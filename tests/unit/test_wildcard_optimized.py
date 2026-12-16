"""通配符候选、截断、跨词跨度与病态模式的回归测试。"""

from itertools import product
import re

from ir.index.wildcard import WildcardIndex, build_wildcard_files, find_pattern_matches
from ir.search.wildcard_search import WildcardEngine


def test_wildcard_expansion_matches_brute_force(tmp_path):
    terms = ["".join(t) for n in range(1, 5) for t in product("中ab", repeat=n)]
    build_wildcard_files(tmp_path, terms)
    index = WildcardIndex.load(tmp_path)
    assert index is not None
    for pattern in ("中*", "*中", "?中?", "a*中", "中?b", "*中*", "B**?*中", "a*?a*", "*$*"):
        regex = re.compile(re.escape(pattern.lower()).replace(r"\?", ".").replace(r"\*", ".*"))
        expected = sorted(t for t in terms if regex.fullmatch(t))
        assert index.expand(pattern) == (expected, False)


def test_wildcard_top_df_and_tie_break(tmp_path):
    terms = [f"中{i:03d}" for i in range(240)]
    index = build_wildcard_files(tmp_path, terms)
    counts = {term: 1 + i % 7 for i, term in enumerate(terms)}
    expanded, truncated = index.expand("中＊", df_of=counts.get)
    assert truncated
    assert expanded == sorted(terms, key=lambda t: (-counts[t], t))[:200]
    assert index.expand("中00?", df_of=counts.get)[1] is False


def test_boundary_minimal_highlight_and_punctuation():
    assert find_pattern_matches("*大模型*", "研究团队发布大模型新版本") == ["大模型"]
    assert find_pattern_matches("a?发布", "AI发布") == ["AI发布"]
    assert find_pattern_matches("成?大运", "成。大运") == []
    assert find_pattern_matches("成*会", "成" + "运" * 8 + "会") == ["成" + "运" * 8 + "会"]
    assert find_pattern_matches("成***会", "成" + "运" * 9 + "会") == []


def test_multi_gap_matching_does_not_backtrack_exponentially():
    assert find_pattern_matches("甲*乙*丙*丁", "甲乙丙。丁甲乙乙丙丁") == ["甲乙乙丙丁"]
    assert find_pattern_matches("甲*" * 50 + "乙", "甲" * 200) == []
    assert find_pattern_matches("甲*" * 50 + "乙", "甲" * 50 + "乙") == ["甲" * 50 + "乙"]
    for gap in (2, 3, 27, 28):
        text = "甲" + "中" * gap + "乙"
        expected = [text] if 3 <= gap <= 27 else []
        assert find_pattern_matches("甲*??*?*乙", text) == expected
    assert find_pattern_matches("甲" + "*?" * 100 + "乙", "甲" + "中。" * 120 + "乙") == []


def test_cross_token_filter_and_highlight(ctx):
    engine = WildcardEngine(ctx.snapshot.inverted, ctx.snapshot.wildcard, ctx.repo)
    selected = {ctx.doc_ids[2]}
    hits = engine.search("成？大运会", allowed_docs=selected, ranked=False)["hits"]
    assert selected == {ctx.doc_ids[2]}
    assert [h.doc_id for h in hits] == [ctx.doc_ids[2]]
    assert "成都大运会" in hits[0].matched_terms
