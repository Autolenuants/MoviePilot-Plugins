"""把 MoviePilot 当前订阅的缺集与三个动漫渠道的磁力候选对应。"""

from app.chain.media import MediaChain
from app.core.context import MediaInfo
from app.db.subscribe_oper import SubscribeOper
from app.log import logger
from app.schemas.types import MediaType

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


class SubscriptionSync:
    def __init__(self, config, registry):
        self.config = config
        self.registry = registry
        self.completion = SubscribeHandler()
        self.rules = PlatformRuleService()

    def search(self, query):
        results = []
        for rank, key in enumerate(self.config["search_source_order"]):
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

    def run(self, sub, queue):
        if not self.included(sub):
            return
        media = subscription_media(sub)
        if not is_anime_media(media, {"category": getattr(sub, "media_category", ""),
                                     "bangumi_id": getattr(sub, "bangumiid", None),
                                     "anilist_id": getattr(sub, "anilistid", None)}):
            return
        movie = media.type == MediaType.MOVIE
        season = int(sub.season if sub.season is not None else 1) if not movie else None
        start = max(1, int(sub.start_episode or 1))
        wanted = {1} if movie else set(range(start, int(sub.total_episode or 0) + 1))
        identity = target_identity(sub)
        wanted -= positive_ints(sub.note or []) | queue.covered(identity)
        if not wanted:
            return
        source, media_id = media_identity(sub)
        query = SearchQuery(media, media.type, season, tuple(sorted(wanted)) if not movie else (), subscribe=sub)
        for row in self.search(query):
            episodes = positive_ints(row.get("episodes") or [])
            if movie and (episodes or extract_season(row["title"]) is not None):
                continue
            covered = wanted & ({1} if movie else episodes)
            if not covered:
                continue
            target = {"identity": identity, "episodes": sorted(covered),
                      "media": {"title": sub.name or media.title,
                                "type": media.type.value, "year": getattr(sub, "year", None) or getattr(media, "year", None),
                                "tmdb_id": getattr(media, "tmdb_id", None), "season": season,
                                "media_source": source, "media_id": media_id,
                                "custom_words": getattr(sub, "custom_words", None),
                                "media_category": getattr(sub, "media_category", None)}}
            result = queue.submit(row["url"], row["title"], target, channel=row.get("source") or "")
            if result["success"]:
                wanted -= covered
                if not wanted:
                    break
