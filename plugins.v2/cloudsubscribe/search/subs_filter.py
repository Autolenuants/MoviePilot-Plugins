"""动漫资源的集数解析、合集判定、字幕组偏好与渠道排除规则。

本模块只处理「一条已确认属于目标作品的发布」的质量与形态判定，
标题归属判定见 :mod:`matching`。
"""

import unicodedata
import re
from typing import Any, Dict, Iterable, List, Optional

from .matching import (
    extract_season,
    is_movie_release,
    release_titles,
    title_matches,
    title_without_season,
)

FANSUB_PRESETS = [
    {"title": "LoliHouse", "value": "LoliHouse"},
    {"title": "VCB-Studio", "value": "VCB-Studio"},
    {"title": "喵萌奶茶屋", "value": "喵萌奶茶|Nekomoe"},
    {"title": "Nix-Raws", "value": "Nix-Raws"},
    {"title": "ANI", "value": r"(?<![A-Za-z0-9])ANI(?![A-Za-z0-9])"},
    {"title": "SweetSub", "value": "SweetSub"},
    {"title": "千夏字幕组", "value": "千夏"},
    {"title": "动漫国字幕组", "value": "动漫国|動漫國|DMG"},
    {"title": "樱都字幕组", "value": "桜都|樱都|櫻都|Sakurato"},
    {"title": "诸神字幕组", "value": "诸神|諸神|Kamigami"},
    {"title": "北宇治字幕组", "value": "北宇治|Kitauji"},
    {"title": "悠哈璃羽字幕社", "value": "悠哈璃羽|UHA-WINGS"},
    {"title": "爱恋字幕社", "value": "爱恋字幕|愛戀字幕|KissSub"},
    {"title": "拨雪寻春", "value": "拨雪寻春|撥雪尋春"},
    {"title": "HaruHana", "value": r"\bHaru[ &]*Hana\b"},
    {"title": "澄空学园", "value": "澄空|Sumisora"},
    {"title": "华盟字幕社", "value": "华盟|華盟|CASO"},
    {"title": "霜庭云花", "value": "霜庭云花|霜庭雲花|STYH"},
    {"title": "豌豆字幕组", "value": "豌豆|Dymy"},
    {"title": "Airota", "value": "Airota"},
    {"title": "Lilith-Raws", "value": "Lilith-Raws"},
    {"title": "NC-Raws", "value": r"\bNC-Raws\b"},
    {"title": "雪飘工作室", "value": "雪飘|FLsnow"},
    {"title": "幻樱字幕组", "value": "幻樱|HYSub"},
    {"title": "7³ACG", "value": r"(?<![A-Za-z0-9])7(?:³|\^3)ACG(?![A-Za-z0-9])"},
    *[
        {"title": name, "value": rf"(?<![A-Za-z0-9]){name}(?![A-Za-z0-9])"}
        for name in ("Beatrice-Raws", "Kawaiika-Raws", "Moozzi2", "ReinForce")
    ],
]
DEFAULT_FANSUB_ORDER = tuple(group["value"] for group in FANSUB_PRESETS)
LEGACY_ANI = r"\bANI\b|ANi"
ANI_PATTERN = next(group["value"] for group in FANSUB_PRESETS if group["title"] == "ANI")


def normalize_group_pattern(pattern: str) -> str:
    return ANI_PATTERN if pattern == LEGACY_ANI else pattern


DEFAULT_BLOCKED_GROUPS = (
    r"极影|極影|(?<![A-Za-z0-9])(?:KTXP|JY[ ._-]*Fan[ ._-]*Subs?)(?![A-Za-z0-9])",
    r"(?<![A-Za-z0-9])DBD[ ._-]*(?:Raws?|[制製]作[组組])(?![A-Za-z0-9])",
)
FANSUB_PRESETS.extend({"title": title, "value": pattern} for title, pattern in (
    ("极影字幕社", DEFAULT_BLOCKED_GROUPS[0]), ("DBD-Raws", DEFAULT_BLOCKED_GROUPS[1]),
    ("天月字幕组", "天月字幕|Amatsuki"), ("星空字幕组", "星空字幕|XKsub"),
    ("幻之字幕组", "幻之字幕|Mabors"), ("风之圣殿", "风之圣殿|風之聖殿|FZSD"),
    ("诸星字幕组", "诸星字幕|諸星字幕|Moroboshi"), ("枫叶字幕组", "枫叶字幕|楓葉字幕|Maplesub"),
    ("织梦字幕组", "织梦字幕|織夢字幕|DreamSub"),
    ("猎户手抄", "猎户手抄|獵戶手抄"), ("桜井字幕组", "桜井字幕|樱井字幕|櫻井字幕"),
    ("百冬练习组", "百冬练习|百冬練習"), ("氢气烤肉架", "氢气烤肉架|氫氣烤肉架"),
    ("漫猫字幕组", "漫猫字幕|漫貓字幕|Comicat"),
    ("DHR 动研字幕组", r"DHR|動研字幕|动研字幕"), ("恶魔岛字幕组", "恶魔岛字幕|惡魔島字幕|EMD"),
    ("YYQ 字幕组", r"YYQ"), ("六四位元", "六四位元|64BitsSub"),
    ("虹咲学园烤肉同好会", "虹咲学园|虹咲學園"), ("驯兽师联盟", "驯兽师联盟|馴獸師聯盟"),
))
FANSUB_PRESETS.extend({"title": name, "value": rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])"}
                      for name in ("FS-Raw", "LittleBakas!", "U2-Rip", "ANK-Raws", "Ohys-Raws", "Yousei-raws",
                                   "YURASUKA", "Doki", "Commie", "SubsPlease", "Erai-raws"))
_EXTERNAL_SUBS = re.compile(r"外[挂掛]|外置|(?:无|無|未)[内內][嵌封置]|字幕[包檔档]|external(?:[ ._-]*subs?)?|sidecar(?:[ ._-]*subs?)?", re.I)
_INCLUDED_SUBS = re.compile(r"[内內][嵌封置建]|硬字幕|软字幕|軟字幕|(?:hard|soft)[ ._-]*sub(?:bed|s)?|embedded|burn(?:ed|t)[ ._-]*in", re.I)


def _has_included_subtitles(title: str) -> bool:
    return bool(_INCLUDED_SUBS.search(title) and not (
        _EXTERNAL_SUBS.search(title)
        or re.search(DEFAULT_NO_SUBS_RE, title, re.I)
    ))


#: 默认无字幕/生肉排除正则
DEFAULT_NO_SUBS_RE = r"无字幕|無字幕|无字版|無字版|生肉|\b(?:unsubbed|no[ ._-]*subs?|subtitle[ ._-]*free)\b"

#: 默认中文字幕匹配正则
_PREVIOUS_CHINESE_RE = (
    r"简[体體繁中]|簡[体體繁中]|繁[体體简簡中]|中[日英双雙文]|[简簡繁]日|"
    r"\b(?:CHS|CHT|BIG5|GB|SC|TC|ZH|CHI|ZHO)(?:\b|_)"
)

DEFAULT_CHINESE_RE = _PREVIOUS_CHINESE_RE + r"|中字|[简簡繁]字"


def normalize_chinese_pattern(pattern: str) -> str:
    """将已保存的旧默认中文字幕规则升级到当前默认值。"""
    return DEFAULT_CHINESE_RE if pattern == _PREVIOUS_CHINESE_RE else pattern


#: 默认动漫排除规则。
#: 注意：这里不再包含 ``\d+-\d+`` 这类集数跨度规则——
#: 完整季度的合集会写成 ``01-13``、``BD-BOX 1-13``，旧规则会把它们全部误杀。
DEFAULT_ANIME_EXCLUDE_RE = (
    r"720[pP]|480[pP]|576[pP]|360[pP]|[xX](?:360|480|576|720)\b|"
    r"特别篇|特別篇|(?<![A-Za-z])(?:SP|OVA|OAD)(?![A-Za-z])"
)

#: 1.8.0 之前默认排除正则里的「集数跨度」片段，会把 01-13 这类整季合集聚误杀。
_LEGACY_SPAN_FRAGMENT = r"|\b\d+\s*-\s*\d+\b"

_SPECIAL_CORE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:OVA|OAD|SP|EX)(?=[\W_\d]|$)|S00E|特别篇|特別篇", re.I
)
_SPECIAL_BRACKET_RE = re.compile(r"^(?:OVA|OAD|SP|EX|特别篇|特別篇)$", re.I)
_BRACKET_RE = re.compile(r"[\[【]([^\]】]*)[\]】]")
_TECHNICAL_TAG_RE = re.compile(
    r"^(?:4K|2160[pP]|1080[pP]|720[pP]|480[pP]|WEB(?:-?DL|-?Rip)?|BD(?:-?Rip)?|BDRip|MKV|MP4|"
    r"HEVC.*|AVC.*|x264.*|x265.*|H\.?264.*|H\.?265.*|\d+bit.*|AAC.*|FLAC.*|RAW.*|"
    r"\d{1,4}|\d{4}|S\d+|EP?\d+)$",
    re.I,
)
#: 括号内的集数区间，如 ``[01-13]``、``[EP01~13]``、``[01-13合集]``
_BRACKET_RANGE_RE = re.compile(
    r"\[\s*(?:EP|E)?\s*0*(\d{1,3})\s*[-~～–—至到]\s*(?:EP|E)?\s*0*(\d{1,3})(?:v\d)?\s*[^\]]*\]",
    re.I,
)
#: 裸集数区间，如 ``S01 | 01-13``、``BD-BOX 1-13``、``01-13``
_BARE_RANGE_RE = re.compile(r"(?<![\dxX])(\d{1,3})\s*[-~～–—]\s*(\d{1,3})(?![\dxXpPiI])")
_ALL_RANGE_RE = re.compile(
    r"(?:\[|[\s\-_(（])全\s*0*(\d{1,3})\s*[话話集](?:\]|[\s\-_)）]|$)", re.I
)
_BRACKET_EPISODE_RE = re.compile(
    r"\[\s*(?:EP|E)?\s*0*(\d{1,2})(?:\s*[-~～]\s*0*(\d{1,2}))?(?:v\d)?\s*\]", re.I
)
_DASH_EPISODE_RE = re.compile(r"\s-\s0*(\d{1,3})(?:v\d)?(?=\s|\[|\(|$)", re.I)
_CN_EPISODE_RE = re.compile(r"第\s*0*(\d{1,3})\s*[话話集]", re.I)


def extract_fansub_from_title(title: str) -> Optional[str]:
    """从动漫资源标题前缀方括号中提取字幕组名称。"""
    if not title:
        return None
    for segment in _BRACKET_RE.findall(str(title).strip()):
        cleaned = str(segment or "").strip()
        if not cleaned or _TECHNICAL_TAG_RE.match(cleaned):
            continue
        return cleaned
    return None


def release_group(title, group=None):
    """规范化署名，保留联合发布组身份。"""
    prefix = re.match(r"^\s*[\[【]([^\]】]+)[\]】]", str(title or ""))
    label = str(group or (prefix.group(1) if prefix else ""))
    if prefix and re.search(r"[&＆×+]", prefix.group(1)):
        label = prefix.group(1)
    if not label or _TECHNICAL_TAG_RE.fullmatch(label):
        return ""
    normalized = unicodedata.normalize("NFKC", label).casefold()
    return re.sub(r"[\s._-]+", "", normalized)


def is_special_release(title: str) -> bool:
    """判定是否为特别篇、SP、OVA、OAD 等非正片季度资源。

    只在「片名正文」与「独立成段的方括号标签」中判定，避免把
    ``[S1-S2 + OVA&OAD Fin]`` 这类合集说明误当成特别篇。
    """
    raw = str(title or "")
    if not raw:
        return False
    for segment in _BRACKET_RE.findall(raw):
        segment = str(segment or "").strip()
        if segment and _SPECIAL_BRACKET_RE.match(segment):
            return True
    core = _BRACKET_RE.sub(" ", raw)
    return bool(_SPECIAL_CORE_RE.search(core))


def special_episodes(title: str) -> List[int]:
    """提取 S00 特别篇集数。"""
    found = set()
    for match in re.finditer(
            r"(?<![A-Za-z0-9])(?:S00E|OVA|OAD|SP|EX)[ ._-]*0*(\d{1,3})"
            r"|(?:特别篇|特別篇)[ ._-]*0*(\d{1,3})",
            str(title or ""),
            re.I,
    ):
        ep = match.group(1) or match.group(2)
        if ep:
            found.add(int(ep))
    return sorted(found)


def release_season_matches(title: str, season: Optional[int]) -> bool:
    """判断资源标题是否属于当前目标季度（严防正片与特别篇互相误选）。"""
    if season == 0:
        return bool(special_episodes(title))
    return not is_special_release(title)


def _range_episodes(title: str) -> List[int]:
    """从标题中解析「一整个区间」的集号，返回空列表表示不是区间资源。"""
    episodes = set()

    for start, end in _BRACKET_RANGE_RE.findall(title):
        first, last = int(start), int(end)
        if 0 < first <= last <= 999 and (last - first) <= 200:
            episodes.update(range(first, last + 1))

    if not episodes:
        for total in _ALL_RANGE_RE.findall(title):
            val = int(total)
            if 0 < val <= 200:
                episodes.update(range(1, val + 1))

    if not episodes:
        # 裸区间：只接受「看起来就是季度/合集跨度」的写法，
        # 排除分辨率、年份跨度（2010-2011）、编码版本（x264-10bit）等噪声。
        for start, end in _BARE_RANGE_RE.findall(title):
            first, last = int(start), int(end)
            if not (0 < first < last <= 999):
                continue
            if (last - first) > 200:
                continue
            if len(start) == 4 and len(end) == 4:
                continue
            episodes.update(range(first, last + 1))
            break

    return sorted(episodes)


def release_episodes(title: str, season: Optional[int] = None) -> List[int]:
    """从标题中提取显式集数，支持单集、双集、区间与完结合集。"""
    title_str = str(title or "")
    if season == 0:
        return special_episodes(title_str)
    if is_special_release(title_str):
        return []

    ranged = _range_episodes(title_str)
    if ranged:
        return ranged

    episodes = set()
    for start, end in _BRACKET_EPISODE_RE.findall(title_str):
        first, last = int(start), int(end or start)
        if 0 < first <= last <= 999:
            episodes.update(range(first, last + 1))
    if not episodes:
        for number in _DASH_EPISODE_RE.findall(title_str):
            val = int(number)
            if 0 < val <= 999:
                episodes.add(val)
    if not episodes:
        for number in _CN_EPISODE_RE.findall(title_str):
            val = int(number)
            if 0 < val <= 999:
                episodes.add(val)
    return sorted(episodes)


def is_pack_release(title: str, episodes: Optional[List[int]] = None) -> bool:
    """判定是否为动漫完结合集或批量资源包。"""
    if episodes and len(episodes) > 1:
        return True
    title_str = str(title or "")
    if re.search(
            r"合集|全集|全\s*\d+\s*[话話集]|\bComplete\b|\bPack\b|BD-?BOX|"
            r"\[\s*0*\d{1,3}\s*[-~～–—至到]\s*0*\d{1,3}[^\]]*\]",
            title_str,
            re.I,
    ):
        return True
    return False


def sanitize_exclude_re(expression: Any) -> str:
    """剔除历史默认规则里的集数跨度片段，防止整季合集被误判为排除项。"""
    text = str(expression or "")
    if not text:
        return ""
    while _LEGACY_SPAN_FRAGMENT in text:
        text = text.replace(_LEGACY_SPAN_FRAGMENT, "")
    return text.strip()


def anime_is_excluded(
        title: str,
        config: Optional[Dict[str, Any]] = None,
        prefix: str = "mikan",
        exclude_re: Optional[Any] = None,
) -> bool:
    """检查标题是否匹配渠道独立的动漫排除规则。"""
    if not title:
        return False
    cfg = config or {}
    target_season = cfg.get("_target_season")
    if target_season is not None and target_season != 0 and is_special_release(title):
        return True
    pattern = (
        exclude_re
        if exclude_re is not None
        else (
                cfg.get("exclude_re") or cfg.get(f"{prefix}_exclude_re")
                or cfg.get(f"{prefix}_filter_exclude")
                or cfg.get("anime_exclude_re")
                or DEFAULT_ANIME_EXCLUDE_RE
        )
    )
    if target_season == 0 and pattern == DEFAULT_ANIME_EXCLUDE_RE:
        pattern = r"720[pP]|480[pP]|576[pP]|360[pP]"

    if isinstance(pattern, str):
        pattern = sanitize_exclude_re(pattern)

    if isinstance(pattern, (list, tuple)):
        for item in pattern:
            expr = str(item or "").strip()
            if expr and re.search(expr, title, re.I):
                return True
        return False
    expr = str(pattern or "").strip()
    if expr and re.search(expr, title, re.I):
        return True
    return False


def fansub_priority(
        title: str,
        config: Optional[Dict[str, Any]] = None,
        prefix: str = "mikan",
        fansub_order: Optional[Any] = None,
        exclude_re: Optional[Any] = None,
        no_subs_re: Optional[str] = None,
        chinese_re: Optional[str] = None,
        group: str = "",
        strict: bool = True,
) -> Optional[int]:
    """计算资源的字幕组优先级分数。

    返回 None 表示拒绝（无字幕/生肉/非中文字幕/命中排除规则）；整数值越大优先级越高。
    """
    title = str(title or "")
    cfg = config or {}

    if any(re.search(pattern, f"{group} {title}", re.I) for pattern in cfg.get("fansub_block", DEFAULT_BLOCKED_GROUPS)):
        return None
    if not _has_included_subtitles(title):
        return None
    exclude_pattern = (
        no_subs_re
        if no_subs_re is not None
        else (
                cfg.get("no_subs_re") or cfg.get(f"{prefix}_no_subs_re")
                or cfg.get(f"{prefix}_fansub_exclude")
                or cfg.get("mikan_no_subs_re")
                or DEFAULT_NO_SUBS_RE
        )
    )
    chinese_pattern = (
        chinese_re
        if chinese_re is not None
        else (
                cfg.get("chinese_re") or cfg.get(f"{prefix}_chinese_re")
                or cfg.get("mikan_chinese_re")
                or DEFAULT_CHINESE_RE
        )
    )
    if (exclude_pattern and re.search(exclude_pattern, title, re.I)) or (
            chinese_pattern and not re.search(chinese_pattern, title, re.I)
    ):
        return None

    if anime_is_excluded(title, config=cfg, prefix=prefix, exclude_re=exclude_re):
        return None if strict else 10

    tags = " ".join([group, *_BRACKET_RE.findall(title)])

    raw_order = (
        fansub_order
        if fansub_order is not None
        else (
                cfg.get(f"{prefix}_fansub_order")
                or cfg.get(f"{prefix}_fansub_priority")
                or cfg.get(f"{prefix}_fansubs")
                or cfg.get("mikan_fansub_order")
        )
    )
    if fansub_order is None and "fansub_order" in cfg:
        raw_order = cfg["fansub_order"]
    if raw_order and isinstance(raw_order, (list, tuple)):
        fansub_list = []
        for item in raw_order:
            if isinstance(item, dict):
                val = str(item.get("value") or item.get("title") or "").strip()
            else:
                val = str(item or "").strip()
            if val:
                fansub_list.append(normalize_group_pattern(val))
        for index, pattern in enumerate(fansub_list):
            try:
                matched = re.search(pattern, tags, re.I) or re.search(pattern, title, re.I)
            except re.error:
                continue
            if matched:
                return 1001 + len(fansub_list) - index

    if "fansub_order" in cfg:
        return 40

    for index, pattern in enumerate(DEFAULT_FANSUB_ORDER):
        if re.search(pattern, tags, re.I) or re.search(pattern, title, re.I):
            return max(100, 1000 - index * 10)

    if re.search(r"[^\s\[\]]{2,}(?:字幕组|字幕組|字幕社|字幕屋)", tags):
        return 50

    # 兜底：标题带具名字幕组前缀（已通过中文字幕校验）即接受，仅排在已知组之后，
    # 避免像 7³ACG、野生菌、LoliHouse 新组这类未收录的组被整条丢弃。
    if group or extract_fansub_from_title(title):
        return 40
    return None if strict else 10


def filter_fansubs(
        resources: List[Dict[str, Any]],
        config: Optional[Dict[str, Any]] = None,
        prefix: str = "mikan",
        strict: bool = True,
        fansub_order: Optional[Any] = None,
        exclude_re: Optional[Any] = None,
        no_subs_re: Optional[str] = None,
        chinese_re: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """按字幕组偏好与渠道排除规则过滤候选，并附加 ``fansub_priority`` 权重。

    :param strict: 两种模式都要求自带中文字幕且排除指定组。列表模式允许显示其他低优先级资源。
    """
    accepted = []
    for resource in resources:
        # filter_title 用于「渠道已给出结构化字幕信息」的场景，
        # 只参与生肉/中文字幕判定，不影响展示标题。
        title = (
                resource.get("filter_title")
                or resource.get("title")
                or resource.get("name")
        )
        priority = fansub_priority(
            title,
            config=config,
            prefix=prefix,
            fansub_order=fansub_order,
            exclude_re=exclude_re,
            no_subs_re=no_subs_re,
            chinese_re=chinese_re,
            group=str(resource.get("fansub") or ""),
            strict=strict,
        )
        if priority is not None:
            accepted.append({**resource, "fansub_priority": priority})
    return sort_candidates(accepted)


def sort_candidates(resources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按「目标集覆盖 → 季度贴合度 → 字幕组优先级 → 集数完整度」稳定排序。"""
    return sorted(
        resources,
        key=lambda item: (
            int(item.get("coverage_rank") if item.get("coverage_rank") is not None else 1),
            -int(item.get("season_alignment") or 0),
            -int(item.get("fansub_priority") or 0),
            int(item.get("source_rank") or 0),
            -len(item.get("episodes") or []),
            -int(item.get("platform_priority") or 0),
        ),
    )


def release_titles_of(title: str) -> List[str]:
    """兼容旧调用：返回发布标题中的作品名候选。"""
    return release_titles(title)


def anime_file_candidates(
        files: List[Dict[str, Any]],
        release_title: str,
        season: int,
        targets: Iterable[int],
        config: Optional[Dict[str, Any]] = None,
        prefix: str = "mikan",
) -> Dict[int, List[Dict[str, Any]]]:
    """利用已匹配发布的双语名称精确匹配种子内的文件候选。"""
    aliases = release_titles(release_title)
    aliases += [
        re.sub(r"\s+The Animation$", "", name, flags=re.I)
        for name in list(aliases)
        if re.search(r"\s+The Animation$", name, re.I)
    ]
    candidates: Dict[int, List[Dict[str, Any]]] = {
        int(episode): [] for episode in targets if int(episode) > 0
    }
    for file in files:
        name = str(file.get("name") or "")
        episodes = release_episodes(name)
        if (
                len(episodes) != 1
                or episodes[0] not in candidates
                or fansub_priority(name, config=config, prefix=prefix) is None
        ):
            continue
        parts = release_titles(name)
        if not any(
                title_matches(part, aliases)
                or title_without_season(alias) in title_without_season(part)
                for part in parts
                for alias in aliases
                if len(title_without_season(alias)) >= 2
        ):
            continue
        candidates[episodes[0]].append(file)
    return candidates


def build_anime_candidate(
        title: str,
        magnet: str,
        size: int,
        source: str,
        season: int = 1,
        fansub: Optional[str] = None,
        extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """统一构建动漫磁力候选资源字典。"""
    title_str = str(title or "").strip()
    magnet_str = str(magnet or "").strip()
    episodes = release_episodes(title_str, season)
    candidate = {
        "title": title_str,
        "name": title_str,
        "url": magnet_str,
        "magnet": magnet_str,
        "size": int(size or 0),
        "resource_type": "magnet",
        "source": str(source or "").strip(),
        "fansub": fansub,
        "season": int(season or 1),
        "episodes": episodes,
        "preview_episodes": {str(season or 1): episodes},
        "is_pack": is_pack_release(title_str, episodes),
    }
    if extra:
        candidate.update(extra)
    return candidate
