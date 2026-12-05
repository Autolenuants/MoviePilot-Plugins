"""115 目录、文件查询和文件变更能力。"""

from pathlib import PurePosixPath
from typing import Any, List, Optional, Tuple

from app.log import logger

from ..common import normalize_path
from ...core import OwnerDelegator

try:
    from p115client.tool.edit import batch_move, makedir, update_name
    from p115client.tool.iterdir import iterdir
except ImportError:
    iterdir = makedir = None


class P115FileService(OwnerDelegator):
    DIRECTORY_PAGE_SIZE = 1000

    def _iter_directory(self, cid: Any, ensure_file: Optional[bool] = None):
        """按页读取一个115目录，并让工具层处理字段标准化和响应校验。"""
        return self.rate_limiter.call(
            iterdir,
            self.client,
            cid=cid,
            page_size=self.DIRECTORY_PAGE_SIZE,
            show_dir=1,
            fc_mix=0,
            ensure_file=ensure_file,
            app="web",
            cooldown=self.rate_limiter.min_interval,
            max_workers=0,
            max_retries=0,
            **self._ios_request_kwargs(app=False),
        )

    def _list_child_directories(self, cid: Any) -> List[dict]:
        """只读取目录项；115 目录与文件可能混合排序，不能依赖“目录置顶”提前停止。"""
        return list(self._iter_directory(cid, ensure_file=False))

    def _resolve_pid_by_path(
            self, path: str, create: bool
    ) -> Tuple[bool, int]:
        """按路径解析目录 CID；优先服务端一次解析，失败回退逐级定位。

        返回 (检查是否成功, 目录CID)；CID 为 -1 表示确认目录不存在。
        """
        if not self.client:
            return False, -1
        raw_path = str(path or "").replace("\\", "/")
        if "://" in raw_path:
            logger.warning(f"115目录路径不能是URL，已跳过目录解析：{raw_path}")
            return False, -1
        normalized = normalize_path(raw_path)
        if normalized == "/":
            return True, 0

        cached_cid = self.path_cache.get(normalized)
        if cached_cid is not None:
            return True, int(cached_cid)

        directory_id = self._resolve_directory_id_api(normalized, create)
        if directory_id is None:
            logger.debug(f"115 路径一次解析不可用，回退逐级定位：{normalized}")
            return self._resolve_pid_by_path_walk(normalized, create)
        if directory_id == -1:
            if create:
                logger.debug(f"115 路径一次解析未创建目录，回退逐级创建：{normalized}")
                return self._resolve_pid_by_path_walk(normalized, create)
            return True, -1
        self.path_cache.set(normalized, directory_id)
        return True, directory_id

    def _resolve_directory_id_api(
            self, normalized: str, create: bool
    ) -> Optional[int]:
        """调用 115 服务端 files/getid 一次解析目录；不可用时返回 None。

        返回目录 CID；-1 表示目录不存在，None 表示接口不可用或解析失败。
        """
        try:
            if create:
                response = self._rate_limited_call(
                    self.client.fs_dir_getid2,
                    {"path": normalized, "is_create": 1},
                )
                raw_id = (response.get("data") or {}).get("file_id")
            else:
                response = self._rate_limited_call(
                    self.client.fs_dir_getid,
                    {"path": normalized},
                )
                raw_id = response.get("id")
        except Exception as error:
            logger.warning(f"115 路径一次解析异常 {normalized}: {error}")
            return None

        if not response or not response.get("state"):
            logger.warning(
                f"115 路径一次解析失败 {normalized}: "
                f"{(response or {}).get('error') or (response or {}).get('message') or ''}"
            )
            return None

        if raw_id in (None, "", 0, "0"):
            return -1
        try:
            return int(raw_id)
        except (TypeError, ValueError):
            logger.warning(f"115 目录ID解析失败：{normalized} -> {raw_id!r}")
            return None

    def _resolve_pid_by_path_walk(
            self, normalized: str, create: bool
    ) -> Tuple[bool, int]:
        """逐级列举目录定位 CID，作为服务端一次解析的兜底。"""
        parent_id = 0
        current_path = ""
        for part in (part for part in normalized.split("/") if part):
            current_path = f"{current_path}/{part}"
            cached = self.path_cache.get(current_path)
            if cached is not None:
                parent_id = int(cached)
                continue

            try:
                directories = self._list_child_directories(parent_id)
            except Exception as error:
                logger.warning(f"检查115目录异常 {current_path}: {error}")
                return False, -1

            matches = [
                item for item in directories
                if str(item.get("name") or "") == part and item.get("id")
            ]
            if matches:
                if len(matches) > 1:
                    logger.debug(
                        f"检测到 {len(matches)} 个同名目录 {current_path}，"
                        f"复用列表首项，禁止继续创建重复目录"
                    )
                parent_id = int(matches[0]["id"])
                self.path_cache.set(current_path, parent_id)
                continue

            if not create:
                return True, -1

            try:
                parent_id = self._rate_limited_call(
                    makedir,
                    self.client,
                    part,
                    pid=parent_id,
                    contain_dir=True,
                    app="ios",
                    **self._ios_request_kwargs(app=False),
                )
                self.path_cache.set(current_path, parent_id)
                logger.debug(f"创建目录成功: {current_path} -> {parent_id}")
            except Exception as error:
                logger.error(f"创建目录异常 {current_path}: {error}")
                return False, -1

        return True, parent_id

    def get_pid_by_path(self, path: str, mkdir: bool = True) -> int:
        """通过路径获取目录 CID；需要时逐级创建目录。"""
        checked, directory_id = self._resolve_pid_by_path(path, create=mkdir)
        return directory_id if checked else -1

    def get_pid_by_path_checked(self, path: str) -> Tuple[bool, int]:
        """只读解析目录，区分“确认不存在”和“115接口检查失败”。"""
        return self._resolve_pid_by_path(path, create=False)

    def list_files_by_cid(self, cid: Any) -> List[dict]:
        """使用已解析的目录 CID 列出文件，避免重复进行路径定位。"""
        _, items = self.list_files_by_cid_checked(cid)
        return items

    def list_files_by_cid_checked(self, cid: Any) -> Tuple[bool, List[dict]]:
        """按 CID 列目录，并区分空目录和115接口失败。"""
        if not self.client or cid in (None, "", -1):
            return False, []
        try:
            return True, list(self._iter_directory(cid))
        except Exception as e:
            logger.error(f"列出文件失败: {e}")
            return False, []

    def list_directories(self, path: str) -> List[dict]:
        """
        列出指定路径下的所有目录（不包含文件）

        :param path: 目录路径
        :return: 目录列表，每个目录包含 name 和 path 字段
        """
        checked, cid = self.get_pid_by_path_checked(path)
        if not checked or cid == -1:
            raise RuntimeError(f"无法读取115目录：{path}")
        listed, files = self.list_files_by_cid_checked(cid)
        if not listed:
            raise RuntimeError(f"列出115目录失败：{path}")

        directories = []
        for item in files:
            if not item.get("is_dir"):
                continue
            dir_name = str(
                item.get("name") or item.get("n") or item.get("file_name") or ""
            ).strip()
            dir_id = item.get("id") or item.get("file_id") or item.get("cid")
            if not dir_name or dir_id in (None, ""):
                continue
            dir_path = (
                f"{path.rstrip('/')}/{dir_name}"
                if path != "/"
                else f"/{dir_name}"
            )
            directories.append({
                "name": dir_name,
                "path": dir_path,
                "cid": dir_id,
            })

        return directories

    def clear_path_cache(self):
        """清空路径缓存"""
        self.path_cache.clear()

    def clean_task_directories(self, task: dict, staging: str, protected_paths: list[str]) -> int:
        """按任务 ID 定位来源目录，自底向上将仍为空的目录移入回收站。"""
        parent = str(task.get("parent_id"))
        root = str(task.get("file_id"))
        if (not root.isdecimal() or int(root) <= 0 or root == parent or not parent.isdecimal()
                or str(self.get_pid_by_path(staging, mkdir=False)) != parent):
            raise ValueError("无法确认离线任务的来源目录")

        def entries(cid):
            ok, rows = self.list_files_by_cid_checked(cid)
            if not ok:
                raise RuntimeError("无法检查目录内容，请重试清理")
            return rows

        item = next((entry for entry in entries(parent) if str(entry["id"]) == root), None)
        if not item or not item.get("is_dir"):
            return 0

        protected = {PurePosixPath(path) for path in protected_paths if path}
        seen = {parent, "0"}

        def prune(directory, path, parent_id):
            cid = str(directory["id"])
            if not cid.isdecimal() or int(cid) <= 0 or cid in seen:
                raise ValueError("115 返回了无效的任务目录 ID")
            seen.add(cid)
            if path in protected:
                return 0
            children = entries(cid)
            removed = 0
            for child in children:
                if child.get("is_dir"):
                    removed += prune(child, path / child["name"], cid)
            if children and not removed:
                return 0
            if not any(str(item["id"]) == cid and item.get("is_dir") and item["name"] == directory["name"]
                       for item in entries(parent_id)):
                return removed
            if entries(cid):
                return removed
            response = self._rate_limited_call(
                self.client.fs_delete, int(cid), max_retries=0, **self._ios_request_kwargs(app=False)
            )
            if not response or not response.get("state"):
                raise RuntimeError("115 未确认空目录已移入回收站，请重试清理")
            self.clear_path_cache()
            return removed + 1

        return prune(item, PurePosixPath(staging) / item["name"], parent)

    def place_item(self, file_id: str, parent_id: str, target_path: str, name: str):
        """按稳定文件 ID 移动并改名，重复调用可从移动完成处继续。"""
        if not file_id.isdecimal() or int(file_id) <= 0 or name in ("", ".", "..") or "/" in name:
            raise ValueError("文件标识或文件名无效")
        destination = self.get_pid_by_path(target_path, mkdir=True)
        if destination < 0:
            raise RuntimeError("无法创建媒体库目录")

        def listing(cid):
            ok, entries = self.list_files_by_cid_checked(cid)
            if not ok:
                raise RuntimeError("无法读取 115 目录")
            return {str(entry["id"]): entry["name"] for entry in entries}

        items = listing(destination)
        if any(key != file_id and value == name for key, value in items.items()):
            raise ValueError("目标目录存在同名文件")
        if file_id not in items:
            source = listing(parent_id)
            if file_id not in source:
                raise ValueError("任务文件已不在原目录")
            if source[file_id] in items.values():
                raise ValueError("目标目录存在同名文件")
            self._rate_limited_call(batch_move, self.client, [file_id], pid=destination,
                                    batch_size=1, app="web", **self._ios_request_kwargs(app=False))
            items = listing(destination)
        if file_id not in items:
            raise RuntimeError("115 尚未确认文件移动")
        if items[file_id] != name:
            self._rate_limited_call(update_name, self.client, [(file_id, name)], batch_size=1,
                                    app="web", **self._ios_request_kwargs(app=False))
            if listing(destination).get(file_id) != name:
                raise RuntimeError("115 尚未确认文件改名")
