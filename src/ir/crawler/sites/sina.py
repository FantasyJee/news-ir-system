"""新浪新闻定向采集与解析适配器（滚动 JSON Feed + 评论计数补全）。"""

from __future__ import annotations

import json
import re
import time
from typing import AsyncIterator

from ...crawler.base import BaseSiteCrawler, Candidate, ArticleDraft
from ...text.channel import SOURCE_BASE_URLS, SOURCE_NAMES

# 新浪滚动接口（pageid=153）公开频道 lid 映射；该接口不提供独立“社会”频道，
# 2512 实际为体育频道，严禁将其标记为社会新闻。
_CHANNELS = {
    "国内": 2510,
    "国际": 2511,
    "体育": 2512,
    "文娱": 2513,
    "科技": 2515,
    "财经": 2509,
}
_BLOCKED_URL_MARKERS = ("sports.sina.com.cn", "sports.sina.cn", "lottery.sina.com.cn")


class SinaCrawler(BaseSiteCrawler):
    source_id = "sina"
    source_name = SOURCE_NAMES["sina"]
    base_url = SOURCE_BASE_URLS["sina"]
    channels = {str(v): k for k, v in _CHANNELS.items()}

    async def iter_candidates(self, days: int) -> AsyncIterator[Candidate]:
        seen: set[str] = set()
        cutoff = int(time.time()) - max(1, days) * 86400
        for label, lid in _CHANNELS.items():
            for page in range(1, 31):
                url = (
                    "https://feed.mix.sina.com.cn/api/roll/get"
                    f"?pageid=153&lid={lid}&k=&num=50&page={page}"
                )
                data = await self.client.get_json(self.source_id, url)
                if not data:
                    break
                items = (((data or {}).get("result") or {}).get("data")) or []
                if not items:
                    break
                fresh = 0
                for item in items:
                    article_url = item.get("url") or item.get("wapurl")
                    if not article_url:
                        continue
                    if article_url.startswith("//"):
                        article_url = "https:" + article_url
                    if any(marker in article_url for marker in _BLOCKED_URL_MARKERS):
                        # 拦截体育/彩票等误入其他频道的链接，避免污染社会新闻标记
                        continue
                    published_hint = item.get("ctime") or item.get("mtime") or item.get("newstime")
                    try:
                        published_ts = int(published_hint)
                    except (TypeError, ValueError):
                        published_ts = None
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
                        published_hint=published_hint,
                    )
                if fresh == 0:
                    break

    async def enrich_interactions(self, draft: ArticleDraft, html_text: str) -> None:
        stem = draft.url.rsplit("/", 1)[-1].split("?")[0].replace(".shtml", "")
        if not stem:
            return
        url = (
            "https://comment5.news.sina.com.cn/comment/api/commentCount"
            f"?channel=gn&newsid=comos-{stem}"
        )
        # 单次请求同时兼容 JSON 与文本响应，避免失败后重复请求同一地址
        text = await self.client.get_text(f"{self.source_id}_interaction", url, timeout=5.0)
        if not text:
            return
        count: int | None = None
        try:
            data = json.loads(text.strip())
        except (ValueError, TypeError):
            data = None
        if isinstance(data, dict):
            result = data.get("result") or data
            raw_count = result.get("count") if isinstance(result, dict) else None
            if raw_count is not None:
                try:
                    number = int(raw_count)
                except (TypeError, ValueError):
                    number = None
                # 负数属于异常互动数据，按未公开处理
                count = None if number is None or number < 0 else number
        if count is None:
            match = re.search(r'"count"\s*:\s*(\d+)', text)
            if match:
                count = int(match.group(1))
        if count is not None:
            draft.raw_comments = count
