"""US1 状态与热重载集成：状态契约、回环鉴权与原子切换。"""

from __future__ import annotations

import httpx
import pytest

from ir.web.app import create_app


def _app(ctx):
    return create_app(ctx.settings, embedder=ctx.embedder)


async def _get(app, path: str, host: str = "127.0.0.1", **params):
    transport = httpx.ASGITransport(app=app, client=(host, 4100))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, params=params)


async def _reload(app, host: str = "127.0.0.1"):
    transport = httpx.ASGITransport(app=app, client=(host, 4100))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post("/api/v1/admin/reload-index")


@pytest.mark.asyncio
async def test_status_contract_and_acceptance(ctx):
    response = await _get(_app(ctx), "/api/v1/status")
    assert response.status_code == 200
    data = response.json()
    assert data["total_articles"] == 12
    assert data["social_articles"] >= 1
    assert data["active_site_count"] == 5
    assert len(data["site_counts"]) == 5
    assert data["active_index_version"] == ctx.snapshot.version
    assert data["vocab_size"] > 0
    assert data["index_disk_bytes"] > 0
    assert data["acceptance"]["meets_min_sites"] is True
    assert data["acceptance"]["meets_min_articles"] is False
    assert data["acceptance"]["all_passed"] is False
    assert data["llm_configured"] is False
    assert data["multi_rag_enabled"] is False
    assert isinstance(data["recent_runs"], list)
    for site in data["site_counts"]:
        assert {
            "source_id",
            "source_name",
            "count",
            "last_status",
            "consecutive_failures",
        } <= set(site)


@pytest.mark.asyncio
async def test_status_last_crawl_not_overwritten_by_reindex(ctx):
    crawl_id = ctx.repo.start_run("incremental", notes="测试增量采集")
    ctx.repo.finish_run(
        crawl_id,
        "completed",
        fetched_count=5,
        inserted_count=2,
        duplicate_count=1,
    )
    reindex_id = ctx.repo.start_run("reindex", notes="测试索引重建")
    ctx.repo.finish_run(
        reindex_id, "completed", index_version=ctx.snapshot.version
    )

    data = (await _get(_app(ctx), "/api/v1/status")).json()
    assert data["last_crawl_run"]["run_id"] == crawl_id
    assert data["last_crawl_run"]["run_type"] == "incremental"
    assert data["last_crawl_run"]["inserted_count"] == 2
    run_ids = {run["run_id"] for run in data["recent_runs"]}
    assert {crawl_id, reindex_id} <= run_ids


@pytest.mark.asyncio
async def test_reload_rejects_non_loopback(ctx):
    response = await _reload(_app(ctx), host="10.1.2.3")
    assert response.status_code == 403
    assert response.json()["code"] == "FORBIDDEN"


@pytest.mark.asyncio
async def test_reload_switches_snapshot_atomically(ctx):
    app = _app(ctx)
    before = app.state.engine_manager.snapshot
    response = await _reload(app)
    assert response.status_code == 200
    data = response.json()
    assert data["previous_version"] == ctx.snapshot.version
    assert data["current_version"] == ctx.snapshot.version
    assert data["total_docs"] == 12
    assert app.state.engine_manager.snapshot is not before
    assert app.state.engine_manager.snapshot.version == ctx.snapshot.version


@pytest.mark.asyncio
async def test_reload_failure_returns_500(ctx):
    app = _app(ctx)
    (ctx.settings.index_dir / "CURRENT").unlink()
    response = await _reload(app)
    assert response.status_code == 500
    assert response.json()["code"] == "RELOAD_FAILED"
