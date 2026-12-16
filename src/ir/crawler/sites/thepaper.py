"""澎湃新闻定向采集与解析适配器（频道分页 API + 详情 API 解析）。"""

from __future__ import annotations

import time
from datetime import datetime
from typing import AsyncIterator

from bs4 import BeautifulSoup

from ...crawler.base import (
    UTC8,
    ArticleDraft,
    BaseSiteCrawler,
    Candidate,
    canonicalize_url,
    classify_channel,
    clean_html_text,
    parse_published_datetime,
)
from ...text.analyzer import analyze_document
from ...text.channel import SOURCE_BASE_URLS, SOURCE_NAMES
from ..dedup import simhash64

_API = "https://api.thepaper.cn/contentapi/nodeCont/getByChannelId"
_DETAIL_API = "https://api.thepaper.cn/contentapi/article/detail"
_CHANNELS = {
    "channel_25950": "社会",
    "channel_25951": "国内",
    "channel_25952": "国际",
    "channel_25953": "财经",
    "channel_25954": "科技",
    "channel_25955": "体育",
}


def _optional_int(detail: dict, *keys: str) -> int | None:
    for key in keys:
        value = detail.get(key)
        if value is None:
            continue
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        # 负数属于异常互动数据，按未公开处理
        if number < 0:
            return None
        return number
    return None


class ThepaperCrawler(BaseSiteCrawler):
    source_id = "thepaper"
    source_name = SOURCE_NAMES["thepaper"]
    base_url = SOURCE_BASE_URLS["thepaper"]
    channels = _CHANNELS

    async def iter_candidates(self, days: int) -> AsyncIterator[Candidate]:
        seen: set[str] = set()
        cutoff_ts = int(time.time()) - max(1, days) * 86400
        # 频道页为客户端渲染，HTML 仅有首屏约 19 条；改用官方分页 API 回溯
        for channel, label in self.channels.items():
            start_time = int(time.time() * 1000)
            for _ in range(600):
                payload = {
                    "channelId": channel.removeprefix("channel_"),
                    "pageSize": 20,
                    "startTime": start_time,
                    "excludeContIds": [],
                }
                data = await self.client.post_json(self.source_id, _API, payload)
                block = (data or {}).get("data") or {}
                items = block.get("list") or []
                if not items:
                    break
                fresh = 0
                for item in items:
                    cont_id = str(item.get("contId") or "").strip()
                    if not cont_id:
                        continue
                    published = parse_published_datetime(item.get("publishTime"))
                    if published is not None and int(published.timestamp()) < cutoff_ts:
                        continue
                    fresh += 1
                    url = f"{self.base_url}/newsDetail_forward_{cont_id}"
                    if url in seen:
                        continue
                    seen.add(url)
                    yield Candidate(
                        url=url,
                        channel=label,
                        title_hint=item.get("name") or "",
                        published_hint=item.get("publishTime"),
                    )
                next_start = block.get("startTime")
                if fresh == 0 or not block.get("hasNext") or not next_start:
                    break
                start_time = int(next_start)

    async def fetch_article(self, candidate: Candidate) -> ArticleDraft | None:
        # 详情 HTML 在连续请求后会触发站点 403，改用公开详情 API
        cont_id = candidate.url.rsplit("_", 1)[-1]
        data = await self.client.get_json(
            self.source_id, f"{_DETAIL_API}/{cont_id}"
        )
        if not data:
            return None
        detail = ((data.get("data") or {}).get("contentDetail")) or {}
        title = clean_html_text(detail.get("name") or "")
        content = detail.get("content") or ""
        body = clean_html_text(BeautifulSoup(content, "lxml").get_text("\n", strip=True))
        if not title or len(body) < 50:
            return None
        published = parse_published_datetime(detail.get("pubTime")) or parse_published_datetime(
            detail.get("publishTime")
        )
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
        # 优先采用详情接口返回的真实栏目名，避免把 “时事” 频道整体硬编码为社会
        raw_channel = ((detail.get("nodeInfo") or {}).get("name") or "").strip() or (
            candidate.channel or ""
        )
        channel_info = classify_channel(raw_channel)
        analysis = analyze_document(title, body)
        return ArticleDraft(
            url=candidate.url,
            url_canonical=canonicalize_url(candidate.url),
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
            raw_views=_optional_int(detail, "viewNum", "pageViews", "readNum"),
            raw_comments=_optional_int(detail, "commentNum", "commentCount"),
            raw_likes=_optional_int(detail, "praiseNum", "likeNum"),
            raw_shares=_optional_int(detail, "shareNum", "forwardNum"),
        )
