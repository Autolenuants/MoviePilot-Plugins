"""网盘适配器共享的无状态转换和目录操作。"""

from __future__ import annotations

import time
from contextlib import nullcontext
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import PurePosixPath
from random import uniform
from threading import Lock, RLock
from typing import Any, Callable, ClassVar, Dict, FrozenSet, Iterator, List, Mapping, Optional, Sequence

try:
    import requests
except ImportError:  # pragma: no cover - requests is a platform dependency
    requests = None

from app.core.cache import TTLCache
from app.log import logger
from app.utils.string import StringUtils

from ..utils.cache import create_platform_ttl_cache

if requests is not None:
    DRIVE_RETRY_EXCEPTIONS = (
        TimeoutError,
        ConnectionError,
        requests.exceptions.Timeout,
        requests.exceptions.ConnectionError,
    )
else:
    DRIVE_RETRY_EXCEPTIONS = (TimeoutError, ConnectionError)


class DriveRateLimiter:
    """网盘客户端共享的串行请求门控，避免同一账号突发请求触发风控。"""

    _shared: dict[tuple[str, str, float, float], "DriveRateLimiter"] = {}
    _shared_lock = RLock()

    def __init__(self, min_interval: float = 0.5, jitter_ratio: float = 0.2):
        self.min_interval = max(0.0, min(float(min_interval or 0.5), 60.0))
        self.jitter_ratio = max(0.0, min(float(jitter_ratio or 0.0), 0.5))
        self._last_request = 0.0
        self._lock = Lock()

    @classmethod
    def shared(
            cls, provider: str, identity: Any, *, min_interval: float = 0.5,
            jitter_ratio: float = 0.2,
    ) -> "DriveRateLimiter":
        identity_key = sha256(
            str(identity or "").encode("utf-8")
        ).hexdigest()[:16]
        key = (
            str(provider or "drive").strip().lower(),
            identity_key,
            round(float(min_interval or 0.5), 3),
            round(float(jitter_ratio or 0.0), 3),
        )
        with cls._shared_lock:
            limiter = cls._shared.get(key)
            if limiter is None:
                limiter = cls(
                    min_interval=min_interval,
                    jitter_ratio=jitter_ratio,
                )
                cls._shared[key] = limiter
            return limiter

    def _before_request(self) -> None:
        with self._lock:
            elapsed = time.monotonic() - self._last_request
            jitter = self.min_interval * self.jitter_ratio
            interval = self.min_interval + uniform(-jitter, jitter)
            if elapsed < interval:
                time.sleep(interval - elapsed)
            self._last_request = time.monotonic()

    def call(
            self,
            func: Callable,
            *args,
            retry_exceptions: tuple[type[BaseException], ...] = None,
            max_retries: int = 2,
            initial_delay: float = 0.5,
            backoff_factor: float = 2.0,
            **kwargs,
    ):
        """限流执行请求，并仅对调用方指定的瞬态异常指数退避重试。"""
        if retry_exceptions is None:
            retry_exceptions = DRIVE_RETRY_EXCEPTIONS
        retries = max(0, min(int(max_retries or 0), 5))
        delay = max(0.1, min(float(initial_delay or 0.5), 30.0))
        factor = max(1.0, min(float(backoff_factor or 2.0), 4.0))
        for attempt in range(retries + 1):
            self._before_request()
            try:
                return func(*args, **kwargs)
            except retry_exceptions as error:
                if attempt >= retries:
                    raise
                name = getattr(func, "__name__", type(func).__name__)
                logger.debug(
                    f"网盘请求 {name} 失败：{error}，"
                    f"{delay:.2f} 秒后第 {attempt + 1} 次重试"
                )
                time.sleep(delay)
                delay = min(delay * factor, 60.0)


def safe_int(value: Any) -> int:
    """将外部接口值转换为整数，空值和非法值按 0 处理。"""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def positive_int(value: Any) -> Optional[int]:
    """将外部接口值转换为正整数，空值或非正值返回 None。"""
    val = safe_int(value)
    return val if val > 0 else None


def normalize_path(path: str) -> str:
    value = str(path or "/").replace("\\", "/")
    return str(PurePosixPath("/" + value.lstrip("/")))


def create_directory_cache(provider: str, client: Any) -> TTLCache:
    """创建按账号隔离的统一平台目录缓存。"""
    return create_platform_ttl_cache(
        f"{provider}:directories",
        client,
        maxsize=256,
        ttl=5,
    )


class DirectoryPathCache:
    """统一维护网盘路径到目录 ID 的短期映射。"""

    def __init__(
            self,
            provider: str,
            identity: Any,
            root_directory_id: Any,
            *,
            ttl: int = 3600,
            maxsize: int = 2000,
    ):
        self.provider = str(provider or "drive")
        self.root_directory_id = (
            "" if root_directory_id is None else str(root_directory_id)
        )
        self.ttl = max(1, int(ttl or 3600))
        self.maxsize = max(16, int(maxsize or 2000))
        self._cache = create_platform_ttl_cache(
            f"{self.provider}:paths",
            identity,
            maxsize=self.maxsize,
            ttl=self.ttl,
        )
        self.set("/", self.root_directory_id)

    def get(self, path: str) -> Optional[str]:
        value = self._cache.get(normalize_path(path))
        return None if value is None else str(value)

    def set(self, path: str, directory_id: Any) -> None:
        value = "" if directory_id is None else str(directory_id)
        self._cache.set(normalize_path(path), value)

    def delete(self, path: str) -> None:
        self._cache.delete(normalize_path(path))

    def clear(self) -> None:
        self._cache.clear()
        self.set("/", self.root_directory_id)

    def stats(self) -> dict[str, int]:
        return {
            "entries": len(list(self._cache.items())),
            "limit": self.maxsize,
            "ttl_seconds": self.ttl,
        }


def create_directory_path_cache(
        provider: str,
        client: Any,
        root_directory_id: Any,
        *,
        ttl: int = 3600,
        maxsize: int = 2000,
) -> DirectoryPathCache:
    return DirectoryPathCache(
        provider,
        client,
        root_directory_id,
        ttl=ttl,
        maxsize=maxsize,
    )
