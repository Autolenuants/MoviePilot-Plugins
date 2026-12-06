"""115 磁力订阅的配置与旧版兼容。"""

from copy import deepcopy
import re

from ..search.subs_filter import (
    DEFAULT_ANIME_EXCLUDE_RE, DEFAULT_BLOCKED_GROUPS, DEFAULT_CHINESE_RE, DEFAULT_NO_SUBS_RE,
    FANSUB_PRESETS, normalize_chinese_pattern, normalize_group_pattern,
)

DEFAULT_AUTO_SUBSCRIBE_USERNAME = "115动漫离线助手"
SOURCES = ("mikan", "animegarden", "anibt")
DEFAULTS = {
    "organize_after_transfer": False, "p115_media_path": "",
    "takeover_policy": "off", "takeover_only_ids": [], "takeover_fallback_ids": [],
    "enabled": False, "cookies": "", "reuse_strmhelper_cookie": False,
    "p115_transfer_path": "/", "cron": "30 2,10,18 * * *",
    "show_sidebar_nav": True, "agent_enabled": True, "search_source_order": list(SOURCES),
    "search_proxy": "", "subscribe_filter_mode": "exclude", "include_subscribes": [],
    "exclude_subscribes": [], "auto_subscribe_enabled": False, "auto_subscribe_cron": "0 8 * * *",
}
DEFAULTS.update({
    "exclude_re": DEFAULT_ANIME_EXCLUDE_RE, "no_subs_re": DEFAULT_NO_SUBS_RE, "chinese_re": DEFAULT_CHINESE_RE,
    "fansub_order": [g["value"] for g in FANSUB_PRESETS if g["title"] in {
        "LoliHouse", "VCB-Studio", "喵萌奶茶屋", "Nix-Raws", "ANI", "SweetSub", "Beatrice-Raws",
    }],
    "fansub_block": list(DEFAULT_BLOCKED_GROUPS), "custom_groups": [], "hidden_groups": [],
})
PROFILE_KEYS = ("p115_transfer_path", "p115_media_path", "search_source_order", "fansub_order", "fansub_block",
                "hidden_groups", "custom_groups", "exclude_re", "no_subs_re", "chinese_re")
DEFAULTS.update({"profiles": {}, "finished_subscription_ids": [], "airing_subscription_ids": []})


def profile_settings(config, profile):
    """选择一种动漫类型的目录、搜索平台和过滤规则。"""
    return config if profile == "airing" else config["profiles"][profile]


_RULE_ALIASES = {"exclude_re": ("exclude_re", "filter_exclude"), "no_subs_re": ("no_subs_re", "fansub_exclude"),
                 "chinese_re": ("chinese_re",), "fansub_order": ("fansub_order", "fansub_priority", "fansubs")}


def migrate_rules(raw, sources):
    """旧渠道按首选平台顺序合并组名单，正则采用首个自定义值。"""
    updates = {}
    for key, aliases in _RULE_ALIASES.items():
        if key in raw:
            continue
        values = []
        for source in sources:
            value = next((raw[f"{source}_{alias}"] for alias in aliases if raw.get(f"{source}_{alias}")), None)
            if value:
                values.append(value)
        if not values:
            continue
        if key == "fansub_order":
            order = []
            custom = []
            for group_list in values:
                for item in group_list if isinstance(group_list, list) else []:
                    pattern = item.get("value") or item.get("title") if isinstance(item, dict) else item
                    pattern = normalize_group_pattern(str(pattern or "").strip())
                    if not pattern:
                        continue
                    if pattern not in order:
                        order.append(pattern)
                        if isinstance(item, dict):
                            custom.append({"title": item.get("title") or pattern, "value": pattern})
            if order:
                updates["fansub_order"] = order
                if custom:
                    updates["custom_groups"] = custom
        else:
            if key == "chinese_re":
                values = [normalize_chinese_pattern(v) for v in values]
            updates[key] = next((v for v in values if v != DEFAULTS[key]), DEFAULTS[key])
    return updates


def _clean_common(raw):
    """读取统一规则并保留各渠道的连接设置。"""
    raw = raw or {}
    config = dict(DEFAULTS)
    old_keys = {f"{source}_{alias}" for source in SOURCES for aliases in _RULE_ALIASES.values() for alias in aliases}
    for key, value in raw.items():
        if key not in old_keys and (key in DEFAULTS or key.startswith(("auto_subscribe_", *(s + "_" for s in SOURCES)))):
            config[key] = value
    order = config["search_source_order"]
    if isinstance(order, str):
        order = order.split(",")
    order = list(dict.fromkeys(s for s in order or [] if s in SOURCES))
    config["search_source_order"] = order
    config.update(migrate_rules(raw, order + [s for s in SOURCES if s not in order]))
    for key in ("fansub_block", "fansub_order", "hidden_groups"):
        config[key] = list(dict.fromkeys(config[key]))
    config["fansub_order"] = [v for v in config["fansub_order"] if v not in config["fansub_block"]]
    known = {g["value"] for g in FANSUB_PRESETS}
    custom = {g["value"]: g for g in config["custom_groups"] if g["value"] not in known}
    for pattern in config["fansub_order"] + config["fansub_block"]:
        if pattern not in known:
            custom.setdefault(pattern, {"title": pattern, "value": pattern})
    config["custom_groups"] = list(custom.values())
    return config


def clean_config(raw):
    """从旧配置独立初始化新番、完结和剧场版设置。"""
    config = _clean_common(raw)
    profiles = {}
    for key in ("finished", "movie"):
        values = {k: deepcopy(config[k]) for k in PROFILE_KEYS}
        values.update((config.get("profiles") or {}).get(key, {}))
        normalized = _clean_common(values)
        profiles[key] = {k: normalized[k] for k in PROFILE_KEYS}
    config["profiles"] = profiles
    return config


def validate_config(config):
    if config["takeover_policy"] not in ("off", "only", "fallback"):
        raise ValueError("无效的订阅接管策略")
    if set(map(str, config["takeover_only_ids"])) & set(map(str, config["takeover_fallback_ids"])):
        raise ValueError("同一订阅 ID 只能指定一种接管策略")
    _validate_profile(config)
    for key, profile in config["profiles"].items():
        try:
            _validate_profile({**profile, "organize_after_transfer": config["organize_after_transfer"]})
        except (ValueError, re.error) as exc:
            label = "完结剧集" if key == "finished" else "剧场版"
            raise ValueError(f"{label}：{exc}") from exc
    if set(map(str, config["finished_subscription_ids"])) & set(map(str, config["airing_subscription_ids"])):
        raise ValueError("同一订阅 ID 只能指定一种播出状态")


def _validate_profile(config):
    if not config["search_source_order"]:
        raise ValueError("请至少启用一个搜索平台")
    for group in config["custom_groups"]:
        if not group["title"].strip() or not group["value"].strip():
            raise ValueError("自定义字幕组需要名称和匹配正则")
        try:
            re.compile(group["value"], re.I)
        except re.error as exc:
            raise ValueError(f"{group['title']} 的正则无效：{exc}") from exc
    for key in ("exclude_re", "chinese_re", "no_subs_re", "fansub_order", "fansub_block"):
        value = config[key]
        for pattern in value if isinstance(value, list) else [value]:
            if pattern:
                re.compile(pattern, re.I)
    path = config.get("p115_transfer_path") or "/"
    if not isinstance(path, str) or not path.startswith("/") or "://" in path or ".." in path.split("/"):
        raise ValueError("请输入以 / 开头的 115 目录")
    if config.get("organize_after_transfer") or config.get("p115_media_path"):
        library = config.get("p115_media_path")
        if not isinstance(library, str) or not library.startswith("/") or library.startswith("//") or ".." in library.split("/") or not library.strip("/ ") or library.rstrip("/") == path.rstrip("/"):
            raise ValueError("请设置独立的 115 媒体库目录")
