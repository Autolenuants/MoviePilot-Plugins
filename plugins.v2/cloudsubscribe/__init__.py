"""MoviePilot V2 的动漫订阅检索和 115 磁力离线助手。"""

import hashlib
import re
from threading import RLock
from typing import Any, Optional

from app.chain.media import MediaChain
from app.core.config import settings
from app.core.context import MediaInfo
from app.core.event import Event, eventmanager
from app.db.subscribe_oper import SubscribeOper
from app.log import logger
from app.plugins import _PluginBase
from app.schemas.types import ChainEventType, EventType, MediaType
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

try:
    from app.api.dependencies.auth import get_current_active_user
except ImportError:
    get_current_active_user = None

from . import subscribe as _subscribe_providers  # 导入时注册榜单
from .core.config import DEFAULTS, clean_config, profile_settings, validate_config
from .core.media import is_actionable_subscribe, normalize_media_source, recognize_media
from .core.offline import OfflineQueue
from .core.search import SearchQuery
from .core.storage import CloudSubscribeDataStore
from .core.subscribe import AutoSubscribeService
from .core.subscription_sync import (
    SubscriptionSync, season_profile, subscription_episodes, subscription_media, target_identity, target_media,
)
from .core.takeover import intercept_subscription
from .drive.p115 import P115ClientManager
from .search.btih import magnet_hash
from .search.matching import positive_ints
from .search.registry import create_search_registry
from .search.subs_filter import FANSUB_PRESETS


class CloudSubscribe(_PluginBase):
    plugin_name = "115动漫离线助手"
    plugin_desc = "按动漫发布组偏好补全订阅，将磁力离线到 115 指定目录。"
    plugin_icon = "https://raw.githubusercontent.com/odomu/MoviePilot-Plugins/main/icons/cloud.png"
    plugin_version = "2.0.19"
    plugin_author = "Autolenuants"
    author_url = "https://github.com/Autolenuants"
    plugin_config_prefix = "cloudsubscribe_"
    plugin_order = 21
    auth_level = 1
    _lock = RLock()
    _scheduler = None
    _enabled = False
    _applied_config = {}

    def init_plugin(self, config: dict = None):
        with self._lock:
            self.stop_service()
            self.store = CloudSubscribeDataStore(self)
            self.store.initialize()
            if not self.store.config_migrated():
                if config and not self.store.load_config():
                    self.store.save_config(config)
                self.store.mark_config_migrated()
            stored = self.store.load_config()
            self._apply(clean_config(stored or config))
            self._recover_legacy(stored)

    def _apply(self, config):
        self._applied_config = config
        self._enabled = bool(config["enabled"])
        self.sync = SubscriptionSync(config, create_search_registry(config))
        self._set_drive(self._resolve_cookie(config))
        if self._enabled:
            scheduler = BackgroundScheduler(timezone=settings.TZ)
            scheduler.add_job(self.run_sync, self._cron(config["cron"], DEFAULTS["cron"]),
                              id="subscription", max_instances=1, coalesce=True)
            scheduler.add_job(self.refresh, "interval", minutes=2, id="offline", coalesce=True)
            if config.get("auto_subscribe_enabled"):
                scheduler.add_job(self.run_rankings, self._cron(config["auto_subscribe_cron"], "0 8 * * *"))
            scheduler.start()
            self._scheduler = scheduler

    def _resolve_cookie(self, config: dict) -> str:
        if not config["reuse_strmhelper_cookie"]:
            return str(config.get("cookies") or "")
        try:
            helper_config = self.get_config(plugin_id="P115StrmHelper")
        except Exception:
            logger.warning("无法读取 115 网盘 STRM 助手的配置")
            return ""
        cookie = helper_config.get("cookies") if isinstance(helper_config, dict) else None
        return cookie.strip() if isinstance(cookie, str) else ""

    def _set_drive(self, cookie: str) -> None:
        config = self._applied_config
        drive = P115ClientManager(cookie)
        uid = re.search(r"(?:^|;\s*)UID=(\d+)", cookie, re.I)
        account = hashlib.sha256((uid.group(1) if uid else cookie).encode()).hexdigest()[:16] if cookie else ""
        organize = config["organize_after_transfer"]
        profiles = {
            key: (profile["p115_transfer_path"], profile["p115_media_path"] if organize else "")
            for key, profile in config["profiles"].items()
        }
        self.queue = OfflineQueue(
            self.store.repositories.history, drive, account, config["p115_transfer_path"] or "/",
            self.sync.advance, config["p115_media_path"] if organize else "", profiles,
        )
        self.drive = drive

    def _refresh_shared_drive(self) -> None:
        if self._applied_config["reuse_strmhelper_cookie"]:
            cookie = self._resolve_cookie(self._applied_config)
            if cookie != self.drive.cookies:
                self._set_drive(cookie)

    @staticmethod
    def _cron(value, default):
        try:
            return CronTrigger.from_crontab(value or default, timezone=settings.TZ)
        except ValueError:
            return CronTrigger.from_crontab(default, timezone=settings.TZ)

    def _recover_legacy(self, old):
        """旧队列只恢复原 115 磁力，沿用已提交的任务，不重新下载。"""
        meta = self.store.repositories.meta
        if meta.get("offline_v2_migrated"):
            return
        if self.queue.account and str((old or {}).get("cloud_drive") or "115") == "115":
            from .core.legacy import restore_pending
            restore_pending(self.store, self.queue)
        meta.set("offline_v2_migrated", {"done": True})

    def get_config(self, plugin_id=None):
        if plugin_id and plugin_id != self.__class__.__name__:
            return super().get_config(plugin_id=plugin_id)
        return dict(self._applied_config)

    def update_config(self, config, plugin_id=None):
        if plugin_id and plugin_id != self.__class__.__name__:
            return super().update_config(config, plugin_id=plugin_id)
        return self.save_settings(config)["success"]

    def save_settings(self, payload: dict):
        with self._lock:
            try:
                from .core.config import SOURCES, migrate_rules
                order = self._applied_config["search_source_order"]
                legacy = migrate_rules(payload, order + [s for s in SOURCES if s not in order])
                if "custom_groups" in legacy:
                    legacy["custom_groups"] = self._applied_config["custom_groups"] + legacy["custom_groups"]
                config = clean_config({**self._applied_config, **legacy, **payload})
                validate_config(config)
                if config["reuse_strmhelper_cookie"] and not self._resolve_cookie(config):
                    raise ValueError("115 网盘 STRM 助手未保存 Cookie，请先在该插件登录并保存")
                for key in ("cron", "auto_subscribe_cron"):
                    CronTrigger.from_crontab(config[key], timezone=settings.TZ)
            except (KeyError, TypeError, ValueError, re.error) as exc:
                return {"success": False, "message": str(exc)}
            if self._scheduler:
                self._scheduler.shutdown(wait=False)
                self._scheduler = None
            self.store.save_config(config)
            self._apply(config)
            return {"success": True, "message": "配置已保存"}

    def settings_page(self):
        return {"success": True, "data": self.get_config(), "groups": FANSUB_PRESETS}

    def get_state(self):
        return self._enabled

    @staticmethod
    def get_render_mode():
        return "vue", "dist/assets"

    def get_form(self):
        return None, dict(DEFAULTS)

    def get_page(self):
        return None

    def get_command(self):
        return []

    def get_service(self):
        return []

    def get_dashboard_meta(self):
        return [{"key": "overview", "name": "115 离线任务"}] if self._enabled else []

    def get_dashboard(self, key="overview", **kwargs):
        if self._enabled and key == "overview":
            return {"cols": 12}, {"title": "115 离线任务", "refresh": 60}, None

    def get_sidebar_nav(self):
        if not self._enabled or not self._applied_config["show_sidebar_nav"]:
            return []
        entries = [
            ("main", "115 离线任务", "mdi-cloud-download-outline", "subscribe"),
            ("resource", "动漫磁力搜索", "mdi-magnify", "discovery"),
        ]
        if get_current_active_user is not None:
            entries.append(("subscriptions", "动漫订阅搜索", "mdi-magnify", "subscribe"))
        return [{"nav_key": key, "title": title, "icon": icon, "section": section, "permission": section}
                for key, title, icon, section in entries]

    def get_agent_tools(self):
        if self._enabled and self._applied_config["agent_enabled"]:
            from .core.agent.tools import MagnetTool, ResourceSearchTool
            return [ResourceSearchTool, MagnetTool]
        return []

    def run_rankings(self):
        with self._lock:
            if self._enabled and self._applied_config.get("auto_subscribe_enabled"):
                return AutoSubscribeService(self).run()

    def run_sync(self, subscribe_id=None):
        with self._lock:
            self._refresh_shared_drive()
            if not self._enabled or not self.queue.account:
                return {"success": False, "message": "请先启用插件并配置 115 账号"}
            self.queue.refresh()
            subs = [SubscribeOper().get(subscribe_id)] if subscribe_id else SubscribeOper().list("N,R")
            errors = 0
            for sub in subs or []:
                if sub:
                    try:
                        self.sync.run(sub, self.queue)
                    except Exception as exc:
                        errors += 1
                        logger.error(f"订阅 {sub.id} 磁力检索失败：{exc}")
            return {"success": not errors, "message": f"已检查订阅，异常 {errors} 项" if errors else "订阅检查完成"}

    @eventmanager.register(EventType.SubscribeAdded)
    def on_subscribe_added(self, event: Event):
        data = event.event_data if event else {}
        sub_id = (data or {}).get("subscribe_id") if isinstance(data, dict) else None
        with self._lock:
            if sub_id and self._scheduler:
                self._scheduler.add_job(self.run_sync, args=[int(sub_id)], id=f"sub-{sub_id}", replace_existing=True)

    @eventmanager.register(ChainEventType.ResourceDownload)
    def on_resource_download(self, event: Event):
        """在 MP 提交订阅资源前按配置处理 115 接管。"""
        data = getattr(event, "event_data", None)
        origin = getattr(data, "origin", None)
        if not self._enabled or not isinstance(origin, str) or not origin.startswith("Subscribe|"):
            return
        with self._lock:
            if self._enabled:
                self._refresh_shared_drive()
                intercept_subscription(data, self._applied_config, self.sync, self.queue)

    def search_resources(self, payload: dict):
        title = str(payload.get("keyword") or payload.get("title") or "").strip()
        if not title:
            return {"success": False, "message": "请输入作品名"}
        movie = payload.get("media_type") in ("movie", "电影") or payload.get("profile") == "movie"
        kind = MediaType.MOVIE if movie else MediaType.TV
        try:
            season = None if movie else max(0, int(payload.get("season", 1)))
        except (TypeError, ValueError):
            return {"success": False, "message": "季号无效"}
        query = SearchQuery(MediaInfo(title=title, type=kind), kind, season,
                            keyword=title, resource_list_mode=True, profile="movie" if movie else (
                                "finished" if payload.get("profile") == "finished" else "airing"))
        return {"success": True, "data": [{**row, "profile": query.profile} for row in self.sync.search(query)]}

    def submit(self, payload: dict):
        values = payload.get("resources") or payload.get("resource_links") or payload.get("url")
        if not isinstance(values, list):
            values = [values]
        with self._lock:
            if not self._enabled:
                return {"success": False, "message": "请先启用插件"}
            self._refresh_shared_drive()
            results = []
            for value in values:
                entry = value if isinstance(value, dict) else {"url": value}
                results.append(self.queue.submit(entry.get("url"), entry.get("title") or "", channel=entry.get("source") or "",
                                                 profile=entry.get("profile") or payload.get("profile") or "airing"))
            return {"success": all(r["success"] for r in results), "data": results,
                    "message": "；".join(dict.fromkeys(r["message"] for r in results))}

    def history(self):
        with self._lock:
            self._refresh_shared_drive()
            rows = self.store.repositories.history.list_all()
            data = [{"record_id": r["record_id"], "title": r.get("title") or r.get("file_name"),
                     "status": r.get("status"), "time": r.get("time"), "path": r.get("save_path"),
                     "source": r.get("source"), "episodes": sorted({ep for t in r.get("targets") or []
                                                                   for ep in t["episodes"]}),
                     "can_organize": self._enabled and self.queue.owns(r) and r["status"] == "completed" and not r.get("organize"),
                     "can_clean": self._enabled and self.queue.owns(r) and self._needs_cleanup(r),
                     "organization": (r.get("organize") or {}).get("message"),
                     "retry_organize": self.queue.owns(r) and (r.get("organize") or {}).get("state") == "error",
                     "can_research": self._enabled and self.queue.can_redownload(r)
                     and any(self._can_search_target(target) for target in r["targets"]),
                     "can_redownload": self._enabled and self.queue.can_redownload(r),
                     "can_delete": self._can_delete_history(r),
                     "retryable": self.queue.owns(r) and r["status"] in ("failed", "submitting")}
                    for r in rows]
            paths = {
                profile: profile_settings(self._applied_config, profile)["p115_media_path"]
                for profile in ("airing", "finished", "movie")
            }
            return {"success": True, "data": sorted(data, key=lambda r: str(r["time"] or ""), reverse=True),
                    "organize_paths": paths}

    def _can_delete_history(self, row: dict) -> bool:
        return self._enabled and self.queue.owns(row) and row.get("status") in ("completed", "failed")

    def delete_history(self, payload: dict) -> dict:
        """
        删除当前账号的一条已结束的本地离线记录

        :param payload (dict): 包含记录 ID 的请求数据

        :return dict: 删除结果
        """
        with self._lock:
            if not self._enabled:
                return {"success": False, "message": "请先启用插件"}
            self._refresh_shared_drive()
            with self.queue.lock:
                record_id = str(payload.get("record_id") or "")
                row = self.queue.history.get_record(record_id)
                if not row or not self._can_delete_history(row):
                    return {"success": False, "message": "请选择当前 115 账号已完成或失败的记录"}
                self.queue.history.delete_record(record_id)
            return {"success": True, "message": "已删除本地下载记录"}

    def refresh(self):
        with self._lock:
            if self._enabled:
                self._refresh_shared_drive()
                self.queue.refresh()
            return self.history()

    def organize_history(self, payload: dict):
        """只按当前账号的历史任务 ID 定位已下载的文件。"""
        with self._lock:
            self._refresh_shared_drive()
            row = self.store.repositories.history.get_record(str(payload.get("record_id") or ""))
            if not self._enabled or not row or not self.queue.owns(row) or row["status"] != "completed":
                return {"success": False, "message": "请选择当前 115 账号已完成的离线任务"}
            if row.get("organize"):
                return {"success": False, "message": row["organize"].get("message") or "任务已进入整理流程"}
            old_movie = any(t.get("media", {}).get("type") == MediaType.MOVIE.value for t in row.get("targets", []))
            profile = row.get("profile") or ("movie" if old_movie else "airing")
            root = profile_settings(self._applied_config, profile).get("p115_media_path")
            if not root or root.rstrip("/") == (row.get("save_path") or "/").rstrip("/"):
                return {"success": False, "message": "请先在设置中保存独立的 115 媒体库目录"}
            task = row.get("completed_task")
            if not task:
                snapshot = self.queue.drive.get_offline_task_list_snapshot(force=True)
                if not snapshot["refresh_ok"]:
                    return {"success": False, "message": "暂时无法读取 115 离线列表，请稍后重试"}
                from .search.btih import magnet_hash
                digest = magnet_hash(row["url"])
                task = next((item for item in snapshot["tasks"]
                             if item["id"] == digest and item["state"] == "completed"), None)
            if not task or not task.get("file_id"):
                return {"success": False, "message": "115 离线列表未返回该历史任务的文件 ID，无法定位文件"}
            row["organize"] = {"root": root, "task": task, "state": "ready"}
            self.queue.history.put_record(row)
            return self.queue.organize(row)

    @staticmethod
    def _needs_cleanup(row):
        job = row.get("organize") or {}
        return row["status"] == "completed" and job.get("state") == "done" and not job.get("cleaned")

    def clean_history(self, payload: dict):
        """清理当前账号已整理任务留下的空目录。"""
        with self._lock:
            self._refresh_shared_drive()
            row = self.queue.history.get_record(str(payload.get("record_id") or ""))
            if not self._enabled or not row or not self.queue.owns(row) or not self._needs_cleanup(row):
                return {"success": False, "message": "请选择当前账号已整理且待清理的任务"}
            return self.queue.clean_directories(row, [self._applied_config.get("p115_media_path")])

    def retry(self, payload: dict):
        with self._lock:
            self._refresh_shared_drive()
            row = self.store.repositories.history.get_record(str(payload.get("record_id") or ""))
            if not self._enabled or not row or not self.queue.owns(row):
                return {"success": False, "message": "此记录不可重试"}
            if row.get("organize", {}).get("state") == "error":
                with self.queue.lock:
                    job = row["organize"]
                    if "actions" not in job:
                        snapshot = self.drive.get_offline_task_list_snapshot(force=True)
                        for task in snapshot["tasks"] if snapshot["refresh_ok"] else []:
                            if task["id"] == job["task"]["id"] and task["state"] == "completed":
                                job["task"] = task
                                break
                    return self.queue.organize(row)
            return self.queue.submit(row["url"], retry=True)

    def directories(self, path: str = "/"):
        with self._lock:
            self._refresh_shared_drive()
            try:
                return {"success": True, "data": self.drive.list_directories(path)}
            except RuntimeError as exc:
                return {"success": False, "message": str(exc)}

    def _history_organize_root(self, row: dict, profile: Optional[str]) -> str:
        if profile is None:
            return (row.get("organize") or {}).get("root") or ""
        if profile not in ("airing", "finished", "movie"):
            raise ValueError("无效的整理目录类型")
        root = profile_settings(self._applied_config, profile)["p115_media_path"]
        if not root or root.rstrip("/") == row["save_path"].rstrip("/"):
            raise ValueError("请为所选类型配置独立的 115 媒体库目录")
        return root

    def redownload(self, payload: dict) -> dict:
        """
        重新提交当前账号已完成的订阅离线任务

        :param payload (dict): 包含记录 ID 和可选整理目录类型的请求数据

        :return dict: 重新提交结果
        """
        with self._lock:
            if not self._enabled:
                return {"success": False, "message": "请先启用插件"}
            self._refresh_shared_drive()
            record_id = str(payload.get("record_id") or "")
            row = self.queue.history.get_record(record_id)
            if not row or not self.queue.can_redownload(row):
                return {"success": False, "message": "请选择当前 115 账号已完成的订阅任务"}
            try:
                root = self._history_organize_root(row, payload.get("organize_profile"))
            except ValueError as exc:
                return {"success": False, "message": str(exc)}
            return self.queue.redownload(record_id, organize_root=root)

    @staticmethod
    def _can_search_target(target: dict) -> bool:
        identity = target.get("identity") or []
        snapshot = target.get("media") or {}
        if len(identity) != 4 or not target.get("episodes"):
            return False
        source, _, media_id = str(identity[2]).partition(":")
        return bool(snapshot.get("title") or (source and media_id))

    def _history_search_context(self, target: dict, saved_profile: Optional[str], oper: Any):
        identity = target["identity"]
        snapshot = target.get("media") or {}
        try:
            kind = MediaType(identity[1])
            season = None if kind == MediaType.MOVIE else int(identity[3])
        except (TypeError, ValueError):
            return None
        sub = oper.get(identity[0])
        if not sub or target_identity(sub) != list(identity):
            matches = [item for item in oper.list("N,R") or []
                       if target_identity(item)[1:] == list(identity[1:])]
            sub = matches[0] if len(matches) == 1 else None
        source, _, media_id = str(identity[2]).partition(":")
        source = normalize_media_source(source)
        if sub is not None:
            media = subscription_media(sub)
        else:
            media = recognize_media(MediaChain(), mtype=kind, media_source=source, media_id=media_id) if source else None
            if not isinstance(getattr(media, "title", None), str) or not media.title:
                if not snapshot.get("title"):
                    return None
                media = MediaInfo(title=snapshot["title"], type=kind, year=snapshot.get("year"))
        profile = (season_profile(media, sub, self._applied_config, season=season)
                   if sub is not None or not saved_profile or kind == MediaType.MOVIE else saved_profile)
        return media, kind, season, sub, profile, source, media_id

    def research_history(self, payload: dict) -> dict:
        """
        按历史订阅的作品和季集查找其他磁力，并在用户选中后提交

        :param payload (dict): 包含记录 ID 及可选磁力、订阅目标序号和整理目录类型的请求数据

        :return dict: 搜索候选或提交结果
        """
        with self._lock:
            if not self._enabled:
                return {"success": False, "message": "请先启用插件"}
            self._refresh_shared_drive()
            row = self.queue.history.get_record(str(payload.get("record_id") or ""))
            if not row or not self.queue.can_redownload(row):
                return {"success": False, "message": "请选择当前 115 账号已完成的订阅任务"}

            selection = payload.get("url")
            try:
                root = self._history_organize_root(row, payload.get("organize_profile") if selection is not None else None)
            except ValueError as exc:
                return {"success": False, "message": str(exc)}
            original = magnet_hash(row["url"])
            results = []
            sources = set()
            searched = False
            include_extra = payload.get("include_extra") is True
            oper = SubscribeOper()
            for index, target in enumerate(row["targets"]):
                if selection is not None and index != payload.get("target_index"):
                    continue
                episodes = positive_ints(target.get("episodes") or [])
                if not self._can_search_target(target) or not episodes:
                    continue
                context = self._history_search_context(target, row.get("profile"), oper)
                if context is None:
                    continue
                media, kind, season, sub, profile, source, media_id = context
                movie = kind == MediaType.MOVIE
                requested = tuple(sorted(episodes)) if not movie else ()
                expected = subscription_episodes(media, sub, season) if profile == "finished" else set()
                query = SearchQuery(
                    media, kind, season, requested, subscribe=sub, profile=profile,
                    season_episodes=tuple(sorted(expected or episodes)) if profile == "finished" else (),
                )
                searched = True
                sources.update(self.sync.source_order(profile, include_extra))
                for candidate in self.sync.search(query, include_extra=include_extra):
                    if magnet_hash(candidate["url"]) == original:
                        continue
                    covered = episodes if movie else episodes & positive_ints(candidate.get("episodes") or [])
                    if not covered:
                        continue
                    if selection is not None:
                        if magnet_hash(selection) != magnet_hash(candidate["url"]):
                            continue
                        media_snapshot = target_media(media, season, sub, source, media_id)
                        replacement = {
                            **target, "episodes": sorted(covered), "applied": False,
                            "release_group": candidate.get("fansub_identity"),
                            "identity": target_identity(sub) if sub is not None else target["identity"],
                            "media": {**(target.get("media") or {}),
                                      **{key: value for key, value in media_snapshot.items() if value is not None}},
                        }
                        return self.queue.submit(
                            candidate["url"], candidate["title"], replacement,
                            channel=candidate.get("source") or "", profile=profile,
                            destination=(row["save_path"], root),
                        )
                    results.append({**candidate, "target_index": index, "matched_episodes": sorted(covered) if not movie else []})
            if selection is not None:
                return {"success": False, "message": "该资源已不在候选中，请重新搜寻"}
            if not searched:
                return {"success": False, "message": "无法恢复此记录对应的作品或季号"}
            return {"success": True, "data": results, "sources": sorted(sources)}

    def search_subscription(self, payload: dict, current_user: Any) -> dict:
        """
        为当前用户可见的订阅搜索资源，或提交选中的磁力

        :param payload (dict): 订阅 ID、渠道范围及可选磁力
        :param current_user (Any): MoviePilot 已认证的用户

        :return dict: 搜索候选或离线提交结果
        """
        with self._lock:
            if not self._enabled:
                return {"success": False, "message": "请先启用插件"}
            sid = payload.get("subscribe_id")
            if type(sid) is not int or sid <= 0:
                return {"success": False, "message": "请选择要搜索的订阅"}
            sub = SubscribeOper().get(sid)
            if not sub or not (current_user.is_superuser or sub.username == current_user.name):
                return {"success": False, "message": "该订阅已结束、已移除或当前账号无权访问"}
            if not is_actionable_subscribe(sub) or sub.type not in (MediaType.TV.value, MediaType.MOVIE.value):
                return {"success": False, "message": "请选择有效的电影或剧集订阅"}
            media = subscription_media(sub)
            movie = media.type == MediaType.MOVIE
            season = None if movie else int(sub.season if sub.season is not None else 1)
            profile = season_profile(media, sub, self._applied_config)
            expected = subscription_episodes(media, sub, season) if not movie else set()
            query = SearchQuery(media, media.type, season, tuple(sorted(expected)), subscribe=sub,
                                profile=profile, season_episodes=tuple(sorted(expected)) if profile == "finished" else ())
            include_extra = payload.get("include_extra") is True
            rows = self.sync.search(query, include_extra=include_extra)
            candidates = []
            selection = payload.get("url")
            for row in rows:
                covered = {1} if movie else positive_ints(row.get("episodes") or [])
                if expected:
                    covered &= expected
                if not covered:
                    continue
                candidates.append({**row, "matched_episodes": sorted(covered) if not movie else []})
                if selection and magnet_hash(selection) == magnet_hash(row["url"]):
                    self._refresh_shared_drive()
                    target = {"identity": target_identity(sub), "media": target_media(media, season, sub),
                              "episodes": sorted(covered), "release_group": row.get("fansub_identity")}
                    return self.queue.submit(row["url"], row["title"], target, channel=row.get("source") or "",
                                             profile=profile)
            if selection:
                return {"success": False, "message": "该资源已不在候选中，请重新搜索"}
            return {"success": True, "data": candidates, "sources": self.sync.source_order(profile, include_extra)}

    def qr_start(self):
        return {"success": True, "data": self.drive.create_qrcode_login()}

    def qr_check(self, payload: dict):
        result = self.drive.check_qrcode_login(payload.get("uid"), payload.get("time"), payload.get("sign"),
                                             payload.get("client_type", "alipaymini"))

        return {"success": True, "data": result, "message": result["message"]}

    def get_api(self):
        routes = [
            ("/config/load", "GET", self.settings_page), ("/config/save", "POST", self.save_settings),
            ("/qrcode", "GET", self.qr_start), ("/qrcode/check", "POST", self.qr_check),
            ("/cloud/directories", "GET", self.directories), ("/sync/start", "POST", self.run_sync),
            ("/resource/search_resources", "POST", self.search_resources), ("/sync/manual", "POST", self.submit),
            ("/offline", "GET", self.history), ("/offline/refresh", "POST", self.refresh),
            ("/history/clean", "POST", self.clean_history),
            ("/history/delete", "POST", self.delete_history),
            ("/history/research", "POST", self.research_history),
            ("/history/redownload", "POST", self.redownload),
            ("/history/retry", "POST", self.retry), ("/history/organize", "POST", self.organize_history),
        ]
        endpoints = [{"path": path, "methods": [method], "endpoint": endpoint, "auth": "bear",
                      "summary": endpoint.__name__} for path, method, endpoint in routes]
        if get_current_active_user is not None:
            from fastapi import Depends

            def search_subscription(payload: dict, current_user: Any = Depends(get_current_active_user)) -> dict:
                return self.search_subscription(payload, current_user)

            endpoints.append({"path": "/subscription/search", "methods": ["POST"], "endpoint": search_subscription,
                              "auth": "bear", "summary": "搜索指定订阅的磁力资源"})
        return endpoints

    def stop_service(self):
        with self._lock:
            self._enabled = False
            if self._scheduler:
                self._scheduler.shutdown(wait=False)
                self._scheduler = None
            if getattr(self, "store", None):
                self.store.close()
