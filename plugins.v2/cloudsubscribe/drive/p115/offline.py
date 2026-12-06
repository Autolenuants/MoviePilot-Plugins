"""115 离线任务与磁力批量提交。"""

import re
import time
from itertools import islice
from typing import Any, Dict, List, Optional, Tuple

from app.log import logger

from ...core import OwnerDelegator
from ...search.btih import magnet_hash
from urllib.parse import parse_qs, urlsplit

try:
    from p115client import check_response
    from p115client.tool.clouddownload import clouddownload_iter
except ImportError:
    pass


class OfflineDownloadService(OwnerDelegator):
    """管理115离线任务及磁力下载。"""

    _OFFLINE_TASK_CACHE_LIMIT = 500
    @staticmethod
    def _normalize_hash(value: Any) -> str:
        return re.sub(r"[^0-9A-Fa-f]", "", str(value or "")).upper()

    @staticmethod
    def _format_offline_task(task: Dict[str, Any]) -> Dict[str, Any]:
        status = int(task.get("status", -1) or 0)
        move = int(task.get("move", 0) or 0)
        failed = move == -1 or (task.get("status") is not None and status == -1)
        state = (
            "failed" if failed
            else {0: "queued", 1: "running", 2: "completed", 3: "retrying"}.get(
                status, "processing"
            )
        )
        size = int(task.get("size", 0) or 0)
        percent = float(task.get("percentDone", task.get("percent", 0)) or 0)
        if 0 < percent <= 1:
            percent *= 100
        return {
            "id": str(task.get("info_hash") or "").upper(),
            "name": str(task.get("name") or "未命名任务"),
            "size": size,
            "state": state,
            "completed": state == "completed",
            "failed": failed,
            "status_text": (
                "下载失败" if failed
                else {0: "等待下载", 1: "下载中", 2: "已完成", 3: "重试中"}.get(
                    status, "处理中"
                )
            ),
            "percent": max(0.0, min(percent, 100.0)),
            "add_time": int(task.get("add_time", 0) or 0),
            "file_id": str(task.get("file_id") or ""),
            "parent_id": str(task.get("wp_path_id") if task.get("wp_path_id") is not None else ""),
        }

    def get_offline_tasks(self, force: bool = False) -> List[Dict[str, Any]]:
        """读取离线任务列表；所有调用方共享同一份 10 分钟缓存。"""
        if not self.client:
            return []
        now = time.time()
        with self._offline_task_lock:
            if (not force and
                    self._offline_task_cache_time
                    and now - self._offline_task_cache_time < self.OFFLINE_TASK_CACHE_TTL
            ):
                return [dict(task) for task in self._offline_task_cache]
            while self._offline_task_refreshing:
                self._offline_task_condition.wait(timeout=30)
                if self._offline_task_cache_time > 0:
                    return [dict(task) for task in self._offline_task_cache]
            self._offline_task_refreshing = True
            refresh_revision = self._offline_task_cache_revision

        try:
            rows = self.rate_limiter.call(
                lambda: list(islice(
                    clouddownload_iter(
                        self.client,
                        page_size=100,
                        cooldown=2,
                        type="web",
                        **self._ios_request_kwargs(app=False),
                    ),
                    self._OFFLINE_TASK_CACHE_LIMIT,
                ))
            )
            tasks = [
                self._format_offline_task(task)
                for task in rows
            ]
            tasks = tasks[:self._OFFLINE_TASK_CACHE_LIMIT]
        except Exception as error:
            with self._offline_task_lock:
                self._offline_task_refresh_ok = False
                self._offline_task_refreshing = False
                cached = [dict(task) for task in self._offline_task_cache]
                self._offline_task_condition.notify_all()
            logger.warning(f"读取 115 离线任务失败，继续使用缓存：{error}")
            return cached

        with self._offline_task_lock:
            current_status = {
                task["id"]: task["state"]
                for task in tasks
                if task["id"]
            }
            status_changes: Dict[Tuple[int, int], int] = {}
            changed_names: List[str] = []
            for task in tasks:
                task_id = task["id"]
                previous = self._offline_task_status.get(task_id)
                if previous is not None and previous != task["state"]:
                    transition = (previous, task["state"])
                    status_changes[transition] = status_changes.get(transition, 0) + 1
                    changed_names.append(str(task.get("name") or task_id))
            for (previous, current), count in status_changes.items():
                logger.debug(
                    f"115 离线任务状态批量更新："
                    f"{self._format_offline_status(previous)} -> "
                    f"{self._format_offline_status(current)} {count} 个"
                )
            if changed_names:
                logger.debug(f"115 离线任务状态变化文件：{', '.join(changed_names)}")
            if refresh_revision == self._offline_task_cache_revision:
                self._offline_task_status = current_status
                self._offline_task_cache = tasks
                self._offline_task_cache_time = time.time()
                self._offline_task_refresh_ok = True
            result = [dict(task) for task in self._offline_task_cache]
            self._offline_task_refreshing = False
            self._offline_task_condition.notify_all()
        return result

    @staticmethod
    def _format_offline_status(state: str) -> str:
        return {
            "queued": "等待下载",
            "running": "下载中",
            "completed": "已完成",
            "retrying": "重试中",
            "failed": "下载失败",
        }.get(state, "处理中")

    def get_offline_task_list_snapshot(self, force: bool = False) -> Dict[str, Any]:
        """读取供后处理共享的完整任务列表快照，不请求离线额度。"""
        tasks = self.get_offline_tasks(force=force)
        with self._offline_task_lock:
            updated_at = self._offline_task_cache_time
            refresh_ok = self._offline_task_refresh_ok
        return {
            "tasks": tasks,
            "updated_at": updated_at,
            "cache_ttl": self.OFFLINE_TASK_CACHE_TTL,
            "refresh_ok": refresh_ok,
        }

    def restart_offline_task(self, task_id: str) -> bool:
        """手动重启失败的115离线任务。"""
        normalized_hash = str(task_id or "").strip().lower()
        if not normalized_hash:
            raise ValueError("离线任务 info_hash 不能为空")
        response = self._rate_limited_call(
            self.client.clouddownload_task_restart,
            normalized_hash,
            **self._ios_request_kwargs(app=False),
        )
        check_response(response)
        with self._offline_task_lock:
            self._offline_task_cache_time = 0
            self._offline_task_status.pop(normalized_hash.upper(), None)
            self._offline_task_cache_revision += 1
        logger.info(f"115 离线任务已重启：{normalized_hash.upper()}")
        return True

    def remove_offline_task_record(self, task_id: str) -> None:
        """
        移除单条 115 离线任务记录并保留网盘文件

        :param task_id (str): 离线任务的磁力哈希
        """
        digest = task_id.upper()
        if not re.fullmatch(r"[0-9A-F]{40}", digest):
            raise ValueError("无效的离线任务哈希")
        response = self._rate_limited_call(
            self.client.clouddownload_task_del,
            {"hash[0]": digest.lower(), "flag": 0},
            **self._ios_request_kwargs(app=False),
        )
        check_response(response)
        with self._offline_task_lock:
            self._offline_task_cache = [task for task in self._offline_task_cache if task["id"] != digest]
            self._offline_task_status.pop(digest, None)
            self._offline_task_cache_revision += 1

    def add_offline_download(self, offline_url: str, save_path: str, target_name: str = None) -> bool:
        """将 磁力 资源提交到 115 离线下载。"""
        success_hashes, _ = self.add_offline_downloads_batch(
            [{"url": offline_url, "target_name": target_name}],
            save_path=save_path,
            batch_size=1,
        )
        file_info = self.parse_magnet_link(offline_url)
        return bool(file_info and file_info["hash"] in success_hashes)

    def add_offline_downloads_batch(
            self,
            items: List[Dict[str, Any]],
            save_path: str,
            batch_size: int = 1,
            batch_interval: float = 2.0,
    ) -> Tuple[List[str], List[str]]:
        """批量添加 磁力 离线任务，同一批只调用一次115添加接口。"""
        prepared: List[Dict[str, Any]] = []
        invalid_hashes: List[str] = []
        seen = set()
        for item in items or []:
            raw_url = str(item.get("url") or "").strip()
            file_info = self.parse_magnet_link(raw_url)
            if not file_info:
                invalid_hashes.append(raw_url)
                continue
            if file_info["hash"] in seen:
                continue
            seen.add(file_info["hash"])
            prepared.append({**file_info, "download_url": raw_url, "display_name": file_info["name"]})

        if not prepared:
            return [], invalid_hashes

        if not self.client:
            logger.error("添加 115 离线下载失败：客户端未初始化")
            return [], invalid_hashes + [item["hash"] for item in prepared]
        if not self._login_checked and not self.check_login():
            logger.error("添加 115 离线下载失败：登录状态无效")
            return [], invalid_hashes + [item["hash"] for item in prepared]
        if not self.is_vip:
            logger.warning("添加 115 离线下载失败：当前账号不是会员")
            return [], invalid_hashes + [item["hash"] for item in prepared]

        parent_id = self.get_pid_by_path(save_path, mkdir=True)
        if parent_id == -1:
            logger.error(f"添加 115 离线下载失败：无法获取或创建目标目录 {save_path}")
            return [], invalid_hashes + [item["hash"] for item in prepared]
        existing = {task["id"]: task for task in self.get_offline_tasks() if task.get("id")}
        success_hashes = []
        pending_items = []
        for item in prepared:
            digest = item["hash"]
            task = existing.get(digest)
            if not task:
                pending_items.append(item)
            elif task.get("failed") or str(task.get("parent_id")) != str(parent_id):
                invalid_hashes.append(digest)
            else:
                success_hashes.append(digest)
        if not pending_items:
            return success_hashes, invalid_hashes

        batch_size = max(1, min(int(batch_size or 20), 20))
        total_batches = (len(pending_items) + batch_size - 1) // batch_size
        failed_hashes = list(invalid_hashes)
        synthetic_tasks: List[Dict[str, Any]] = []
        logger.debug(
            f"115 批量离线提交：共 {len(pending_items)} 个任务，"
            f"分 {total_batches} 批（每批最多 {batch_size} 个）"
        )
        for offset in range(0, len(pending_items), batch_size):
            batch = pending_items[offset:offset + batch_size]
            payload = {
                f"url[{index}]": item["download_url"]
                for index, item in enumerate(batch)
            }
            payload["wp_path_id"] = parent_id
            try:
                resp = self._rate_limited_call(
                    self.client.clouddownload_task_add_urls,
                    payload,
                    **self._ios_request_kwargs(app=False),
                )
            except Exception as error:
                logger.error(f"115 批量离线提交异常：{error}")
                failed_hashes.extend(item["hash"] for item in batch)
                continue
            if not resp.get("state"):
                error_msg = resp.get("error") or resp.get("message") or "未知错误"
                error_code = resp.get("errno", resp.get("errcode", 0))
                logger.error(
                    f"115 批量离线提交失败：{error_msg} (错误码: {error_code})"
                )
                failed_hashes.extend(item["hash"] for item in batch)
                continue

            result = (resp.get("data") or {}).get("result") or []
            result_by_hash = {
                self._normalize_hash(result_item.get("info_hash")): result_item
                for result_item in result
                if result_item.get("info_hash")
            }
            for item in batch:
                info_hash = item["hash"]
                task_data = result_by_hash.get(info_hash, {})
                if (result and not task_data) or task_data.get("state") is False or task_data.get("error"):
                    failed_hashes.append(info_hash)
                    continue
                success_hashes.append(info_hash)
                synthetic_tasks.append(self._format_offline_task({
                    **task_data,
                    "info_hash": info_hash,
                    "name": item["display_name"],
                    "size": item["size"],
                    "status": task_data.get("status", 0),
                    "percentDone": task_data.get("percentDone", 0),
                    "add_time": task_data.get("add_time", int(time.time())),
                    "wp_path_id": parent_id,
                }))
            if offset + batch_size < len(pending_items):
                time.sleep(max(0.0, float(batch_interval)))

        if synthetic_tasks:
            submitted_hashes = {task["id"] for task in synthetic_tasks}
            with self._offline_task_lock:
                self._offline_task_cache = [
                    task for task in self._offline_task_cache
                    if self._normalize_hash(task.get("id")) not in submitted_hashes
                ]
                self._offline_task_cache[0:0] = synthetic_tasks
                for task in synthetic_tasks:
                    self._offline_task_status[task["id"]] = task["state"]
                self._offline_task_cache_time = time.time()
                self._offline_task_cache_revision += 1
        logger.debug(
            f"115 批量离线提交完成：成功 {len(success_hashes)} 个，"
            f"失败 {len(failed_hashes)} 个"
        )
        return success_hashes, failed_hashes

    @staticmethod
    def parse_magnet_link(url: str) -> Optional[Dict[str, Any]]:
        """读取经校验的磁力参数，原链接完整交给 115。"""
        digest = magnet_hash(url)
        if not digest:
            return None
        query = parse_qs(urlsplit(url.strip()).query)
        size = query.get("xl", ["0"])[0]
        return {"url": url.strip(), "hash": digest, "name": query.get("dn", [digest])[0],
                "size": int(size) if size.isascii() and size.isdigit() and len(size) < 20 else 0}
