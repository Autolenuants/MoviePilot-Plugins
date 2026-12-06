"""动漫媒体的标题、季度与集数识别工具。

本模块只做「把一条发布标题拆解成可比较的名字与季度」这件事，
不做任何渠道相关的过滤；渠道过滤见 :mod:`subs_filter`。
"""

import html
import re
import unicodedata
from typing import Any, Callable, Iterable, List, Optional, Tuple

# 归一化指纹时丢弃的分隔符（不含全角星号等有语义的字符）
_TITLE_SEPARATOR_RE = re.compile(
    r"[\s\u3000\-_:：~～·•丨｜|¦.,，。!！?？'\"“”‘’()（）\[\]【】/\\＊*]+"
)
_ROMAN_SEASON_PATTERN = re.compile(
    r"(?i)(?<=[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af])"
    r"[\s\u3000._-]*(VIII|VII|VI|IV|III|II|IX|X|V|I)"
    r"(?=$|[\s\u3000._:：~～-])"
)
_SEASON_PATTERNS = (
    re.compile(r"(?i)\bS(?:eason)?[ ._-]*0*(\d{1,3})\b"),
    re.compile(r"(?i)\bSeason[ ._-]*0*(\d{1,3})\b"),
    _ROMAN_SEASON_PATTERN,
    re.compile(r"第\s*([零〇一二两三四五六七八九十百\d]{1,6})\s*[季期部]"),
)
_ROMAN_NUMBERS = {
    "I": 1, "II": 2, "III": 3, "IV": 4, "V": 5,
    "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10,
}

_BRACKET_RE = re.compile(r"[\[【]([^\]】]*)[\]】]")
_LEADING_BRACKET_RE = re.compile(r"^\s*[\[【][^\]】]*[\]】]\s*")
#: 片名之后出现即代表「技术参数区」开始的标记。
_CUT_MARKERS_RE = re.compile(
    r"(?:\s+\|\s+|\s+-\s+\d|\s+[（(]|\[|【|\s+第\s*\d+\s*[话話集]"
    r"|\s+BD(?:[- ]?BOX|Rip)?\b|\s+BDRip\b|\s+WEB(?:[- ]?DL|[- ]?Rip)?\b"
    r"|\s+\d{3,4}[pPiI]\b|\s+全\s*\d+\s*[话話集]|\s+x26[45]\b|\s+HEVC\b|\s+AVC\b)",
    re.I,
)
_NAME_SPLIT_RE = re.compile(r"\s*[/|｜／]\s*")
_TECHNICAL_SEGMENT_RE = re.compile(
    r"^(?:"
    r"\d{3,4}[pPiI]|4K|2160[pP]|1080[pP]|720[pP]|480[pP]|BIG5|GB|SC|TC|CHS|CHT|JPN|ENG|"
    r"MKV|MP4|RMVB|AVI|TS|HEVC.*|AVC.*|x26[45].*|H\.?26[45].*|\d+bit.*|"
    r"WEB(?:-?DL|-?Rip)?|BD(?:-?Rip)?|BDRip|DVDRip|BDRIP|REMUX|"
    r"AAC.*|FLAC.*|AC3.*|OPUS.*|DTS.*|"
    r"FIN|END|完|完结|全集|合集|OVA|OAD|SP|EX|特别篇|特別篇|"
    r"简[体繁中].*|繁[体简中].*|中日.*|中字|内嵌|内封|外挂|字幕|双语|招募.*|附.*|"
    r"\d{1,4}(?:v\d+)?|\d+\s*[-~～]\s*\d+.*|S\d+E\d+.*|S\d+|EP?\d+"
    r")$",
    re.I,
)


def unique_texts(
        values: Iterable[object],
        normalizer: Optional[Callable[[str], str]] = None,
) -> List[str]:
    """清理、按原顺序去重一组文本，并可统一规范化。"""
    result = []
    seen = set()
    for value in values or []:
        text = str(value or "").strip()
        if normalizer:
            text = normalizer(text)
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _nfkc(value: object) -> str:
    return unicodedata.normalize("NFKC", html.unescape(str(value or "")))


def normalize_title(value: object) -> str:
    """生成忽略空白、标点和大小写的标题指纹。"""
    return _TITLE_SEPARATOR_RE.sub("", _nfkc(value).casefold())


def _chinese_number(value: str) -> Optional[int]:
    text = str(value or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
              "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    units = {"十": 10, "百": 100}
    total = 0
    current = 0
    for char in text:
        if char in digits:
            current = digits[char]
        elif char in units:
            total += (current or 1) * units[char]
            current = 0
        else:
            return None
    return total + current


def extract_season(value: object) -> Optional[int]:
    """从中英文发布标题提取季号。"""
    text = _nfkc(value)
    for index, pattern in enumerate(_SEASON_PATTERNS):
        matched = pattern.search(text)
        if not matched:
            continue
        if index < 2:
            return int(matched.group(1))
        if pattern is _ROMAN_SEASON_PATTERN:
            return _ROMAN_NUMBERS.get(matched.group(1).upper())
        return _chinese_number(matched.group(1))
    return None


def normalize_season(value: Any, default: int = 1) -> int:
    """规范化季号：None 或空字符串回退默认季号；0 视为真实的特别篇 S00。"""
    try:
        return max(0, int(default if value is None or value == "" else value))
    except (TypeError, ValueError):
        return default


def title_without_season(value: object) -> str:
    """移除季号后生成标题指纹，用于作品级匹配。"""
    text = _nfkc(value)
    for pattern in _SEASON_PATTERNS:
        text = pattern.sub(" ", text)
    return normalize_title(text)


def strip_season_text(value: object) -> str:
    """去掉标题中的季号标记，保留原始字符形态（用于构造搜索关键词）。"""
    text = _nfkc(value)
    for pattern in _SEASON_PATTERNS:
        text = pattern.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip(" -~～·•")


def title_matches(candidate: object, expected_titles: Iterable[object]) -> bool:
    """要求候选标题与至少一个期望标题在作品级精确一致。"""
    candidate_normalized = title_without_season(candidate)
    if not candidate_normalized:
        return False
    return any(
        candidate_normalized == title_without_season(expected)
        for expected in expected_titles
        if str(expected or "").strip()
    )


def _is_technical_segment(text: str) -> bool:
    segment = str(text or "").strip()
    if not segment:
        return True
    if _TECHNICAL_SEGMENT_RE.match(segment):
        return True
    # 纯数字/纯符号段
    if not re.search(r"[^\W\d_]", segment, re.UNICODE):
        return True
    return False


def _cut_technical(text: str) -> str:
    """截断片名之后的技术参数区。"""
    matched = _CUT_MARKERS_RE.search(text)
    return text[: matched.start()] if matched else text


def _split_names(text: str) -> List[str]:
    """把一段片名文本按多语言分隔符拆成独立名字。"""
    cleaned = str(text or "").replace("_", " ").strip()
    if not cleaned:
        return []
    return [
        part.strip(" -~～·•")
        for part in _NAME_SPLIT_RE.split(cleaned)
        if part and part.strip(" -~～·•")
    ]


def release_titles(title: object) -> List[str]:
    """从发布标题中提取全部可能代表作品名的片段。

    同一部作品的发布标题在不同字幕组手里写法差异极大，这里同时从
    「去掉字幕组前缀后的正文」「每个方括号内的片段」「去掉所有方括号后的正文」
    三个视角抽取，交给匹配阶段统一比较，避免因写法差异漏掉资源。
    """
    raw = _nfkc(title).strip()
    if not raw:
        return []

    candidates: List[str] = []

    # 视角一：去掉首个方括号（通常是字幕组）后的正文
    body = _LEADING_BRACKET_RE.sub("", raw, count=1)
    candidates.extend(_split_names(_cut_technical(body)))

    # 视角二：逐个方括号内的片段（应对「[片名][01-13][MKV]」这类纯标签式标题）
    for segment in _BRACKET_RE.findall(raw):
        if _is_technical_segment(segment):
            continue
        candidates.extend(_split_names(segment))

    # 视角三：把所有方括号视作分隔，只保留正文
    plain = _BRACKET_RE.sub(" ", raw)
    candidates.extend(_split_names(_cut_technical(plain)))

    return unique_texts(candidates)


_MOVIE_MARKERS_RE = re.compile(r"剧场版|劇場版|映画|Gekijouban|Gekijōban|\bMovie\b|The Movie", re.I)


def is_movie_release(title: object) -> bool:
    """判定发布是否为剧场版/电影版资源。"""
    return bool(_MOVIE_MARKERS_RE.search(_nfkc(title)))


def release_matches(
        title: object,
        expected: Iterable[object],
        season: Optional[int] = None,
        fuzzy: bool = True,
        allow_movie: bool = True,
) -> bool:
    """验证资源标题是否与预期媒体标题及季度匹配。

    :param season: 目标季号；为 None 时忽略季度判定
    :param fuzzy: 允许作品名互为子串（解决「Re:」「冰结之绊」这类副标题写法）
    :param allow_movie: 目标不是剧场版时置 False，避免把剧场版当成 TV 正片
    """
    raw_title = str(title or "").strip()
    if not raw_title:
        return False
    if not allow_movie and is_movie_release(raw_title):
        return False

    expected_titles = [
        str(item).strip() for item in (expected or []) if str(item or "").strip()
    ]
    if not expected_titles:
        return False

    explicit_season = extract_season(raw_title)
    if season is not None and explicit_season is not None and explicit_season != season:
        return False

    parts = release_titles(raw_title)
    if not parts:
        return False

    for part in parts:
        if title_matches(part, expected_titles):
            return True

    if not fuzzy:
        return False

    for expected_title in expected_titles:
        expected_clean = title_without_season(expected_title)
        if len(expected_clean) < 2:
            continue
        for part in parts:
            part_clean = title_without_season(part)
            if len(part_clean) < 2:
                continue
            if expected_clean in part_clean or part_clean in expected_clean:
                return True
    return False


def season_alignment(title: object, season: Optional[int]) -> int:
    """返回资源标题与目标季度的贴合度：2 明确同季，1 未标注，0 不适用。"""
    if season is None:
        return 1
    explicit = extract_season(title)
    if explicit is None:
        return 1
    return 2 if explicit == season else 0


def extract_year(value: object) -> str:
    matched = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", str(value or ""))
    return matched.group(1) if matched else ""


def extract_mikan_rss_params(text: object) -> Optional[Tuple[str, Optional[str]]]:
    """从文本或 URL 中提取 Mikan RSS 的 bangumiId 和 subgroupid。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    match = re.search(r"bangumiId=(\d+)", raw, re.I)
    if not match:
        return None
    bangumi_id = match.group(1)
    subgroup_match = re.search(r"subgroupid=(\d+)", raw, re.I)
    subgroup_id = subgroup_match.group(1) if subgroup_match else None
    return bangumi_id, subgroup_id


def positive_ints(values: Iterable[object]) -> set:
    """返回有效正整数集合，忽略外部接口中的空值和非法值。"""
    result = set()
    for value in values or []:
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number > 0:
            result.add(number)
    return result


def resource_preview_episodes(
        resource: Any,
        season: Optional[int],
) -> Optional[set]:
    """返回资源预览覆盖的集号；渠道未提供预览时返回 None。"""
    preview = (resource or {}).get("preview_episodes")
    if not preview or not isinstance(preview, dict):
        return None
    if season is None:
        values = [
            episode
            for episodes in preview.values()
            for episode in (episodes or [])
        ]
    else:
        season_key = str(int(season))
        if season_key not in preview:
            return set()
        values = preview.get(season_key) or []
    return positive_ints(values)


def missing_episode_coverage(
        resource: Any,
        season: Optional[int],
        targets: Iterable[int],
) -> Tuple[int, set]:
    """按缺集覆盖给资源分级：0 全部覆盖，1 部分或未知，2 未覆盖。"""
    target_set = positive_ints(targets)
    preview = resource_preview_episodes(resource, season)
    if preview is None:
        return 1, set()
    covered = preview & target_set
    if not covered:
        return 2, set()
    if covered >= target_set:
        return 0, covered
    return 1, covered


def is_anime_media(
    media: Any, candidate: Optional[Any] = None, *, allow_other_languages: bool = False
) -> bool:
    """判断媒体是否属于日本动漫番剧或动画电影。

    判定顺序：二次元平台 ID → 纯动漫渠道来源 → 明确分类 → 日语原声 + 动画类型。
    任何一条命中即可，避免因元数据字段缺失而整条渠道被跳过。

    :param allow_other_languages (bool): 允许通过明确的动画类型识别非日语作品
    """
    targets = [t for t in (candidate, media) if t is not None]
    if not targets:
        return False

    def _get(obj: Any, key: str) -> Any:
        if isinstance(obj, dict):
            return obj.get(key)
        val = getattr(obj, key, None)
        if hasattr(val, "_mock_return_value"):
            return None
        return val

    for target in targets:
        for id_field in ("bangumi_id", "bgm_id", "anilist_id", "anidb_id", "mikan_id"):
            val = _get(target, id_field)
            if val is not None:
                sval = str(val).strip()
                if sval and sval not in {"0", "None"}:
                    return True

    for target in targets:
        source = str(_get(target, "source") or "").lower()
        if source in ("mikan", "bangumi", "anilist", "anibt", "animegarden"):
            return True

    for target in targets:
        category = str(_get(target, "category") or "")
        if any(keyword in category for keyword in ("日番", "日本动画", "番剧", "动漫")):
            return True

    for target in targets:
        lang = str(_get(target, "original_language") or "").lower()
        if lang != "ja" and not allow_other_languages:
            continue
        genre_ids = _get(target, "genre_ids")
        if genre_ids:
            if isinstance(genre_ids, str):
                genre_id_list = [g.strip() for g in genre_ids.split(",") if g.strip()]
            elif isinstance(genre_ids, (list, tuple, set)):
                genre_id_list = [str(g).strip() for g in genre_ids if str(g).strip()]
            else:
                genre_id_list = [str(genre_ids).strip()]
            if any(gid in {"16", "Animation"} for gid in genre_id_list):
                return True
        genres = _get(target, "genres") or []
        if isinstance(genres, (list, tuple, set)):
            for genre in genres:
                name = str(genre.get("name") if isinstance(genre, dict) else genre or "")
                if any(kw in name for kw in ("动画", "Animation", "动漫", "Anime")):
                    return True
        # 日语原声 + 剧集形态，基本可判定为日番（覆盖元数据缺少类型的情况）
        if lang == "ja" and str(_get(target, "media_type") or "").lower() in {"tv", "电视剧"}:
            return True

    return False


_TAG_LANGUAGE_INNER_RE = re.compile(
    r"内封(?:简繁英|简繁中英|简繁|简中|繁中|中文|英语|英文)", re.IGNORECASE
)
_TRASH_TAG_WORDS = frozenset({
    "盘酱酱", "panweb", "国产剧", "美剧", "日韩剧", "韩剧", "日剧", "泰剧",
    "动漫", "电影", "电视剧", "全集", "合集", "更新", "更新至", "最新",
    "分享", "免费", "链接", "未删减", "超清", "高清", "热播", "完结",
    "首发", "独家", "推荐", "资源",
})
_SEASON_EPISODE_TAG_RE = re.compile(
    r"^(?:s\d+|e\d+|ep\d+|第[0-9一二三四五六七八九十]+[季期集]|19\d\d|20\d\d)$",
    re.IGNORECASE
)
_TAG_SPLIT_RE = re.compile(r"[\s,，;；|/]+")


def extract_resource_tags(
        title: str,
        existing_tags: Optional[Iterable[Any]] = None,
) -> List[str]:
    """从资源标题和已有标签中直接提取并规范化全部规格标签。"""
    specs: List[str] = []
    seen_upper = set()

    def add_spec(val: str) -> None:
        if not val:
            return
        upper_val = val.upper()
        if upper_val not in seen_upper:
            seen_upper.add(upper_val)
            specs.append(val)

    raw_title = str(title or "").strip()
    upper_title = raw_title.upper()

    if re.search(r"(?:\b|\[|\.)(?:4K|2160P|UHD)(?:\b|\]|\.)", upper_title, re.I):
        add_spec("4K")
    elif re.search(r"(?:\b|\[|\.)(?:1080P|1080I|FHD)(?:\b|\]|\.)", upper_title, re.I):
        add_spec("1080P")
    elif re.search(r"(?:\b|\[|\.)(?:720P)(?:\b|\]|\.)", upper_title, re.I):
        add_spec("720P")

    if re.search(r"\.ISO\b|\[\d+(?:\.\d+)?GB\]\.ISO", upper_title, re.I):
        add_spec("原盘ISO")
    elif "REMUX" in upper_title:
        add_spec("REMUX")
    elif re.search(r"(?:\b|\[|\.)(?:BDMV|BLURAY|BLU-RAY)(?:\b|\]|\.)", upper_title, re.I):
        add_spec("BluRay")
    elif re.search(r"WEB-?RIP", upper_title, re.I):
        add_spec("WebRip")
    elif re.search(r"WEB-?DL", upper_title, re.I):
        add_spec("WEB-DL")

    if re.search(r"DV|DOLBY\s*VISION|杜比视界", upper_title, re.I):
        add_spec("杜比视界")
    if "HDR10+" in upper_title:
        add_spec("HDR10+")
    elif re.search(r"(?:\b|\[|\.)HDR10?(?:\b|\]|\.)", upper_title, re.I):
        add_spec("HDR")

    if re.search(r"60FPS|60帧", upper_title, re.I):
        add_spec("60帧")
    elif re.search(r"120FPS|120帧", upper_title, re.I):
        add_spec("120帧")

    has_no_chs = bool(re.search(r"无(?:中文字幕|中字|字幕)|RAW|生肉", upper_title, re.I))
    lang_match = _TAG_LANGUAGE_INNER_RE.search(raw_title)
    if has_no_chs:
        add_spec("无中字")
    elif lang_match:
        add_spec(lang_match.group(0))
    elif re.search(r"(?<![无没])(?:中字|内嵌|简繁|双语|中英|\bCHS\b|\bCHT\b)", raw_title, re.I):
        add_spec("中字")
    if re.search(r"国语|国配|国粤", upper_title, re.I):
        add_spec("国语")
    if re.search(r"粤语|国粤", upper_title, re.I):
        add_spec("粤语")

    if re.search(r"ATMOS|全景声", upper_title, re.I):
        add_spec("杜比全景声")

    if existing_tags:
        lower_title = raw_title.lower()
        for tag in existing_tags:
            if not tag:
                continue
            for part in _TAG_SPLIT_RE.split(str(tag).strip()):
                clean = part.lstrip("#").strip()
                if not clean or len(clean) < 2 or len(clean) > 10:
                    continue
                clean_lower = clean.lower()
                if clean_lower in _TRASH_TAG_WORDS or any(w in clean_lower for w in _TRASH_TAG_WORDS):
                    continue
                if _SEASON_EPISODE_TAG_RE.match(clean):
                    continue
                if lower_title and clean_lower == lower_title:
                    continue
                add_spec(clean)
                if len(specs) >= 8:
                    break
            if len(specs) >= 8:
                break
    return specs


def media_aliases(mediainfo: Any) -> List[str]:
    """提取媒体元数据中附带的多语言译名与别名。"""
    if not mediainfo:
        return []
    names = getattr(mediainfo, "names", None)
    alias_list: List[str] = list(names) if isinstance(names, (list, tuple)) else []
    for field in ("en_title", "hk_title", "tw_title", "sg_title", "cn_name", "en_name"):
        val = getattr(mediainfo, field, None)
        if val and isinstance(val, str):
            alias_list.append(val)
    return unique_texts(alias_list)


def media_titles(mediainfo: Any) -> List[str]:
    """返回媒体的主标题候选（按可信度排序）。"""
    if not mediainfo:
        return []
    return unique_texts((
        getattr(mediainfo, "title", ""),
        getattr(mediainfo, "original_title", ""),
        getattr(mediainfo, "original_name", ""),
    ))


def build_search_titles(query: Any) -> Tuple[List[str], List[str]]:
    """从搜索请求构造（标题候选, 别名候选）。

    标题候选用于「资源是否属于这部作品」的判定，别名用于扩展关键词。
    """
    base_titles = unique_texts(
        ([str(getattr(query, "keyword", "") or "").strip()]
         if str(getattr(query, "keyword", "") or "").strip() else [])
        + ([getattr(query.subscribe, "name", "")] if getattr(query, "subscribe", None) else [])
        + media_titles(getattr(query, "mediainfo", None))
        + ([getattr(query, "title", "")] if getattr(query, "title", None) else [])
        + ([getattr(query, "original_title", "")] if getattr(query, "original_title", None) else [])
    )
    aliases = media_aliases(getattr(query, "mediainfo", None))

    expanded = list(base_titles)
    for title in base_titles:
        for sep in ("，", "、", "：", ":", " - ", " ~ ", "～"):
            if sep in title:
                short = title.split(sep)[0].strip()
                if len(short) >= 2 and short not in expanded:
                    expanded.append(short)
    return unique_texts(expanded), aliases


def search_keyword_candidates(
        base_titles: Iterable[Any],
        aliases: Iterable[Any],
        limit: int = 6,
) -> List[str]:
    """构建优先包含中英文等多译名的高优先级搜索关键词序列。"""
    base = unique_texts(base_titles)
    alias_items = unique_texts(aliases)
    chinese_aliases = [t for t in alias_items if re.search(r"[\u4e00-\u9fff]", t)]
    ordered = unique_texts([*base[:1], *chinese_aliases, *base[1:], *alias_items])
    return ordered[:limit]
