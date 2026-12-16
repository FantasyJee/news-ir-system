"""采集去重、URL 规范化、频道直通与时间解析单元测试。"""

from __future__ import annotations

import time
from datetime import datetime, timezone

import pytest

from ir.crawler.base import ArticleDraft, parse_published_datetime
from ir.crawler.dedup import (
    DedupChecker,
    canonicalize_url,
    hamming_distance,
    simhash64,
)
from ir.crawler.sites.chinanews import ChinanewsCrawler
from ir.text.channel import classify_channel


def _draft(url: str, title: str, body: str, source_id: str = "chinanews") -> ArticleDraft:
    now = int(time.time())
    return ArticleDraft(
        url=url,
        url_canonical=canonicalize_url(url),
        source_id=source_id,
        source_name="中新网",
        title=title,
        body=body,
        category="社会",
        raw_channel="社会",
        is_social=True,
        published_at=datetime.now(timezone.utc).isoformat(),
        published_ts=now,
        published_at_estimated=False,
        crawled_at=datetime.now(timezone.utc).isoformat(),
        crawled_ts=now,
        content_simhash=simhash64(title + body),
        title_len=10,
        body_len=len(body),
    )


def test_canonicalize_url_strips_tracking_and_normalizes_scheme():
    url = "http://News.Example.com:80/2026/12/04/arti-1/?utm_source=x&spm=abc&id=7#comment"
    assert canonicalize_url(url) == "https://news.example.com/2026/12/04/arti-1?id=7"
    assert canonicalize_url("https://example.com/") == "https://example.com/"
    assert canonicalize_url("https://example.com/a/") == "https://example.com/a"


def test_simhash_near_duplicate_and_different_content():
    text1 = (
        "成都大运会开幕式今晚在主场馆举行，现场观众热情高涨，开幕式展示了城市形象和青年风采。"
        "来自多个国家和地区的代表团依次入场，掌声不断。"
    )
    text2 = (
        "成都大运会开幕式今晚在主场馆举行，现场观众热情很高，开幕式展示了城市形象和青年风采。"
        "来自多个国家和地区的代表团依次入场，掌声不断。"
    )
    text3 = (
        "国际油价震荡上行，市场关注供应变化，油价波动影响物流成本。"
        "分析人士认为后期走势仍存在不确定性。"
    )
    h1, h2, h3 = simhash64(text1), simhash64(text2), simhash64(text3)
    assert hamming_distance(h1, h2) <= 3
    assert hamming_distance(h1, h3) > 3


def test_channel_classification_only_social_channels_are_social():
    assert classify_channel("社会新闻").is_social is True
    assert classify_channel("民生").is_social is True
    assert classify_channel("法治").is_social is True
    assert classify_channel("城事").is_social is True
    assert classify_channel("教育").is_social is True
    assert classify_channel("体育").is_social is False
    assert classify_channel("科技").is_social is False
    assert classify_channel("综合").is_social is False
    assert classify_channel("要闻").category == "国内"
    assert classify_channel("体育").category == "体育"


def test_parse_published_datetime_formats():
    assert parse_published_datetime("2026-12-04T10:20:30+08:00").hour == 10
    assert parse_published_datetime("2026-12-04 10:20").minute == 20
    assert parse_published_datetime("2026年12月04日 10:20") is not None
    assert parse_published_datetime("2010-01-01 10:00") is None
    ts = int(datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc).timestamp())
    assert parse_published_datetime(ts).day == 1


def test_dedup_checker_exact_url_and_near_duplicate(ctx):
    checker = DedupChecker(ctx.repo, "chinanews", window_days=30)
    draft = _draft("https://example.com/chinanews/article-0", "成都大运会开幕式举行", "正文" * 80)
    assert checker.is_duplicate(draft.url_canonical, draft.content_simhash) is True

    new = _draft(
        "https://example.com/chinanews/new-unique",
        "城市地铁新线路开通",
        "城市地铁新线路今日开通，沿线居民出行更加便利，设置多个换乘站。" * 3,
    )
    assert checker.is_duplicate(new.url_canonical, new.content_simhash) is False
    checker.add(new.url_canonical, new.content_simhash)
    assert checker.is_duplicate(new.url_canonical, new.content_simhash) is True


def test_dedup_is_scoped_by_site(ctx):
    other_source = DedupChecker(ctx.repo, "sina", window_days=30)
    url = canonicalize_url("https://example.com/chinanews/article-0")
    assert other_source.is_duplicate(url, 0) is False


def test_article_validation_rejects_short_and_non_chinese(ctx):
    crawler = ChinanewsCrawler(ctx.settings, client=None)  # type: ignore[arg-type]
    good = _draft(
        "https://example.com/ok",
        "一篇合格新闻标题",
        "这是一篇合格的中文新闻正文。" * 10,
    )
    assert crawler.validate(good)[0] is True
    short = _draft("https://example.com/short", "短标题新闻", "太短")
    assert crawler.validate(short)[0] is False
    english = _draft(
        "https://example.com/en",
        "An English News Title Here",
        "This is an English body without enough Chinese characters. " * 5,
    )
    assert crawler.validate(english)[0] is False
