"""关键词布尔检索、短语、软合取、筛选排序分页与异常契约测试。"""

from __future__ import annotations

import time

import pytest

from ir.search.service import SearchError


def test_boolean_and_phrase_and_soft_conjunction(ctx):
    assert ctx.service.search("大运会 AND 志愿者")["total"] == 1
    assert ctx.service.search("大运会 OR 人工智能")["total"] >= 5
    assert ctx.service.search("大运会 AND NOT 志愿者")["total"] == 2
    phrase = ctx.service.search('"大运会开幕式"')
    assert phrase["total"] == 2
    assert all("大运会开幕式" in item["title"] for item in phrase["items"])
    soft = ctx.service.search("大运会 人工智能")
    assert soft["total"] >= 5
    assert soft["mode"] == "keyword"


def test_stopword_only_query_returns_notice(ctx):
    result = ctx.service.search("的 了 和")
    assert result["total"] == 0
    assert any("停用词" in notice for notice in result["notices"])


def test_vsm_scorer_returns_results(ctx):
    result = ctx.service.search("人工智能", scorer="vsm")
    assert result["total"] >= 2
    assert all(0.0 < item["relevance_score"] <= 1.01 for item in result["items"])


def test_filters_are_applied(ctx):
    by_source = ctx.service.search("大运会", source="sina")
    assert by_source["total"] == 1
    assert all(item["source_id"] == "sina" for item in by_source["items"])

    by_category = ctx.service.search("人工智能", category="科技")
    assert by_category["total"] >= 2
    assert all(item["category"] == "科技" for item in by_category["items"])

    social = ctx.service.search("人工智能", social_only=True)
    assert social["total"] == 0
    assert any("筛选条件" in notice for notice in social["notices"])

    today = time.strftime("%Y-%m-%d")
    by_date = ctx.service.search("大运会", date_from=today, date_to=today)
    assert by_date["total"] >= 1
    assert all(item["published_at"][:10] == today for item in by_date["items"])


def test_sorting_relevance_time_hotness(ctx):
    by_time = ctx.service.search("大运会", sort="time")
    timestamps = [item["published_at"] for item in by_time["items"]]
    assert timestamps == sorted(timestamps, reverse=True)

    by_hot = ctx.service.search("大运会", sort="hotness")
    hotness = [item["hotness_score"] for item in by_hot["items"]]
    assert hotness == sorted(hotness, reverse=True)

    by_rel = ctx.service.search("大运会", sort="relevance")
    relevance = [item["relevance_score"] for item in by_rel["items"]]
    assert relevance == sorted(relevance, reverse=True)


def test_pagination_and_depth_limit(ctx):
    first = ctx.service.search("大运会", page=1, page_size=1)
    second = ctx.service.search("大运会", page=2, page_size=1)
    assert first["total"] == 3
    assert first["items"][0]["doc_id"] != second["items"][0]["doc_id"]
    with pytest.raises(SearchError) as exc:
        ctx.service.search("大运会", page=101, page_size=10)
    assert exc.value.code == "PAGE_DEPTH_EXCEEDED"


@pytest.mark.parametrize(
    "query,kwargs,code",
    [
        ("", {}, "EMPTY_QUERY"),
        ("x" * 301, {}, "QUERY_TOO_LONG"),
        ("好", {"mode": "bad"}, "INVALID_MODE"),
        ("好", {"sort": "bad"}, "INVALID_SORT"),
        ("好", {"scorer": "bad"}, "INVALID_SCORER"),
        ("好", {"date_from": "2026/12/04"}, "INVALID_DATE_FORMAT"),
        ("好", {"date_from": "2026-12-05", "date_to": "2026-12-01"}, "INVALID_DATE_RANGE"),
        ("*", {"mode": "wildcard"}, "INVALID_WILDCARD"),
        ("abc", {"mode": "wildcard"}, "INVALID_WILDCARD"),
    ],
)
def test_search_error_contract(ctx, query, kwargs, code):
    with pytest.raises(SearchError) as exc:
        ctx.service.search(query, **kwargs)
    assert exc.value.code == code


def test_related_queries_exclude_current_query(ctx):
    result = ctx.service.search("人工智能大模型")
    assert result["related_queries"]
    assert all("人工智能大模型" != q for q in result["related_queries"])
    assert len(result["related_queries"]) >= 5
    assert len(set(result["related_queries"])) == len(result["related_queries"])
