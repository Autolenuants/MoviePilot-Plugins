"""AniBT（anibt.net）Open API 客户端。

AniBT 以 bgm.tv 番剧条目为主键组织资源，检索分两步：
先用 ``/api/bgm/search`` 把番剧名映射成 ``bgmId``，
再用 ``/api/anime/groups`` 取该番剧下各字幕组的资源列表。
接口文档见 https://wiki.anibt.net/docs/open-api/reference 。
"""

from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from ...utils.http_client import (
    RequestGate,
    gated_request,
    normalize_proxies,
    request_error_summary,
    requests,
)


class AniBTClientError(Exception):
    """AniBT 客户端异常。"""


class AniBTClient:
    """AniBT API 客户端。"""

    _HEADERS = {
        "User-Agent": "MoviePilot-CloudSubscribe-AniBT/1.0",
        "Accept": "application/json",
    }

    def __init__(
            self,
            base_url: str = "https://anibt.net",
            timeout: int = 30,
            interval: float = 1.5,
            proxy: Optional[str] = None,
    ):
        self.base_url = str(base_url or "https://anibt.net").strip().rstrip("/")
        if urlparse(self.base_url).scheme not in {"http", "https"}:
            raise ValueError("AniBT 服务地址必须为 HTTP(S)")
        self.timeout = max(5, min(int(timeout or 30), 60))
        self.interval = max(1.0, min(float(interval or 1.5), 30.0))
        self._proxy_address = proxy
        self.proxies = normalize_proxies(proxy)
        # AniBT 对单 IP 有 30~60 次/分钟的限额，串行请求更安全
        self._gate = RequestGate.shared(
            "AniBT",
            f"{self.base_url}|{self._proxy_address}",
            request_interval=self.interval,
            minimum_interval=1.0,
            serial_requests=True,
        )

    def _get_json(self, path: str, params: Dict[str, Any], action: str) -> Any:
        def _requester() -> Any:
            return requests.get(
                f"{self.base_url}{path}",
                params=params,
                timeout=self.timeout,
                proxies=self.proxies,
                headers=self._HEADERS,
            )

        try:
            response = gated_request(
                self._gate,
                _requester,
                retry_exceptions=(requests.exceptions.Timeout, requests.exceptions.ConnectionError),
                max_retries=2,
                initial_delay=1.0,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            summary = request_error_summary(exc)
            raise AniBTClientError(f"{action}失败：{summary}") from exc

        if not isinstance(payload, dict) or not payload.get("ok"):
            message = ""
            if isinstance(payload, dict):
                message = str((payload.get("error") or {}).get("message") or "")
            raise AniBTClientError(f"{action}失败：{message or '返回结构异常'}")
        return payload.get("data")

    def search_bangumi(self, keyword: str, limit: int = 10) -> List[Dict[str, Any]]:
        """把番剧名映射为 bgm.tv 条目列表。"""
        data = self._get_json(
            "/api/bgm/search",
            {"q": str(keyword).strip(), "limit": max(1, min(int(limit or 10), 25))},
            "搜索 AniBT 番剧",
        )
        return [item for item in (data or []) if isinstance(item, dict)]

    def anime_groups(self, bgm_id: int) -> Dict[str, Any]:
        """获取指定 bgmId 下的字幕组与最近资源。"""
        data = self._get_json(
            "/api/anime/groups",
            {"bgmId": int(bgm_id)},
            "获取 AniBT 番剧资源",
        )
        return data if isinstance(data, dict) else {}

    @staticmethod
    def subtitle_marker(item: Dict[str, Any]) -> str:
        """把结构化字幕字段翻译成可复用的中文字幕标记。"""
        subtitle = str(item.get("subtitle") or "").upper()
        if subtitle == "NONE":
            return " 生肉"
        if subtitle == "EXTERNAL":
            return " 外挂"
        mode = " 内封" if subtitle in {"EMBEDDED", "SOFTSUB", "HARDSUB", "BURNED_IN"} else ""
        languages = {
            str(lang).upper() for lang in (item.get("language") or []) if str(lang).strip()
        }
        has_chs = "CHS" in languages
        has_cht = "CHT" in languages
        if has_chs and has_cht:
            return mode + " 简繁"
        if has_chs:
            return mode + " 简体"
        if has_cht:
            return mode + " 繁体"
        return " 日语"

    @staticmethod
    def parse_episode_key(value: Any) -> List[int]:
        """解析 AniBT 的 episodeKey：``5`` / ``1-13`` / ``5.5``。"""
        text = str(value or "").strip()
        if not text:
            return []
        if "-" in text:
            start, _, end = text.partition("-")
            try:
                first, last = int(start), int(end)
            except (TypeError, ValueError):
                return []
            if 0 < first <= last <= 999 and (last - first) <= 200:
                return list(range(first, last + 1))
            return []
        try:
            number = int(float(text))
        except (TypeError, ValueError):
            return []
        return [number] if number > 0 else []
