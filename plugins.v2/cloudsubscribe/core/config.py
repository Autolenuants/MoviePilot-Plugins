"""115 磁力订阅的配置与旧版兼容。"""

import re

from ..search.subs_filter import (
    DEFAULT_ANIME_EXCLUDE_RE, DEFAULT_CHINESE_RE, DEFAULT_NO_SUBS_RE, normalize_chinese_pattern, normalize_group_pattern,
)

DEFAULT_AUTO_SUBSCRIBE_USERNAME = "115动漫离线助手"
SOURCES = ("mikan", "animegarden", "anibt")
DEFAULTS = {
    "organize_after_transfer": False, "p115_media_path": "",
    "enabled": False, "cookies": "", "p115_transfer_path": "/", "cron": "30 2,10,18 * * *",
    "show_sidebar_nav": True, "agent_enabled": True, "search_source_order": list(SOURCES),
    "search_proxy": "", "subscribe_filter_mode": "exclude", "include_subscribes": [],
    "exclude_subscribes": [], "auto_subscribe_enabled": False, "auto_subscribe_cron": "0 8 * * *",
}
for source in SOURCES:
    DEFAULTS.update({f"{source}_fansub_order": [], f"{source}_exclude_re": DEFAULT_ANIME_EXCLUDE_RE,
                     f"{source}_no_subs_re": DEFAULT_NO_SUBS_RE, f"{source}_chinese_re": DEFAULT_CHINESE_RE})


def clean_config(raw):
    """沿用已保存的账号、目标路径、订阅及渠道设置。"""
    config = dict(DEFAULTS)
    for key, value in (raw or {}).items():
        if key in DEFAULTS or key.startswith(("auto_subscribe_", *(source + "_" for source in SOURCES))):
            config[key] = value
    order = config.get("search_source_order")
    if isinstance(order, str):
        order = order.split(",")
    config["search_source_order"] = list(dict.fromkeys(key for key in order or [] if key in SOURCES))
    if not config["search_source_order"]:
        config["search_source_order"] = list(SOURCES)
    for source in SOURCES:
        key = f"{source}_chinese_re"
        config[key] = normalize_chinese_pattern(config[key])
        for modern, old in (("exclude_re", "filter_exclude"), ("no_subs_re", "fansub_exclude")):
            key = f"{source}_{modern}"
            if key not in (raw or {}) and (raw or {}).get(f"{source}_{old}"):
                config[key] = raw[f"{source}_{old}"]
        key = f"{source}_fansub_order"
        values = config[key] or config.get(f"{source}_fansub_priority") or config.get(f"{source}_fansubs") or []
        config[key] = [normalize_group_pattern(str(item.get("value") or item.get("title") or "")
                                               if isinstance(item, dict) else str(item))
                       for item in values] if isinstance(values, (list, tuple)) else []
    return config


def validate_config(config):
    for source in SOURCES:
        for key in ("exclude_re", "chinese_re", "no_subs_re", "fansub_order"):
            value = config.get(f"{source}_{key}")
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
