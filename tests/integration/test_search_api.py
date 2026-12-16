"""US3 检索 API 集成：三模式成功契约、排序分页与 400 错误码边界。"""

from __future__ import annotations

import httpx
import pytest

from ir.web.app import create_app

ITEM_FIELDS = {
    "doc_id",
    "title",
    "title_highlight",
    "snippet",
    "source_id",
    "source_name",
    "category",
    "is_social",
    "published_at",
    "published_at_estimated",
    "hotness_score",
    "relevance_score",
    "url",
    "cluster_source_count",
    "matched_terms",
}


def _app(ctx):
    return create_app(ctx.settings, embedder=ctx.embedder)


async def _get(app, path: str, **params):
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 4100))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, params=params)


@pytest.mark.asyncio
async def test_keyword_response_contract(ctx):
    response = await _get(_app(ctx), "/api/v1/search", q="大运会")
    assert response.status_code == 200
    data = response.json()
    assert data["query"] == "大运会"
    assert data["mode"] == "keyword"
    assert data["total"] >= 2
    assert data["max_accessible"] == data["total"]
    assert data["elapsed_ms"] >= 0
    assert isinstance(data["notices"], list)
    assert isinstance(data["related_queries"], list)
    assert data["items"]
    for item in data["items"]:
        assert ITEM_FIELDS <= set(item)
        assert "<mark>" in item["title_highlight"] or "<mark>" in item["snippet"]
        assert item["url"].startswith("https://")


@pytest.mark.asyncio
async def test_three_modes_and_sorts(ctx):
    app = _app(ctx)

    wildcard = (await _get(app, "/api/v1/search", q="大运*", mode="wildcard")).json()
    assert wildcard["total"] >= 1
    assert wildcard["expanded_terms"]

    semantic = (await _get(app, "/api/v1/search", q="人工智能大模型", mode="semantic")).json()
    assert semantic["total"] >= 1

    by_time = (await _get(app, "/api/v1/search", q="大运会", sort="time")).json()
    times = [item["published_at"] for item in by_time["items"]]
    assert times == sorted(times, reverse=True)

    by_hot = (await _get(app, "/api/v1/search", q="大运会", sort="hotness")).json()
    hotness = [item["hotness_score"] for item in by_hot["items"]]
    assert hotness == sorted(hotness, reverse=True)

    vsm = (await _get(app, "/api/v1/search", q="大运会", scorer="vsm")).json()
    assert vsm["total"] == by_time["total"]


@pytest.mark.asyncio
async def test_pagination_depth_and_page(ctx):
    app = _app(ctx)
    page2 = (
        await _get(app, "/api/v1/search", q="大运会", page=2, page_size=2)
    ).json()
    assert page2["page"] == 2
    assert page2["page_size"] == 2
    assert len(page2["items"]) == 1
    assert page2["total"] == 3

    beyond = await _get(app, "/api/v1/search", q="大运会", page=101, page_size=10)
    assert beyond.status_code == 400
    assert beyond.json()["code"] == "PAGE_DEPTH_EXCEEDED"

    invalid_page = await _get(app, "/api/v1/search", q="大运会", page=0)
    assert invalid_page.status_code == 400
    assert invalid_page.json()["code"] == "INVALID_PAGE"


@pytest.mark.asyncio
async def test_zero_hit_suggestion(ctx):
    data = (await _get(_app(ctx), "/api/v1/search", q="大运绘")).json()
    assert data["total"] == 0
    assert data["items"] == []
    assert any("未找到" in n for n in data["notices"])
    assert data["did_you_mean"]
    assert "大运会" in data["did_you_mean"][0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"q": ""}, "EMPTY_QUERY"),
        ({"q": "字" * 301}, "QUERY_TOO_LONG"),
        ({"q": "大运会", "mode": "fuzzy"}, "INVALID_MODE"),
        ({"q": "大运会", "sort": "random"}, "INVALID_SORT"),
        ({"q": "大运会", "scorer": "tfidf"}, "INVALID_SCORER"),
        ({"q": "大运会", "page": 0}, "INVALID_PAGE"),
        ({"q": "大运会", "page_size": 51}, "INVALID_PAGE_SIZE"),
        ({"q": "大运会", "page": 101, "page_size": 10}, "PAGE_DEPTH_EXCEEDED"),
        ({"q": "*", "mode": "wildcard"}, "INVALID_WILDCARD"),
        ({"q": "大运会", "date_from": "2024/01/01"}, "INVALID_DATE_FORMAT"),
        (
            {"q": "大运会", "date_from": "2024-02-01", "date_to": "2024-01-01"},
            "INVALID_DATE_RANGE",
        ),
    ],
)
async def test_error_contract(ctx, params, code):
    response = await _get(_app(ctx), "/api/v1/search", **params)
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == code
    assert body["message"]


@pytest.mark.asyncio
async def test_search_without_index_returns_notice(empty_ctx, tmp_path):
    from ir.config import Settings

    settings = Settings(ir_data_dir=tmp_path / "noindex")
    app = create_app(settings, embedder=empty_ctx.embedder)
    response = await _get(app, "/api/v1/search", q="任意")
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 0
    assert data["items"] == []
    assert any("索引尚未构建" in n for n in data["notices"])
