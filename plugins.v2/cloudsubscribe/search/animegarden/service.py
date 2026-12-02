"""AnimeGarden 搜索服务。"""

import time
from threading import RLock
from typing import Any, Dict, List, Optional

from app.log import logger

from .client import AnimeGardenClient, AnimeGardenClientError
from ..matching import normalize_season
from ..pipeline import build_candidates, merge_rows, query_allows_movie, search_keywords
from ...core.search import SearchQuery


class AnimeGardenSearchService:
    """基于 AnimeGarden REST API 的动漫搜索实现。"""

    _CACHE_TTL = 300
    _CACHE_MAXSIZE = 64

    def __init__(
            self,
            client: AnimeGardenClient,
            result_limit: int = 50,
            config: Optional[Dict[str, Any]] = None,
    ):
        self._client = client
        self._result_limit = max(1, min(int(result_limit or 50), 200))
        self._config = dict(config or {})
        self._cache: Dict[str, tuple] = {}
        self._lock = RLock()

    def _cached_search(self, keyword: str, page_size: int) -> List[Dict[str, Any]]:
        cache_key = f"{keyword}|{page_size}"
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached and time.monotonic() - cached[0] < self._CACHE_TTL:
                return cached[1]
        rows = self._client.search(keyword=keyword, page=1, page_size=page_size)
        with self._lock:
            if len(self._cache) >= self._CACHE_MAXSIZE:
                self._cache.pop(next(iter(self._cache)))
            self._cache[cache_key] = (time.monotonic(), rows)
        return rows

    def clear_cache(self) -> int:
        with self._lock:
            count = len(self._cache)
            self._cache.clear()
            return count

    def search(self, query: SearchQuery) -> List[Dict[str, Any]]:
        is_list_mode = bool(getattr(query, "resource_list_mode", False))
        strict = not is_list_mode
        season = normalize_season(getattr(query, "season", None))
        limit = int(getattr(query, "result_limit", None) or self._result_limit)

        keywords = search_keywords(query, limit=3)
        if not keywords:
            return []

        page_size = 200 if is_list_mode else max(100, limit * 4)
        groups = []
        for keyword in keywords:
            try:
                group = self._cached_search(keyword, page_size)
            except AnimeGardenClientError as exc:
                logger.warning(f"[ANIMEGARDEN] 关键词={keyword} 请求异常：{exc}")
                continue
            groups.append(group)
            # 首个关键词已取满一页时，补充关键词的边际收益很低
            if len(group) >= page_size:
                break
        rows = merge_rows(*groups)
        logger.debug(f"[ANIMEGARDEN] 关键词={keywords}，原始条目={len(rows)}")

        if not rows:
            return []

        results = build_candidates(
            rows,
            source="animegarden",
            query=query,
            season=season,
            config=self._config,
            prefix="animegarden",
            strict=strict,
            limit=limit,
            allow_movie=query_allows_movie(query),
            log_prefix="[ANIMEGARDEN]",
        )
        logger.info(f"[ANIMEGARDEN] 候选={len(results)}（列表模式={is_list_mode}）")
        return results

