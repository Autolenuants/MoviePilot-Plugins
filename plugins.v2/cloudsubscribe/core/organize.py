"""按 115 离线任务文件 ID 收集媒体，生成可重试的同盘整理清单。"""

from pathlib import PurePosixPath
from types import SimpleNamespace

from .media import localized_title, normalize_season, recognize_media
from ..utils.file_parser import MediaFileParser as Parser


def task_files(drive, task, staging):
    parent = str(task.get("parent_id") or "")
    root = str(task.get("file_id") or "")
    if not root.isdecimal() or int(root) == 0 or str(drive.get_pid_by_path(staging, mkdir=False)) != parent:
        raise ValueError("115 尚未确认任务文件及保存目录")

    def entries(cid):
        ok, rows = drive.list_files_by_cid_checked(cid)
        if not ok:
            raise RuntimeError("无法读取任务文件目录")
        return rows

    roots = [r for r in entries(parent) if str(r.get("id")) == root]
    if len(roots) != 1:
        raise ValueError("未在下载目录找到该任务的文件 ID")
    pending = [(roots[0], parent)]
    files = []
    while pending:
        item, cid = pending.pop()
        if item.get("is_dir"):
            child = str(item["id"])
            pending.extend((i, child) for i in entries(child))
        else:
            files.append((str(item["id"]), cid, item["name"]))
    return files


def build_plan(files, root, media):
    from app.chain.media import MediaChain
    from app.core.context import MediaInfo
    from app.core.metainfo import MetaInfo
    from .naming import SyncNamingService
    from app.schemas.types import MediaType

    naming = SyncNamingService()
    subscribe = SimpleNamespace(**media, name=media.get("title")) if media else None
    actions = []
    for fid, parent, name in files:
        if not Parser.is_video(name):
            continue
        meta = MetaInfo(name)
        kind = MediaType(media["type"]) if media else meta.type
        chinese_title = localized_title(media)
        recognized = None
        if not chinese_title or media.get("tmdb_id") or media.get("media_id"):
            recognized = recognize_media(MediaChain(), meta=meta, mtype=kind, tmdb_id=media.get("tmdb_id"),
                                         media_source=media.get("media_source"), media_id=media.get("media_id"))
            chinese_title = chinese_title or localized_title(recognized) or localized_title(None, getattr(meta, "cn_name", None))
            if not media and recognized:
                kind = recognized.type
        title = chinese_title or media.get("title") or getattr(recognized, "title", None) or meta.name
        if not title:
            continue
        if kind not in (MediaType.TV, MediaType.MOVIE):
            continue
        season = normalize_season(media.get("season") if media.get("season") is not None else getattr(meta, "begin_season", None))
        episode = None
        if kind == MediaType.TV:
            parsed = Parser.extract_episode_number(name, season)
            if not parsed or (media and parsed[0] != season):
                continue
            season, episode = parsed
        info = recognized or MediaInfo(title=title, type=kind, year=media.get("year") or meta.year,
                                       tmdb_id=media.get("tmdb_id"))
        if not subscribe and chinese_title:
            effective_sub = SimpleNamespace(name=chinese_title)
        else:
            effective_sub = subscribe
        path = naming._platform_rename_path(root, effective_sub, info, name, season if episode is not None else None, episode)
        if not path:
            raise ValueError("无法确定平台分类目录")
        extension = PurePosixPath(name).suffix
        if extension and not path.name.endswith(extension):
            path = path.with_suffix(extension)
        destination = str(path.parent)
        actions.append((fid, parent, destination, path.name))
        stem = PurePosixPath(name).stem
        for sid, sp, subtitle in files:
            if sp == parent and Parser.is_subtitle(subtitle) and subtitle.startswith(stem + "."):
                actions.append((sid, sp, destination, path.stem + subtitle[len(stem):]))
    if not actions:
        raise ValueError("未识别到可按平台模板整理的媒体文件")
    if len({(a[2], a[3]) for a in actions}) != len(actions) or len({a[0] for a in actions}) != len(actions):
        raise ValueError("多个文件对应相同目标或字幕归属不明确")
    return actions
