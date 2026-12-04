"""115 离线入口和搜索渠道共用的 BTIH 身份校验。"""

import base64
import re
from urllib.parse import parse_qsl, urlsplit


def magnet_hash(uri: object) -> str:
    """校验磁力链接的完整 xt 参数，返回大写十六进制 BTIH。"""
    if not isinstance(uri, str) or not uri.strip().lower().startswith("magnet:?"):
        return ""
    try:
        parts = urlsplit(uri.strip())
        if parts.fragment or any(char.isspace() for char in uri.strip()):
            return ""
        hashes = set()
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            if key.lower() != "xt" or not value.lower().startswith("urn:btih:"):
                continue
            digest = value[9:].upper()
            if re.fullmatch(r"[A-Z2-7]{32}", digest):
                digest = base64.b32decode(digest).hex().upper()
            if not re.fullmatch(r"[0-9A-F]{40}", digest):
                return ""
            hashes.add(digest)
        return hashes.pop() if len(hashes) == 1 else ""
    except ValueError:
        return ""
