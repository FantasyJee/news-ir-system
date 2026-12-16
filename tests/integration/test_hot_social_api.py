"""US2 热点社会新闻接口集成：榜单契约、五维解释与双时间基准。"""

from __future__ import annotations

import httpx
import pytest

from ir.web.app import create_app


def _app(ctx):
    return create_app(ctx.settings, embedder=ctx.embedder)


async def _get(app, path: str, **params):
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 4100))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, params=params)


@pytest.mark.asyncio
async def test_hot_social_contract(ctx):
    response = await _get(_app(ctx), "/api/v1/hot-social", limit=15)
    assert response.status_code == 200
    data = response.json()
    assert data["time_baseline_mode"] in {"realtime", "corpus_latest"}
    assert data["window_days"] in {7, 30}
    assert data["time_baseline_at"]
    assert data["updated_at"]
    assert data["items"]

    for rank, item in enumerate(data["items"], start=1):
        assert item["rank"] == rank
        assert item["title"]
        assert item["source_id"] in {"chinanews", "thepaper", "sina", "cctv", "netease"}
        assert item["cluster_source_count"] >= 1
        assert item["cluster_doc_count"] >= 1
        breakdown = item["hotness_breakdown"]
        assert {
            "cross_source",
            "freshness",
            "burstiness",
            "raw_interaction",
            "local_interaction",
            "raw_interaction_applied",
            "local_refresh_note",
        } <= set(breakdown)
        assert breakdown["local_refresh_note"]
        assert item["hotness_score"] >= 0.0


@pytest.mark.asyncio
async def test_hot_social_excludes_estimated_time_representatives(ctx):
    data = (await _get(_app(ctx), "/api/v1/hot-social", limit=50)).json()
    doc_ids = [item["doc_id"] for item in data["items"]]
    assert doc_ids
    for doc_id in doc_ids:
        row = ctx.repo.get_article(doc_id)
        assert row is not None
        assert int(row["published_at_estimated"]) == 0
    # 语料中第 8 篇为估算发布时间，不应进入首页热点榜
    assert ctx.doc_ids[7] not in doc_ids


@pytest.mark.asyncio
async def test_hot_social_reflects_baseline_meta(ctx):
    ctx.repo.set_meta("hotness_time_baseline_mode", "corpus_latest")
    ctx.repo.set_meta("hotness_time_baseline_at", "2026-01-15T00:00:00+08:00")
    ctx.repo.set_meta("hotness_window_days", "30")
    data = (await _get(_app(ctx), "/api/v1/hot-social")).json()
    assert data["time_baseline_mode"] == "corpus_latest"
    assert data["window_days"] == 30
    assert data["time_baseline_at"].startswith("2026-01-15")


@pytest.mark.asyncio
async def test_hot_social_limit_clamped(ctx):
    data = (await _get(_app(ctx), "/api/v1/hot-social", limit=500)).json()
    assert len(data["items"]) <= 50
