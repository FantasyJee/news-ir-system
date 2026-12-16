"""通配符（轮排 / 2-gram / 跨边界）与防 XSS 摘要测试。"""

from __future__ import annotations

import pytest

from ir.search.service import SearchError
from ir.search.snippet import make_snippet, title_highlight


def test_permuterm_prefix_and_suffix(ctx):
    prefix = ctx.service.search("大运*", mode="wildcard")
    assert prefix["total"] >= 3
    assert any("大运" in term for term in prefix["expanded_terms"])
    suffix = ctx.service.search("*运会", mode="wildcard")
    assert suffix["total"] >= 3


def test_question_mark_matches_single_character(ctx):
    result = ctx.service.search("大?会", mode="wildcard")
    assert result["total"] >= 1
    assert "大运会" in result["expanded_terms"]


def test_cross_token_boundary_fallback(ctx):
    result = ctx.service.search("大运*志愿", mode="wildcard")
    assert result["total"] >= 1
    assert any("跨越中文分词边界" in notice for notice in result["notices"])
    assert any(item["matched_terms"] for item in result["items"])


def test_wildcard_validation_error(ctx):
    with pytest.raises(SearchError) as exc:
        ctx.service.search("*", mode="wildcard")
    assert exc.value.code == "INVALID_WILDCARD"


def test_snippet_escapes_script_and_highlights():
    body = "这是正文开头。<script>alert(1)</script> 后面继续介绍人工智能的发展与安全治理。"
    snippet = make_snippet("人工智能安全", body, ["人工智能", "安全"])
    assert "<script>" not in snippet
    assert "&lt;script&gt;" in snippet
    assert "<mark>人工智能</mark>" in snippet
    assert len(snippet) > 0


def test_title_highlight_escapes_quotes():
    html = title_highlight('<b>人工智能</b> "测试"', ["人工智能"])
    assert "<b>" not in html
    assert "&lt;b&gt;" in html
    assert "<mark>人工智能</mark>" in html


def test_snippet_falls_back_to_lead_when_only_title_hits():
    body = "这是新闻的第一段内容，用来测试标题命中而正文没有查询词时的摘要行为。" * 4
    snippet = make_snippet("大运会开幕式", body, ["大运会"], title_hit=True)
    assert "大运会" not in snippet.replace("<mark>", "").replace("</mark>", "")
    assert len(snippet) <= 400


def test_snippet_bounds_length():
    body = "人工智能技术进展。" * 200
    snippet = make_snippet("人工智能", body, ["人工智能"])
    plain = snippet.replace("<mark>", "").replace("</mark>", "")
    assert 60 <= len(plain) <= 240
