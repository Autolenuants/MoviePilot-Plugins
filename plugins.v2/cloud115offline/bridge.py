"""
qBittorrent 兼容网关

MoviePilot 的下载器是"按类型实例化"的封闭实现（qbittorrent / transmission / rtorrent），
插件无法注册新的下载器类型，因此这里换一条更稳的路：

**插件在本地起一个实现了 qBittorrent WebAPI v2 子集的 HTTP 服务**，
MoviePilot 只要按"qBittorrent 类型 + 本机地址"接入，就等价于把 115 云下载当成了下载器

这样做的好处是不改动 MoviePilot 任何一行代码，升级 MoviePilot 也不会失效；
代价是必须严格对齐 qBittorrent 的响应结构，本文件即为该适配层

只实现 MoviePilot 实际会调用的接口，其余返回空结构，避免未实现的方法打断下载链
"""
from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import PurePosixPath
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from . import magnet as magnet_util
from .store import (
    STATE_COMPLETED,
    STATE_DOWNLOADING,
    STATE_ERROR,
    STATE_PAUSED,
    STATE_QUEUED,
    TaskStore,
    new_task,
)

API_PREFIX = "/api/v2"
# 只读接口集合：GET / POST 两种方式都要支持
_READ_ONLY_PATHS = {
    f"{API_PREFIX}/app/version",
    f"{API_PREFIX}/app/webapiVersion",
    f"{API_PREFIX}/app/buildInfo",
    f"{API_PREFIX}/app/preferences",
    f"{API_PREFIX}/app/defaultSavePath",
    f"{API_PREFIX}/torrents/info",
    f"{API_PREFIX}/torrents/files",
    f"{API_PREFIX}/torrents/properties",
    f"{API_PREFIX}/torrents/trackers",
    f"{API_PREFIX}/torrents/categories",
    f"{API_PREFIX}/transfer/info",
    f"{API_PREFIX}/transfer/downloadLimit",
    f"{API_PREFIX}/transfer/uploadLimit",
    f"{API_PREFIX}/sync/maindata",
}
# 115 侧任务尚未出现在列表里时，本地任务保持"排队"状态的最长时间（秒）
_PENDING_GRACE = 60
# 暂停后延迟提交给 115 的等待时间：MoviePilot 会先暂停添加、选集，再恢复
_DEFER_GRACE = 45
# 提交失败后的重试间隔（秒）
_SUBMIT_RETRY_INTERVAL = 300
# 无真实文件清单时给 MoviePilot 的占位文件名：中文"集"号、不带季号
# MoviePilot 3.3+ 的选集要求文件列表能覆盖本次目标集数，缺一条就整单判失败并删除任务；
# 115 云下载只拿到磁力，没有种子内部清单，所以造一份覆盖 1..199 集的占位清单让选集通过。
# 不带季号很关键：带 S01/E01 会被识别出季号，与目标季（如第 3 季）冲突后被判为"季集冲突"排除。
# 同时给 mkv / mp4 两种后缀，兼容用户改过 RMT_MEDIAEXT 的情况
_FALLBACK_FILES = (
    ("第01-199集.mkv", ".mkv"),
    ("第01-199集.mp4", ".mp4"),
)
# 115 侧查不到任务时，按目录实际文件确认完成的冷却时间（秒）
_FILE_CHECK_INTERVAL = 120


class QbBridge:
    """
    qBittorrent 兼容网关
    """

    def __init__(self, store: TaskStore, backend: Any, host: str = "127.0.0.1", port: int = 11580,
                 logger: Any = None, default_save_path: str = "",
                 allow_delete_files: bool = False, cloud_dir_path: str = "") -> None:
        """
        :param store (TaskStore): 任务表
        :param backend (Any): 115 后端（需实现 add_url / add_bt / list_tasks / pause / resume / delete）
        :param host (str): 监听地址
        :param port (int): 监听端口
        :param logger (Any): 日志对象
        :param default_save_path (str): 默认保存目录（用于 preferences 与 content_path 兜底）
        :param allow_delete_files (bool): 删除任务时是否允许同时删除 115 上的文件

            默认关闭：MoviePilot 整理完成后会按"删除源文件"的配置调用删除接口，
            而 115 上的文件正是媒体库的来源（通常通过挂载播放），误删代价不可逆
        :param cloud_dir_path (str): 115 云下载保存目录，用于把下载器的保存路径换算成子目录
        """
        self.store = store
        self.backend = backend
        self.host = host or "127.0.0.1"
        self.port = int(port or 11580)
        self.logger = logger
        self.default_save_path = (default_save_path or "").rstrip("/")
        self.cloud_dir_path = (cloud_dir_path or "").rstrip("/")
        self.allow_delete_files = bool(allow_delete_files)
        # 分类目录路径 -> 115 目录 id，避免每次提交都解析一遍
        self._dir_cid_cache: Dict[str, str] = {}
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.RLock()
        self._last_sync_at = 0
        self._last_sync_error = ""

    @property
    def running(self) -> bool:
        """网关是否在监听"""
        return self._server is not None

    @property
    def address(self) -> str:
        """MoviePilot 侧应填写的地址"""
        host = "127.0.0.1" if self.host in ("0.0.0.0", "", "::") else self.host
        return f"http://{host}:{self.port}"

    def _log(self, message: str, level: str = "info") -> None:
        if self.logger:
            getattr(self.logger, level, self.logger.info)(message)

    def start(self) -> None:
        """启动网关端口被占用时抛出异常，由插件提示用户换端口"""
        with self._lock:
            if self._server is not None:
                return
            handler = _build_handler(self)
            server = ThreadingHTTPServer((self.host, self.port), handler)
            server.daemon_threads = True
            self._server = server
            self._thread = threading.Thread(target=server.serve_forever,
                                            name="Cloud115OfflineBridge", daemon=True)
            self._thread.start()
            self._log(f"115 云下载网关已启动：{self.address}")

    def stop(self) -> None:
        """停止网关"""
        with self._lock:
            server, thread = self._server, self._thread
            self._server, self._thread = None, None
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception as err:
                self._log(f"停止网关失败：{err}", "error")
        if thread is not None and thread.is_alive():
            thread.join(timeout=5)
        self._log("115 云下载网关已停止")

    def submit(self, task_hash: str) -> bool:
        """
        把本地任务提交给 115

        选集的处理：如果本地已经拿到种子文件清单且用户取消勾选了部分文件，
        走 ``add_task_bt`` 并带上 ``wanted``（115 支持按索引选集）；
        否则退化为磁力链提交（整包下载）

        :param task_hash (str): 任务 hash
        :return bool: 是否提交成功
        """
        task = self.store.get(task_hash)
        if not task:
            return False
        if (task.get("p115") or {}).get("submitted"):
            return True

        wanted = _wanted_indexes(task)
        info_hash = task["hash"]
        errors: List[str] = []
        # 把 MoviePilot 传来的保存目录换算成 115 云下载目录下的相对子路径，
        # 这样 /云下载/完结/、/云下载/新番/ 这类分类目录才能真正落在 115 对应子目录里
        sub_path = task.get("sub_path")
        if sub_path is None:
            sub_path = _relative_sub_path(task.get("save_path") or "", self.cloud_dir_path)

        # 再给任务套一层"以种子名命名的子目录"：
        # 115 对根层级散文件的种子会把文件平铺进分类目录，MoviePilot 按种子名找目录就会落空，
        # 整理因此永远失败。分类目录已存在时用它的目录 id 作为父目录、种子名作为一级子目录，
        # 既保证每个种子都有独立文件夹，也不依赖 115 是否支持多级 savepath
        folder = _task_folder_name(task)
        base_dir = _join_path(self.cloud_dir_path, sub_path) if sub_path else self.cloud_dir_path
        dir_id = self._dir_cid(base_dir)
        if dir_id and folder:
            save_arg, dir_arg = folder, dir_id
            content_path = _join_path(base_dir, folder)
        else:
            # 分类目录解析不到（如 115 目录还没建好）或拿不到可读种子名时退回旧行为，
            # 不让任务提交失败，也不在 115 里建出 hash 命名的目录
            save_arg, dir_arg = sub_path, ""
            content_path = _join_path(task.get("save_path") or "", task.get("name") or "")

        if wanted is not None:
            try:
                self.backend.add_bt(info_hash, wanted=wanted, save_path=save_arg, dir_id=dir_arg)
                self._mark_submitted(task, selection=True, content_path=content_path)
                return True
            except Exception as err:
                if _is_duplicate_error(err):
                    self._log(f"任务 {task.get('name')} 在 115 上已存在，按已提交处理")
                    self._mark_submitted(task, selection=True, content_path=content_path)
                    return True
                errors.append(f"按选集提交失败：{err}")
                self._log(f"任务 {task['name']} 按选集提交失败，改用磁力链整包提交：{err}", "warning")

        url = task.get("magnet") or magnet_util.build_magnet(info_hash, task.get("name"))
        try:
            self.backend.add_url(url, save_path=save_arg, dir_id=dir_arg)
            self._mark_submitted(task, selection=False, content_path=content_path)
            return True
        except Exception as err:
            if _is_duplicate_error(err):
                # 115 对同一 info_hash 只允许一条任务，重复提交会返回 10008；
                # 这代表资源已经在云端了，属于成功而不是失败
                self._log(f"任务 {task.get('name')} 在 115 上已存在，按已提交处理")
                self._mark_submitted(task, selection=False, content_path=content_path)
                return True
            errors.append(f"提交失败：{err}")

        message = "；".join(errors)
        self.store.mutate(task_hash, state=STATE_ERROR, error=message)
        self._log(f"任务 {task.get('name')} 提交到 115 失败：{message}", "error")
        return False

    def _dir_cid(self, path: str) -> str:
        """
        把 115 内的绝对路径解析成目录 id，解析结果缓存

        :param path (str): 115 内的绝对目录路径（如 /云下载/完结）
        :return str: 目录 id；解析不了返回空串
        """
        target = (path or "").strip().rstrip("/")
        if not target:
            return ""
        cached = self._dir_cid_cache.get(target)
        if cached is not None:
            return cached
        resolver = getattr(self.backend, "resolve_dir_id", None)
        if resolver is None:
            return ""
        try:
            cid = str(resolver(target) or "")
        except Exception as err:
            self._log(f"解析 115 目录 {target} 失败：{err}", "debug")
            return ""
        # 目录可能是稍后才建好的，失败时不缓存，下次提交再试
        if cid:
            self._dir_cid_cache[target] = cid
        return cid

    def _mark_submitted(self, task: Dict[str, Any], selection: bool,
                        content_path: str = "") -> None:
        """记录提交状态"""
        p115 = dict(task.get("p115") or {})
        p115.update({"submitted": True, "submitted_at": int(time.time()), "selection": selection})
        fields: Dict[str, Any] = {
            "state": STATE_QUEUED if not task.get("paused") else STATE_PAUSED,
            "deferred": False,
            "error": "",
            "p115": p115,
        }
        if content_path:
            fields["content_path"] = content_path
        self.store.mutate(task["hash"], **fields)
        self._log(f"任务 {task.get('name')} 已提交到 115 云下载"
                  f"（{'按选集' if selection else '整包'}）")

    def sync(self) -> Dict[str, Any]:
        """
        从 115 拉取任务状态并写回本地任务表

        :return Dict: {ok, message, remote, updated}
        """
        with self._lock:
            self._last_sync_at = int(time.time())
            if not self.backend.available:
                self._last_sync_error = "未配置 115 Cookie"
                return {"ok": False, "message": self._last_sync_error, "remote": 0, "updated": 0}
            try:
                # 单页 50 条足以覆盖在跑的任务，减少对 115 的请求频率
                remote_tasks = self.backend.list_tasks(pages=1)
            except Exception as err:
                self._last_sync_error = str(err)
                return {"ok": False, "message": str(err), "remote": 0, "updated": 0}
            self._last_sync_error = ""

            by_hash = {item["hash"]: item for item in remote_tasks if item.get("hash")}
            by_name = {item["name"]: item for item in remote_tasks if item.get("name")}
            updated = 0
            now = int(time.time())
            for task in self.store.all():
                p115 = task.get("p115") or {}
                if not p115.get("submitted"):
                    # 暂停添加的任务，等 MoviePilot 选集完成后由 resume 触发提交；
                    # 超时未收到 resume（例如 MoviePilot 中途重启）则兜底提交，避免任务悬空
                    if task.get("deferred") and now - int(task.get("added_on") or now) > _DEFER_GRACE:
                        self.submit(task["hash"])
                        continue
                    # 提交失败的任务不能永久卡死：
                    # 历史误判（115 回「任务已存在」）直接按已提交处理，
                    # 其余失败每 5 分钟重试一次，最多 3 次
                    if task.get("state") == STATE_ERROR:
                        if _is_duplicate_error(Exception(str(task.get("error") or ""))):
                            self._mark_submitted(task, selection=False)
                        elif int(task.get("submit_retry") or 0) < 3 \
                                and now - int(task.get("updated_at") or 0) > _SUBMIT_RETRY_INTERVAL:
                            self.store.mutate(task["hash"], persist=False,
                                              submit_retry=int(task.get("submit_retry") or 0) + 1)
                            self.submit(task["hash"])
                    continue
                remote = by_hash.get(task["hash"])
                if not remote and task.get("name"):
                    remote = by_name.get(task["name"])
                if not remote:
                    # 115 对已缓存资源会"秒传"：文件直接落盘且不保留任务记录，
                    # 此时按目标目录里的实际文件确认完成，否则 MoviePilot 会一直停在 0%
                    if task.get("state") not in (STATE_COMPLETED, STATE_ERROR) \
                            and self._confirm_by_files(task, now):
                        updated += 1
                        continue
                    if task.get("state") not in (STATE_COMPLETED, STATE_ERROR):
                        self.store.mutate(task["hash"], state=STATE_QUEUED, dlspeed=0, persist=False)
                    continue
                if self._apply_remote(task, remote, now):
                    updated += 1
            self.store.save()
            return {"ok": True, "message": "", "remote": len(remote_tasks), "updated": updated}

    def _confirm_by_files(self, task: Dict[str, Any], now: int) -> bool:
        """
        按 115 目标目录里的实际文件确认任务已完成

        115 秒传不会留下云下载任务记录，只看任务列表会让这类任务永远停在 0%；
        这里在 115 明确查不到任务时，退一步核对目录内容，命中即标记完成，
        并按文件的实际层级修正 content_path（115 会把种子根层级直接铺到保存目录里）

        :param task (Dict): 本地任务
        :param now (int): 当前时间戳

        :return bool: 是否已确认完成
        """
        files = [item for item in (task.get("files") or []) if int(item.get("priority", 1)) > 0]
        if not files:
            return False
        if now - int(task.get("file_check_at") or 0) < _FILE_CHECK_INTERVAL:
            return False
        lister = getattr(self.backend, "list_dir_entries", None)
        if not callable(lister):
            return False

        save_path = task.get("save_path") or self.default_save_path or ""
        sub_path = task.get("sub_path")
        if sub_path is None:
            sub_path = _relative_sub_path(save_path, self.cloud_dir_path)
        base = (self.cloud_dir_path or "").rstrip("/")
        target_dir = f"{base}/{sub_path}".rstrip("/") if sub_path else (base or "/")

        self.store.mutate(task["hash"], persist=False, file_check_at=now)

        # 新任务会被提交到 <分类>/<种子名> 子目录，老任务可能直接铺在分类目录，
        # 两处都要核对，按顺序命中即止
        candidates: List[str] = []
        recorded = str(task.get("content_path") or "").rstrip("/")
        if recorded and recorded != target_dir:
            candidates.append(recorded)
        if target_dir not in candidates:
            candidates.append(target_dir)

        names = set()
        roots = set()
        for item in files:
            raw = str(item.get("name") or "").replace("\\", "/").strip("/")
            if not raw:
                continue
            names.add(PurePosixPath(raw).name)
            parts = PurePosixPath(raw).parts
            if len(parts) > 1:
                roots.add(parts[0])
        if not names:
            return False

        task_name = str(task.get("name") or "").strip()
        content_path = ""
        for check_dir in candidates:
            try:
                entries = lister(check_dir)
            except Exception as err:
                self._log(f"任务 {task.get('name')} 目录核对失败：{err}", "debug")
                continue
            if entries is None:
                continue
            entry_names = set(entries)
            if len(roots) == 1 and roots <= entry_names:
                # 种子带根目录：115 会在保存目录下建出同名目录
                content_path = _join_path(check_dir, next(iter(roots)))
            elif task_name and task_name in entry_names and not names & entry_names:
                content_path = _join_path(check_dir, task_name)
            elif names <= entry_names:
                # 种子根层级就是文件本身：115 直接把文件铺进保存目录
                content_path = check_dir
            if content_path:
                break
        if not content_path:
            return False

        size = sum(int(item.get("size") or 0) for item in files) or int(task.get("size") or 0)
        self.store.mutate(
            task["hash"], persist=False,
            state=STATE_COMPLETED, progress=1.0, error="",
            size=size, downloaded=size, dlspeed=0,
            content_path=content_path,
            completion_on=int(task.get("completion_on") or now),
        )
        self._log(f"任务 {task.get('name')} 在 115 上已秒传完成，按目录内容标记完成")
        return True

    def _apply_remote(self, task: Dict[str, Any], remote: Dict[str, Any], now: int) -> bool:
        """
        把 115 的任务状态写回本地任务

        :return bool: 状态是否发生变化
        """
        from .p115 import classify

        size = int(remote.get("size") or task.get("size") or 0)
        percent = float(remote.get("percent") or 0.0)
        downloaded = int(size * percent) if size else int(task.get("downloaded") or 0)
        if percent >= 1.0 and size:
            downloaded = size

        sample_ts = int(task.get("sample_ts") or now)
        sample_value = int(task.get("sample_downloaded") or 0)
        elapsed = max(now - sample_ts, 1)
        speed = 0
        if downloaded > sample_value and elapsed:
            speed = int((downloaded - sample_value) / elapsed)

        category = classify(remote)
        paused = bool(task.get("paused"))
        state = task.get("state")
        error = ""
        completion_on = int(task.get("completion_on") or 0)
        if category == "completed":
            state = STATE_COMPLETED
            percent = 1.0
            downloaded = size or downloaded
            completion_on = completion_on or now
            speed = 0
        elif category == "failed":
            state = STATE_ERROR
            error = remote.get("status_text") or "115 云下载失败"
            speed = 0
        elif paused:
            state = STATE_PAUSED
            speed = 0
        elif category == "running":
            state = STATE_DOWNLOADING
        else:
            state = STATE_QUEUED

        name = task.get("name") or remote.get("name") or task["hash"]
        if remote.get("name") and (name == task["hash"] or not task.get("files")):
            name = remote["name"]

        save_path = task.get("save_path") or self.default_save_path
        content_path = task.get("content_path") or ""
        # 磁力提交时拿不到种子名，content_path 只能先按 hash 占位；115 回来后有了真实文件名，
        # 且 115 对磁力（add_task_urls）不支持 savepath、文件是平铺在分类目录里的，
        # 所以这里把占位路径改成真实的文件级路径，MoviePilot 才能按文件整理
        if not content_path or PurePosixPath(content_path).name == task["hash"]:
            content_path = _join_path(save_path, name)

        p115 = dict(task.get("p115") or {})
        p115.update({
            "status": remote.get("status"),
            "status_text": remote.get("status_text"),
            "file_id": remote.get("file_id"),
            "percent": percent,
            "synced_at": now,
        })

        changed = (state != task.get("state")
                   or abs(float(task.get("progress") or 0) - percent) > 0.0001
                   or error != (task.get("error") or ""))
        self.store.mutate(
            task["hash"], persist=False,
            size=size or task.get("size") or 0,
            downloaded=downloaded,
            progress=percent,
            state=state,
            error=error,
            name=name,
            save_path=save_path,
            content_path=content_path,
            completion_on=completion_on,
            dlspeed=speed,
            sample_ts=now,
            sample_downloaded=downloaded,
            p115=p115,
        )
        return changed

    def stats(self) -> Dict[str, Any]:
        """网关运行状态"""
        tasks = self.store.all()
        active = [task for task in tasks if task.get("state") not in (STATE_COMPLETED, STATE_ERROR)]
        return {
            "running": self.running,
            "address": self.address,
            "tasks": len(tasks),
            "active": len(active),
            "completed": len([task for task in tasks if task.get("state") == STATE_COMPLETED]),
            "error": len([task for task in tasks if task.get("state") == STATE_ERROR]),
            "last_sync_at": self._last_sync_at,
            "last_sync_error": self._last_sync_error,
        }


def _join_path(base: str, name: str) -> str:
    """拼接保存目录与任务名"""
    base = (base or "").rstrip("/")
    name = (name or "").strip("/")
    if not base:
        return name
    return f"{base}/{name}"


def _relative_sub_path(save_path: str, cloud_dir_path: str) -> str:
    """
    把下载器收到的保存目录换算成 115 云下载目录下的相对子路径

    MoviePilot 会按"目录"配置把 /云下载/新番/、/云下载/完结/ 这类分类目录当作
    savepath 传进来；115 只认 wp_path_id + 相对子路径，因此这里做一次换算，
    让分类目录真正落到 115 对应子目录，整理时才能按同一路径找到文件

    :param save_path (str): MoviePilot 传入的保存目录（如 /云下载/完结/）
    :param cloud_dir_path (str): 插件配置的 115 云下载保存目录（如 /云下载）
    :return str: 相对子路径（如 完结）；不在云下载目录之下时返回空串，表示落在云下载目录根
    """
    save = (save_path or "").strip()
    if not save:
        return ""
    # 兼容 MoviePilot 未做路径映射时带上的存储前缀（如 u115:/云下载/完结/）
    if ":" in save and save.split(":", 1)[1].startswith("/"):
        save = save.split(":", 1)[1]
    save = save.rstrip("/")
    base = (cloud_dir_path or "").strip().rstrip("/")
    if not base or base == "/":
        return save.strip("/")
    if ":" in base and base.split(":", 1)[1].startswith("/"):
        base = base.split(":", 1)[1].rstrip("/")
    if save == base:
        return ""
    prefix = f"{base}/"
    if not save.startswith(prefix):
        return ""
    return save[len(prefix):].strip("/")


_FOLDER_BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
# MoviePilot 没有透传磁力 dn 时，任务名会退化成 info_hash
_HASH_LIKE = re.compile(r"^[0-9a-fA-F]{32,40}$")
# 115 对同一 info_hash 重复提交的返回特征（errcode 10008）
_DUPLICATE_HINTS = ("任务已存在", "10008", "重复的链接")


def _is_duplicate_error(err: Exception) -> bool:
    """
    判断异常是否为 115 的「任务已存在」

    115 同一 info_hash 只允许一条任务，重复提交返回 errcode 10008。
    这代表资源已经在云端，对下载器而言属于成功

    :param err (Exception): 提交时抛出的异常
    :return bool: 是否为重复任务
    """
    text = str(err or "")
    return any(hint in text for hint in _DUPLICATE_HINTS)


def _task_folder_name(task: Dict[str, Any]) -> str:
    """
    给任务生成 115 内的独立目录名

    115 对"根层级就是散文件"的种子（例如 BDRip 合集把 13 个 mkv 直接放在根）
    会把文件平铺在保存目录里，MoviePilot 却按种子名当目录去找，
    整理时自然找不到源文件。统一让每个任务落进以种子名命名的子目录，
    既贴合常见种子的结构，也让 content_path 恒定指向真实存在的目录

    :param task (Dict): 本地任务
    :return str: 可用作 115 目录名的字符串；拿不到可读种子名时返回空串，表示不做隔离
    """
    name = str(task.get("name") or "").strip()
    if not name or _HASH_LIKE.match(name):
        # 名字就是 info_hash 时建目录没有意义，只会得到一堆 hash 目录
        return ""
    name = _FOLDER_BAD_CHARS.sub("_", name).strip(". ")
    # 115 对过长的目录名不友好，保守截断
    if len(name) > 100:
        name = name[:100].strip(". ")
    return name


def _wanted_indexes(task: Dict[str, Any]) -> Optional[List[int]]:
    """
    计算需要下载的文件索引

    :return List: 文件索引列表；返回 None 表示不做选集（整包下载）
    """
    files = task.get("files") or []
    if len(files) < 2:
        return None
    wanted = [int(item["index"]) for item in files if int(item.get("priority", 1)) > 0]
    if len(wanted) == len(files):
        return None
    return wanted or None


def _qb_state(task: Dict[str, Any]) -> str:
    """把内部状态映射成 qBittorrent 的状态名"""
    state = task.get("state")
    completed = (task.get("progress") or 0) >= 1.0
    if state == STATE_PAUSED:
        return "pausedUP" if completed else "pausedDL"
    if state == STATE_COMPLETED:
        return "stalledUP"
    if state == STATE_ERROR:
        return "error"
    if state == STATE_DOWNLOADING:
        return "downloading"
    return "queuedDL"


def _task_payload(task: Dict[str, Any], default_save_path: str = "") -> Dict[str, Any]:
    """把内部任务转换成 qBittorrent 的 torrent info 结构"""
    size = int(task.get("size") or 0)
    progress = float(task.get("progress") or 0.0)
    if progress >= 1.0:
        progress = 1.0
    downloaded = int(task.get("downloaded") or 0)
    if progress >= 1.0 and size:
        downloaded = size
    save_path = task.get("save_path") or default_save_path or ""
    content_path = task.get("content_path") or _join_path(save_path, task.get("name") or "")
    tags = task.get("tags") or []
    dlspeed = int(task.get("dlspeed") or 0)
    left = max(size - downloaded, 0)
    return {
        "hash": task.get("hash"),
        "name": task.get("name") or task.get("hash"),
        "size": size,
        "total_size": size,
        "progress": progress,
        "dlspeed": dlspeed,
        "upspeed": 0,
        "downloaded": downloaded,
        "uploaded": 0,
        "amount_left": left,
        "state": _qb_state(task),
        "category": task.get("category") or "",
        "tags": ",".join(str(tag) for tag in tags),
        "save_path": save_path,
        "content_path": content_path,
        "added_on": int(task.get("added_on") or 0),
        "completion_on": int(task.get("completion_on") or 0),
        "ratio": 1.0 if progress >= 1.0 else 0.0,
        "eta": int(left / dlspeed) if dlspeed > 0 else 8640000,
        "num_seeds": 0,
        "num_leechs": 0,
        "seq_dl": False,
        "f_l_piece_prio": False,
        "auto_tmm": False,
        "magnet_uri": task.get("magnet") or "",
        "infohash_v1": task.get("hash"),
        "infohash_v2": "",
        "tracker": "",
        "time_active": max(int(time.time()) - int(task.get("added_on") or 0), 0),
        "seeding_time": 0,
        "last_activity": int(task.get("updated_at") or 0),
    }


def _filter_tasks(tasks: List[Dict[str, Any]], filter_value: str) -> List[Dict[str, Any]]:
    """按 qBittorrent 的 filter 参数过滤任务"""
    value = (filter_value or "all").strip().lower()
    if value in ("", "all"):
        return tasks
    result = []
    for task in tasks:
        state = _qb_state(task).lower()
        progress = float(task.get("progress") or 0.0)
        if value == "downloading" and state in ("downloading", "queueddl", "metadl", "stalleddl"):
            result.append(task)
        elif value == "completed" and progress >= 1.0:
            result.append(task)
        elif value in ("paused", "stopped") and state.startswith("paused"):
            result.append(task)
        elif value == "seeding" and state in ("stalledup", "uploading"):
            result.append(task)
        elif value == "errored" and state == "error":
            result.append(task)
        elif value in ("queued", "stalled", "running") and state in (
                "queueddl", "stalleddl", "downloading", "stalledup"):
            result.append(task)
    return result


def _build_handler(bridge: QbBridge):
    """构造绑定到具体网关实例的请求处理器"""

    class Handler(BaseHTTPRequestHandler):
        """qBittorrent WebAPI v2 子集实现"""

        protocol_version = "HTTP/1.1"
        server_version = "qBittorrent/4.6.2"
        sys_version = ""

        def log_message(self, fmt: str, *args) -> None:  # noqa: A003
            """把访问日志降到 debug 级别，避免刷屏"""
            if bridge.logger:
                bridge.logger.debug(f"[115网关] {self.address_string()} {fmt % args}")

        def _send(self, body: bytes = b"", status: int = 200,
                  content_type: str = "text/plain; charset=utf-8",
                  headers: Optional[Dict[str, str]] = None) -> None:
            """统一响应出口，始终写入 Content-Length 以支持长连接"""
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _json(self, payload: Any, status: int = 200) -> None:
            self._send(json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                       status=status, content_type="application/json; charset=utf-8")

        def _ok(self) -> None:
            self._send(b"Ok.")

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return b""
            return self.rfile.read(length)

        def _parse(self) -> Tuple[Dict[str, List[str]], Dict[str, bytes]]:
            """解析表单或 multipart 请求体，返回 (普通字段, 文件字段)"""
            body = self._read_body()
            content_type = (self.headers.get("Content-Type") or "").lower()
            if not body:
                return {}, {}
            if "multipart/form-data" in content_type:
                boundary = ""
                for part in content_type.split(";"):
                    part = part.strip()
                    if part.startswith("boundary="):
                        boundary = part[len("boundary="):].strip('"')
                return parse_multipart(body, boundary.encode() if boundary else b"")
            try:
                fields = parse_qs(body.decode("utf-8", errors="ignore"), keep_blank_values=True)
            except Exception:
                return {}, {}
            return fields, {}

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def _dispatch(self, method: str) -> None:
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/")
            query = {key: values[-1] for key, values in
                     parse_qs(parsed.query, keep_blank_values=True).items()}
            try:
                if method == "GET":
                    self._handle_get(path, query)
                else:
                    self._handle_post(path, query)
            except BrokenPipeError:
                return
            except Exception as err:
                if bridge.logger:
                    bridge.logger.error(f"[115网关] 处理 {path} 出错：{err}")
                self._json({"error": str(err)}, status=200)

        def _handle_get(self, path: str, query: Dict[str, str]) -> None:
            if path in (f"{API_PREFIX}/app/version",):
                self._send(b"v4.6.2")
            elif path == f"{API_PREFIX}/app/webapiVersion":
                # 保持 < 2.11.3，MoviePilot 会跳过依赖 cookie 注入的兼容分支
                self._send(b"2.9.3")
            elif path == f"{API_PREFIX}/app/buildInfo":
                self._json({"qt": "5.15.2", "libtorrent": "1.2.19.0", "boost": "1.81.0",
                            "openssl": "3.0.8", "bitness": 64})
            elif path == f"{API_PREFIX}/app/preferences":
                self._json({
                    "save_path": bridge.default_save_path,
                    "temp_path": bridge.default_save_path,
                    "torrent_content_layout": bridge.store.layout,
                    "incomplete_files_ext": bridge.store.incomplete_ext,
                    "start_paused_enabled": False,
                    "max_active_downloads": 100,
                    "queueing_enabled": False,
                    "dht": False,
                    "pex": False,
                    "lsd": False,
                })
            elif path == f"{API_PREFIX}/app/defaultSavePath":
                self._send(bridge.default_save_path.encode("utf-8"))
            elif path == f"{API_PREFIX}/torrents/info":
                tasks = _filter_tasks(bridge.store.all(), query.get("filter", "all"))
                hashes = [item for item in (query.get("hashes") or "").split("|") if item]
                if hashes:
                    wanted = {item.lower() for item in hashes}
                    tasks = [task for task in tasks if task["hash"] in wanted]
                tag = query.get("tag") or ""
                if tag:
                    wanted_tags = {item.strip() for item in tag.split(",") if item.strip()}
                    tasks = [task for task in tasks
                             if wanted_tags.issubset({str(t) for t in task.get("tags") or []})]
                self._json([_task_payload(task, bridge.default_save_path) for task in tasks])
            elif path == f"{API_PREFIX}/torrents/files":
                self._json(self._files(query.get("hash", "")))
            elif path == f"{API_PREFIX}/torrents/properties":
                task = bridge.store.get(query.get("hash", "")) or {}
                payload = _task_payload(task, bridge.default_save_path) if task else {}
                payload.update({"piece_size": 0, "pieces_num": 0, "pieces_have": 0,
                                "total_wasted": 0, "up_limit": -1, "dl_limit": -1,
                                "seeding_time": 0, "creation_date": 0, "comment": "115 云下载"})
                self._json(payload)
            elif path == f"{API_PREFIX}/torrents/trackers":
                self._json([])
            elif path == f"{API_PREFIX}/torrents/categories":
                self._json({})
            elif path == f"{API_PREFIX}/transfer/info":
                self._json(self._transfer_info())
            elif path in (f"{API_PREFIX}/transfer/downloadLimit", f"{API_PREFIX}/transfer/uploadLimit"):
                self._send(b"0")
            elif path == f"{API_PREFIX}/sync/maindata":
                self._json({"rid": int(time.time()), "full_update": True, "torrents": {},
                            "categories": {}, "tags": bridge.store.tags(),
                            "server_state": self._transfer_info()})
            elif path.startswith(f"{API_PREFIX}/"):
                # 未实现的只读接口返回空对象，避免打断 MoviePilot 的下载链
                self._json({})
            else:
                self._send(b"Not Found", status=404)

        def _handle_post(self, path: str, query: Dict[str, str]) -> None:
            fields, files = self._parse()

            def value(key: str, default: str = "") -> str:
                items = fields.get(key)
                return items[-1] if items else default

            def hashes() -> str:
                """任务 hash 参数：qBittorrent 不同接口分别使用 hashes / hash 两个名字"""
                return value("hashes") or value("hash")

            # qBittorrent 的查询类接口同时接受 GET 与 POST（qbittorrentapi 默认走 POST），
            # 这里把表单字段并入查询参数后复用同一套只读实现
            if path in _READ_ONLY_PATHS:
                params = dict(query)
                params.update({key: values[-1] for key, values in fields.items() if values})
                self._handle_get(path, params)
                return

            if path == f"{API_PREFIX}/auth/login":
                self._send(b"Ok.", headers={
                    "Set-Cookie": "SID=cloud115offline; path=/; HttpOnly; SameSite=Lax"})
            elif path == f"{API_PREFIX}/auth/logout":
                self._ok()
            elif path == f"{API_PREFIX}/app/setPreferences":
                raw = value("json")
                try:
                    preferences = json.loads(raw) if raw else {}
                except Exception:
                    preferences = {}
                if "torrent_content_layout" in preferences:
                    bridge.store.layout = preferences["torrent_content_layout"]
                if "incomplete_files_ext" in preferences:
                    bridge.store.incomplete_ext = bool(preferences["incomplete_files_ext"])
                self._ok()
            elif path == f"{API_PREFIX}/torrents/add":
                self._handle_add(fields, files, value)
            elif path == f"{API_PREFIX}/torrents/filePrio":
                self._handle_file_priority(value)
            elif path in (f"{API_PREFIX}/torrents/pause", f"{API_PREFIX}/torrents/stop"):
                self._handle_pause(hashes(), paused=True)
            elif path in (f"{API_PREFIX}/torrents/resume", f"{API_PREFIX}/torrents/start"):
                self._handle_pause(hashes(), paused=False)
            elif path == f"{API_PREFIX}/torrents/delete":
                self._handle_delete(hashes(), value("deleteFiles").lower() == "true")
            elif path == f"{API_PREFIX}/torrents/addTags":
                self._handle_tags(hashes(), value("tags"), mode="add")
            elif path == f"{API_PREFIX}/torrents/removeTags":
                self._handle_tags(hashes(), value("tags"), mode="remove")
            elif path == f"{API_PREFIX}/torrents/deleteTags":
                for tag in [item.strip() for item in value("tags").split(",") if item.strip()]:
                    bridge.store.delete_tag(tag)
                self._ok()
            elif path == f"{API_PREFIX}/torrents/setCategory":
                category = value("category")
                for task_hash in _split_hashes(hashes()):
                    bridge.store.mutate(task_hash, persist=False, category=category)
                bridge.store.save()
                self._ok()
            elif path == f"{API_PREFIX}/torrents/setLocation":
                location = value("location")
                for task_hash in _split_hashes(hashes()):
                    task = bridge.store.get(task_hash)
                    if task:
                        bridge.store.mutate(task_hash, persist=False, save_path=location,
                                            content_path=_join_path(location, task.get("name") or ""))
                bridge.store.save()
                self._ok()
            elif path in (f"{API_PREFIX}/transfer/downloadLimit",
                          f"{API_PREFIX}/transfer/uploadLimit",
                          f"{API_PREFIX}/torrents/setDownloadLimit",
                          f"{API_PREFIX}/torrents/setUploadLimit",
                          f"{API_PREFIX}/torrents/setShareLimits",
                          f"{API_PREFIX}/torrents/setForceStart",
                          f"{API_PREFIX}/torrents/addTrackers",
                          f"{API_PREFIX}/torrents/recheck",
                          f"{API_PREFIX}/torrents/setAutoManagement"):
                # 115 云下载没有对应的限速/校验概念，接受请求但不下发
                self._ok()
            elif path.startswith(f"{API_PREFIX}/"):
                self._ok()
            else:
                self._send(b"Not Found", status=404)

        def _handle_add(self, fields: Dict[str, List[str]], files: Dict[str, bytes], value) -> None:
            """添加任务：磁力链 / 种子文件"""
            urls = [item.strip() for item in value("urls").split("\n") if item.strip()]
            # 种子文件字段名随 qbittorrentapi 版本变化（torrents / torrent__0 / torrent__1 ...）
            torrent_payloads = [payload for name, payload in files.items()
                                if name.startswith("torrent") and payload]
            save_path = value("savepath") or bridge.default_save_path
            tags = [item.strip() for item in value("tags").split(",") if item.strip()]
            category = value("category")
            paused = value("paused", value("stopped", "false")).lower() == "true"

            contents: List[Any] = list(urls) + torrent_payloads
            if not contents:
                self._send(b"Fails.", status=200)
                return

            failed = False
            for content in contents:
                info = magnet_util.identify(content)
                task_hash = info.get("hash")
                if not task_hash:
                    failed = True
                    continue
                existing = bridge.store.get(task_hash)
                if existing:
                    merged = sorted({*[str(tag) for tag in existing.get("tags") or []], *tags})
                    bridge.store.mutate(task_hash, tags=merged)
                    # 同一任务换了分类目录时，同步更新要落盘的子目录
                    bridge.store.mutate(task_hash, save_path=save_path,
                                        sub_path=_relative_sub_path(save_path, bridge.cloud_dir_path))
                    if not paused and not (existing.get("p115") or {}).get("submitted"):
                        bridge.submit(task_hash)
                    continue

                task = new_task(task_hash, info.get("name") or task_hash, save_path)
                task["size"] = int(info.get("size") or 0)
                task["tags"] = tags
                task["category"] = category
                task["magnet"] = info.get("magnet") or ""
                task["paused"] = paused
                task["deferred"] = paused
                task["state"] = STATE_PAUSED if paused else STATE_QUEUED
                task["sub_path"] = _relative_sub_path(save_path, bridge.cloud_dir_path)
                task["content_path"] = _join_path(save_path, task["name"])
                task["files"] = [
                    {"index": index, "name": item["name"], "size": item["size"], "priority": 1}
                    for index, item in enumerate(info.get("files") or [])
                ]
                bridge.store.put(task)
                for tag in tags:
                    bridge.store.add_tag(tag, persist=False)
                bridge.store.save()

                if not paused:
                    if not bridge.submit(task_hash):
                        failed = True
            self._send(b"Fails." if failed else b"Ok.", status=200)

        def _handle_file_priority(self, value) -> None:
            """设置文件下载优先级：0 表示不下载"""
            task_hash = value("hashes") or value("hash")
            indexes = [int(item) for item in (value("id") or value("ids")).split(",")
                       if item.strip().isdigit()]
            priority = int(value("priority") or 0)
            task = bridge.store.get(task_hash)
            if not task:
                self._ok()
                return
            if not task.get("files"):
                # 占位清单（见 _files）：115 只能整包下载，选集结果不影响落盘，记录无意义
                self._ok()
                return
            wanted = {item["index"]: item for item in task.get("files") or []}
            for index in indexes:
                if index in wanted:
                    wanted[index]["priority"] = priority
            bridge.store.mutate(task_hash, files=list(wanted.values()))
            self._ok()

        def _handle_pause(self, hashes: str, paused: bool) -> None:
            """暂停 / 继续任务"""
            for task_hash in _split_hashes(hashes):
                task = bridge.store.get(task_hash)
                if not task:
                    continue
                submitted = (task.get("p115") or {}).get("submitted")
                if paused:
                    bridge.store.mutate(task_hash, paused=True, state=STATE_PAUSED, dlspeed=0)
                    if submitted:
                        try:
                            bridge.backend.pause(task_hash)
                        except Exception as err:
                            bridge.logger and bridge.logger.warning(
                                f"暂停 115 任务 {task_hash} 失败：{err}")
                else:
                    bridge.store.mutate(task_hash, paused=False)
                    if not submitted:
                        bridge.submit(task_hash)
                    else:
                        try:
                            bridge.backend.resume(task_hash)
                        except Exception as err:
                            bridge.logger and bridge.logger.warning(
                                f"继续 115 任务 {task_hash} 失败：{err}")
                    task = bridge.store.get(task_hash) or {}
                    if task.get("state") == STATE_PAUSED:
                        bridge.store.mutate(task_hash, state=STATE_QUEUED)
            self._ok()

        def _handle_delete(self, hashes: str, delete_files: bool) -> None:
            """删除任务，可选择是否同时删除 115 上的文件"""
            for task_hash in _split_hashes(hashes):
                task = bridge.store.get(task_hash)
                if not task:
                    continue
                if (task.get("p115") or {}).get("submitted"):
                    # 未开启"同时删除云端文件"时，只移除任务，保留 115 上的文件
                    effective_delete = delete_files and bridge.allow_delete_files
                    if delete_files and not bridge.allow_delete_files:
                        bridge.logger and bridge.logger.info(
                            f"删除任务 {task_hash}：已忽略删除文件的请求，115 上的文件保留")
                    try:
                        bridge.backend.delete(task_hash, delete_files=effective_delete)
                    except Exception as err:
                        bridge.logger and bridge.logger.warning(
                            f"删除 115 任务 {task_hash} 失败：{err}")
                bridge.store.remove(task_hash)
            self._ok()

        def _handle_tags(self, hashes: str, tags: str, mode: str) -> None:
            """增删任务标签"""
            tag_list = [item.strip() for item in (tags or "").split(",") if item.strip()]
            for task_hash in _split_hashes(hashes):
                task = bridge.store.get(task_hash)
                if not task:
                    continue
                current = [str(tag) for tag in task.get("tags") or []]
                if mode == "add":
                    merged = current + [tag for tag in tag_list if tag not in current]
                    bridge.store.mutate(task_hash, tags=merged)
                    for tag in tag_list:
                        bridge.store.add_tag(tag, persist=False)
                else:
                    merged = [tag for tag in current if tag not in tag_list]
                    bridge.store.mutate(task_hash, tags=merged)
            bridge.store.save()
            self._ok()

        def _files(self, task_hash: str) -> List[Dict[str, Any]]:
            """返回任务的文件清单

            115 云下载只接收磁力，拿不到种子里每个文件的真实清单；而 MoviePilot 3.3 起
            新增了严格的选集流程（读取文件列表 → 按目标集数比对 → 只保留命中文件），
            清单里缺目标集数就会判"选集失败"并删除任务。所以没有真实清单时，这里按集号
            生成一份占位清单（E001..E199），让任意单集 / 整季请求都能匹配成功，
            真实落盘仍由 115 按整包下载，不受影响。
            """
            task = bridge.store.get(task_hash)
            if not task:
                return []
            files = task.get("files") or []
            progress = float(task.get("progress") or 0.0)
            if not files:
                total = int(task.get("size") or 0)
                each = total // len(_FALLBACK_FILES) if total else 0
                return [{
                    "index": index,
                    "name": name,
                    "size": each,
                    "progress": progress,
                    "priority": 1,
                    "is_seed": progress >= 1.0,
                    "piece_range": [0, 0],
                    "availability": 1.0,
                } for index, (name, _ext) in enumerate(_FALLBACK_FILES)]
            return [{
                "index": int(item["index"]),
                "name": item["name"],
                "size": int(item.get("size") or 0),
                "progress": 1.0 if progress >= 1.0 else progress,
                "priority": int(item.get("priority", 1)),
                "is_seed": progress >= 1.0,
                "piece_range": [0, 0],
                "availability": 1.0,
            } for item in files]

        def _transfer_info(self) -> Dict[str, Any]:
            """汇总传输信息"""
            tasks = bridge.store.all()
            speed = sum(int(task.get("dlspeed") or 0) for task in tasks)
            downloaded = sum(int(task.get("downloaded") or 0) for task in tasks)
            return {
                "dl_info_speed": speed,
                "dl_info_data": downloaded,
                "up_info_speed": 0,
                "up_info_data": 0,
                "dl_rate_limit": 0,
                "up_rate_limit": 0,
                "dht_nodes": 0,
                "connection_status": "connected",
                "queueing": False,
                "use_alt_speed_limits": False,
                "refresh_interval": 1500,
            }

    return Handler


def _split_hashes(value: str) -> List[str]:
    """拆分 hash 参数（qBittorrent 用 ``|`` 分隔）"""
    return [item.strip().lower() for item in (value or "").replace(",", "|").split("|") if item.strip()]


def parse_multipart(body: bytes, boundary: bytes) -> Tuple[Dict[str, List[str]], Dict[str, bytes]]:
    """
    解析 multipart/form-data 请求体

    MoviePilot 通过 qbittorrentapi 上传种子文件时走的就是这个格式，标准库没有现成实现，
    这里按 RFC 7578 的常规结构做最小解析：以 ``--boundary`` 分段，每段解析头部与内容

    :param body (bytes): 请求体
    :param boundary (bytes): 分隔符
    :return Tuple: (普通字段, 文件字段)
    """
    fields: Dict[str, List[str]] = {}
    files: Dict[str, bytes] = {}
    if not boundary:
        return fields, files
    delimiter = b"--" + boundary
    for chunk in body.split(delimiter):
        if not chunk or chunk in (b"--\r\n", b"--", b"\r\n"):
            continue
        chunk = chunk.lstrip(b"\r\n")
        if chunk.startswith(b"--"):
            continue
        head, _, content = chunk.partition(b"\r\n\r\n")
        if not _:
            continue
        content = content.rstrip(b"\r\n")
        name = ""
        filename = ""
        for line in head.split(b"\r\n"):
            if line.lower().startswith(b"content-disposition:"):
                for part in line.decode("utf-8", errors="ignore").split(";"):
                    part = part.strip()
                    if part.startswith("name="):
                        name = part[len("name="):].strip('"')
                    elif part.startswith("filename="):
                        filename = part[len("filename="):].strip('"')
        if not name:
            continue
        if filename:
            files[name] = content
        else:
            fields.setdefault(name, []).append(content.decode("utf-8", errors="ignore"))
    return fields, files
