"""按 115 离线任务文件 ID 收集媒体，生成可重试的同盘整理清单。"""

from pathlib import PurePosixPath
from types import SimpleNamespace

from .media import localized_title, normalize_season, recognize_media
from ..utils.file_parser import MediaFileParser as Parser


_BONUS_DIRECTORIES = {"特典映像", "映像特典", "menu", "menus", "fonts", "scans", "cds", "ncop", "nced"}


def task_files(drive, task, staging, sizes=None):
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
            pending.extend((i, child) for i in entries(child)
                           if not (i.get("is_dir") and str(i.get("name", "")).strip().casefold() in _BONUS_DIRECTORIES))
        else:
            if sizes is not None:
                sizes[str(item["id"])] = int(item.get("size") or 0)
            files.append((str(item["id"]), cid, item["name"]))
    return files


def build_plan(files, root, media, details=None):
    from app.chain.media import MediaChain
    from app.core.context import MediaInfo
    from app.core.metainfo import MetaInfo
    from .naming import SyncNamingService
    from app.schemas.types import MediaType

    naming = SyncNamingService()
    subscribe = SimpleNamespace(**media, name=media.get("title")) if media else None
    actions = []
    skipped = []
    recognition_cache = {}
    identity = media.get("media_id") or media.get("tmdb_id")
    for fid, parent, name in files:
        if not Parser.is_video(name):
            continue
        meta = MetaInfo(name)
        kind = MediaType(media["type"]) if media else meta.type
        if not media and kind not in (MediaType.MOVIE, MediaType.TV) and Parser.extract_episode_number(name):
            kind = MediaType.TV
        chinese_title = localized_title(media)
        recognized = None
        if not chinese_title or media.get("tmdb_id") or media.get("media_id"):
            key = (kind, identity) if identity else (kind, meta.name or name, getattr(meta, "year", None))
            if key not in recognition_cache:
                recognition_cache[key] = recognize_media(
                    MediaChain(), meta=meta, mtype=kind, tmdb_id=media.get("tmdb_id"),
                    media_source=media.get("media_source"), media_id=media.get("media_id"),
                )
            recognized = recognition_cache[key]
            chinese_title = chinese_title or localized_title(recognized) or localized_title(None, getattr(meta, "cn_name", None))
            if not media and recognized:
                kind = recognized.type
        title = chinese_title or media.get("title") or getattr(recognized, "title", None) or meta.name
        if not title:
            skipped.append(f"无法识别片名：{name}")
            continue
        if kind not in (MediaType.TV, MediaType.MOVIE):
            skipped.append(f"无法识别电影或剧集类型：{name}")
            continue
        season = normalize_season(media.get("season") if media.get("season") is not None else getattr(meta, "begin_season", None))
        episode = None
        if kind == MediaType.TV:
            parsed = Parser.extract_episode_number(name, season)
            if not parsed and isinstance(getattr(meta, "begin_episode", None), int) and meta.begin_episode > 0:
                parsed = (normalize_season(getattr(meta, "begin_season", None), season), meta.begin_episode)
            if not parsed:
                skipped.append(f"无法识别集号：{name}")
                continue
            if media and parsed[0] != season:
                skipped.append(f"文件第 {parsed[0]} 季与订阅第 {season} 季不符：{name}")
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
        if details is not None:
            poster = getattr(info, "get_poster_image", None)
            image = poster() if callable(poster) else None
            details[str(fid)] = {"source_name": name, "title": media.get("title") or title,
                                 "type": kind.value, "year": str(media.get("year") or getattr(info, "year", "") or ""),
                                 "tmdb_id": media.get("tmdb_id") or getattr(info, "tmdb_id", None),
                                 "image": image if isinstance(image, str) else None,
                                 "season": season if episode is not None else None, "episode": episode}
        stem = PurePosixPath(name).stem
        for sid, sp, subtitle in files:
            if sp == parent and Parser.is_subtitle(subtitle) and subtitle.startswith(stem + "."):
                actions.append((sid, sp, destination, path.stem + subtitle[len(stem):]))
    if not actions:
        if skipped:
            raise ValueError(f"{len(skipped)} 个视频未能整理；" + "；".join(skipped[:3]))
        raise ValueError("任务目录中没有受支持的视频文件：" + "、".join(f[2] for f in files[:3]))
    sources = {fid: name for fid, _, name in files}
    destinations = {}
    used_files = set()
    for fid, _, directory, filename in actions:
        target = (directory, filename)
        if target in destinations:
            raise ValueError(f"目标重名：{sources[destinations[target]]} 和 {sources[fid]} → {directory}/{filename}")
        if fid in used_files:
            raise ValueError(f"字幕匹配到多个视频：{sources[fid]}")
        destinations[target] = fid
        used_files.add(fid)
    return actions
