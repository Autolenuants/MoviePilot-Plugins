"""动漫渠道的公共候选构建流水线。

三个动漫渠道（Mikan / AnimeGarden / AniBT）拿到的原始条目形态各不相同，
但「标题归属判定 → 季度判定 → 集数解析 → 字幕组过滤 → 排序」这一步完全一致，
统一收敛到这里，避免各渠道各写一套导致行为漂移。
"""

from typing import Any, Dict, Iterable, List, Optional

from app.log import logger

from .btih import magnet_hash
from .matching import (
    build_search_titles,
    extract_season,
    missing_episode_coverage,
    normalize_season,
    positive_ints,
    release_matches,
    search_keyword_candidates,
    season_alignment,
    strip_season_text,
)
from .subs_filter import (
    build_anime_candidate,
    filter_fansubs,
    release_episodes,
    release_group,
    is_pack_release,
    release_season_matches,
    sort_candidates,
)

#: 只在动漫渠道之间使用的「目标季度」配置键，用于排除特别篇
_TARGET_SEASON_KEY = "_target_season"


def resolve_limit(limit: Optional[int], default: int) -> int:
    """统一候选上限计算。"""
    try:
        value = int(limit or 0)
    except (TypeError, ValueError):
        value = 0
    return max(1, min(value or default, 200))


def build_candidates(
        rows: Iterable[Dict[str, Any]],
        *,
        source: str,
        query: Any,
        season: Optional[int],
        config: Optional[Dict[str, Any]] = None,
        prefix: str = "",
        strict: bool = True,
        limit: int = 50,
        allow_movie: bool = True,
        log_prefix: str = "",
) -> List[Dict[str, Any]]:
    """把渠道原始条目转换成统一候选并按偏好排序。

    :param rows: 渠道原始条目，至少包含 ``title`` 与 ``url``
    :param season: 目标季号
    :param strict: True 时丢弃生肉/无中文字幕/命中排除规则的资源
    :param allow_movie: 目标不是剧场版时置 False
    :param log_prefix: 日志前缀，如 ``[MIKAN]``
    """
    season_num = normalize_season(season)
    titles, aliases = build_search_titles(query)
    if not titles:
        return []

    cfg = dict(config or {})
    profile = getattr(query, "profile", "airing")
    cfg.update(cfg.get("profiles", {}).get(profile, {}))
    cfg[_TARGET_SEASON_KEY] = season_num

    candidates: List[Dict[str, Any]] = []
    seen_hash = set()
    matched_count = 0

    for row in rows or []:
        title = str(row.get("title") or "").strip()
        url = str(row.get("url") or row.get("magnet") or "").strip()
        digest = magnet_hash(url)
        if not title or not digest:
            continue
        if not release_matches(title, titles, season_num, allow_movie=allow_movie):
            continue
        matched_count += 1

        # 渠道已给出结构化集数/季度时以其为准（AniBT 的 episodeKey 就是权威值）
        episodes = row.get("episodes")
        if not isinstance(episodes, list) or not episodes:
            if not release_season_matches(title, season_num):
                continue
            episodes = release_episodes(title, season_num)
        alignment = row.get("alignment")
        if not isinstance(alignment, int):
            alignment = season_alignment(title, season_num)

        candidate = build_anime_candidate(
            title=title,
            magnet=url,
            size=int(row.get("size") or 0),
            source=source,
            season=season_num,
            fansub=row.get("fansub"),
            extra={
                "filter_title": row.get("filter_title"),
                "season_alignment": alignment,
                "source_url": str(row.get("source_url") or ""),
                "torrent_url": row.get("torrent_url"),
                "pubdate": str(row.get("pubdate") or ""),
                "update_time": str(row.get("pubdate") or ""),
                "provider_data": dict(row.get("provider_data") or {}),
            },
        )
        if profile == "movie" and (episodes or extract_season(title) is not None):
            continue
        candidate["is_pack"] = is_pack_release(title, episodes)
        candidate["fansub_identity"] = release_group(title, candidate.get("fansub"))
        if profile == "finished" and (not candidate["is_pack"] or not set(getattr(query, "season_episodes", ())).issubset(episodes)):
            continue
        if getattr(query, "locked_group", "") and candidate["fansub_identity"] != query.locked_group:
            continue
        candidate["episodes"] = list(episodes)
        candidate["preview_episodes"] = {str(season_num): list(episodes)}
        if row.get("preview_episodes_authoritative"):
            candidate["preview_episodes_authoritative"] = True

        key = digest
        if key in seen_hash:
            continue
        seen_hash.add(key)
        candidates.append(candidate)

    # 订阅搜索只关心「缺的那几集」：先按覆盖度排，再按偏好排。
    # 否则结果上限（如 10 条）会被不覆盖目标集数的合集占满，
    # 真正命中缺失集的单集资源进不了候选窗口，表现为「有资源却搜不到」。
    targets = positive_ints(getattr(query, "target_episodes", ()) or ())
    if targets:
        for candidate in candidates:
            rank, _covered = missing_episode_coverage(candidate, season_num, targets)
            candidate["coverage_rank"] = rank

    filtered = filter_fansubs(candidates, config=cfg, prefix=prefix, strict=strict)
    if log_prefix:
        logger.debug(
            f"{log_prefix} 匹配={matched_count}，可用候选={len(filtered)}（strict={strict}）"
        )
    return sort_candidates(filtered)[:resolve_limit(limit, limit)]


def merge_rows(*groups: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按标题+磁力合并多关键词的检索结果。"""
    merged: List[Dict[str, Any]] = []
    seen = set()
    for group in groups:
        for row in group or []:
            title = str(row.get("title") or "")
            url = str(row.get("url") or "")
            key = (title, url.split("&dn=")[0])
            if not title or key in seen:
                continue
            seen.add(key)
            merged.append(row)
    return merged


def query_allows_movie(query: Any) -> bool:
    """目标本身是剧场版时才允许剧场版资源参与匹配。"""
    media_type = str(getattr(query, "media_type", "") or "").lower()
    if "movie" in media_type or "电影" in media_type:
        return True
    mediainfo = getattr(query, "mediainfo", None)
    category = str(getattr(mediainfo, "category", "") or "")
    return "电影" in category or "剧场版" in category


def search_keywords(query: Any, limit: int = 3) -> List[str]:
    """构造搜索关键词：优先原文标题，其次去掉季号的作品名，最后是别名。

    订阅标题常带「第二季」「S2」这类后缀，直接拿去站点搜索会显著缩小召回，
    因此同时补一条去掉季号的版本。
    """
    titles, aliases = build_search_titles(query)
    stripped = []
    for title in titles[:2]:
        bare = strip_season_text(title)
        if bare and bare != title and len(bare) >= 2:
            stripped.append(bare)
    ordered = []
    for item in [*titles[:1], *stripped, *titles[1:]]:
        if item and item not in ordered:
            ordered.append(item)
    return search_keyword_candidates(ordered, aliases, limit=limit)
