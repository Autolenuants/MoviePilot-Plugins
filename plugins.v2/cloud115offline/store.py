"""
下载任务存储

MoviePilot 只认 qBittorrent 的任务模型，而 115 云下载的任务模型要简单得多，
所以这里维护一份"本地任务表"：

- 它是 MoviePilot 看到的任务来源（网关只读这张表）
- 它记录 115 侧的 info_hash、file_id 等映射信息
- 它落盘到插件数据目录，MoviePilot 重启后任务不会丢

所有读写都在同一把可重入锁内完成，网关是多线程的 HTTP 服务，必须保证一致性
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# 未完成 / 已完成 / 暂停 / 出错，取值与 qBittorrent 的状态名保持一致
STATE_DOWNLOADING = "downloading"
STATE_QUEUED = "queuedDL"
STATE_PAUSED = "pausedDL"
STATE_COMPLETED = "stalledUP"
STATE_ERROR = "error"
STATE_CHECKING = "checkingDL"


def new_task(task_hash: str, name: str, save_path: str = "") -> Dict[str, Any]:
    """
    构造一条空任务

    :param task_hash (str): 40 位小写 hex
    :param name (str): 任务名
    :param save_path (str): 保存目录（MoviePilot 传入的本地路径）
    :return Dict: 任务字典
    """
    now = int(time.time())
    return {
        "hash": task_hash,
        "name": name or task_hash,
        "size": 0,
        "downloaded": 0,
        "progress": 0.0,
        "state": STATE_QUEUED,
        "save_path": save_path or "",
        "sub_path": None,
        "content_path": "",
        "added_on": now,
        "completion_on": 0,
        "tags": [],
        "category": "",
        "files": [],
        "magnet": "",
        "paused": False,
        "deferred": False,
        "error": "",
        "dlspeed": 0,
        "p115": {},
        "sample_ts": now,
        "sample_downloaded": 0,
        "updated_at": now,
    }


class TaskStore:
    """
    任务表，带 JSON 落盘
    """

    def __init__(self, path: Path, logger: Any = None) -> None:
        """
        :param path (Path): 任务表文件路径
        :param logger (Any): 日志对象
        """
        self._path = Path(path)
        self._logger = logger
        self._lock = threading.RLock()
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._tags: List[str] = []
        self._layout = "Original"
        self._incomplete_ext = True
        self.load()

    def load(self) -> None:
        """从磁盘读取任务表，文件损坏时以空表启动并保留现场"""
        with self._lock:
            if not self._path.exists():
                return
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
            except Exception as err:
                if self._logger:
                    self._logger.error(f"读取任务表失败，将以空表启动：{err}")
                try:
                    self._path.replace(self._path.with_suffix(".broken"))
                except Exception:
                    pass
                return
            tasks = data.get("tasks") or {}
            if isinstance(tasks, dict):
                self._tasks = {key: value for key, value in tasks.items() if isinstance(value, dict)}
            self._tags = [str(tag) for tag in data.get("tags") or []]
            self._layout = data.get("layout") or "Original"
            self._incomplete_ext = bool(data.get("incomplete_ext", True))

    def save(self) -> None:
        """原子写入任务表"""
        with self._lock:
            payload = {
                "version": 1,
                "saved_at": int(time.time()),
                "tasks": self._tasks,
                "tags": self._tags,
                "layout": self._layout,
                "incomplete_ext": self._incomplete_ext,
            }
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._path.with_suffix(".tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, self._path)
            except Exception as err:
                if self._logger:
                    self._logger.error(f"保存任务表失败：{err}")

    def all(self) -> List[Dict[str, Any]]:
        """返回全部任务的快照（深拷贝，避免调用方改动内部状态）"""
        with self._lock:
            return [dict(task, tags=list(task.get("tags") or []),
                         files=[dict(item) for item in task.get("files") or []])
                    for task in self._tasks.values()]

    def get(self, task_hash: str) -> Optional[Dict[str, Any]]:
        """按 hash 取任务副本"""
        with self._lock:
            task = self._tasks.get(str(task_hash or "").lower())
            if not task:
                return None
            return dict(task, tags=list(task.get("tags") or []),
                        files=[dict(item) for item in task.get("files") or []])

    def exists(self, task_hash: str) -> bool:
        """判断任务是否存在"""
        with self._lock:
            return str(task_hash or "").lower() in self._tasks

    def put(self, task: Dict[str, Any], persist: bool = True) -> Dict[str, Any]:
        """写入一条任务"""
        with self._lock:
            task["hash"] = str(task.get("hash") or "").lower()
            task["updated_at"] = int(time.time())
            self._tasks[task["hash"]] = task
            if persist:
                self.save()
            return task

    def mutate(self, task_hash: str, persist: bool = True, **fields: Any) -> Optional[Dict[str, Any]]:
        """
        更新任务字段

        :param task_hash (str): 任务 hash
        :param persist (bool): 是否立即落盘
        :param fields (Any): 需要覆盖的字段
        :return Dict: 更新后的任务；任务不存在时返回 None
        """
        with self._lock:
            task = self._tasks.get(str(task_hash or "").lower())
            if not task:
                return None
            task.update(fields)
            task["updated_at"] = int(time.time())
            if persist:
                self.save()
            return task

    def remove(self, task_hash: str, persist: bool = True) -> bool:
        """删除任务"""
        with self._lock:
            removed = self._tasks.pop(str(task_hash or "").lower(), None) is not None
            if removed and persist:
                self.save()
            return removed

    def tags(self) -> List[str]:
        """全局标签列表"""
        with self._lock:
            return list(self._tags)

    def add_tag(self, tag: str, persist: bool = True) -> None:
        """登记全局标签"""
        with self._lock:
            tag = str(tag or "").strip()
            if tag and tag not in self._tags:
                self._tags.append(tag)
                if persist:
                    self.save()

    def delete_tag(self, tag: str, persist: bool = True) -> None:
        """删除全局标签定义（不影响任务上的标签）"""
        with self._lock:
            if tag in self._tags:
                self._tags.remove(tag)
                if persist:
                    self.save()

    @property
    def layout(self) -> str:
        """种子内容布局"""
        with self._lock:
            return self._layout

    @layout.setter
    def layout(self, value: str) -> None:
        with self._lock:
            self._layout = value or "Original"
            self.save()

    @property
    def incomplete_ext(self) -> bool:
        """未完成文件是否追加后缀"""
        with self._lock:
            return self._incomplete_ext

    @incomplete_ext.setter
    def incomplete_ext(self, value: bool) -> None:
        with self._lock:
            self._incomplete_ext = bool(value)
            self.save()
