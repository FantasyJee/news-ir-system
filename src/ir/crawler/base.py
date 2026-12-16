"""通用异步站点抓取基类：礼貌限速、重试、熔断、正文抽取、字段校验与互动补全。"""

from __future__ import annotations

import asyncio
import html as html_lib
import json
import logging
import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator
from urllib.parse import urljoin

import httpx
import trafilatura
from bs4 import BeautifulSoup

from ..config import Settings
from ..text.analyzer import analyze_document, normalize_text
from ..text.channel import classify_channel
from .dedup import canonicalize_url, simhash64

logger = logging.getLogger(__name__)
UTC8 = timezone(timedelta(hours=8))
EARLIEST_TS = int(datetime(2015, 1, 1, tzinfo=UTC8).timestamp())

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36 IRCourseBot/1.0"
)


class CircuitOpenError(RuntimeError):
    pass


@dataclass
class Candidate:
    url: str
    channel: str = ""
    title_hint: str = ""
    published_hint: Any = None


@dataclass
class ArticleDraft:
    url: str
    url_canonical: str
    source_id: str
    source_name: str
    title: str
    body: str
    category: str
    raw_channel: str
    is_social: bool
    published_at: str
    published_ts: int
    published_at_estimated: bool
    crawled_at: str
    crawled_ts: int
    content_simhash: int
    title_len: int
    body_len: int
    raw_views: int | None = None
    raw_comments: int | None = None
    raw_likes: int | None = None
    raw_shares: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_record(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "url_canonical": self.url_canonical,
            "source_id": self.source_id,
            "source_name": self.source_name,
            "title": self.title,
            "body": self.body,
            "category": self.category,
            "raw_channel": self.raw_channel,
            "is_social": self.is_social,
            "published_at": self.published_at,
            "published_ts": self.published_ts,
            "published_at_estimated": self.published_at_estimated,
            "crawled_at": self.crawled_at,
            "crawled_ts": self.crawled_ts,
            "content_simhash": self.content_simhash,
            "raw_views": self.raw_views,
            "raw_comments": self.raw_comments,
            "raw_likes": self.raw_likes,
            "raw_shares": self.raw_shares,
            "title_len": self.title_len,
            "body_len": self.body_len,
        }


def parse_published_datetime(raw: Any) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        ts = float(raw)
        if ts > 1e12:
            ts /= 1000
        try:
            dt = datetime.fromtimestamp(ts, UTC8)
        except (OverflowError, OSError, ValueError):
            return None
        return _validate_dt(dt)
    text = str(raw).strip()
    if not text:
        return None
    if text.isdigit():
        return parse_published_datetime(int(text))
    text = text.replace("年", "-").replace("月", "-").replace("日", " ")
    text = text.replace("/", "-").strip()
    text = re.sub(r"(\d{2}):(\d{2}):(\d{2})\.\d+", r"\1:\2:\3", text)
    candidates = [text, text.replace(" ", "T")]
    for cand in candidates:
        try:
            dt = datetime.fromisoformat(cand.replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC8)
        return _validate_dt(dt.astimezone(UTC8))
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%m-%d-%Y %H:%M:%S",
    ):
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=UTC8)
            return _validate_dt(dt)
        except ValueError:
            continue
    return None


def _validate_dt(dt: datetime) -> datetime | None:
    ts = dt.timestamp()
    if ts < EARLIEST_TS or ts > time.time() + 86400:
        return None
    return dt


def clean_html_text(text: str) -> str:
    text = html_lib.unescape(text or "")
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("\u3000", " ")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return text.strip()


def chinese_ratio(text: str) -> float:
    if not text:
        return 0.0
    chinese = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return chinese / max(1, len(text))


def extract_body_from_html(html_text: str) -> str:
    try:
        extracted = trafilatura.extract(
            html_text,
            include_comments=False,
            include_tables=False,
            favor_precision=True,
            no_fallback=False,
        )
        if extracted and len(extracted.strip()) >= 50:
            return extracted.strip()
    except Exception:  # noqa: BLE001
        pass
    soup = BeautifulSoup(html_text, "lxml")
    for tag in soup(["script", "style", "noscript", "nav", "footer", "aside"]):
        tag.decompose()
    paragraphs = []
    for p in soup.find_all(["p", "div"]):
        text = clean_html_text(p.get_text(" ", strip=True))
        if len(text) >= 30:
            paragraphs.append(text)
    deduped: list[str] = []
    seen: set[str] = set()
    for p in paragraphs:
        if p in seen:
            continue
        seen.add(p)
        deduped.append(p)
    return "\n".join(deduped)


class PoliteHttpClient:
    """按站点礼貌限速的异步 HTTP 客户端。"""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._client = httpx.AsyncClient(
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/json,text/plain,*/*",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5",
            },
            timeout=httpx.Timeout(settings.crawl_timeout),
            follow_redirects=True,
        )
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._last_request: dict[str, float] = {}
        self._failures: dict[str, int] = {}

    async def aclose(self) -> None:
        await self._client.aclose()

    def _semaphore(self, site: str) -> asyncio.Semaphore:
        if site not in self._semaphores:
            self._semaphores[site] = asyncio.Semaphore(self.settings.crawl_concurrency)
        return self._semaphores[site]

    def _lock(self, site: str) -> asyncio.Lock:
        if site not in self._locks:
            self._locks[site] = asyncio.Lock()
        return self._locks[site]

    def failures(self, site: str) -> int:
        return self._failures.get(site, 0)

    async def get_text(
        self,
        site: str,
        url: str,
        *,
        timeout: float | None = None,
        encoding: str | None = None,
    ) -> str | None:
        response = await self._get(site, url, timeout=timeout)
        if response is None:
            return None
        if encoding:
            # 部分站点（如网易旧版 JSONP）仍使用 GBK/GB2312 编码
            try:
                return response.content.decode(encoding, errors="replace")
            except LookupError:
                pass
        return response.text

    async def get_json(self, site: str, url: str, *, timeout: float | None = None) -> Any | None:
        response = await self._get(site, url, timeout=timeout)
        if response is None:
            return None
        text = response.text.strip()
        if text.startswith("data_callback(") or text.startswith("callback("):
            start = text.find("(")
            end = text.rfind(")")
            text = text[start + 1 : end]
        try:
            return json.loads(text)
        except Exception:  # noqa: BLE001
            return None

    async def post_json(
        self,
        site: str,
        url: str,
        payload: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> Any | None:
        response = await self._request(site, url, json_body=payload, timeout=timeout)
        if response is None:
            return None
        try:
            return json.loads(response.text)
        except Exception:  # noqa: BLE001
            return None

    async def _get(
        self, site: str, url: str, *, timeout: float | None = None
    ) -> httpx.Response | None:
        return await self._request(site, url, timeout=timeout)

    async def _request(
        self,
        site: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response | None:
        if self._failures.get(site, 0) >= self.settings.crawl_circuit_threshold:
            raise CircuitOpenError(f"{site} 连续失败达到熔断阈值")
        async with self._semaphore(site):
            async with self._lock(site):
                now = time.monotonic()
                wait = self._last_request.get(site, 0.0) + self.settings.crawl_min_interval - now
                if wait > 0:
                    await asyncio.sleep(wait + random.uniform(0, 0.05))
                self._last_request[site] = time.monotonic()
            attempts = self.settings.crawl_max_retries + 1
            for attempt in range(attempts):
                try:
                    if json_body is None:
                        response = await self._client.get(
                            url, timeout=timeout or self.settings.crawl_timeout
                        )
                    else:
                        response = await self._client.post(
                            url,
                            json=json_body,
                            timeout=timeout or self.settings.crawl_timeout,
                        )
                    if response.status_code >= 500 or response.status_code == 429:
                        raise httpx.HTTPStatusError(
                            f"HTTP {response.status_code}", request=response.request, response=response
                        )
                    response.raise_for_status()
                    self._failures[site] = 0
                    return response
                except Exception as exc:  # noqa: BLE001
                    if attempt + 1 >= attempts:
                        self._failures[site] = self._failures.get(site, 0) + 1
                        logger.debug("请求失败（%s）：%s -> %s", site, url, exc)
                        return None
                    await asyncio.sleep(0.5 * (2**attempt))
        return None


class BaseSiteCrawler:
    source_id: str = ""
    source_name: str = ""
    base_url: str = ""
    channels: dict[str, str] = {}

    def __init__(self, settings: Settings, client: PoliteHttpClient):
        self.settings = settings
        self.client = client

    async def iter_candidates(self, days: int) -> AsyncIterator[Candidate]:
        raise NotImplementedError

    # ------------------------------------------------------------------
    async def fetch_article(self, candidate: Candidate) -> ArticleDraft | None:
        html_text = await self.client.get_text(self.source_id, candidate.url)
        if not html_text:
            return None
        # 解析（BeautifulSoup/trafilatura/jieba）为 CPU 密集同步操作，放入线程池避免阻塞事件循环
        draft = await asyncio.to_thread(self.parse_article, html_text, candidate)
        if draft is None:
            return None
        try:
            await asyncio.wait_for(
                self.enrich_interactions(draft, html_text),
                timeout=self.settings.crawl_interaction_timeout,
            )
        except Exception:  # noqa: BLE001
            pass
        return draft

    async def enrich_interactions(self, draft: ArticleDraft, html_text: str) -> None:
        """可选公开基础互动数补全，失败保持 None。"""

    def parse_article(self, html_text: str, candidate: Candidate) -> ArticleDraft | None:
        soup = BeautifulSoup(html_text, "lxml")
        title = self._extract_title(soup)
        if not title:
            return None
        published = self._extract_published(soup, candidate.published_hint)
        body = extract_body_from_html(html_text)
        if not body:
            return None
        now = datetime.now(UTC8)
        crawled_ts = int(now.timestamp())
        if published is None:
            published_at = now.isoformat(timespec="seconds")
            published_ts = crawled_ts
            estimated = True
        else:
            published_at = published.isoformat(timespec="seconds")
            published_ts = int(published.timestamp())
            estimated = False
        raw_channel = candidate.channel or self._extract_channel(soup)
        channel_info = classify_channel(raw_channel)
        analysis = analyze_document(title, body)
        url_canonical = canonicalize_url(candidate.url)
        return ArticleDraft(
            url=candidate.url,
            url_canonical=url_canonical,
            source_id=self.source_id,
            source_name=self.source_name,
            title=title,
            body=body,
            category=channel_info.category,
            raw_channel=raw_channel,
            is_social=channel_info.is_social,
            published_at=published_at,
            published_ts=published_ts,
            published_at_estimated=estimated,
            crawled_at=now.isoformat(timespec="seconds"),
            crawled_ts=crawled_ts,
            content_simhash=simhash64(f"{title}\n{body}"),
            title_len=analysis.title_len,
            body_len=analysis.body_len,
        )

    def _extract_title(self, soup: BeautifulSoup) -> str:
        for selector, attr in (
            ("meta[property='og:title']", "content"),
            ("meta[name='title']", "content"),
            ("h1", None),
        ):
            el = soup.select_one(selector)
            if el is not None:
                text = el.get(attr) if attr else el.get_text(" ", strip=True)
                text = clean_html_text(text or "")
                text = re.sub(r"\s*[-_|—]\s*(中国新闻网|澎湃新闻|新浪新闻|央视网|网易新闻|网易).*$", "", text)
                if 4 <= len(text) <= 200:
                    return text
        if soup.title and soup.title.string:
            text = clean_html_text(soup.title.string)
            text = re.sub(r"\s*[-_|—]\s*.*$", "", text).strip()
            if 4 <= len(text) <= 200:
                return text
        return ""

    def _extract_published(self, soup: BeautifulSoup, hint: Any = None) -> datetime | None:
        keys = [
            ("meta[property='article:published_time']", "content"),
            ("meta[property='og:published_time']", "content"),
            ("meta[name='publishdate']", "content"),
            ("meta[name='pubdate']", "content"),
            ("meta[name='publish_time']", "content"),
            ("meta[name='weibo:article:create_at']", "content"),
        ]
        for selector, attr in keys:
            el = soup.select_one(selector)
            if el is not None:
                dt = parse_published_datetime(el.get(attr))
                if dt:
                    return dt
        time_el = soup.select_one("time[datetime]")
        if time_el is not None:
            dt = parse_published_datetime(time_el.get("datetime"))
            if dt:
                return dt
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.string or "")
            except Exception:  # noqa: BLE001
                continue
            for obj in data if isinstance(data, list) else [data]:
                if isinstance(obj, dict) and obj.get("datePublished"):
                    dt = parse_published_datetime(obj["datePublished"])
                    if dt:
                        return dt
        return parse_published_datetime(hint)

    def _extract_channel(self, soup: BeautifulSoup) -> str:
        el = soup.select_one("meta[name='keywords']")
        if el is not None:
            return (el.get("content") or "").split(",")[0].strip()
        return ""

    def validate(self, draft: ArticleDraft) -> tuple[bool, str]:
        if not (4 <= len(draft.title.strip()) <= 200):
            return False, "标题长度不合法"
        body = draft.body.strip()
        if len(body) < 50:
            return False, "正文过短"
        if chinese_ratio(body) < 0.3:
            return False, "正文汉字占比过低"
        if not draft.url_canonical:
            return False, "URL 不合法"
        return True, ""

    def article_url(self, href: str) -> str:
        return urljoin(self.base_url, href)
