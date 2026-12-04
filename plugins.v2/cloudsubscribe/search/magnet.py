import re
from typing import Any, Optional
from urllib.parse import quote

from .btih import magnet_hash

_SIZE_REGEX = re.compile(r"(\d+(?:\.\d+)?)\s*(PB|TB|GB|MB|KB|B)?", re.IGNORECASE)

SIZE_UNITS = {
    "B": 1,
    "KB": 1024,
    "MB": 1024 ** 2,
    "GB": 1024 ** 3,
    "TB": 1024 ** 4,
    "PB": 1024 ** 5,
}


def parse_size_str(size_text: Any) -> int:
    """解析字符串大小或数值为整数字节数。

    支持例如 '1.5 GB'、'500MB'、'12,345 KB'、'1024'，或者已经是整型/浮点型的输入。
    """
    if size_text is None:
        return 0
    if isinstance(size_text, (int, float)):
        return max(0, int(size_text))
    text = str(size_text).strip().replace(",", "")
    if not text:
        return 0
    match = _SIZE_REGEX.search(text)
    if not match:
        return 0
    val = float(match.group(1))
    unit = (match.group(2) or "B").upper()
    return int(val * SIZE_UNITS.get(unit, 1))


def build_magnet_url(info_hash: str, display_name: Optional[str] = None) -> str:
    """标准构建磁力链接。"""
    clean_hash = str(info_hash or "").strip().lower()
    if not magnet_hash(f"magnet:?xt=urn:btih:{clean_hash}"):
        return ""
    base = f"magnet:?xt=urn:btih:{clean_hash}"
    if display_name:
        clean_name = str(display_name).strip()
        if clean_name:
            return f"{base}&dn={quote(clean_name)}"
    return base
