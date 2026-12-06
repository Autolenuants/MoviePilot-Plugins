"""在 MoviePilot 的订阅资源创建下载前匹配目标并执行接管策略。"""

import json

from app.db.subscribe_oper import SubscribeOper
from app.log import logger
from app.schemas.types import MediaType

from .media import media_identity
from .subscription_sync import target_identity
from ..search.matching import is_anime_media, positive_ints


def intercept_subscription(data, config, sync, queue):
    """仅处理有明确订阅来源、媒体身份和季集范围的下载请求。"""
    origin = getattr(data, "origin", None)
    if getattr(data, "cancel", False):
        return
    try:
        source = json.loads(origin.partition("|")[2])
        sid = int(source["id"])
    except (ValueError, TypeError, KeyError):
        return
    policy = config["takeover_policy"]
    for override in ("only", "fallback"):
        if str(sid) in map(str, config[f"takeover_{override}_ids"]):
            policy = override
    if policy == "off":
        return
    context = getattr(data, "context", None)
    media = getattr(context, "media_info", None)
    meta = getattr(context, "meta_info", None)
    sub = SubscribeOper().get(sid)
    if not sub or not sync.included(sub) or not media or not meta:
        return
    identity = media_identity(sub)
    if not all(identity) or identity != media_identity(media) or identity != media_identity(source):
        return
    hints = {
        "category": getattr(sub, "media_category", ""),
        "bangumi_id": getattr(sub, "bangumiid", None),
        "anilist_id": getattr(sub, "anilistid", None),
    }
    if getattr(media.type, "value", None) != sub.type or not is_anime_media(
        media, hints, allow_other_languages=True
    ):
        return
    if media.type == MediaType.MOVIE:
        requested = {1}
    elif media.type == MediaType.TV:
        season = int(sub.season if sub.season is not None else 1)
        seasons = getattr(meta, "season_list", None) or [1]
        if set(seasons) != {season} or source.get("season") not in (season, None):
            return
        requested = positive_ints(getattr(data, "episodes", None) or getattr(meta, "episode_list", None) or [])
        start, end = int(sub.start_episode or 1), int(sub.total_episode or 0)
        if not requested and end >= start:
            requested = set(range(start, end + 1))
        if not requested or min(requested) < start or (end and max(requested) > end):
            return
    else:
        return
    key = target_identity(sub)
    try:
        if queue.account:
            sync.run(sub, queue, requested=requested, media=media, require_full=policy == "fallback")
    except Exception as exc:
        logger.warning(f"订阅 {sid} 的 115 接管检索失败：{exc}")
    confirmed = queue.covered(key, confirmed=True)
    missing = requested - positive_ints(sub.note or []) - confirmed
    if not missing:
        reason = "请求的季集已完成或已由 115 受理"
    elif policy == "only":
        reason = "仅用 115，等待合规资源或受理确认"
    elif requested & queue.covered(key):
        reason = "请求中已有 115 任务，等待缺集单独匹配，避免整包重复下载"
    else:
        return
    data.cancel = True
    data.source = "115动漫离线助手"
    data.reason = reason
    logger.info(f"已接管订阅 {sid}《{sub.name}》：{reason}")
