"""AnimeGarden REST API 搜索客户端。

Anime Garden 是动漫花园（dmhy.org）的第三方聚合站，
接口规范见 https://animes.garden/docs/api 。
"""

from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlparse

from ...utils.http_client import (
    RequestGate,
    gated_request,
    normalize_proxies,
    request_error_summary,
    requests,
)


class AnimeGardenClientError(Exception):
    """AnimeGarden 客户端异常。"""


class AnimeGardenClient:
    """AnimeGarden API 客户端，使用共享门控 RequestGate。"""

    _HEADERS = {
        "User-Agent": "MoviePilot-CloudSubscribe-AnimeGarden/2.0",
        "Accept": "application/json",
    }
    _FRONTEND_HOSTS = {"animes.garden", "www.animes.garden"}

    def __init__(
            self,
            base_url: str = "https://api.animes.garden",
            timeout: int = 30,
            interval: float = 1.0,
            proxy: Optional[str] = None,
    ):
        raw_base = str(base_url or "https://api.animes.garden").strip().rstrip("/")
        parsed = urlparse(raw_base)
        # 用户填的是网站前台地址时自动换成官方 API 域名
        if parsed.netloc in self._FRONTEND_HOSTS:
            raw_base = f"{parsed.scheme or 'https'}://api.animes.garden"
        self.base_url = raw_base
        if urlparse(self.base_url).scheme not in {"http", "https"}:
            raise ValueError("AnimeGarden 服务地址必须为 HTTP(S)")
        self.timeout = max(5, min(int(timeout or 30), 60))
        self.interval = max(0.5, min(float(interval or 1.0), 30.0))
        self._proxy_address = proxy
        self.proxies = normalize_proxies(proxy)
        self._gate = RequestGate.shared(
            "AnimeGarden",
            f"{self.base_url}|{self._proxy_address}",
            request_interval=self.interval,
            minimum_interval=0.5,
            serial_requests=False,
        )

    def search(
            self,
            keyword: str,
            page: int = 1,
            page_size: int = 100,
            exclude: Optional[Iterable[str]] = None,
    ) -> List[Dict[str, Any]]:
        """按关键词检索资源，返回归一化后的条目。"""
        query_params: List[tuple] = [
            ("page", max(1, int(page or 1))),
            ("pageSize", max(1, min(int(page_size or 100), 200))),
        ]
        text = str(keyword or "").strip()
        if text:
            query_params.append(("include", text))
        for item in exclude or []:
            value = str(item or "").strip()
            if value:
                query_params.append(("exclude", value))

        def _requester() -> Any:
            return requests.get(
                f"{self.base_url}/resources",
                params=query_params,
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
                initial_delay=0.8,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            summary = request_error_summary(exc)
            raise AnimeGardenClientError(f"请求 AnimeGarden 失败：{summary}") from exc

        resources = payload.get("resources") if isinstance(payload, dict) else None
        if not isinstance(resources, list):
            return []
        return [self.normalize(row) for row in resources if isinstance(row, dict)]

    @staticmethod
    def normalize(row: Dict[str, Any]) -> Dict[str, Any]:
        """把 API 条目转换成渠道无关的候选行。"""
        fansub = row.get("fansub")
        fansub_name = fansub.get("name") if isinstance(fansub, dict) else None
        return {
            "title": str(row.get("title") or "").strip(),
            "url": str(row.get("magnet") or "").strip(),
            "size": int(row.get("size") or 0),
            "pubdate": str(row.get("createdAt") or ""),
            "fansub": fansub_name,
            "source_url": str(row.get("href") or ""),
            "provider_data": {
                "provider": str(row.get("provider") or ""),
                "provider_id": str(row.get("providerId") or ""),
                "category": str(row.get("type") or ""),
            },
        }
