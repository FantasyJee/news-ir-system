"""央视网定向采集与解析适配器（公开频道 JSONP 列表 + 精准发布时间/正文解析）。"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ...crawler.base import (
    EARLIEST_TS,
    BaseSiteCrawler,
    Candidate,
    parse_published_datetime,
)
from ...text.channel import SOURCE_BASE_URLS, SOURCE_NAMES

UTC8 = timezone(timedelta(hours=8))
_ARTICLE_RE = re.compile(
    r'href="((?:https?://news\.cctv\.com)?/20\d{2}/\d{2}/\d{2}/ARTI[\w-]+\.shtml)"'
)
_PUBLISH_DATE_RE = re.compile(r'publishDate\s*=\s*"(\d{14})')
_LIST_API = "https://news.cctv.com/2019/07/gaiban/cmsdatainterface/page/{channel}_{page}.jsonp"
_CHANNELS = {
    "society": "社会",
    "china": "国内",
    "world": "国际",
    "finance": "财经",
    "sports": "体育",
    "tech": "科技",
    "ent": "文娱",
    "law": "法治",
}


class CctvCrawler(BaseSiteCrawler):
    source_id = "cctv"
    source_name = SOURCE_NAMES["cctv"]
    base_url = SOURCE_BASE_URLS["cctv"]
    channels = _CHANNELS

    def _parse_list(self, text: str) -> tuple[list[dict[str, Any]], int]:
        if not text:
            return [], 0
        start = text.find("(")
        end = text.rfind(")")
        if start < 0 or end <= start:
            return [], 0
        try:
            payload = json.loads(text[start + 1 : end])
        except Exception:  # noqa: BLE001
            return [], 0
        data = payload.get("data") or {}
        items = data.get("list") or []
        total = int(data.get("total") or 0)
        return (items if isinstance(items, list) else []), total

    async def iter_candidates(self, days: int) -> AsyncIterator[Candidate]:
        seen: set[str] = set()
        yielded = 0
        cutoff = datetime.now(UTC8) - timedelta(days=max(1, days))
        # 公开 JSONP 列表：每频道最多约 500 条，优先使用（含可靠发布时间）
        for channel, label in self.channels.items():
            for page in range(1, 26):
                url = _LIST_API.format(channel=channel, page=page)
                text = await self.client.get_text(self.source_id, url)
                items, total = self._parse_list(text or "")
                if not items:
                    break
                fresh = 0
                for item in items:
                    article_url = item.get("url") or ""
                    if not article_url.startswith("http"):
                        continue
                    published = parse_published_datetime(item.get("focus_date"))
                    if published is not None and published < cutoff:
                        continue
                    fresh += 1
                    if article_url in seen:
                        continue
                    seen.add(article_url)
                    yielded += 1
                    yield Candidate(
                        url=article_url,
                        channel=label,
                        title_hint=item.get("title") or "",
                        published_hint=item.get("focus_date"),
                    )
                if fresh == 0:
                    break
                if total and page * len(items) >= total:
                    break
        if yielded:
            return
        # 兜底：频道首页 HTML 列表
        for channel, label in self.channels.items():
            for page in range(1, 4):
                url = f"{self.base_url}/{channel}/"
                if page > 1:
                    url = f"{self.base_url}/{channel}/index_{page}.shtml"
                html_text = await self.client.get_text(self.source_id, url)
                if not html_text:
                    break
                found = 0
                for href in _ARTICLE_RE.findall(html_text):
                    full = urljoin(self.base_url, href)
                    if full in seen:
                        continue
                    seen.add(full)
                    found += 1
                    yield Candidate(url=full, channel=label)
                if found == 0:
                    break

    def _extract_published(self, soup: BeautifulSoup, hint: Any = None):
        for script in soup.find_all("script"):
            content = script.string or ""
            match = _PUBLISH_DATE_RE.search(content)
            if match:
                try:
                    dt = datetime.strptime(match.group(1), "%Y%m%d%H%M%S").replace(
                        tzinfo=UTC8
                    )
                except ValueError:
                    continue
                # 与通用解析保持一致：早于 2015 年或晚于当前时间 +1 天的发布时间视为无效
                ts = dt.timestamp()
                if ts < EARLIEST_TS or ts > time.time() + 86400:
                    continue
                return dt
        return super()._extract_published(soup, hint)
