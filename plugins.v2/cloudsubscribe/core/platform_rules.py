"""MoviePilot 平台规则适配与资源候选排名。"""

import hashlib
import json
import time
from importlib import import_module
from typing import Any, Dict, List, Optional

from app.log import logger
from app.schemas import MediaInfo, TorrentInfo
from app.utils.string import StringUtils

from threading import Lock

from ..utils.cache import create_platform_ttl_cache


class PlatformRuleService:
    """集中处理平台过滤规则与 CloudSubscribe 资源结构之间的适配。"""

    def __init__(self):
        self._platform_filter_lock = Lock()
        self._platform_filter_module = None
        self._platform_filter_signature = ""
        self._platform_filter_signature_cache = create_platform_ttl_cache("rule_signature", maxsize=1, ttl=10)

    @staticmethod
    def _resource_filter_title(resource: Dict[str, Any]) -> str:
        """将搜索源的结构化发布信息还原为可识别的规则标题。"""
        video_info = resource.get("video_info") or {}
        language_values = []
        for value in (
                resource.get("languages"), resource.get("subtitle_languages")
        ):
            if isinstance(value, (list, tuple, set)):
                language_values.extend(value)
            elif value:
                language_values.append(value)
        fields = (
            resource.get("title"),
            resource.get("resolution"),
            resource.get("quality"),
            resource.get("source_type"),
            resource.get("codec"),
            resource.get("audio_codec"),
            resource.get("audio_channels"),
            resource.get("hdr_type"),
            video_info.get("hdr") if isinstance(video_info, dict) else "",
            resource.get("release_group"),
            " ".join(str(value) for value in language_values if str(value).strip()),
            resource.get("subtitle"),
            resource.get("description"),
        )
        return " ".join(dict.fromkeys(
            str(value).strip() for value in fields if str(value or "").strip()
        ))

    @staticmethod
    def _resolve_subscribe_chain() -> Any:
        """解析订阅链：v2 走包根，v3 同时兼容查询模块的独立入口。"""
        for module_name, attr_name in (
                ("app.chain.subscribe", "SubscribeChain"),
                ("app.chain.subscribe.query", "SubscribeQueryChain"),
        ):
            try:
                module = import_module(module_name)
            except ImportError:
                continue
            chain = getattr(module, attr_name, None)
            if chain is not None:
                return chain
        return None

    @staticmethod
    def _safe_subscribe_params(subscribe: Any) -> Optional[Dict[str, Any]]:
        """安全读取订阅参数，同时兼容 MoviePilot v2 与 v3 契约。"""
        if not subscribe:
            return None
        SubscribeChain = PlatformRuleService._resolve_subscribe_chain()
        if not SubscribeChain:
            return None

        # 补充所有可能字段的默认值，防止 v3 dot-access 触发 AttributeError
        for attr in (
            "quality", "resolution", "effect", "include", "exclude",
            "audio_quality", "audio_format", "min_bitrate", "min_bit_depth",
            "min_sample_rate", "filter_groups", "sites", "custom_words",
        ):
            if not hasattr(subscribe, attr):
                try:
                    setattr(subscribe, attr, None)
                except Exception:
                    pass

        # 优先类方法/静态方法（v3）
        get_params = getattr(SubscribeChain, "get_params", None)
        if callable(get_params):
            try:
                return get_params(subscribe)
            except TypeError:
                try:
                    chain = SubscribeChain() if callable(SubscribeChain) else None
                    if chain and hasattr(chain, "get_params"):
                        return chain.get_params(subscribe)
                except Exception:
                    pass
            except Exception as err:
                logger.debug(f"SubscribeChain.get_params 读取失败：{err}")
                return None

        # 备选实例化调用（v2）
        try:
            chain = SubscribeChain() if callable(SubscribeChain) else None
            if chain and hasattr(chain, "get_params") and callable(chain.get_params):
                return chain.get_params(subscribe)
        except Exception:
            pass

        return None

    def _filter_by_platform_rules(
            self,
            resources: List[Dict],
            mediainfo: MediaInfo,
            subscribe: Any = None,
            season: Optional[int] = None,
            target_episodes: Optional[List[int]] = None,
    ) -> List[Dict]:
        """使用平台规则组筛选并按平台优先级排序。"""
        if not resources:
            return []
        try:
            try:
                from app.application.torrent.download import TorrentHelper
            except ImportError:
                try:
                    from app.helper.torrent import TorrentHelper
                except ImportError:
                    TorrentHelper = None

            rule_groups = self._platform_rule_groups(subscribe)
            filter_params = self._safe_subscribe_params(subscribe)
            torrent_helper = TorrentHelper() if TorrentHelper else None

            torrents = []
            resource_by_url = {}
            for index, resource in enumerate(resources):
                title = self._resource_filter_title(resource)
                page_url = f"https://cloudsubscribe.invalid/resource/{index}"
                torrent_info = TorrentInfo(
                    title=title or f"resource-{index}",
                    description=str(resource.get("description") or ""),
                    page_url=page_url,
                    size=max(
                        0,
                        int(StringUtils.num_filesize(resource.get("size")) or 0),
                    ),
                    labels=[],
                )
                if filter_params and torrent_helper and not torrent_helper.filter_torrent(
                        torrent_info=torrent_info, filter_params=filter_params
                ):
                    logger.debug(
                        f"[平台过滤] 资源未通过订阅卡片规则过滤：{torrent_info.title}"
                    )
                    continue

                torrents.append(torrent_info)
                resource_by_url[page_url] = resource

            if not torrents:
                return []

            if not rule_groups:
                return [resource_by_url[t.page_url] for t in torrents if t.page_url in resource_by_url]

            matched = self.filter_torrents_by_rules(
                rule_groups=rule_groups,
                torrent_list=torrents,
                mediainfo=mediainfo,
            ) or []
            filtered = []
            for item in matched:
                resource = resource_by_url.get(getattr(item, "page_url", None))
                if resource is None:
                    continue
                resource = dict(resource)
                resource["platform_priority"] = int(
                    getattr(item, "pri_order", 0) or 0
                )
                filtered.append(resource)
            logger.debug(
                f"平台优先级规则组筛选资源：{len(resources)} -> {len(filtered)}，"
                f"规则组：{rule_groups}"
            )
            return filtered
        except Exception as error:
            logger.warning(
                f"平台优先级规则组筛选异常，降级使用原始候选：{error}"
            )
            return resources

    def _platform_rule_groups(self, subscribe: Any = None) -> List[str]:
        """读取订阅指定规则组，否则使用对应的全局规则组。"""
        from app.db.systemconfig_oper import SystemConfigOper
        from app.schemas.types import SystemConfigKey

        raw_groups = getattr(subscribe, "filter_groups", None)
        if raw_groups and not hasattr(raw_groups, "_mock_return_value"):
            return list(raw_groups)
        # 全局规则组在一次搜索内被每个搜索源各读一次，短 TTL 缓存避免重复读库。
        cache = self.__dict__.get("_platform_rule_groups_cache")
        if cache is None:
            cache = {}
            object.__setattr__(self, "_platform_rule_groups_cache", cache)
        config_key = SystemConfigKey.SubscribeFilterRuleGroups
        cached = cache.get(config_key)
        now = time.monotonic()
        if cached and now - cached[0] < 5.0:
            return list(cached[1])
        groups: List[str] = []
        try:
            val = SystemConfigOper().get(config_key)
            if val and not hasattr(val, "_mock_return_value"):
                groups = list(val)
        except Exception:
            pass
        if not groups:
            # MoviePilot 未选择订阅/洗版规则组时，评分会全部为 0，
            # 回退到“用户规则组”，由规则库按媒体类型与分类自动筛选。
            try:
                user_groups = SystemConfigOper().get(
                    SystemConfigKey.UserFilterRuleGroups
                ) or []
                groups = [
                    str(group.get("name"))
                    for group in user_groups
                    if isinstance(group, dict) and group.get("name")
                ]
                if groups:
                    logger.debug(
                        f"未配置 {config_key}，回退使用用户规则组："
                        f"{','.join(groups)}"
                    )
            except Exception:
                pass
        cache[config_key] = (now, groups)
        return list(groups)

    def filter_torrents_by_rules(
            self,
            rule_groups: List[str],
            torrent_list: List[Any],
            mediainfo: MediaInfo,
    ) -> List[Any]:
        """复用 MoviePilot 过滤模块，避免每次搜索或评分重复加载规则集。"""
        with self._platform_filter_lock:
            signature = self._platform_rules_signature()
            if (
                    self._platform_filter_module is None
                    or signature != self._platform_filter_signature
            ):
                from app.modules.filter import FilterModule

                self._platform_filter_module = FilterModule()
                self._platform_filter_module.init_module()
                self._platform_filter_signature = signature
                logger.debug("MoviePilot平台过滤规则已同步到 CloudSubscribe")
            return self._platform_filter_module.filter_torrents(
                rule_groups=rule_groups,
                torrent_list=torrent_list,
                mediainfo=mediainfo,
            ) or []

    def _platform_rules_signature(self) -> str:
        """检测平台规则配置变化，避免长期复用已经过期的 FilterModule。"""
        cached = self._platform_filter_signature_cache.get("signature")
        if cached:
            return str(cached)
        from app.db.systemconfig_oper import SystemConfigOper
        from app.schemas.types import SystemConfigKey

        oper = SystemConfigOper()
        payload = {
            "groups": oper.get(SystemConfigKey.UserFilterRuleGroups) or [],
            "rules": oper.get(SystemConfigKey.CustomFilterRules) or [],
        }
        serialized = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        signature = hashlib.sha1(serialized.encode("utf-8")).hexdigest()
        self._platform_filter_signature_cache.set("signature", signature)
        return signature
