"""把 MoviePilot 当前订阅的缺集与三个动漫渠道的磁力候选对应。"""

from datetime import date
from typing import Any, Dict, List, Optional, Set

from app.chain.media import MediaChain
from app.core.context import MediaInfo
from app.db.subscribe_oper import SubscribeOper
from app.log import logger
from app.schemas.types import MediaType

from .config import SOURCES, profile_settings
from .platform_rules import PlatformRuleService
from .media import is_subscribe_best_version, is_actionable_subscribe, media_identity, recognize_media, subscribe_media_key
from .search import SearchQuery
from ..search.btih import magnet_hash
from ..search.matching import extract_season, is_anime_media, positive_ints
from ..search.subs_filter import sort_candidates
from ..handlers.subscription import SubscribeHandler


def target_identity(sub):
    return [int(sub.id), *subscribe_media_key(sub)]


def subscription_media(sub):
    source, media_id = media_identity(sub)
    kind = MediaType(sub.type)
    if source and media_id:
        media = recognize_media(MediaChain(), mtype=kind, media_source=source, media_id=media_id,
                               tmdb_id=getattr(sub, "tmdbid", None), douban_id=getattr(sub, "doubanid", None))
        if media:
            return media
    return MediaInfo(title=sub.name, type=kind, year=getattr(sub, "year", None),
                     original_title=getattr(sub, "original_title", None), tmdb_id=getattr(sub, "tmdbid", None))


def season_profile(media, sub, config, *, season=None):
    """按订阅覆盖设置和 MoviePilot 元数据判断目标季的播出状态。"""
    if media.type == MediaType.MOVIE:
        return "movie"
    for key in ("finished", "airing"):
        if sub is not None and str(sub.id) in set(map(str, config[f"{key}_subscription_ids"])):
            return key
    tmdb = getattr(media, "tmdb_info", None) or {}
    status = str(getattr(media, "status", "") or tmdb.get("status", "")).casefold()
    if status in {"ended", "canceled", "cancelled", "finished", "完结", "已完结"}:
        return "finished"
    if season is None:
        sub_season = getattr(sub, "season", None)
        season = int(sub_season if sub_season is not None else 1)
    last = tmdb.get("last_episode_to_air") or {}
    if (last.get("season_number") or 0) > season:
        return "finished"
    if last.get("season_number") == season and last.get("episode_type") == "finale":
        return "finished"
    today = date.today().isoformat()
    for entry in getattr(media, "season_info", None) or []:
        air_date = entry.get("air_date")
        if (entry.get("season_number") or 0) > season and air_date and air_date <= today:
            return "finished"
    return "airing"


def subscription_episodes(media: Any, sub: Any, season: Optional[int]) -> Set[int]:
    """获取订阅季的应有集数，优先使用订阅设置"""
    start = max(1, int(getattr(sub, "start_episode", None) or 1))
    total = int(getattr(sub, "total_episode", None) or 0)
    if not total:
        total = max(positive_ints((getattr(media, "seasons", {}) or {}).get(season, [])), default=0)
    return set(range(start, total + 1))


def target_media(media: Any, season: Optional[int], sub: Any = None,
                 source: Optional[str] = None, media_id: Optional[str] = None) -> Dict[str, Any]:
    """生成用于离线任务和媒体整理的作品快照"""
    if sub is not None:
        source, media_id = media_identity(sub)
    return {"title": getattr(sub, "name", None) or media.title, "type": media.type.value,
            "year": getattr(sub, "year", None) or getattr(media, "year", None),
            "tmdb_id": getattr(media, "tmdb_id", None), "season": season,
            "media_source": source, "media_id": media_id,
            "custom_words": getattr(sub, "custom_words", None),
            "media_category": getattr(sub, "media_category", None)}


class SubscriptionSync:
    def __init__(self, config, registry):
        self.config = config
        self.registry = registry
        self.completion = SubscribeHandler()
        self.rules = PlatformRuleService()

    def source_order(self, profile: str, include_extra: bool = False) -> List[str]:
        """按用户的渠道顺序搜索，可在手动搜索时追加其他渠道"""
        order = list(profile_settings(self.config, profile)["search_source_order"])
        if include_extra:
            order.extend(key for key in SOURCES if key not in order)
        return order

    def search(self, query, *, include_extra=False):
        results = []
        for rank, key in enumerate(self.source_order(query.profile, include_extra)):
            provider = self.registry.get(key)
            if provider:
                try:
                    results.extend({**item, "source_rank": rank} for item in provider.search(query))
                except Exception as exc:
                    logger.warning(f"{key} 检索失败：{exc}")
        if query.subscribe is not None:
            results = self.rules._filter_by_platform_rules(results, query.mediainfo, query.subscribe)
        seen = set()
        valid = []
        for row in sort_candidates(results):
            digest = magnet_hash(row.get("url"))
            if digest and digest not in seen:
                seen.add(digest)
                valid.append(row)
        return valid

    def included(self, sub):
        include = self.config["subscribe_filter_mode"] == "include"
        values = self.config.get("include_subscribes" if include else "exclude_subscribes")
        selected = str(sub.id) in {str(value) for value in values or []}
        return selected == include and is_actionable_subscribe(sub) and not is_subscribe_best_version(sub)

    def advance(self, target):
        sub = SubscribeOper().get(target["identity"][0])
        if not sub or target_identity(sub) != target["identity"]:
            return True
        if not self.included(sub):
            return False
        return self.completion.check_and_finish_subscribe(sub, subscription_media(sub), target["episodes"]) is not None

    def run(self, sub, queue, *, requested=None, media=None, require_full=False):
        if not self.included(sub):
            logger.debug(f"订阅 {sub.id} 未通过订阅范围、状态或洗版检查")
            return
        media = media or subscription_media(sub)
        if not is_anime_media(media, {"category": getattr(sub, "media_category", ""),
                                     "bangumi_id": getattr(sub, "bangumiid", None),
                                     "anilist_id": getattr(sub, "anilistid", None)},
                              allow_other_languages=True):
            logger.info(f"订阅 {sub.id} {sub.name} 未识别为动画，跳过磁力检索")
            return
        movie = media.type == MediaType.MOVIE
        season = int(sub.season if sub.season is not None else 1) if not movie else None
        start = max(1, int(sub.start_episode or 1))
        identity = target_identity(sub)
        profile = season_profile(media, sub, self.config)
        total = int(sub.total_episode or 0)
        if profile == "finished" and not total:
            total = max(positive_ints((getattr(media, "seasons", {}) or {}).get(season, [])), default=0)
        expected = {1} if movie else set(range(start, total + 1))
        existing = positive_ints(sub.note or []) | queue.covered(identity)
        wanted = expected - existing
        open_ended = profile == "airing" and not total
        if requested is not None:
            wanted = (requested if open_ended else wanted & requested) - existing
            open_ended = False
        if not wanted and not open_ended:
            logger.info(f"订阅 {sub.id} {sub.name} 没有待检索的集数")
            return
        lock = queue.locked_group(identity) if not movie else ""
        query = SearchQuery(media, media.type, season, tuple(sorted(wanted)) if not movie else (), subscribe=sub,
                            profile=profile, locked_group=lock,
                            season_episodes=tuple(sorted(expected)) if profile == "finished" else ())
        results = self.search(query)
        logger.info(f"订阅 {sub.id} {sub.name} 季号 {season} 磁力检索找到 {len(results)} 条候选")
        if open_ended:
            wanted = {ep for row in results for ep in positive_ints(row.get("episodes", [])) if ep >= start} - existing
        if require_full and not movie:
            coverage = {}
            for row in results:
                group = row.get("fansub_identity") if profile == "airing" else "*"
                if group and (not lock or row.get("fansub_identity") == lock):
                    coverage.setdefault(group, set()).update(positive_ints(row.get("episodes") or []))
            viable = {group for group, episodes in coverage.items() if wanted <= episodes}
            if not viable:
                return
            if profile == "airing":
                results = [row for row in results if row.get("fansub_identity") in viable]
        for row in results:
            episodes = positive_ints(row.get("episodes") or [])
            if movie and (episodes or extract_season(row["title"]) is not None):
                continue
            covered = wanted & ({1} if movie else episodes)
            if not covered:
                continue
            group = row.get("fansub_identity")
            if profile == "airing" and (not group or (lock and group != lock)):
                continue
            target = {"release_group": group, "identity": identity, "episodes": sorted(covered),
                      "media": target_media(media, season, sub)}
            result = queue.submit(row["url"], row["title"], target, channel=row.get("source") or "", profile=profile)
            if result.get("status") == "submitting":
                break
            if result["success"]:
                if profile == "airing":
                    lock = group
                wanted -= covered
                if not wanted:
                    break
