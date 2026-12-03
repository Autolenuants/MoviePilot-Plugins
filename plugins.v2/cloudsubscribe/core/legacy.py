"""从 1.x 队列恢复已受理的 115 磁力，不执行旧的文件操作。"""

from datetime import datetime

from app.db.subscribe_oper import SubscribeOper

from .media import media_identity
from .subscription_sync import target_identity
from ..search.btih import magnet_hash
from ..search.matching import positive_ints


def restore_pending(store, queue):
    history = store.repositories.history
    for item in (store.load(store.OFFLINE_PENDING_KEY) or {}).values():
        if not isinstance(item, dict) or item.get("task_type") != "magnet":
            continue
        uri = item.get("share_url")
        digest = magnet_hash(uri)
        if not digest or str(item.get("drive") or item.get("drive_key") or "115") != "115":
            continue
        record_id = f"115:{queue.account}:{digest}"
        existing = history.get_record(record_id)
        media = item.get("mediainfo") or {}
        targets = []
        sub = SubscribeOper().get(item["subscribe_id"]) if item.get("subscribe_id") else None
        if sub and media_identity(media)[1] and media_identity(sub) == media_identity(media):
            identity = target_identity(sub)
            season = int(item.get("season") or 0)
            if season == identity[-1] and not item.get("upgrade"):
                episodes = sorted(positive_ints(item.get("target_episodes") or [])) if season else [1]
                if episodes:
                    targets.append({"identity": identity, "episodes": episodes})
        if existing:
            for target in targets:
                if target not in existing["targets"]:
                    existing["targets"].append(target)
            history.put_record(existing)
            continue
        history.put_record({"record_id": record_id, "account": queue.account, "url": uri, "drive": "115",
                            "resource_type": "magnet", "title": item.get("file_name") or digest,
                            "status": "queued", "targets": targets, "source": "subscribe" if targets else "manual",
                            "time": datetime.fromtimestamp(item.get("created_at") or 0).isoformat(timespec="seconds"),
                            "save_path": item.get("staging_dir") or queue.path})
