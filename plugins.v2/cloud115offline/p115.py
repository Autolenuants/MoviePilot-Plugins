"""
115 云下载（离线下载）后端

统一走 ``p115client``：它负责 115 的请求签名、加密与 cookie 维护，
本模块只做三件事：

1. 把 p115client 的响应翻译成插件内部结构（字段名容错，115 不同端返回的键并不完全一致）
2. 把 115 的任务状态归类成 MoviePilot 需要的语义（下载中 / 已完成 / 失败 / 排队）
3. 把异常收敛成 :class:`Cloud115Error`，由上层决定如何提示用户

支持的接口（p115client 的 cookie 模式）：

- ``clouddownload_task_add_urls`` 添加链接任务（磁力 / HTTP / 电驴）
- ``clouddownload_task_add_bt`` 添加 BT 任务，可按 ``wanted`` 选集
- ``clouddownload_task_list`` 任务列表
- ``clouddownload_task_pause`` / ``clouddownload_task_restart`` 暂停 / 继续
- ``clouddownload_task_del`` 删除任务
- ``clouddownload_quota_info`` 配额
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, Iterable, List, Optional

# 115 的任务状态码：1-9 失败，10-13 已完成，12 进行中（不同端略有差异，按区间判断更稳）
_FAILED_RANGE = range(1, 10)
_COMPLETED_CODES = {10, 11, 13}
_RUNNING_CODE = 12


class Cloud115Error(RuntimeError):
    """115 接口调用失败"""


def _as_int(value: Any, default: int = 0) -> int:
    """宽松地转 int"""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    """宽松地转 float"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _first(raw: Dict[str, Any], *keys: str, default: Any = None) -> Any:
    """按顺序取第一个存在的键"""
    for key in keys:
        if key in raw and raw[key] not in (None, ""):
            return raw[key]
    return default


class Cloud115Backend:
    """
    115 云下载后端

    一个实例对应一份 cookie；插件在配置变化时重建实例
    """

    def __init__(self, cookie: str, dir_id: str = "0", logger: Any = None, page_size: int = 50) -> None:
        """
        :param cookie (str): 115 Cookie 字符串（UID/CID/SEID）
        :param dir_id (str): 云下载保存目录 id，0 表示根目录
        :param logger (Any): 日志对象
        :param page_size (int): 任务列表分页大小
        """
        self._cookie = (cookie or "").strip()
        self._dir_id = str(dir_id or "0").strip() or "0"
        self._logger = logger
        self._page_size = max(10, min(int(page_size or 50), 100))
        self._lock = threading.RLock()
        self._client = None
        self._last_error = ""
        self._last_ok_at = 0

    def _log(self, message: str, level: str = "info") -> None:
        if not self._logger:
            return
        getattr(self._logger, level, self._logger.info)(message)

    @property
    def available(self) -> bool:
        """是否已配置 cookie"""
        return bool(self._cookie)

    @property
    def last_error(self) -> str:
        """最近一次错误信息"""
        return self._last_error

    @property
    def dir_id(self) -> str:
        """云下载目标目录 id"""
        return self._dir_id

    def set_dir_id(self, dir_id: str) -> None:
        """
        更新云下载目标目录 id

        :param dir_id (str): 目录 id，空值按根目录处理
        """
        self._dir_id = str(dir_id or "0").strip() or "0"

    def resolve_dir_id(self, path: str) -> str:
        """
        把 115 目录路径解析成目录 id

        路径来自 MoviePilot 存储目录树的选择结果，与 115 网盘内的路径一致

        :param path (str): 以 ``/`` 开头的目录路径，例如 ``/我的接收/云下载``

        :return str: 目录 id，根目录返回 ``0``，解析不到返回空字符串
        """
        target = (path or "").strip()
        if not target:
            return ""
        if not target.startswith("/"):
            target = f"/{target}"
        if len(target) > 1:
            target = target.rstrip("/")
        if target == "/":
            return "0"
        response = self._call("fs_dir_getid", {"path": target})
        found = _first(response, "id", "cid", "file_id")
        if found in (None, ""):
            data = response.get("data")
            if isinstance(data, dict):
                found = _first(data, "id", "cid", "file_id")
        return "" if found in (None, "") else str(found)

    def list_dir_entries(self, path: str) -> Optional[Dict[str, int]]:
        """
        列出 115 目录下的条目名与大小

        用于兜底确认"秒传"场景：115 对已缓存过的资源会直接落盘且不留下任务记录，
        此时只能按目标目录里的实际文件判断任务是否已经完成

        :param path (str): 115 内的绝对目录路径，例如 /云下载/完结

        :return Dict[str, int]: 名字 -> 字节数（目录为 0）；目录读不到时返回 None
        """
        target = (path or "").strip()
        if not target:
            return None
        try:
            from p115client.tool.iterdir import iterdir
        except ImportError:
            return None
        cid = self.resolve_dir_id(target)
        if cid in (None, ""):
            return None
        try:
            try:
                iterator = iterdir(self._get_client(), cid=int(cid), page_size=200, show_dir=1)
            except TypeError:
                # 不同 p115client 版本的 iterdir 关键字不完全一致，退回最小参数
                iterator = iterdir(self._get_client(), cid=int(cid))
            entries: Dict[str, int] = {}
            for item in iterator:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or item.get("n") or item.get("file_name") or "").strip()
                if not name or name in entries:
                    continue
                entries[name] = _as_int(item.get("size") or item.get("s"))
            return entries
        except Exception as err:
            self._last_error = str(err)
            return None

    def _get_client(self):
        """
        惰性创建 p115client 实例

        p115client 会在首次请求时补齐设备信息与签名参数，这里不做额外预热
        """
        if self._client is not None:
            return self._client
        if not self._cookie:
            raise Cloud115Error("未配置 115 Cookie")
        try:
            from p115client import P115Client
        except ImportError as err:
            raise Cloud115Error(f"缺少依赖 p115client，请在插件目录安装依赖后重启：{err}") from err
        try:
            self._client = P115Client(self._cookie)
        except Exception as err:
            raise Cloud115Error(f"初始化 115 客户端失败：{err}") from err
        return self._client

    def _call(self, name: str, *args, **kwargs):
        """
        调用 p115client 的云下载接口，并统一处理响应与异常

        :param name (str): 方法名
        :return: 接口返回的原始 dict
        """
        with self._lock:
            client = self._get_client()
            method = getattr(client, name, None)
            if method is None:
                raise Cloud115Error(f"当前 p115client 版本不支持 {name}，请升级 p115client")
            try:
                response = method(*args, **kwargs)
                from p115client import check_response

                check_response(response)
            except Cloud115Error:
                raise
            except Exception as err:
                self._last_error = str(err)
                raise Cloud115Error(f"调用 115 接口 {name} 失败：{err}") from err
            self._last_ok_at = int(time.time())
            self._last_error = ""
            return response if isinstance(response, dict) else {}

    def add_url(self, url: str, save_path: str = "", dir_id: str = "") -> Dict[str, Any]:
        """
        添加一条链接任务（磁力 / HTTP / 电驴）

        :param url (str): 链接
        :param save_path (str): 相对 ``dir_id``（默认云下载目录）的一级子目录名
        :param dir_id (str): 覆盖保存目录 id，用于让任务落到分类目录下
        :return Dict: 115 的原始响应
        """
        payload: Dict[str, Any] = {"url[0]": url, "wp_path_id": str(dir_id or self._dir_id)}
        if save_path:
            payload["savepath"] = save_path
        return self._call("clouddownload_task_add_urls", payload)

    def add_bt(self, info_hash: str, wanted: Optional[Iterable[int]] = None,
               save_path: str = "", dir_id: str = "") -> Dict[str, Any]:
        """
        添加一个 BT 任务，可指定要下载的文件索引

        :param info_hash (str): 40 位 hex
        :param wanted (Iterable): 需要下载的文件索引；None 表示全部
        :param save_path (str): 相对 ``dir_id``（默认云下载目录）的一级子目录名
        :param dir_id (str): 覆盖保存目录 id，用于让任务落到分类目录下
        :return Dict: 115 的原始响应
        """
        payload: Dict[str, Any] = {"info_hash": info_hash, "wp_path_id": str(dir_id or self._dir_id)}
        if wanted is not None:
            payload["wanted"] = ",".join(str(index) for index in sorted(set(wanted)))
        if save_path:
            payload["savepath"] = save_path
        return self._call("clouddownload_task_add_bt", payload)

    def list_tasks(self, pages: int = 2) -> List[Dict[str, Any]]:
        """
        拉取任务列表并归一

        :param pages (int): 最多翻几页
        :return List: 归一后的任务列表
        """
        result: List[Dict[str, Any]] = []
        seen = set()
        for page in range(1, max(1, pages) + 1):
            response = self._call("clouddownload_task_list",
                                  {"page": page, "page_size": self._page_size, "stat": 0})
            items = extract_tasks(response)
            if not items:
                break
            for item in items:
                task = normalize_task(item)
                key = task.get("hash") or f"{task.get('name')}:{task.get('size')}"
                if key in seen:
                    continue
                seen.add(key)
                result.append(task)
            if len(items) < self._page_size:
                break
        return result

    def task_info(self, info_hash: str) -> Optional[Dict[str, Any]]:
        """
        查询单个任务

        :param info_hash (str): 任务 hash
        :return Dict: 归一后的任务；查不到时返回 None
        """
        if not info_hash:
            return None
        try:
            response = self._call("clouddownload_task", info_hash)
        except Cloud115Error:
            return None
        items = extract_tasks(response)
        if not items:
            single = response.get("data") if isinstance(response.get("data"), dict) else None
            if single and _first(single, "info_hash", "name"):
                items = [single]
        if not items:
            return None
        task = normalize_task(items[0])
        task.setdefault("hash", info_hash)
        return task

    def pause(self, info_hash: str) -> None:
        """暂停任务"""
        self._call("clouddownload_task_pause", info_hash)

    def resume(self, info_hash: str) -> None:
        """继续任务"""
        self._call("clouddownload_task_restart", info_hash)

    def delete(self, info_hash: str, delete_files: bool = False) -> None:
        """
        删除任务

        :param info_hash (str): 任务 hash
        :param delete_files (bool): 是否同时删除 115 上已落地的文件
        """
        self._call("clouddownload_task_del",
                   {"hash[0]": info_hash, "flag": 1 if delete_files else 0})

    def quota(self) -> Dict[str, Any]:
        """
        查询云下载配额

        :return Dict: {used, total, remain}；字段缺失时为 0
        """
        response = self._call("clouddownload_quota_info")
        data = response.get("data") if isinstance(response.get("data"), dict) else response
        used = _as_int(_first(data, "used", "used_count", "quota_used"))
        total = _as_int(_first(data, "total", "count", "quota_total"))
        remain = _as_int(_first(data, "remain", "surplus", "quota_remain"), max(total - used, 0))
        return {"used": used, "total": total, "remain": remain}

    def check(self) -> Dict[str, Any]:
        """
        连通性自检：确认 cookie 有效并读取配额

        :return Dict: {ok, message, quota, dir_id}
        """
        if not self.available:
            return {"ok": False, "message": "未配置 115 Cookie"}
        try:
            tasks = self.list_tasks(pages=1)
        except Cloud115Error as err:
            return {"ok": False, "message": str(err)}
        quota: Dict[str, Any] = {}
        try:
            quota = self.quota()
        except Cloud115Error as err:
            self._log(f"读取 115 配额失败（不影响下载）：{err}", "warning")
        return {
            "ok": True,
            "message": f"连接正常，当前云下载任务 {len(tasks)} 条",
            "quota": quota,
            "dir_id": self._dir_id,
        }


def extract_tasks(response: Any) -> List[Dict[str, Any]]:
    """
    从 115 响应里取出任务数组

    115 不同端的结构不一致：开放接口把数组放在顶层 ``tasks``，网页接口可能放在
    ``data`` 或 ``data.list`` / ``data.tasks`` 里，这里全部兼容

    :param response (Any): 115 响应
    :return List: 任务原始字典列表
    """
    if not isinstance(response, dict):
        return []

    def _list_of(value: Any) -> List[Dict[str, Any]]:
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        return []

    for key in ("tasks", "list", "data"):
        items = _list_of(response.get(key))
        if items:
            return items

    data = response.get("data")
    if isinstance(data, dict):
        for key in ("tasks", "list", "data", "items"):
            items = _list_of(data.get(key))
            if items:
                return items
    return []


def normalize_task(raw: Dict[str, Any]) -> Dict[str, Any]:
    """
    把 115 的任务结构归一

    :param raw (Dict): 115 原始任务
    :return Dict: {hash, name, size, percent, status, status_text, file_id, wp_path_id, url}
    """
    url = str(_first(raw, "url", "source_url", "magnet", default="") or "")
    info_hash = str(_first(raw, "info_hash", "hash", "infohash", default="") or "").lower()
    if not info_hash and url.lower().startswith("magnet:?"):
        from .magnet import hash_from_magnet

        info_hash = hash_from_magnet(url) or ""

    percent = _first(raw, "percentDone", "percent_done", "percent", "progress")
    if percent is None:
        percent = 0.0
    percent = _as_float(percent)
    if percent > 1.0:
        percent = percent / 100.0

    size = _as_int(_first(raw, "size", "file_size", "total_size"))
    return {
        "hash": info_hash,
        "name": str(_first(raw, "name", "file_name", "title", default="") or ""),
        "size": size,
        "percent": max(0.0, min(percent, 1.0)),
        "status": _as_int(_first(raw, "status", "state"), -1),
        "status_text": str(_first(raw, "status_text", "display_status", "status_name", default="") or ""),
        "file_id": str(_first(raw, "file_id", "cid", default="") or ""),
        "wp_path_id": str(_first(raw, "wp_path_id", "dir_id", default="") or ""),
        "url": url,
        "pick_code": str(_first(raw, "pick_code", default="") or ""),
        "add_time": _as_int(_first(raw, "add_time", "create_time")),
    }


def classify(task: Dict[str, Any]) -> str:
    """
    把 115 任务归类成插件内部状态

    115 的状态码语义在不同接口/版本间并不统一（同一个数字既可能是"等待中"
    也可能是"已完成"），因此以接口返回的中文文案为准，数字码只在文案缺失时兜底；
    否则排队中的任务会被误判成失败，MoviePilot 侧永远不触发整理

    :param task (Dict): 归一后的任务
    :return str: completed / failed / running / queued
    """
    percent = _as_float(task.get("percent"))
    if percent >= 1.0:
        return "completed"

    text = str(task.get("status_text") or "")
    # 115 对已完成任务既可能写「下载完成」也可能写「下载成功」
    if "完成" in text or "成功" in text:
        return "completed"
    if "失败" in text or "错误" in text or "异常" in text or "违规" in text:
        return "failed"
    if "下载中" in text or "进行" in text or "传输" in text:
        return "running"
    if "等待" in text or "排队" in text or "待" in text or "审核" in text:
        return "queued"

    status = _as_int(task.get("status"), -1)
    if status in _COMPLETED_CODES:
        return "completed"
    if status == _RUNNING_CODE:
        return "running"
    if status in _FAILED_RANGE:
        return "failed"
    return "queued"
