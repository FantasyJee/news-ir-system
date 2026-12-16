"""中新网定向采集与解析适配器。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from ...crawler.base import BaseSiteCrawler, Candidate, parse_published_datetime
from ...text.channel import SOURCE_BASE_URLS, SOURCE_NAMES

UTC8 = timezone(timedelta(hours=8))
_ARTICLE_RE = re.compile(r'href=["\']([^"\']*?/20\d{2}/\d{2}-\d{2}/\d+\.shtml)["\']')
_URL_DATE_RE = re.compile(r"/(20\d{2})/(\d{2})-(\d{2})/")
_PATH_CHANNELS = {
    "sh": "社会",
    "fz": "法治",
    "gn": "国内",
    "gj": "国际",
    "cj": "财经",
    "cul": "文娱",
    "ty": "体育",
    "it": "科技",
    "kj": "科技",
    "life": "社会",
}


def _channel_from_url(url: str) -> str:
    parts = [p for p in urlsplit(url).path.split("/") if p]
    if parts:
        return _PATH_CHANNELS.get(parts[0], "滚动")
    return "滚动"


def _url_date(url: str) -> datetime | None:
    match = _URL_DATE_RE.search(urlsplit(url).path)
    if not match:
        return None
    try:
        return datetime(
            int(match.group(1)), int(match.group(2)), int(match.group(3)), tzinfo=UTC8
        )
    except ValueError:
        return None


class ChinanewsCrawler(BaseSiteCrawler):
    source_id = "chinanews"
    source_name = SOURCE_NAMES["chinanews"]
    base_url = SOURCE_BASE_URLS["chinanews"]
    channels = {
        "society": "社会",
        "china": "国内",
        "world": "国际",
        "finance": "财经",
        "culture": "文娱",
        "sports": "体育",
        "it": "科技",
    }

    def _extract_published(self, soup: BeautifulSoup, hint: Any = None):
        for selector in ("#pubtime_baidu", ".pubtime", "span#pubtime_baidu"):
            el = soup.select_one(selector)
            if el is not None:
                dt = parse_published_datetime(el.get_text(" ", strip=True))
                if dt:
                    return dt
        return super()._extract_published(soup, hint)

    async def iter_candidates(self, days: int) -> AsyncIterator[Candidate]:
        seen: set[str] = set()
        cutoff = datetime.now(UTC8) - timedelta(days=max(1, days))
        for channel, label in self.channels.items():
            for page in range(1, 6):
                if page == 1:
                    url = f"{self.base_url}/{channel}/"
                else:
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
                    if (_url_date(full) or cutoff) < cutoff:
                        continue
                    found += 1
                    yield Candidate(url=full, channel=label)
                if found == 0:
                    break
        # 日期归档滚动列表，便于回溯历史新闻（每日一页，约数百条链接）
        today = datetime.now(UTC8)
        for offset in range(min(days, 180)):
            day = today - timedelta(days=offset)
            url = f"{self.base_url}/scroll-news/{day:%Y}/{day:%m%d}/news.shtml"
            html_text = await self.client.get_text(self.source_id, url)
            if not html_text:
                continue
            for href in _ARTICLE_RE.findall(html_text):
                full = urljoin(self.base_url, href)
                if full in seen:
                    continue
                seen.add(full)
                if (_url_date(full) or cutoff) < cutoff:
                    continue
                yield Candidate(url=full, channel=_channel_from_url(full))
