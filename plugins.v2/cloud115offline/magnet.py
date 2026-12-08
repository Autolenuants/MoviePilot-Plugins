"""
磁力链与 info_hash 工具

MoviePilot 交给下载器的内容可能是磁力链、种子文件字节，也可能是本地种子路径
115 云下载只接受链接（或 info_hash），因此这里负责把各种形态统一成：

- 40 位小写 hex 的 info_hash（qBittorrent / MoviePilot 的任务主键）
- 可提交给 115 的磁力链
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import re
from typing import Any, Dict, List, Optional, Union
from urllib.parse import quote, unquote, unquote_plus, urlparse

_BTIH_RE = re.compile(r"urn:btih:([A-Za-z0-9]+)", re.IGNORECASE)
_HEX40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_BASE32_RE = re.compile(r"^[A-Za-z2-7]{32}$")


def is_magnet(text: Optional[str]) -> bool:
    """
    判断是否为磁力链

    :param text (str): 待判断文本
    :return bool: 是磁力链时返回 True
    """
    return bool(text) and str(text).strip().lower().startswith("magnet:?")


def normalize_hash(value: Optional[str]) -> Optional[str]:
    """
    把 info_hash 归一成 40 位小写 hex

    115 对 32 位 base32 的 ``btih`` 识别率很差，磁力链里的 hash 一律转成 hex 再使用

    :param value (str): 原始 hash（40 位 hex 或 32 位 base32）
    :return str: 归一后的 hash；无法识别时返回 None
    """
    if not value:
        return None
    text = str(value).strip()
    if _HEX40_RE.match(text):
        return text.lower()
    if _BASE32_RE.match(text):
        try:
            raw = base64.b32decode(text.upper())
        except (binascii.Error, ValueError):
            return None
        if len(raw) == 20:
            return raw.hex()
    return None


def hash_from_magnet(magnet: Optional[str]) -> Optional[str]:
    """
    从磁力链中取出 info_hash

    :param magnet (str): 磁力链
    :return str: 40 位小写 hex；解析失败时返回 None
    """
    if not is_magnet(magnet):
        return None
    match = _BTIH_RE.search(str(magnet))
    if not match:
        return None
    return normalize_hash(match.group(1))


def magnet_name(magnet: str) -> Optional[str]:
    """
    读取磁力链里的 ``dn``（显示名）

    :param magnet (str): 磁力链
    :return str: 显示名；没有时返回 None
    """
    for key, value in _magnet_params(magnet):
        if key == "dn" and value:
            return value
    return None


def magnet_trackers(magnet: str) -> List[str]:
    """
    读取磁力链里的全部 ``tr`` 参数

    :param magnet (str): 磁力链
    :return List: tracker 列表
    """
    return [value for key, value in _magnet_params(magnet) if key == "tr" and value]


def build_magnet(info_hash: str, name: Optional[str] = None,
                 trackers: Optional[List[str]] = None) -> str:
    """
    由 info_hash 还原磁力链，供 115 使用

    :param info_hash (str): 40 位 hex 的 info_hash
    :param name (str): 显示名
    :param trackers (List): tracker 列表
    :return str: 磁力链
    """
    parts = [f"magnet:?xt=urn:btih:{info_hash}"]
    if name:
        parts.append(f"dn={quote(name)}")
    for tracker in trackers or []:
        parts.append(f"tr={quote(tracker, safe='')}")
    return "&".join(parts)


def fallback_hash(text: str) -> str:
    """
    为没有 info_hash 的链接生成稳定主键

    115 的普通 HTTP/电驴任务没有 info_hash，但 MoviePilot 需要 40 位 hash 才能跟踪任务，
    这里用链接的 SHA1 作为稳定主键，保证同一链接多次提交得到同一个 hash

    :param text (str): 原始链接
    :return str: 40 位小写 hex
    """
    return hashlib.sha1(str(text).strip().encode("utf-8")).hexdigest()


def identify(content: Union[str, bytes]) -> Dict[str, Any]:
    """
    识别下载内容的形态，返回统一的描述

    :param content (Union): 磁力链字符串或种子文件字节
    :return Dict: 识别结果，包含 kind、hash、name、magnet、torrent_bytes 等字段
    """
    if isinstance(content, bytes):
        try:
            from .bencode import torrent_info

            info = torrent_info(content)
        except Exception:
            return {"kind": "unknown", "hash": None, "name": None, "magnet": None,
                    "torrent_bytes": content}
        return {
            "kind": "torrent",
            "hash": info["info_hash"],
            "name": info["name"],
            "magnet": build_magnet(info["info_hash"], info["name"], info["trackers"]),
            "torrent_bytes": content,
            "size": info["size"],
            "files": info["files"],
            "trackers": info["trackers"],
        }

    text = str(content or "").strip()
    if is_magnet(text):
        info_hash = hash_from_magnet(text)
        return {
            "kind": "magnet",
            "hash": info_hash or fallback_hash(text),
            "name": magnet_name(text) or info_hash or text,
            "magnet": text,
            "torrent_bytes": None,
        }
    return {
        "kind": "url",
        "hash": fallback_hash(text),
        "name": _name_from_url(text),
        "magnet": text,
        "torrent_bytes": None,
    }


def _magnet_params(magnet: str):
    """遍历磁力链的查询参数"""
    query = str(magnet).split("?", 1)[-1]
    for pair in query.split("&"):
        if "=" not in pair:
            continue
        key, value = pair.split("=", 1)
        # 磁力链里的空格有两种写法：%20 和 +，后者要按表单编码解码，
        # 否则种子名会带着加号进到 115 的目录名和任务名里
        yield key.lower(), unquote_plus(value)


def _name_from_url(url: str) -> str:
    """从 URL 里取出可读名称"""
    try:
        path = urlparse(url).path
        name = path.rsplit("/", 1)[-1]
        return unquote(name) or url
    except Exception:
        return url
