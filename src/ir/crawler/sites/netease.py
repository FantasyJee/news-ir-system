"""网易新闻定向采集与解析适配器（公开频道 JSONP 列表 + 跟帖数补全）。"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any, AsyncIterator

from ...crawler.base import BaseSiteCrawler, Candidate, ArticleDraft
from ...text.channel import SOURCE_BASE_URLS, SOURCE_NAMES

_CHANNELS = {
    "shehui": "社会",
    "guonei": "国内",
    "guoji": "国际",
    "money": "财经",
    "tech": "科技",
    "sports": "体育",
    "ent": "文娱",
}
_HTML_ARTICLE_RE = re.compile(r'href="(https://www\.163\.com/news/article/[A-Z0-9]+\.html)"')


def _parse_item_ts(raw: Any) -> int | None:
    if raw is None:
        return None
    text = str(raw).strip()
    for fmt in ("%m/%d/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return int(datetime.strptime(text, fmt).timestamp())
        except ValueError:
            continue
    try:
        return int(parsedate_to_datetime(text).timestamp())
    except (TypeError, ValueError, OverflowError):
        return None


class NeteaseCrawler(BaseSiteCrawler):
    source_id = "netease"
    source_name = SOURCE_NAMES["netease"]
    base_url = SOURCE_BASE_URLS["netease"]
    channels = _CHANNELS

    def _parse_list(self, text: str) -> list[dict[str, Any]]:
        if not text:
            return []
        start = text.find("[")
        end = text.rfind("]")
        if start < 0 or end < 0:
            return []
        try:
            data = json.loads(text[start : end + 1])
            return data if isinstance(data, list) else []
        except Exception:  # noqa: BLE001
            return []

    async def iter_candidates(self, days: int) -> AsyncIterator[Candidate]:
        seen: set[str] = set()
        cutoff = int(time.time()) - max(1, days) * 86400
        # 旧版 JSONP 列表可能长期停更：逐页过滤过期条目，整页过期则停止
        for channel, label in self.channels.items():
            for page in range(0, 4):
                url = f"https://temp.163.com/special/00804KVA/cm_{channel}"
                if page > 0:
                    url += f"_{page + 1:02d}"
                url += ".js?callback=data_callback"
                # 旧版 JSONP 列表为 GBK 编码，需显式按 GBK 解码，避免频道标签乱码
                text = await self.client.get_text(self.source_id, url, encoding="gbk")
                items = self._parse_list(text or "")
                if not items:
                    break
                fresh = 0
                for item in items:
                    article_url = item.get("docurl") or item.get("url") or ""
                    if not article_url:
                        continue
                    if article_url.startswith("//"):
                        article_url = "https:" + article_url
                    published_ts = _parse_item_ts(item.get("time") or item.get("newstime"))
                    if published_ts is not None and published_ts < cutoff:
                        continue
                    fresh += 1
                    if article_url in seen:
                        continue
                    seen.add(article_url)
                    yield Candidate(
                        url=article_url,
                        channel=label,
                        title_hint=item.get("title") or "",
                        published_hint=item.get("time") or item.get("newstime"),
                    )
                if fresh == 0:
                    break
        # 频道首页 HTML 列表作为新鲜新闻兜底
        for channel, label in self.channels.items():
            html_text = await self.client.get_text(
                self.source_id, f"{self.base_url}/{channel}/"
            )
            if not html_text:
                continue
            for article_url in _HTML_ARTICLE_RE.findall(html_text):
                if article_url in seen:
                    continue
                seen.add(article_url)
                yield Candidate(url=article_url, channel=label)

    async def enrich_interactions(self, draft: ArticleDraft, html_text: str) -> None:
        match = re.search(r"/article/([A-Z0-9]+)\.html", draft.url, re.IGNORECASE)
        if not match:
            return
        doc_id = match.group(1)
        url = (
            "https://comment.api.163.com/api/v1/products/"
            f"a2869674571f77b5a0867c3d71db5856/threads/{doc_id}/commentsCount"
        )
        data = await self.client.get_json(f"{self.source_id}_interaction", url, timeout=5.0)
        if isinstance(data, dict):
            # 合法评论数可能为 0，不能用 or 短路吞掉
            count = data.get("comments")
            if count is None:
                count = data.get("count")
            if count is not None:
                try:
                    number = int(count)
                except (TypeError, ValueError):
                    return
                # 负数属于异常数据，按未公开处理
                if number >= 0:
                    draft.raw_comments = number
