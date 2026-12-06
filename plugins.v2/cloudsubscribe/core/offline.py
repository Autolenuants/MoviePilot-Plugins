"""持久化 115 磁力提交、轮询和订阅进度。"""

from datetime import datetime
from threading import RLock
from typing import Any, Dict, Optional

from app.log import logger

from .platform_history import record_placements
from .organize import build_plan, task_files
from ..search.subs_filter import release_group
from ..search.btih import magnet_hash


class OfflineQueue:
    """每个账号和 BTIH 对应一条历史，受理前保存意图以支持重启恢复。"""

    def __init__(self, history, drive, account, path, advance, library="", profiles=None):
        self.history = history
        self.drive = drive
        self.account = account
        self.profiles = profiles or {}
        self.library = library
        self.path = path
        self.advance = advance
        self.lock = RLock()

    def owns(self, row):
        digest = magnet_hash(row.get("url"))
        return bool(self.account and digest and row.get("account") == self.account
                    and row.get("record_id") == f"115:{self.account}:{digest}")

    def submit(self, uri, title="", target=None, *, retry=False, channel="", profile="airing", destination=None):
        digest = magnet_hash(uri)
        if not digest:
            return {"success": False, "message": "需要含有效 BTIH 的磁力链接"}
        if not self.account:
            return {"success": False, "message": "请先配置 115 账号"}
        if profile not in ("airing", "finished", "movie"):
            return {"success": False, "message": "无效的动漫类型"}
        path, library = destination or self.profiles.get(profile, (self.path, self.library))
        with self.lock:
            record_id = f"115:{self.account}:{digest}"
            row = self.history.get_record(record_id)
            if row and not retry and row["save_path"].rstrip("/") != path.rstrip("/"):
                return {"success": False, "message": "同一磁力已在其他目录登记，请检查离线历史"}
            if row and destination:
                existing_root = (row.get("organize") or {}).get("root") or ""
                if existing_root.rstrip("/") != library.rstrip("/"):
                    return {"success": False, "message": "同一磁力已有不同的整理目录，请从其历史记录重新下载"}
            if row and target and not any(t["identity"] == target["identity"] and t["episodes"] == target["episodes"]
                                          for t in row["targets"]):
                row["targets"].append(target)
                self.history.put_record(row)
            if row and row["status"] not in ("failed", "submitting"):
                if row["status"] == "completed":
                    self._advance(row)
                return {"success": True, "message": "已有离线任务", "status": row["status"]}
            if row and not retry:
                return {"success": row["status"] == "submitting", "status": row["status"],
                        "message": "任务等待确认" if row["status"] == "submitting" else "离线失败，可在历史中重试"}
            if not row:
                row = {"record_id": record_id, "account": self.account, "url": uri.strip(),
                       "resource_type": "magnet", "channel": channel, "drive": "115", "title": title or digest,
                       "time": datetime.now().isoformat(timespec="seconds"), "save_path": path, "profile": profile,
                       "targets": [target] if target else [], "source": "subscribe" if target else "manual"}
                if library:
                    row["organize"] = {"root": library, "state": "waiting"}
            row["status"] = "submitting"
            self.history.put_record(row)
            if retry:
                snapshot = self.drive.get_offline_task_list_snapshot(force=True)
                if not snapshot["refresh_ok"]:
                    return {"success": False, "message": "暂时无法确认 115 任务状态"}
                remote = next((t for t in snapshot["tasks"] if t["id"] == digest), {})
                if remote and str(remote.get("parent_id")) != str(self.drive.get_pid_by_path(row["save_path"], mkdir=False)):
                    row["status"] = "failed"
                    self.history.put_record(row)
                    return {"success": False, "message": "已有任务的 115 目录与本记录不同"}
                if remote.get("failed"):
                    ok = self.drive.restart_offline_task(digest)
                else:
                    ok = self.drive.add_offline_download(row["url"], row["save_path"])
            else:
                ok = self.drive.add_offline_download(row["url"], row["save_path"])
            row["status"] = "queued" if ok else "failed"
            if ok:
                row["accepted"] = True
            self.history.put_record(row)
            return {"success": bool(ok), "status": row["status"],
                    "message": "115 已受理" if ok else "115 未受理，请检查账号、额度与目录"}

    def _advance(self, row):
        for target in row["targets"]:
            if not target.get("applied") and self.advance(target):
                target["applied"] = True
                self.history.put_record(row)

    def can_redownload(self, row: Dict[str, Any]) -> bool:
        """
        判断是否可重新下载当前账号已完成的订阅任务
        """
        return self.owns(row) and row.get("status") == "completed" and bool(row.get("targets"))

    def redownload(self, record_id: str, *, organize_root: Optional[str] = None) -> Dict[str, Any]:
        """
        使用历史磁力和目录重新提交已完成的订阅任务

        :param record_id (str): 离线历史记录 ID
        :param organize_root (str): 新的整理根目录，未指定时沿用历史值

        :return Dict: 重新提交结果
        """
        with self.lock:
            row = self.history.get_record(record_id)
            if not row or not self.can_redownload(row):
                return {"success": False, "message": "请选择当前 115 账号已完成的订阅任务"}
            digest = magnet_hash(row["url"])
            try:
                snapshot = self.drive.get_offline_task_list_snapshot(force=True)
                if not snapshot["refresh_ok"]:
                    return {"success": False, "message": "暂时无法确认 115 任务状态，请稍后重试"}
                remote = next((task for task in snapshot["tasks"] if task["id"] == digest), None)
                if remote:
                    old_file_id = (row.get("completed_task") or {}).get("file_id")
                    parent_id = self.drive.get_pid_by_path(row["save_path"], mkdir=False)
                    if (remote["state"] != "completed" or not remote.get("parent_id")
                            or str(remote["parent_id"]) != str(parent_id)
                            or (old_file_id and str(remote.get("file_id")) != str(old_file_id))):
                        return {"success": False, "message": "115 上的同一磁力任务与已完成记录不一致"}
                    self.drive.remove_offline_task_record(digest)

                row.pop("completed_task", None)
                row.pop("accepted", None)
                root = organize_root if organize_root is not None else (row.get("organize") or {}).get("root")
                if root:
                    row["organize"] = {"root": root, "state": "waiting"}
                else:
                    row.pop("organize", None)
                for target in row["targets"]:
                    target.pop("applied", None)
                row.update(status="submitting", time=datetime.now().isoformat(timespec="seconds"))
                self.history.put_record(row)

                ok = self.drive.add_offline_download(row["url"], row["save_path"])
                row["status"] = "queued" if ok else "failed"
                if ok:
                    row["accepted"] = True
                self.history.put_record(row)
                return {"success": bool(ok), "message": "115 已受理重新下载" if ok else "115 未受理，可在离线历史中重试"}
            except Exception:
                logger.error(f"重新下载 115 离线任务失败：{record_id}", exc_info=True)
                return {"success": False, "message": "重新下载失败，请刷新离线状态后重试"}

    def organize(self, row):
        job = row["organize"]
        try:
            if "actions" not in job:
                sizes = {}
                files = task_files(self.drive, job["task"], row["save_path"], sizes)
                media = next((t["media"] for t in row["targets"] if t.get("media")), {})
                details = {}
                job["actions"] = build_plan(files, job["root"], media, details)
                for fid, info in details.items():
                    info["size"] = sizes.get(fid, 0)
                job["video_details"] = details
                self.history.put_record(row)
            actions = job["actions"]
            for index in range(job.get("placed", 0), len(actions)):
                action = actions[index]
                try:
                    self.drive.place_item(*action)
                except Exception as exc:
                    raise RuntimeError(f"已完成 {index}/{len(actions)} 项，处理 {action[2]}/{action[3]} 时失败：{exc}") from exc
                job["placed"] = index + 1
                self.history.put_record(row)
            job.update(state="done", message="已整理", finished_at=datetime.now().isoformat(timespec="seconds"))
            self.history.put_record(row)
            self._sync_platform_history(row)
            return self.clean_directories(row)
        except Exception as exc:
            job.update(state="error", message=str(exc))
            logger.warning(f"115 整理失败：{row.get('title') or row['record_id']} — {exc}")
        self.history.put_record(row)
        return {"success": job["state"] == "done", "message": job["message"]}

    def _sync_platform_history(self, row):
        job = row.get("organize") or {}
        confirmed = len(job.get("actions", [])) if job.get("state") == "done" else job.get("placed", 0)
        start = job.get("history_synced", 0)
        if confirmed <= start:
            return
        try:
            record_placements(row, start, confirmed)
        except Exception as exc:
            logger.warning(f"115 整理历史登记失败，将在刷新时重试：{exc}")
            return
        job["history_synced"] = confirmed
        self.history.put_record(row)

    def clean_directories(self, row, protected_paths=()):
        """为已整理记录清理残留目录，清理失败后可独立重试。"""
        job = row["organize"]
        try:
            count = self.drive.clean_task_directories(
                job["task"], row["save_path"], [job["root"], self.path, self.library, *(p for paths in self.profiles.values() for p in paths), *protected_paths]
            )
            job.update(cleaned=True, message=f"已整理，已清理 {count} 个空目录" if count else "已整理")
        except Exception as exc:
            job.update(cleaned=False, message=f"已整理，空目录清理失败：{exc}")
        self.history.put_record(row)
        return {"success": job["cleaned"], "message": job["message"]}

    def refresh(self):
        with self.lock:
            rows = [row for row in self.history.list_all() if self.owns(row)]
            pending = [row for row in rows if row["status"] not in ("completed", "failed")]
            for row in rows:
                if row["status"] == "completed":
                    if row.get("organize", {}).get("state") == "ready":
                        self.organize(row)
                    else:
                        self._sync_platform_history(row)
                    self._advance(row)
            if not pending:
                return
            snapshot = self.drive.get_offline_task_list_snapshot(force=True)
            if not snapshot["refresh_ok"]:
                return
            states = {task["id"]: task for task in snapshot["tasks"]}
            for row in pending:
                task = states.get(magnet_hash(row["url"]))
                if task is None:
                    continue
                state = task["state"]
                if state == "completed" and task.get("file_id"):
                    row["completed_task"] = {k: task.get(k) for k in ("id", "file_id", "parent_id", "state")}
                if state == "completed" and row.get("organize"):
                    row["organize"].update(state="ready", task=task)
                if row["status"] != state:
                    row["status"] = state
                    self.history.put_record(row)
                if state == "completed":
                    if row.get("organize"):
                        self.organize(row)
                    self._advance(row)

    def locked_group(self, identity):
        """沿用同一账号、订阅和季最早受理记录的发布组。"""
        rows = sorted(self.history.list_all(), key=lambda row: str(row.get("time") or ""))
        for row in rows:
            if not self.owns(row) or row.get("profile", "airing") != "airing":
                continue
            if not row.get("accepted") and row["status"] in ("failed", "submitting"):
                continue
            for target in row.get("targets", []):
                if target.get("identity") == identity:
                    group = target.get("release_group") or release_group(row.get("title"))
                    if group:
                        return group
        return ""

    def covered(self, identity, *, confirmed=False):
        """忽略失效或失败的任务，只扣除同一订阅身份已经占用的集。"""
        return {episode for row in self.history.list_all()
                if self.owns(row) and row["status"] != "failed" and (not confirmed or row["status"] != "submitting")
                for target in row["targets"] if target["identity"] == identity
                for episode in target["episodes"]}
