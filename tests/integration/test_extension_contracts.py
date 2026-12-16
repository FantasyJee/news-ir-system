"""US6 扩展边界集成：四项筛选真实生效、东八区日期闭区间与多篇开关校验。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from ir.crawler.dedup import canonicalize_url, simhash64
from ir.index.builder import IndexBuilder
from ir.text.analyzer import analyze_document
from ir.text.channel import classify_channel
from ir.web.app import create_app

UTC8 = timezone(timedelta(hours=8))


def _app(ctx, *, with_key: bool = False):
    settings = (
        ctx.settings.model_copy(update={"llm_api_key": "sk-test"})
        if with_key
        else ctx.settings
    )
    return create_app(settings, embedder=ctx.embedder, qa_client_factory=lambda: object())


async def _get(app, path: str, **params):
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 4100))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, params=params)


async def _post(app, path: str, payload: dict):
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 4100))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(path, json=payload)


@pytest.mark.asyncio
async def test_filters_effective_in_three_modes(ctx):
    app = _app(ctx)

    keyword = (
        await _get(app, "/api/v1/search", q="大运会", source="sina")
    ).json()
    assert keyword["total"] >= 1
    assert all(item["source_id"] == "sina" for item in keyword["items"])
    assert keyword["filters"]["sources"] == ["sina"]

    wildcard = (
        await _get(
            app,
            "/api/v1/search",
            q="大运*",
            mode="wildcard",
            category="社会",
        )
    ).json()
    assert wildcard["total"] >= 1
    assert all(item["category"] == "社会" for item in wildcard["items"])
    assert wildcard["filters"]["category"] == "社会"

    semantic = (
        await _get(
            app,
            "/api/v1/search",
            q="人工智能大模型",
            mode="semantic",
            source="cctv",
        )
    ).json()
    assert semantic["total"] >= 1
    assert all(item["source_id"] == "cctv" for item in semantic["items"])

    social = (
        await _get(app, "/api/v1/search", q="大运会", social_only="true")
    ).json()
    assert social["total"] >= 1
    assert all(item["is_social"] for item in social["items"])
    assert social["filters"]["social_only"] is True

    empty = (
        await _get(app, "/api/v1/search", q="人工智能", social_only="true")
    ).json()
    assert empty["total"] == 0
    assert any("筛选条件" in n for n in empty["notices"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"date_from": "2024/01/01"}, "INVALID_DATE_FORMAT"),
        ({"date_to": "2024-13-01"}, "INVALID_DATE_FORMAT"),
        (
            {"date_from": "2024-02-01", "date_to": "2024-01-01"},
            "INVALID_DATE_RANGE",
        ),
    ],
)
async def test_date_validation(ctx, params, code):
    response = await _get(_app(ctx), "/api/v1/search", q="大运会", **params)
    assert response.status_code == 400
    assert response.json()["code"] == code


def _boundary_record(index: int, dt: datetime) -> dict:
    label = "甲乙"[index]
    title = f"边界测试新闻{label}"
    body = "边界测试新闻用于验证日期筛选的当日全天闭区间。"
    analysis = analyze_document(title, body)
    info = classify_channel("社会")
    ts = int(dt.timestamp())
    return {
        "url": f"https://example.com/boundary/{index}",
        "url_canonical": canonicalize_url(f"https://example.com/boundary/{index}"),
        "source_id": "chinanews",
        "source_name": "中新网",
        "title": title,
        "body": body,
        "category": "社会",
        "raw_channel": "社会",
        "is_social": info.is_social,
        "published_at": dt.isoformat(timespec="seconds"),
        "published_ts": ts,
        "published_at_estimated": 0,
        "crawled_at": dt.isoformat(timespec="seconds"),
        "crawled_ts": ts,
        "content_simhash": simhash64(f"{title}\n{body}"),
        "raw_views": None,
        "raw_comments": None,
        "raw_likes": None,
        "raw_shares": None,
        "title_len": analysis.title_len,
        "body_len": analysis.body_len,
    }


def test_date_filter_full_day_closed_interval(ctx):
    records = [
        _boundary_record(0, datetime(2026, 1, 15, 0, 0, 1, tzinfo=UTC8)),
        _boundary_record(1, datetime(2026, 1, 15, 23, 59, 59, tzinfo=UTC8)),
    ]
    inserted = ctx.repo.insert_articles(records)
    assert len(inserted) == 2
    IndexBuilder(ctx.settings, ctx.repo, embedder=ctx.embedder).build(run_hotness=False)
    ctx.manager.reload()

    same_day = ctx.service.search(
        "边界测试", date_from="2026-01-15", date_to="2026-01-15"
    )
    assert {item["doc_id"] for item in same_day["items"]} == set(inserted)
    assert same_day["total"] == 2

    next_day = ctx.service.search("边界测试", date_from="2026-01-16")
    assert next_day["total"] == 0

    previous_day = ctx.service.search("边界测试", date_to="2026-01-14")
    assert previous_day["total"] == 0


@pytest.mark.asyncio
async def test_multi_doc_switch_disabled(ctx):
    app = _app(ctx, with_key=True)
    response = await _post(
        app,
        "/api/v1/qa/ask",
        {
            "mode": "multi_rag",
            "reference_doc_ids": [ctx.doc_ids[0], ctx.doc_ids[1]],
            "question": "综合比较",
            "stream": False,
        },
    )
    assert response.status_code == 400
    assert response.json()["code"] == "MULTI_RAG_DISABLED"

    too_many = await _post(
        app,
        "/api/v1/qa/ask",
        {
            "reference_doc_ids": [ctx.doc_ids[0], ctx.doc_ids[1]],
            "question": "综合比较",
            "stream": False,
        },
    )
    assert too_many.status_code == 400
    assert too_many.json()["code"] == "MULTI_RAG_DISABLED"


@pytest.mark.asyncio
async def test_search_item_carries_multi_reference_metadata(ctx):
    data = (await _get(_app(ctx), "/api/v1/search", q="大运会")).json()
    required = {
        "doc_id",
        "title",
        "snippet",
        "source_id",
        "source_name",
        "published_at",
        "url",
        "is_social",
    }
    assert data["items"]
    for item in data["items"]:
        assert required <= set(item)
        assert isinstance(item["doc_id"], int)
        assert isinstance(item["is_social"], bool)
