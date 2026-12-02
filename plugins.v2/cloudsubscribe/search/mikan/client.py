"""蜜柑计划（Mikan）网页端请求与解析客户端。"""

import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, quote, urljoin, urlparse

from bs4 import BeautifulSoup

from ..magnet import build_magnet_url, parse_size_str
from ..subs_filter import extract_fansub_from_title
from ...utils.http_client import (
    RequestGate,
    gated_request,
    normalize_proxies,
    request_error_summary,
    requests,
)

_BTIH_RE = re.compile(r"urn:btih:([a-fA-F0-9]{40}|[A-Za-z2-7]{32})", re.I)
_SIZE_CELL_RE = re.compile(r"^\d+(?:\.\d+)?\s*(?:PB|TB|GB|MB|KB|B)$", re.I)
_DATE_CELL_RE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$")
_CLOUDFLARE_MARKERS = (
    "cf-browser-verification",
    "challenge-running",
    "just a moment...",
    "attention required",
    "cf-chl",
)


class MikanClientError(Exception):
    """Mikan 客户端异常。"""


class MikanClient:
    """Mikan 网站 HTTP 客户端：搜索页解析、RSS 解析与请求门控。"""

    _HEADERS = {
        "User-Agent": "MoviePilot-CloudSubscribe-Mikan/2.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }

    def __init__(
            self,
            base_url: str = "https://mikanani.me",
            timeout: int = 30,
            interval: float = 2.0,
            proxy: Optional[str] = None,
    ):
        self.base_url = str(base_url or "https://mikanani.me").rstrip("/")
        if urlparse(self.base_url).scheme not in {"http", "https"}:
            raise ValueError("Mikan 服务地址必须为 HTTP(S)")
        self.timeout = max(5, min(int(timeout or 30), 60))
        self.interval = max(1.0, min(float(interval or 2.0), 30.0))
        self._proxy_address = proxy
        self.proxies = normalize_proxies(proxy)
        self._gate = RequestGate.shared(
            "Mikan",
            f"{self.base_url}|{self._proxy_address}",
            request_interval=self.interval,
            minimum_interval=1.0,
            serial_requests=False,
        )

    # ------------------------------------------------------------------ 请求
    def _get(self, url: str, params: Optional[Dict[str, Any]] = None, action: str = "请求") -> str:
        def _requester() -> Any:
            return requests.get(
                url,
                params=params,
                timeout=self.timeout,
                proxies=self.proxies,
                headers=self._HEADERS,
            )

        try:
            response = gated_request(
                self._gate,
                _requester,
                retry_exceptions=(requests.exceptions.Timeout, requests.exceptions.ConnectionError),
                max_retries=2,
                initial_delay=0.8,
            )
            response.raise_for_status()
        except Exception as exc:
            summary = request_error_summary(exc)
            raise MikanClientError(f"{action}失败：{summary}") from exc
        return response.text

    def search_html(self, keyword: str) -> List[Dict[str, Any]]:
        """搜索关键词并解析全部资源行。"""
        html = self._get(
            f"{self.base_url}/Home/Search",
            params={"searchstr": keyword},
            action="搜索 Mikan",
        )
        return self.parse_rows(html)

    def fetch_rss(
            self,
            bangumi_id: Optional[str] = None,
            subgroup_id: Optional[str] = None,
            rss_url: Optional[str] = None,
            fansub_name: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """拉取番剧订阅或字幕组订阅的 RSS 条目。"""
        if rss_url:
            target_url = str(rss_url).strip()
        elif bangumi_id:
            target_url = f"{self.base_url}/RSS/Bangumi?bangumiId={bangumi_id}"
            if subgroup_id:
                target_url += f"&subgroupid={subgroup_id}"
        else:
            raise ValueError("fetch_rss 必须指定 bangumi_id 或 rss_url")

        xml_text = self._get(target_url, action="拉取 Mikan RSS")
        return self.parse_rss(xml_text, default_fansub=fansub_name)

    # ------------------------------------------------------------------ 解析
    def parse_rss(self, xml_content: str, default_fansub: Optional[str] = None) -> List[Dict[str, Any]]:
        """解析 Mikan RSS 2.0 条目。"""
        results: List[Dict[str, Any]] = []
        seen = set()
        if not xml_content or "<rss" not in xml_content.lower():
            return results

        try:
            root = ET.fromstring(xml_content)
        except Exception as exc:
            raise MikanClientError(f"解析 Mikan RSS 失败：{exc}") from exc

        for item in root.findall(".//item"):
            title_node = item.find("title")
            title = title_node.text.strip() if title_node is not None and title_node.text else ""
            if not title:
                continue

            link_node = item.find("link")
            link = link_node.text.strip() if link_node is not None and link_node.text else ""
            enclosure = item.find("enclosure")
            enclosure_url = enclosure.get("url", "") if enclosure is not None else ""
            length_str = enclosure.get("length", "") if enclosure is not None else ""
            size = int(length_str) if length_str and length_str.isdigit() else 0

            hash_key = ""
            for candidate in (enclosure_url, link):
                matched = _BTIH_RE.search(candidate or "")
                if matched:
                    hash_key = matched.group(1).lower()
                    break
            if not hash_key:
                guid_node = item.find("guid")
                matched = _BTIH_RE.search((guid_node.text or "") if guid_node is not None else "")
                if matched:
                    hash_key = matched.group(1).lower()

            if hash_key:
                if hash_key in seen:
                    continue
                seen.add(hash_key)
                magnet = build_magnet_url(hash_key, title)
                item_id = f"mikan-{hash_key}"
            else:
                if not enclosure_url or enclosure_url in seen:
                    continue
                seen.add(enclosure_url)
                magnet = enclosure_url
                item_id = f"mikan-{abs(hash(title))}"

            pubdate_node = item.find("pubDate")
            pubdate = pubdate_node.text.strip() if pubdate_node is not None and pubdate_node.text else ""
            results.append({
                "id": item_id,
                "title": title,
                "url": magnet,
                "torrent_url": enclosure_url or None,
                "resource_type": "magnet",
                "source_url": link or (
                    f"{self.base_url}/Home/Episode/{hash_key}" if hash_key else self.base_url
                ),
                "size": size,
                "pubdate": pubdate,
                "fansub": default_fansub or extract_fansub_from_title(title),
            })
        return results

    def parse_rows(self, html: str, default_fansub: Optional[str] = None) -> List[Dict[str, Any]]:
        """解析搜索页表格中的资源行。"""
        results: List[Dict[str, Any]] = []
        seen = set()
        if not html:
            return results

        soup = BeautifulSoup(html, "html.parser")
        for row in soup.select("tr"):
            episode = row.select_one('a[href*="/Home/Episode/"]')
            if not episode:
                continue
            magnet_node = row.select_one(
                '[data-clipboard-text^="magnet:"], [data-magnet^="magnet:"], a[href^="magnet:"]'
            )
            if not magnet_node:
                continue

            title = episode.get_text(" ", strip=True)
            uri = (
                    magnet_node.get("data-clipboard-text")
                    or magnet_node.get("data-magnet")
                    or magnet_node.get("href")
                    or ""
            )
            if not title or not uri.startswith("magnet:"):
                continue

            parsed_query = parse_qs(urlparse(uri).query)
            matched = _BTIH_RE.search(uri)
            hash_key = matched.group(1).lower() if matched else ""
            if not hash_key:
                continue
            if hash_key in seen:
                continue
            seen.add(hash_key)

            # 大小与发布时间按单元格内容启发式识别，兼容列顺序变化。
            # 标题所在单元格可能包含年份/分辨率，必须跳过，否则会把「1080」当成文件大小。
            size_bytes = 0
            pubdate = ""
            for cell in row.select("td"):
                if cell.find("a", href=True) and "/Home/Episode/" in cell.find("a", href=True)["href"]:
                    continue
                text = cell.get_text(strip=True)
                if not text:
                    continue
                if not pubdate and _DATE_CELL_RE.match(text):
                    pubdate = text
                    continue
                if not size_bytes and _SIZE_CELL_RE.match(text):
                    size_bytes = parse_size_str(text)

            torrent_node = row.select_one('a[href*="/Download/"]')
            source_url = urljoin(self.base_url, episode.get("href", ""))
            dn_param = "" if "dn" in parsed_query else "&dn=" + quote(title)

            results.append({
                "id": f"mikan-{hash_key}",
                "title": title,
                "url": uri + dn_param,
                "torrent_url": urljoin(self.base_url, torrent_node["href"]) if torrent_node else None,
                "resource_type": "magnet",
                "source_url": source_url,
                "size": size_bytes,
                "pubdate": pubdate,
                "fansub": default_fansub or extract_fansub_from_title(title),
            })

        if not results:
            html_lower = html.lower()
            if any(marker in html_lower for marker in _CLOUDFLARE_MARKERS):
                raise MikanClientError("Mikan 触发 Cloudflare 验证，请检查网络或配置代理")
        return results
