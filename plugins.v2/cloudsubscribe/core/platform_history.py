"""将已确认的 115 视频移动结果登记到 MoviePilot 媒体整理历史。"""

from hashlib import sha256
from pathlib import PurePosixPath

from ..utils.file_parser import MediaFileParser


def record_placements(row: dict, start: int, stop: int) -> None:
    """按任务和网盘文件 ID 幂等登记已完成的移动；兼容旧整理计划。"""
    from app.db import SessionFactory
    from app.db.models.transferhistory import TransferHistory

    job = row["organize"]
    media = next((target["media"] for target in row.get("targets", []) if target.get("media")), {})
    channel = {"mikan": "Mikan", "animegarden": "AnimeGarden", "anibt": "AniBT"}.get(
        str(row.get("channel") or "").lower(), "115网盘"
    )
    entries = {}
    for fid, _, directory, filename in job["actions"][start:stop]:
        if not MediaFileParser.is_video(filename):
            continue
        details = job.get("video_details", {}).get(str(fid), {})
        path = str(PurePosixPath(directory, filename))
        episode = MediaFileParser.extract_season_episode(filename)
        season_no = details.get("season", episode[0] if episode else None)
        episode_no = details.get("episode", episode[1] if episode else None)
        title = details.get("title") or media.get("title") or PurePosixPath(filename).stem
        token = sha256(f"{row['record_id']}/{fid}".encode()).hexdigest()
        source = f"{channel} · {filename} #{token[:24]}"
        original = details.get("source_name") or filename
        size = details.get("size") or 0
        entries[source] = {
            "src": source, "src_storage": channel,
            "src_fileitem": {"name": original, "path": original, "storage": channel, "size": size},
            "dest": path, "dest_storage": "115网盘",
            "dest_fileitem": {"name": filename, "path": path, "storage": "115网盘", "size": size},
            "mode": "move", "status": True, "files": [path], "title": title,
            "type": details.get("type") or media.get("type") or ("电视剧" if episode else None),
            "year": str(details.get("year") or media.get("year") or "") or None,
            "tmdbid": details.get("tmdb_id") or media.get("tmdb_id"),
            "image": details.get("image"), "category": media.get("media_category"),
            "media_source": media.get("media_source"), "media_id": media.get("media_id"),
            "seasons": f"S{season_no:02d}" if season_no is not None else None,
            "episodes": f"E{episode_no:02d}" if episode_no is not None else None,
            "date": (job.get("finished_at") or row.get("time") or "").replace("T", " ") or None,
            "downloader": "115动漫离线助手",
        }
    if not entries:
        return
    with SessionFactory() as db:
        columns = set(TransferHistory.__table__.columns.keys())
        existing = {src for (src,) in db.query(TransferHistory.src).filter(TransferHistory.src.in_(entries)).all()}
        for src, fields in entries.items():
            if src not in existing:
                db.add(TransferHistory(**{key: value for key, value in fields.items() if key in columns}))
        db.commit()
