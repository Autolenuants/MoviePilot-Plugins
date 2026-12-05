"""按 115 离线任务文件 ID 收集媒体，生成可重试的同盘整理清单。"""

from pathlib import PurePosixPath

from .media import localized_title, recognize_media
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
    from app.modules.filemanager import FileManagerModule
    from app.schemas.types import MediaType

    actions = []
    for fid, parent, name in files:
        if not Parser.is_video(name):
            continue
        meta = MetaInfo(name)
        kind = MediaType(media["type"]) if media else meta.type
        chinese_title = localized_title(media)
        recognized = None
        if not chinese_title:
            recognized = recognize_media(MediaChain(), meta=meta, mtype=kind, tmdb_id=media.get("tmdb_id"))
            chinese_title = localized_title(recognized) or localized_title(None, getattr(meta, "cn_name", None))
            if not media and recognized:
                kind = recognized.type
        title = chinese_title or media.get("title") or getattr(recognized, "title", None) or meta.name
        if not title:
            continue
        if kind not in (MediaType.TV, MediaType.MOVIE):
            continue
        season = media.get("season") or getattr(meta, "begin_season", None) or 1
        meta.type = kind
        meta.year = media.get("year") or getattr(recognized, "year", None) or meta.year
        if kind == MediaType.TV:
            episode = Parser.extract_episode_number(name, season)
            if not episode or (media and episode[0] != season):
                continue
            meta.begin_season = episode[0]
            if hasattr(meta, "set_episode"):
                meta.set_episode(episode[1])
            else:
                meta.begin_episode = episode[1]
        info = MediaInfo(title=title, type=kind, year=meta.year, tmdb_id=media.get("tmdb_id"))
        relative = FileManagerModule.recommend_name(meta, info)
        path = PurePosixPath(str(relative or ""))
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("平台重命名模板生成了无效的相对路径")
        safe_title = str(title).replace("/", " ").replace("\\", " ").strip(". ")
        if not safe_title:
            continue
        if not path.name or (chinese_title and safe_title not in path.name):
            if kind == MediaType.TV:
                path = PurePosixPath(f"{safe_title} - S{episode[0]:02d}E{episode[1]:02d}")
            else:
                path = PurePosixPath(f"{safe_title} ({meta.year})" if meta.year else safe_title)
        extension = PurePosixPath(name).suffix
        if path.suffix.lower() != extension.lower():
            path = PurePosixPath(str(path) + extension)
        destination = str(PurePosixPath(root))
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
