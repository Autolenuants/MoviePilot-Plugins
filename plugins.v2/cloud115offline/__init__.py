"""
115 云下载（离线下载）下载器插件

把 115 云下载接成 MoviePilot 的下载器：插件在本地起一个 qBittorrent 兼容网关，
MoviePilot 侧只要按"qBittorrent 类型 + 本机地址"接入即可，无需改动 MoviePilot 本体

- 115 接口统一走 ``p115client``（Cookie 模式），可复用 ``P115StrmHelper`` 插件已保存的 Cookie
- 支持磁力链、种子文件、HTTP/电驴链接
- 支持按集选集（走 115 的 ``add_task_bt`` 与 ``wanted`` 参数）
- 任务状态、标签、暂停/继续、删除都会双向同步
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional, Tuple

try:  # MoviePilot v2
    from app.log import logger
except Exception:  # pragma: no cover - MoviePilot v3
    from app.sdk.logging import logger

from app.plugins import _PluginBase

from .bridge import QbBridge
from .p115 import Cloud115Backend
from .store import TaskStore

# 复用 Cookie 的来源插件（配置键为 ``plugin.<类名>``，Cookie 字段为 ``cookies``）
_STRM_HELPER_IDS = ("P115StrmHelper", "p115strmhelper", "P115Strmhelper")
_DEFAULT_PORT = 11580
# 插件详情页最多展示的任务条数
_PAGE_TASK_LIMIT = 12

# 插件 ID（页面内按钮触发自身接口时用）
_PLUGIN_ID = "Cloud115Offline"


class Cloud115Offline(_PluginBase):
    """115 云下载下载器"""

    # 插件名称
    plugin_name = "115云下载"
    # 插件描述
    plugin_desc = "把 115 云下载接入为 MoviePilot 下载器，支持磁力、种子、选集与状态回传。"
    # 插件图标
    plugin_icon = "cloud115offline.svg"
    # 插件版本
    plugin_version = "1.1.14"
    # 插件作者
    plugin_author = "Autolenuants"
    # 作者主页
    author_url = "https://github.com/Autolenuants"
    # 插件配置项ID前缀
    plugin_config_prefix = "cloud115offline_"
    # 加载顺序
    plugin_order = 30
    # 可使用的用户级别
    auth_level = 1

    def __init__(self) -> None:
        """初始化运行时状态"""
        super().__init__()
        self._enabled: bool = False
        self._cookie_source: str = "strmhelper"
        self._cookie: str = ""
        self._storage: str = ""
        self._dir_path: str = ""
        self._dir_id: str = "0"
        self._dir_note: str = ""
        self._port: int = _DEFAULT_PORT
        self._sync_interval: int = 30
        self._onlyonce: bool = False
        self._delete_files: bool = False

        self._bridge: Optional[QbBridge] = None
        self._store: Optional[TaskStore] = None
        self._backend: Optional[Cloud115Backend] = None
        self._lock = threading.RLock()
        self._last_check: Dict[str, Any] = {}
        self._startup_error: str = ""

    def init_plugin(self, config: dict = None) -> None:
        """读取配置并启动网关"""
        self.stop_service()
        self._teardown()

        current = config if config is not None else (self.get_config() or {})
        self._enabled = bool(current.get("enabled"))
        self._cookie_source = str(current.get("cookie_source") or "strmhelper")
        self._cookie = str(current.get("cookie") or "").strip()
        self._storage = str(current.get("storage") or "").strip()
        self._dir_path = str(current.get("dir_path") or "").strip()
        self._dir_id = str(current.get("dir_id") or "0").strip() or "0"
        self._dir_note = ""
        self._port = _as_port(current.get("port"))
        self._sync_interval = _as_interval(current.get("sync_interval"))
        self._onlyonce = bool(current.get("onlyonce"))
        self._delete_files = bool(current.get("delete_files"))

        if not self._enabled:
            logger.info("115云下载：插件未启用")
            return

        cookie, source_desc = self._resolve_cookie()
        if not cookie:
            self._startup_error = (
                "未获取到 115 Cookie：请启用 P115StrmHelper 插件并完成登录，"
                "或在插件配置中改为手动填写 Cookie"
            )
            logger.error(f"115云下载：{self._startup_error}")
            self._save_status()
            return

        self._startup_error = ""
        backend = Cloud115Backend(cookie=cookie, dir_id=self._dir_id, logger=logger)
        self._dir_id = self._resolve_dir_id(backend)
        store = TaskStore(self.get_data_path() / "tasks.json", logger)
        bridge = QbBridge(
            store=store,
            backend=backend,
            host="127.0.0.1",
            port=self._port,
            logger=logger,
            default_save_path=str(current.get("mount_path") or ""),
            allow_delete_files=self._delete_files,
            cloud_dir_path=self._dir_path,
        )
        try:
            bridge.start()
        except OSError as err:
            self._startup_error = f"网关端口 {self._port} 启动失败（可能被占用）：{err}"
            logger.error(f"115云下载：{self._startup_error}")
            self._save_status()
            return

        self._backend, self._store, self._bridge = backend, store, bridge
        logger.info(f"115云下载：已就绪，Cookie 来源 {source_desc}，网关地址 {bridge.address}")

        if self._onlyonce:
            self._onlyonce = False
            result = self._run_check()
            self._last_check = result
            self.update_config({
                "enabled": self._enabled,
                "cookie_source": self._cookie_source,
                "cookie": self._cookie,
                "storage": self._storage,
                "dir_path": self._dir_path,
                "dir_id": self._dir_id,
                "port": self._port,
                "sync_interval": self._sync_interval,
                "mount_path": str(current.get("mount_path") or ""),
                "delete_files": self._delete_files,
                "onlyonce": False,
            })
            logger.info(f"115云下载：自检结果 {result.get('message')}")

        self._save_status()

    def get_state(self) -> bool:
        """插件是否处于可用状态"""
        return bool(self._enabled and self._bridge and self._bridge.running)

    def stop_service(self) -> None:
        """停止定时任务与网关"""
        self._teardown()

    def _teardown(self) -> None:
        """释放网关与任务表资源"""
        with self._lock:
            bridge, self._bridge = self._bridge, None
        if bridge:
            try:
                bridge.stop()
            except Exception as err:
                logger.error(f"115云下载：停止网关失败 {err}")

    def get_service(self) -> List[Dict[str, Any]]:
        """注册状态同步任务"""
        if not self._enabled:
            return []
        return [{
            "id": "Cloud115OfflineSync",
            "name": "115云下载状态同步",
            "trigger": "interval",
            "func": self.sync_tasks,
            "kwargs": {"seconds": self._sync_interval},
        }]

    def sync_tasks(self) -> None:
        """从 115 拉取任务状态并写回本地任务表"""
        bridge = self._bridge
        if not bridge:
            return
        try:
            result = bridge.sync()
            if not result.get("ok"):
                logger.warning(f"115云下载：同步任务失败 {result.get('message')}")
        except Exception as err:
            logger.error(f"115云下载：同步任务异常 {err}")
        finally:
            self._save_status()

    def _resolve_cookie(self) -> Tuple[str, str]:
        """
        解析可用的 115 Cookie

        :return Tuple: (cookie, 来源说明)
        """
        if self._cookie_source == "manual":
            if self._cookie:
                return self._cookie, "手动填写"
            return "", ""
        cookie, pid = self._read_strm_helper_cookie()
        if cookie:
            return cookie, f"P115StrmHelper（{pid}）"
        if self._cookie:
            logger.warning("115云下载：未从 P115StrmHelper 读取到 Cookie，回退使用手动填写的 Cookie")
            return self._cookie, "手动填写（回退）"
        return "", ""

    @staticmethod
    def _read_strm_helper_cookie() -> Tuple[str, str]:
        """
        读取 P115StrmHelper 插件保存的 Cookie

        插件的配置以 ``plugin.<类名>`` 为键存在系统配置里，Cookie 字段名为 ``cookies``

        :return Tuple: (cookie, 插件ID)
        """
        try:
            from app.db.systemconfig_oper import SystemConfigOper

            oper = SystemConfigOper()
            for pid in _STRM_HELPER_IDS:
                conf = oper.get(f"plugin.{pid}") or {}
                cookie = _pick_cookie(conf)
                if cookie:
                    return cookie, pid
            # 兜底：类名可能随版本变化，扫描一遍插件配置
            for item in oper.all() or []:
                key = str(getattr(item, "key", "") or "")
                if not key.startswith("plugin.") or "strm" not in key.lower():
                    continue
                cookie = _pick_cookie(getattr(item, "value", None) or {})
                if cookie:
                    return cookie, key[len("plugin."):]
        except Exception as err:
            logger.debug(f"115云下载：读取 P115StrmHelper 配置失败 {err}")
        return "", ""

    def _run_check(self) -> Dict[str, Any]:
        """执行一次连通性自检"""
        if not self._backend:
            return {"ok": False, "message": self._startup_error or "插件未就绪"}
        return self._backend.check()

    def _resolve_dir_id(self, backend: Cloud115Backend) -> str:
        """
        把目录树中选择的路径解析成 115 目录 id

        路径解析失败时回退到手工填写的目录 id，并把原因记录到页面提示

        :param backend (Cloud115Backend): 已绑定 Cookie 的 115 后端

        :return str: 最终生效的目录 id
        """
        fallback = self._dir_id or "0"
        raw_path = (self._dir_path or "").strip()
        if not raw_path:
            backend.set_dir_id(fallback)
            return fallback
        if not raw_path.strip("/"):
            backend.set_dir_id("0")
            return "0"
        try:
            resolved = backend.resolve_dir_id(raw_path)
        except Exception as err:
            self._dir_note = f"目录 {raw_path} 解析失败，已回退到目录 ID {fallback}：{err}"
            logger.warning(f"115云下载：{self._dir_note}")
            backend.set_dir_id(fallback)
            return fallback
        if not resolved:
            self._dir_note = f"目录 {raw_path} 在 115 中不存在，已回退到目录 ID {fallback}"
            logger.warning(f"115云下载：{self._dir_note}")
            backend.set_dir_id(fallback)
            return fallback
        backend.set_dir_id(resolved)
        logger.info(f"115云下载：目录 {raw_path} 解析为 id {resolved}")
        return resolved

    @staticmethod
    def _storage_options() -> List[Dict[str, str]]:
        """
        读取 MoviePilot 已注册的存储，作为目录树的数据源

        :return List: 下拉选项，value 为存储类型（目录树按类型分发）
        """
        try:
            from app.helper.storage import StorageHelper

            confs = StorageHelper.get_storagies() or []
        except Exception as err:
            logger.debug(f"115云下载：读取存储配置失败 {err}")
            return []
        options: List[Dict[str, str]] = []
        for conf in confs:
            storage_type = str(getattr(conf, "type", "") or "").strip()
            if not storage_type:
                continue
            name = str(getattr(conf, "name", "") or "").strip() or storage_type
            options.append({"title": name, "value": storage_type})
        return options

    def _save_status(self) -> None:
        """把运行状态写入插件数据，供页面与 API 展示"""
        try:
            stats = self._bridge.stats() if self._bridge else {
                "running": False, "address": "", "tasks": 0, "active": 0,
                "completed": 0, "error": 0, "last_sync_at": 0, "last_sync_error": "",
            }
            self.save_data("status", {
                "enabled": self._enabled,
                "running": bool(stats.get("running")),
                "address": stats.get("address"),
                "tasks": stats.get("tasks"),
                "active": stats.get("active"),
                "completed": stats.get("completed"),
                "error": stats.get("error"),
                "last_sync_at": stats.get("last_sync_at"),
                "last_sync_error": stats.get("last_sync_error"),
                "startup_error": self._startup_error,
                "cookie_source": self._cookie_source,
                "dir_path": self._dir_path,
                "dir_id": self._dir_id,
                "dir_note": self._dir_note,
                "checked_at": int(time.time()),
            })
            if self._bridge and self._store:
                tasks = sorted(self._store.all(), key=lambda item: item.get("added_on") or 0,
                               reverse=True)[:50]
                self.save_data("tasks", [_task_view(task) for task in tasks])
        except Exception as err:
            logger.debug(f"115云下载：写入状态数据失败 {err}")

    def get_api(self) -> List[Dict[str, Any]]:
        """插件对外接口"""
        return [
            {"path": "/status", "endpoint": self.api_status, "methods": ["GET"],
             "summary": "网关与同步状态", "description": "返回网关地址、任务统计与最近一次同步结果"},
            {"path": "/tasks", "endpoint": self.api_tasks, "methods": ["GET"],
             "summary": "任务列表", "description": "返回插件维护的下载任务快照"},
            {"path": "/sync", "endpoint": self.api_sync, "methods": ["POST"],
             "summary": "立即同步", "description": "立即从 115 拉取一次任务状态"},
            {"path": "/test", "endpoint": self.api_test, "methods": ["POST"],
             "summary": "连通性自检", "description": "校验 Cookie 与云下载配额"},
            {"path": "/tasks/delete", "endpoint": self.api_delete_task, "methods": ["POST"],
             "summary": "删除任务", "description": "删除指定 115 云下载任务，默认保留已下载的文件",
             "auth": "bear"},
            {"path": "/tasks/clear-completed", "endpoint": self.api_clear_completed, "methods": ["POST"],
             "summary": "清理已完成任务", "description": "删除已完成任务记录以释放云下载配额，不删除文件",
             "auth": "bear"},
        ]

    async def api_status(self) -> Dict[str, Any]:
        """返回运行状态"""
        return self.get_data("status") or {}

    async def api_tasks(self) -> List[Dict[str, Any]]:
        """返回任务快照"""
        return self.get_data("tasks") or []

    async def api_sync(self) -> Dict[str, Any]:
        """立即同步一次"""
        self.sync_tasks()
        return {"success": True, "data": self.get_data("status") or {}}

    async def api_test(self) -> Dict[str, Any]:
        """执行连通性自检"""
        result = self._run_check()
        self._last_check = result
        return {"success": bool(result.get("ok")), **result}

    async def api_delete_task(self, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """删除单个任务：默认只删 115 的任务记录，保留已下载的文件"""
        data = payload or {}
        task_hash = str(data.get("hash") or "").strip()
        delete_files = bool(data.get("delete_files"))
        if not task_hash:
            return {"success": False, "message": "缺少任务 hash"}
        backend = self._backend
        if not backend:
            return {"success": False, "message": "115 客户端未就绪，请先启用插件并检查 Cookie"}
        try:
            backend.delete(task_hash, delete_files=delete_files)
        except Exception as err:
            logger.error(f"115云下载：删除任务 {task_hash} 失败 {err}")
            return {"success": False, "message": f"删除失败：{err}"}
        if self._store:
            self._store.remove(task_hash)
        logger.info(f"115云下载：已删除任务 {task_hash}（连带删除文件：{delete_files}）")
        self._save_status()
        return {
            "success": True,
            "message": "已删除任务与文件" if delete_files else "已删除任务（文件保留）",
        }

    async def api_clear_completed(self, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """清理已完成任务的记录，释放 115 云下载配额；不删除已下载的文件"""
        backend, store = self._backend, self._store
        if not backend or not store:
            return {"success": False, "message": "115 客户端未就绪，请先启用插件并检查 Cookie"}
        targets = [task for task in store.all() if _state_text(task.get("state")) == "已完成"]
        if not targets:
            return {"success": True, "message": "没有已完成的任务可清理", "cleared": 0, "failed": 0}
        cleared, failed = 0, 0
        for task in targets:
            task_hash = str(task.get("hash") or "").strip()
            if not task_hash:
                continue
            try:
                backend.delete(task_hash, delete_files=False)
                store.remove(task_hash)
                cleared += 1
            except Exception as err:
                failed += 1
                logger.debug(f"115云下载：清理任务 {task_hash} 失败 {err}")
        self._save_status()
        message = f"已清理 {cleared} 条已完成任务"
        if failed:
            message += f"，{failed} 条失败"
        logger.info(f"115云下载：{message}")
        return {"success": failed == 0, "message": message, "cleared": cleared, "failed": failed}

    def get_page(self) -> Optional[List[dict]]:
        """插件详情页：状态卡片 + 接入指引 + 任务列表"""
        status = self.get_data("status") or {}
        tasks = self.get_data("tasks") or []
        address = status.get("address") or f"http://127.0.0.1:{self._port}"
        startup_error = status.get("startup_error") or ""
        dir_note = status.get("dir_note") or ""
        dir_path = status.get("dir_path") or ""
        dir_text = f"{dir_path}（ID {status.get('dir_id') or '0'}）" if dir_path else "115 根目录"

        content: List[dict] = [{
            "component": "VRow",
            "content": [{
                "component": "VCol",
                "props": {"cols": 12},
                "content": [{
                    "component": "VAlert",
                    "props": {
                        "type": "error" if startup_error else ("success" if status.get("running") else "warning"),
                        "variant": "tonal",
                        "density": "comfortable",
                        "class": "mb-3",
                        "text": startup_error or (
                            f"网关运行中：{address}（在 MoviePilot 下载器中按 qBittorrent 类型接入）"
                            if status.get("running") else "网关未运行，请检查配置并保存插件"
                        ),
                    },
                }],
            }],
        }, {
            "component": "VRow",
            "content": [
                _stat_card("任务总数", status.get("tasks", 0)),
                _stat_card("进行中", status.get("active", 0)),
                _stat_card("已完成", status.get("completed", 0)),
                _stat_card("异常", status.get("error", 0)),
            ],
        }, {
            "component": "VRow",
            "content": [{
                "component": "VCol",
                "props": {"cols": 12},
                "content": [{
                    "component": "VCard",
                    "props": {"variant": "tonal", "class": "mt-3 mb-3"},
                    "content": [{
                        "component": "VCardText",
                        "content": [{
                            "component": "div",
                            "props": {"class": "text-body-2"},
                            "text": (
                                f"云下载目录：{dir_text}。"
                                "接入步骤：设置 → 下载器 → 新增，类型选择 qBittorrent，"
                                f"地址填 {address} 的主机与端口，用户名密码任意填写；"
                                "下载目录请选择与云下载目录对应的本机挂载路径，"
                                "MoviePilot 会按该路径整理文件。"
                            ),
                        }],
                    }],
                }],
            }],
        }, {
            "component": "VRow",
            "content": [{
                "component": "VCol",
                "props": {"cols": 12},
                "content": [_task_list(tasks)],
            }],
        }]
        if dir_note:
            content.insert(3, {
                "component": "VRow",
                "content": [{
                    "component": "VCol",
                    "props": {"cols": 12},
                    "content": [{
                        "component": "VAlert",
                        "props": {
                            "type": "warning",
                            "variant": "tonal",
                            "density": "compact",
                            "class": "mb-3",
                            "text": dir_note,
                        },
                    }],
                }],
            })
        return content

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """配置表单"""
        storage_options = self._storage_options()
        default_storage = _default_storage(storage_options)
        return [{
            "component": "VForm",
            "content": [{
                "component": "VRow",
                "content": [
                    _col_switch("enabled", "启用插件", 12, 3),
                    _col_switch("onlyonce", "保存后立即自检", 12, 3),
                    _col_switch("delete_files", "删除任务时同时删除 115 文件", 12, 6),
                ],
            }, {
                "component": "VRow",
                "content": [{
                    "component": "VCol",
                    "props": {"cols": 12},
                    "content": [{
                        "component": "VAlert",
                        "props": {
                            "type": "warning",
                            "variant": "tonal",
                            "density": "compact",
                            "class": "mb-3",
                            "text": "MoviePilot 整理完成后会按下载器配置删除任务。"
                                    "该开关默认关闭，删除任务时只移除 115 云下载任务，保留云端文件；"
                                    "开启后会把 115 上的文件一并删除，请确认媒体库不是直接从该目录读取。",
                        },
                    }],
                }],
            }, {
                "component": "VRow",
                "content": [{
                    "component": "VCol",
                    "props": {"cols": 12, "md": 4},
                    "content": [{
                        "component": "VSelect",
                        "props": {
                            "model": "cookie_source",
                            "label": "Cookie 来源",
                            "items": [
                                {"title": "复用 P115StrmHelper", "value": "strmhelper"},
                                {"title": "手动填写", "value": "manual"},
                            ],
                            "item-title": "title",
                            "item-value": "value",
                            "hint": "复用时会读取 P115StrmHelper 插件已登录的 Cookie",
                            "persistent-hint": True,
                        },
                    }],
                }, {
                    "component": "VCol",
                    "props": {"cols": 12, "md": 8},
                    "content": [{
                        "component": "VTextField",
                        "props": {
                            "model": "cookie",
                            "label": "115 Cookie",
                            "type": "password",
                            "placeholder": "UID=...; CID=...; SEID=...",
                            "hint": "仅在“手动填写”或复用失败时使用",
                            "persistent-hint": True,
                        },
                    }],
                }],
            }, {
                "component": "VRow",
                "content": [
                    _storage_field(storage_options),
                    _path_field("dir_path", "云下载保存目录", "storage", 12, 8,
                                "点右侧文件夹图标可在 115 目录树中点选，保存时自动解析成目录 ID"),
                ],
            }, {
                "component": "VRow",
                "content": [
                    _col_text("dir_id", "目录 ID（兜底）", "0", 12, 4,
                              "一般留空；仅当目录树不可用或未选择目录时生效，0 表示根目录"),
                    _col_text("port", "网关端口", str(_DEFAULT_PORT), 12, 4,
                              "MoviePilot 连接本网关使用的端口，需与下载器配置一致"),
                    _col_text("sync_interval", "状态同步间隔（秒）", "30", 12, 4,
                              "建议不低于 15 秒，过快可能触发 115 风控"),
                ],
            }, {
                "component": "VRow",
                "content": [_path_field(
                    "mount_path", "默认保存路径（本机挂载）", "local", 12, 12,
                    "与云下载目录对应的本机挂载路径，点右侧图标可在本机目录中选择",
                )],
            }],
        }], {
            "enabled": False,
            "onlyonce": False,
            "delete_files": False,
            "cookie_source": "strmhelper",
            "cookie": "",
            "storage": default_storage,
            "dir_path": "",
            "dir_id": "0",
            "port": _DEFAULT_PORT,
            "sync_interval": 30,
            "mount_path": "",
        }


def _col_switch(model: str, label: str, cols: int, md: int) -> dict:
    """构造一个开关列"""
    return {
        "component": "VCol",
        "props": {"cols": cols, "md": md},
        "content": [{
            "component": "VSwitch",
            "props": {"model": model, "label": label},
        }],
    }


def _col_text(model: str, label: str, placeholder: str, cols: int, md: int, hint: str = "") -> dict:
    """构造一个文本框列"""
    props: Dict[str, Any] = {"model": model, "label": label, "placeholder": placeholder}
    if hint:
        props["hint"] = hint
        props["persistent-hint"] = True
    return {
        "component": "VCol",
        "props": {"cols": cols, "md": md},
        "content": [{"component": "VTextField", "props": props}],
    }


def _storage_field(options: List[Dict[str, str]]) -> dict:
    """
    构造 115 存储选择列

    没有可用存储时退化为文本框，避免目录树拿不到数据时无法配置

    :param options (List): 存储下拉选项

    :return dict: 表单列
    """
    if not options:
        return _col_text(
            "storage", "115 网盘存储", "115网盘", 12, 4,
            "未检测到已注册的存储；安装 115 网盘存储插件后可在目录树中点选，或直接填写目录 ID",
        )
    return {
        "component": "VCol",
        "props": {"cols": 12, "md": 4},
        "content": [{
            "component": "VSelect",
            "props": {
                "model": "storage",
                "label": "115 网盘存储",
                "items": options,
                "item-title": "title",
                "item-value": "value",
                "hint": "目录树按该存储读取，需与 115 网盘对应",
                "persistent-hint": True,
            },
        }],
    }


def _path_field(model: str, label: str, storage: str, cols: int, md: int, hint: str = "") -> dict:
    """
    构造一个带目录树的路径列

    ``storage`` 传入 ``storage`` 时，表单渲染器会把它当成配置键动态取值，
    这样切换存储后目录树会跟着切换

    :param model (str): 绑定的配置键
    :param label (str): 显示名称
    :param storage (str): 存储类型，或同名的配置键
    :param cols (int): 栅格宽度
    :param md (int): 中大屏栅格宽度
    :param hint (str): 提示文案

    :return dict: 表单列
    """
    props: Dict[str, Any] = {"model": model, "label": label, "storage": storage}
    if hint:
        props["hint"] = hint
        props["persistent-hint"] = True
    return {
        "component": "VCol",
        "props": {"cols": cols, "md": md},
        "content": [{"component": "VPathField", "props": props}],
    }


def _default_storage(options: List[Dict[str, str]]) -> str:
    """
    挑选默认存储，优先名称或类型里带 115 的项

    :param options (List): 存储下拉选项

    :return str: 存储类型
    """
    for option in options:
        text = f"{option.get('title', '')}{option.get('value', '')}"
        if "115" in text:
            return str(option.get("value") or "")
    return str(options[0].get("value") or "") if options else ""


def _stat_card(title: str, value: Any) -> dict:
    """构造一个统计卡片"""
    return {
        "component": "VCol",
        "props": {"cols": 6, "md": 3},
        "content": [{
            "component": "VCard",
            "props": {"variant": "tonal"},
            "content": [{
                "component": "VCardText",
                "content": [{
                    "component": "div",
                    "props": {"class": "text-caption text-medium-emphasis"},
                    "text": title,
                }, {
                    "component": "div",
                    "props": {"class": "text-h5"},
                    "text": str(value if value is not None else 0),
                }],
            }],
        }],
    }


def _task_list(tasks: List[Dict[str, Any]]) -> dict:
    """任务列表卡片：用卡片行渲染，不依赖 VDataTable（部分版本渲染为空）"""
    shown = tasks[:_PAGE_TASK_LIMIT]
    rows: List[dict] = []
    for index, task in enumerate(shown):
        if index:
            rows.append({"component": "VDivider", "props": {"class": "my-2"}})
        rows.append(_task_row(task))
    body: List[dict] = rows or [{
        "component": "VAlert",
        "props": {
            "type": "info",
            "variant": "tonal",
            "density": "compact",
            "class": "mb-0",
            "text": "暂无任务：MoviePilot 提交下载后会出现在这里",
        },
    }]
    title = f"下载任务（显示 {len(shown)} 条 / 共 {len(tasks)} 条）" if tasks else "下载任务"
    head: List[dict] = [{
        "component": "div",
        "props": {"class": "text-body-2 text-medium-emphasis"},
        "text": title,
    }]
    done = sum(1 for task in tasks if str(task.get("state") or "") == "已完成")
    if done:
        head.append({
            "component": "VBtn",
            "props": {
                "size": "x-small",
                "variant": "text",
                "color": "warning",
                "prepend-icon": "mdi-broom",
                "title": "删除 115 上已完成的任务记录以释放云下载配额，不会删除已下载的文件",
            },
            "text": f"清理已完成（{done}）",
            "events": {
                "click": {
                    "api": f"/plugin/{_PLUGIN_ID}/tasks/clear-completed",
                    "method": "post",
                    "params": {},
                },
            },
        })
    return {
        "component": "VCard",
        "props": {"variant": "tonal"},
        "content": [{
            "component": "VCardTitle",
            "props": {"class": "d-flex align-center justify-space-between ga-2 text-body-2 text-medium-emphasis"},
            "content": head,
        }, {
            "component": "VCardText",
            "content": body,
        }],
    }


def _task_row(task: Dict[str, Any]) -> dict:
    """一条任务：名称与内容路径 + 状态 + 进度 + 大小与时间"""
    state = str(task.get("state") or "-")
    color = _state_color(state)
    percent = float(task.get("percent") or 0.0)
    head: List[dict] = [{
        "component": "div",
        "props": {"class": "text-body-2 text-truncate"},
        "text": task.get("name") or "-",
    }, {
        "component": "div",
        "props": {"class": "text-caption text-medium-emphasis text-truncate"},
        "text": task.get("content_path") or "未定位内容路径",
    }]
    if task.get("error"):
        head.append({
            "component": "div",
            "props": {"class": "text-caption text-error"},
            "text": str(task["error"]),
        })
    return {
        "component": "VRow",
        "props": {"align": "center"},
        "content": [{
            "component": "VCol",
            "props": {"cols": 12, "md": 5},
            "content": head,
        }, {
            "component": "VCol",
            "props": {"cols": 6, "md": 2},
            "content": [{
                "component": "VChip",
                "props": {"size": "small", "variant": "tonal", "color": color},
                "text": state,
            }],
        }, {
            "component": "VCol",
            "props": {"cols": 6, "md": 2},
            "content": [{
                "component": "VProgressLinear",
                "props": {"model-value": percent, "color": color, "height": 6, "rounded": True},
            }, {
                "component": "div",
                "props": {"class": "text-caption text-medium-emphasis mt-1"},
                "text": f"{percent:.1f}%",
            }],
        }, {
            "component": "VCol",
            "props": {"cols": 12, "md": 2},
            "content": [{
                "component": "div",
                "props": {"class": "text-caption text-medium-emphasis"},
                "text": f"{task.get('size') or '-'} · {task.get('updated') or '-'}",
            }],
        }, {
            "component": "VCol",
            "props": {"cols": 12, "md": 1, "class": "text-end"},
            "content": [{
                "component": "VBtn",
                "props": {
                    "size": "x-small",
                    "variant": "text",
                    "color": "error",
                    "prepend-icon": "mdi-delete-outline",
                    "title": "删除该任务（不删除 115 上已下载的文件）",
                },
                "text": "删除",
                "events": {
                    "click": {
                        "api": f"/plugin/{_PLUGIN_ID}/tasks/delete",
                        "method": "post",
                        "params": {"hash": task.get("hash") or "", "delete_files": False},
                    },
                },
            }],
        }],
    }


def _state_color(state: str) -> str:
    """状态对应的主题色"""
    if state == "已完成":
        return "success"
    if state == "异常":
        return "error"
    if state == "已暂停":
        return "warning"
    return "info"


def _pick_cookie(conf: Any) -> str:
    """从插件配置里取出 115 Cookie"""
    if not isinstance(conf, dict):
        return ""
    for key in ("cookies", "cookie", "p115_cookie", "ck"):
        value = conf.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _as_port(value: Any) -> int:
    """解析端口，非法值回退默认端口"""
    try:
        port = int(value)
    except (TypeError, ValueError):
        return _DEFAULT_PORT
    return port if 1 <= port <= 65535 else _DEFAULT_PORT


def _as_interval(value: Any) -> int:
    """解析同步间隔，限制在 10 秒以上"""
    try:
        interval = int(value)
    except (TypeError, ValueError):
        return 30
    return max(interval, 10)


def _task_view(task: Dict[str, Any]) -> Dict[str, Any]:
    """把任务转换成页面展示结构"""
    size = int(task.get("size") or 0)
    progress = float(task.get("progress") or 0.0)
    return {
        "hash": task.get("hash"),
        "name": task.get("name"),
        "state": _state_text(task.get("state")),
        "progress": f"{progress * 100:.1f}%",
        "percent": round(progress * 100, 1),
        "size": _human_size(size),
        "content_path": task.get("content_path") or "",
        "error": task.get("error") or "",
        "updated": time.strftime("%m-%d %H:%M", time.localtime(int(task.get("updated_at") or 0))),
    }


def _state_text(state: Optional[str]) -> str:
    """状态中文名"""
    return {
        "downloading": "下载中",
        "queuedDL": "排队中",
        "pausedDL": "已暂停",
        "stalledUP": "已完成",
        "error": "异常",
        "checkingDL": "校验中",
    }.get(str(state or ""), str(state or "-"))


def _human_size(size: int) -> str:
    """字节数转可读大小"""
    value = float(size or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f}{unit}" if unit != "B" else f"{int(value)}B"
        value /= 1024
    return f"{value:.1f}TB"
