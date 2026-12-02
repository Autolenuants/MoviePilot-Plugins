"""AniBT 搜索服务。"""

from typing import Any, Dict, List, Optional, Tuple

from app.log import logger

from .client import AniBTClient, AniBTClientError
from ..matching import (
    build_search_titles,
    extract_season,
    normalize_season,
    title_matches,
    title_without_season,
)
from ..pipeline import build_candidates, query_allows_movie, search_keywords
from ...core.search import SearchQuery

#: bgm 条目与目标作品的最低匹配分，低于该值视为「搜到的不是这部番」
_MIN_MATCH_SCORE = 60
#: 单次搜索最多展开的 bgm 条目数（每个条目要额外请求一次字幕组接口）
_MAX_BGM_EXPAND = 2


class AniBTSearchService:
    """基于 AniBT Open API 的动漫搜索实现。

    AniBT 的资源按 bgm.tv 番剧条目归档，因此检索路径是
    「番剧名 → bgmId → 该番剧下全部字幕组资源」，季度由 bgm 条目本身决定，
    不会出现同一部番不同季度资源混在一起的问题。
    """

    def __init__(
            self,
            client: AniBTClient,
            result_limit: int = 50,
            config: Optional[Dict[str, Any]] = None,
    ):
        self._client = client
        self._result_limit = max(1, min(int(result_limit or 50), 200))
        self._config = dict(config or {})

    def clear_cache(self) -> int:
        # AniBT 侧没有本地缓存，保持接口契约即可
        return 0

    # ------------------------------------------------------------------ 打分
    @staticmethod
    def _name_score(entry: Dict[str, Any], titles: List[str]) -> int:
        names = [
            str(entry.get(key) or "").strip()
            for key in ("nameCn", "name")
            if str(entry.get(key) or "").strip()
        ]
        best = 0
        for title in titles:
            expected_clean = title_without_season(title)
            if len(expected_clean) < 2:
                continue
            for name in names:
                if title_matches(name, [title]):
                    best = max(best, 100)
                    continue
                name_clean = title_without_season(name)
                if not name_clean:
                    continue
                if expected_clean == name_clean:
                    best = max(best, 100)
                elif name_clean.startswith(expected_clean) or expected_clean.startswith(name_clean):
                    best = max(best, 80)
                elif expected_clean in name_clean or name_clean in expected_clean:
                    best = max(best, 60)
        return best

    @classmethod
    def _score_entry(
            cls,
            entry: Dict[str, Any],
            titles: List[str],
            season: int,
            year: str,
    ) -> int:
        score = cls._name_score(entry, titles)
        if score <= 0:
            return 0

        name = str(entry.get("nameCn") or entry.get("name") or "")
        entry_season = extract_season(name)
        if entry_season is not None:
            if entry_season != season:
                return 0
            score += 40
        elif season == 1:
            score += 30

        entry_year = str(entry.get("seasonYear") or "")
        if year and entry_year:
            if entry_year == year:
                score += 20
            else:
                try:
                    gap = abs(int(entry_year) - int(year))
                except (TypeError, ValueError):
                    gap = 99
                score += 10 if gap <= 1 else 0
        return score

    # ------------------------------------------------------------------ 搜索
    def _resolve_bangumi(
            self,
            keywords: List[str],
            titles: List[str],
            aliases: List[str],
            season: int,
            year: str,
    ) -> List[Tuple[int, Dict[str, Any], int]]:
        """把番剧名解析成若干 (bgmId, 条目, 分数)。"""
        queries: List[str] = list(keywords)
        for alias in aliases[:1]:
            if alias and alias not in queries:
                queries.append(alias)

        found: Dict[int, Tuple[Dict[str, Any], int]] = {}
        for keyword in keywords:
            try:
                entries = self._client.search_bangumi(keyword, limit=10)
            except AniBTClientError as exc:
                logger.warning(f"[ANIBT] 关键词={keyword} 搜索异常：{exc}")
                continue
            for entry in entries:
                bgm_id = entry.get("bgmId")
                if not bgm_id:
                    continue
                score = self._score_entry(entry, titles, season, year)
                if score < _MIN_MATCH_SCORE:
                    continue
                previous = found.get(int(bgm_id))
                if previous is None or score > previous[1]:
                    found[int(bgm_id)] = (entry, score)
            if found:
                break

        ordered = sorted(found.items(), key=lambda kv: -kv[1][1])
        return [(bgm_id, entry, score) for bgm_id, (entry, score) in ordered[:_MAX_BGM_EXPAND]]

    def search(self, query: SearchQuery) -> List[Dict[str, Any]]:
        is_list_mode = bool(getattr(query, "resource_list_mode", False))
        strict = not is_list_mode
        season = normalize_season(getattr(query, "season", None))
        limit = int(getattr(query, "result_limit", None) or self._result_limit)

        titles, aliases = build_search_titles(query)
        if not titles:
            return []
        keywords = search_keywords(query, limit=2)

        mediainfo = getattr(query, "mediainfo", None)
        year = str(getattr(mediainfo, "year", "") or "")

        targets = self._resolve_bangumi(keywords, titles, aliases, season, year)
        if not targets:
            logger.debug(f"[ANIBT] 未匹配到 bgm 番剧：{titles[:2]}")
            return []

        rows: List[Dict[str, Any]] = []
        for bgm_id, entry, score in targets:
            try:
                payload = self._client.anime_groups(bgm_id)
            except AniBTClientError as exc:
                logger.warning(f"[ANIBT] bgmId={bgm_id} 资源拉取失败：{exc}")
                continue
            rows.extend(self._flatten(payload, season, score))

        logger.debug(f"[ANIBT] bgm 命中={[t[0] for t in targets]}，原始条目={len(rows)}")
        if not rows:
            return []

        results = build_candidates(
            rows,
            source="anibt",
            query=query,
            season=season,
            config=self._config,
            prefix="anibt",
            strict=strict,
            limit=limit,
            allow_movie=query_allows_movie(query),
            log_prefix="[ANIBT]",
        )
        logger.info(f"[ANIBT] 候选={len(results)}（列表模式={is_list_mode}）")
        return results

    def _flatten(self, payload: Dict[str, Any], season: int, score: int) -> List[Dict[str, Any]]:
        """把字幕组响应摊平成候选行。"""
        title_info = payload.get("title") or {}
        primary = str(title_info.get("primary") or title_info.get("chinese") or "")
        rows: List[Dict[str, Any]] = []
        for group in payload.get("groups") or []:
            if not isinstance(group, dict):
                continue
            group_name = str(group.get("name") or group.get("slug") or "")
            for item in group.get("items") or []:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip()
                magnet = str(item.get("magnet") or "").strip()
                if not title or not magnet:
                    continue
                episodes = AniBTClient.parse_episode_key(item.get("episodeKey"))
                marker = AniBTClient.subtitle_marker(item)
                rows.append({
                    "title": title,
                    "url": magnet,
                    "size": int(item.get("size") or 0),
                    "pubdate": str(item.get("publishedAt") or ""),
                    "fansub": group_name,
                    # 仅用于字幕/生肉判定的文本，不参与展示
                    "filter_title": f"{title}{marker}",
                    "episodes": episodes,
                    "alignment": 2,
                    "preview_episodes_authoritative": bool(episodes),
                    "source_url": f"{self._client.base_url}/anime/{payload.get('bgmId')}",
                    "provider_data": {
                        "release_id": str(item.get("releaseId") or ""),
                        "bgm_id": str(payload.get("bgmId") or ""),
                        "group": group_name,
                        "resolution": str(item.get("resolution") or ""),
                        "subtitle": str(item.get("subtitle") or ""),
                        "episode_key": str(item.get("episodeKey") or ""),
                        "anime_title": primary,
                        "match_score": score,
                    },
                })
        return rows

