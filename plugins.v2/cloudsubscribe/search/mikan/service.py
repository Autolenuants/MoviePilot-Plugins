"""蜜柑计划（Mikan）搜索服务。"""

import time
from threading import RLock
from typing import Any, Dict, List, Optional

from app.log import logger

from .client import MikanClient, MikanClientError
from ..matching import extract_mikan_rss_params, normalize_season
from ..pipeline import build_candidates, merge_rows, query_allows_movie, search_keywords
from ...core.search import SearchQuery


class MikanSearchService:
    """蜜柑计划检索服务：关键词搜索页 + 订阅 RSS 直达。"""

    _CACHE_TTL = 300
    _CACHE_MAXSIZE = 64

    def __init__(
            self,
            client: MikanClient,
            result_limit: int = 50,
            config: Optional[Dict[str, Any]] = None,
    ):
        self._client = client
        self._result_limit = max(1, min(int(result_limit or 50), 200))
        self._config = dict(config or {})
        self._cache: Dict[str, tuple] = {}
        self._lock = RLock()

    # ------------------------------------------------------------------ 缓存
    def _cached_search(self, keyword: str) -> List[Dict[str, Any]]:
        with self._lock:
            cached = self._cache.get(keyword)
            if cached and time.monotonic() - cached[0] < self._CACHE_TTL:
                return cached[1]
        rows = self._client.search_html(keyword)
        with self._lock:
            if len(self._cache) >= self._CACHE_MAXSIZE:
                self._cache.pop(next(iter(self._cache)))
            self._cache[keyword] = (time.monotonic(), rows)
        return rows

    def clear_cache(self) -> int:
        with self._lock:
            count = len(self._cache)
            self._cache.clear()
            return count

    # ------------------------------------------------------------------ 搜索
    def _rss_rows(self, query: SearchQuery) -> List[Dict[str, Any]]:
        """订阅链接自带 Mikan 参数时直接拉 RSS，避免关键词搜索的召回损失。"""
        candidates: List[str] = []
        subscribe = getattr(query, "subscribe", None)
        if subscribe:
            for attr in ("url", "rss_url", "name", "custom_words"):
                value = getattr(subscribe, attr, None)
                if value and ("mikan" in str(value).lower() or "bangumiId=" in str(value)):
                    candidates.append(str(value))
        mediainfo = getattr(query, "mediainfo", None)
        if mediainfo:
            meta = getattr(mediainfo, "source_meta", {}) or {}
            if isinstance(meta, dict) and meta.get("mikan_id"):
                candidates.append(f"bangumiId={meta['mikan_id']}")

        for text in candidates:
            params = extract_mikan_rss_params(text)
            if not params:
                continue
            bangumi_id, subgroup_id = params
            try:
                rows = self._client.fetch_rss(
                    bangumi_id=bangumi_id,
                    subgroup_id=subgroup_id,
                    rss_url=text if "RSS/Bangumi" in text else None,
                )
            except Exception as exc:
                logger.debug(f"[MIKAN] 订阅 RSS 拉取失败，回退关键词搜索：{exc}")
                return []
            if rows:
                logger.debug(f"[MIKAN] 订阅 RSS 命中，条目数={len(rows)}")
                return rows
        return []

    def search(self, query: SearchQuery) -> List[Dict[str, Any]]:
        is_list_mode = bool(getattr(query, "resource_list_mode", False))
        strict = not is_list_mode
        season = normalize_season(getattr(query, "season", None))
        limit = int(getattr(query, "result_limit", None) or self._result_limit)

        rows: List[Dict[str, Any]] = []
        rss_rows = self._rss_rows(query)
        if rss_rows:
            rows = rss_rows
        else:
            keywords = search_keywords(query, limit=3)
            groups = []
            for keyword in keywords:
                try:
                    group = self._cached_search(keyword)
                except MikanClientError as exc:
                    logger.warning(f"[MIKAN] 关键词={keyword} 请求异常：{exc}")
                    continue
                groups.append(group)
                # Mikan 的搜索是子串匹配，首个关键词已有充足结果时无需再发请求
                if len(group) >= 100:
                    break
            rows = merge_rows(*groups)
            logger.debug(f"[MIKAN] 关键词={keywords}，原始条目={len(rows)}")

        if not rows:
            return []

        results = build_candidates(
            rows,
            source="mikan",
            query=query,
            season=season,
            config=self._config,
            prefix="mikan",
            strict=strict,
            limit=limit,
            allow_movie=query_allows_movie(query),
            log_prefix="[MIKAN]",
        )
        logger.info(f"[MIKAN] 候选={len(results)}（列表模式={is_list_mode}）")
        return results

