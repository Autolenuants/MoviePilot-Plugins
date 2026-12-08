"""
最小化的 bencode 解析器

只依赖标准库，用于在不引入额外依赖的前提下从种子文件里取出：

- ``info`` 字典的原始字节区间（BT 的 info_hash 必须对原始字节做 SHA1，不能重新序列化）
- 名称、总大小、文件清单（用于 MoviePilot 的选集与展示）
- tracker 列表（用于把种子还原成磁力链）

之所以不直接用 ``torrentool``，是因为插件需要在 MoviePilot 进程内外都能独立测试，
而这里的实现只覆盖种子文件实际会用到的结构
"""
from __future__ import annotations

import hashlib
from typing import Any, Dict, List, Optional, Tuple


class BencodeError(ValueError):
    """种子文件结构非法"""


class _Decoder:
    """带位置回溯的 bencode 解码器"""

    def __init__(self, data: bytes) -> None:
        self.data = data

    def decode(self, index: int = 0) -> Tuple[Any, int]:
        """
        从 ``index`` 开始解码一个值

        :param index (int): 起始偏移
        :return Tuple: (值, 结束偏移)
        """
        if index >= len(self.data):
            raise BencodeError("数据提前结束")
        marker = self.data[index:index + 1]
        if marker == b"i":
            end = self.data.index(b"e", index)
            return int(self.data[index + 1:end]), end + 1
        if marker == b"l":
            items: List[Any] = []
            index += 1
            while self.data[index:index + 1] != b"e":
                value, index = self.decode(index)
                items.append(value)
            return items, index + 1
        if marker == b"d":
            mapping: Dict[bytes, Any] = {}
            index += 1
            while self.data[index:index + 1] != b"e":
                key, index = self.decode(index)
                value, index = self.decode(index)
                if not isinstance(key, bytes):
                    raise BencodeError("字典键必须是字节串")
                mapping[key] = value
            return mapping, index + 1
        if marker.isdigit():
            colon = self.data.index(b":", index)
            length = int(self.data[index:colon])
            start = colon + 1
            end = start + length
            if end > len(self.data):
                raise BencodeError("字符串长度越界")
            return self.data[start:end], end
        raise BencodeError(f"无法识别的标记：{marker!r}")


def decode(data: bytes) -> Any:
    """
    解码整段 bencode 数据

    :param data: 原始字节
    :return Tuple: 解码结果
    """
    value, _ = _Decoder(data).decode(0)
    return value


def find_dict_value_span(data: bytes, key: bytes) -> Optional[Tuple[int, int]]:
    """
    在顶层字典中定位指定键对应值的原始字节区间

    通过重新走一遍解码流程拿到精确偏移，避免用 ``find`` 之类的字符串搜索误命中
    文件内容里恰好相同的字节序列

    :param data (bytes): 种子文件原始字节
    :param key (bytes): 目标键名
    :return Tuple: (起始偏移, 结束偏移)；找不到时返回 None
    """
    if not data or data[0:1] != b"d":
        return None
    decoder = _Decoder(data)
    index = 1
    try:
        while data[index:index + 1] != b"e":
            start = index
            name, index = decoder.decode(index)
            value_start = index
            _, index = decoder.decode(index)
            if name == key:
                return value_start, index
            if index <= start:
                return None
    except (BencodeError, IndexError, ValueError):
        return None
    return None


def torrent_info(data: bytes) -> Dict[str, Any]:
    """
    解析种子文件，返回插件需要的字段

    :param data (bytes): 种子文件原始字节
    :return Dict: 包含 info_hash、name、size、files、trackers 的字典
    :raises BencodeError: 结构非法或缺少 info 段
    """
    span = find_dict_value_span(data, b"info")
    if not span:
        raise BencodeError("种子文件缺少 info 段")
    info_hash = hashlib.sha1(data[span[0]:span[1]]).hexdigest()

    root = decode(data)
    if not isinstance(root, dict):
        raise BencodeError("种子文件根节点不是字典")
    info = root.get(b"info")
    if not isinstance(info, dict):
        raise BencodeError("info 段不是字典")

    name = _as_text(info.get(b"name.utf-8") or info.get(b"name")) or info_hash
    files: List[Dict[str, Any]] = []
    raw_files = info.get(b"files")
    if isinstance(raw_files, list):
        for item in raw_files:
            if not isinstance(item, dict):
                continue
            length = item.get(b"length")
            if not isinstance(length, int):
                continue
            path = _join_path(item.get(b"path.utf-8") or item.get(b"path"))
            if not path:
                continue
            files.append({"name": path, "size": length})
        single = False
    else:
        length = info.get(b"length")
        if isinstance(length, int):
            files.append({"name": name, "size": length})
        single = True

    total = sum(item["size"] for item in files)
    return {
        "info_hash": info_hash,
        "name": name,
        "size": total,
        "files": files,
        "single_file": single,
        "trackers": _trackers(root),
    }


def _as_text(value: Any) -> Optional[str]:
    """把 bencode 字节串转成文本，非法编码时按 UTF-8 忽略错误"""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="ignore").strip() or None
    return None


def _join_path(value: Any) -> str:
    """把种子里的路径片段拼成相对路径"""
    if not isinstance(value, list):
        return ""
    parts = [_as_text(item) for item in value]
    return "/".join(part for part in parts if part)


def _trackers(root: Dict[bytes, Any]) -> List[str]:
    """收集 announce 与 announce-list 中的 tracker"""
    result: List[str] = []
    announce = _as_text(root.get(b"announce"))
    if announce:
        result.append(announce)
    tiers = root.get(b"announce-list")
    if isinstance(tiers, list):
        for tier in tiers:
            if not isinstance(tier, list):
                continue
            for item in tier:
                url = _as_text(item)
                if url and url not in result:
                    result.append(url)
    return result
