"""通配符检索：轮排索引 + 2-gram 词典 + 跨分词边界受限原文校验（课程第 3 讲）。"""

from __future__ import annotations

from typing import Any

from ..index.inverted import InvertedIndex
from ..index.wildcard import (
    WildcardIndex,
    find_pattern_matches,
    has_valid_literal,
    literal_segments,
    normalize_pattern,
)
from ..text.analyzer import tokenize
from .scoring import bm25f_scores, idf, rank_hits

MAX_EXPANDED_TERMS = 200


class WildcardEngine:
    def __init__(self, index: InvertedIndex, wildcard_index: WildcardIndex | None, repo: Any | None = None):
        self.index = index
        self.wildcard_index = wildcard_index
        self.repo = repo

    def validate(self, pattern: str) -> str | None:
        pattern = normalize_pattern(pattern)
        if "*" not in pattern and "?" not in pattern:
            return "通配符查询必须包含 * 或 ? 通配符"
        if not has_valid_literal(pattern):
            return "通配符查询必须至少包含 1 个有效非通配字符"
        return None

    def search(
        self,
        pattern: str,
        *,
        allowed_docs: set[int] | None = None,
        ranked: bool = True,
    ) -> dict[str, Any]:
        notices: list[str] = []
        pattern = normalize_pattern(pattern)
        terms: list[str] = []
        truncated = False
        if self.wildcard_index is not None:
            terms, truncated = self.wildcard_index.expand(
                pattern, df_of=self.index.df, max_terms=MAX_EXPANDED_TERMS
            )
        if truncated:
            notices.append(
                f"通配符展开词项超过 {MAX_EXPANDED_TERMS} 个，已按文档频次保留前 {MAX_EXPANDED_TERMS} 个高频词。"
            )

        if terms:
            matched: dict[int, list[str]] = {}
            scores = bm25f_scores(self.index, terms, allowed_docs=allowed_docs, matched_out=matched)
            if len(terms) > 1:
                # 只出现一种变体时，孤立的罕见词可能靠 IDF 压过主题报道。
                # 向最高频变体的 IDF 收缩；多个变体互相佐证时保留原始 BM25F。
                common_idf = idf(self.index, terms[0])
                weights = {t: 0.35 + 0.65 * common_idf / idf(self.index, t) for t in terms}
                for doc_id, variants in matched.items():
                    if len(variants) == 1:
                        scores[doc_id] *= weights[variants[0]]
            return {
                "hits": rank_hits(scores, matched, ranked=ranked),
                "notices": notices,
                "expanded_terms": terms,
            }

        # ---- 跨分词边界兜底 ----
        if self.repo is None:
            notices.append("未找到匹配该通配符模式的新闻。")
            return {"hits": [], "notices": notices, "expanded_terms": []}
        # 先处理长片段，给末尾的高频短片段留下更多展开余量。
        segments = sorted(set(literal_segments(pattern)), key=lambda s: (-len(s), s))
        segment_term_groups: list[list[str]] = []
        remaining = MAX_EXPANDED_TERMS
        limited = False
        for i, seg in enumerate(segments):
            quota = remaining // (len(segments) - i)
            terms_for_seg: list[str] = [
                t for t in tokenize(seg) if self.index.df(t) > 0
            ]
            if self.wildcard_index is not None:
                # 短片段可能只是长词的一部分，如“成”属于“成都”。
                expanded, clipped = self.wildcard_index.expand(
                    f"*{seg}*", df_of=self.index.df, max_terms=quota
                )
                limited |= clipped
                terms_for_seg.extend(expanded)
            terms_for_seg = list(dict.fromkeys(terms_for_seg))
            if not terms_for_seg:
                # 停用词、数字等可能没有倒排。只要还有其他锚点，交给原文核验。
                continue
            limited |= len(terms_for_seg) > quota
            group = terms_for_seg[:quota]
            remaining -= len(group)
            segment_term_groups.append(group)
        if limited:
            notices.append(f"跨词候选已按片段截断，合计最多展开 {MAX_EXPANDED_TERMS} 个词项。")
        if not segment_term_groups:
            notices.append("未找到匹配该通配符模式的新闻。")
            return {"hits": [], "notices": notices, "expanded_terms": []}
        segment_terms = list(
            dict.fromkeys(t for group in segment_term_groups for t in group)
        )

        # 小集合先求交，命中为空即结束。使用独立集合，不修改调用方传入的筛选集。
        candidates = None
        segment_term_groups.sort(key=lambda group: sum(map(self.index.df, group)))
        for group in segment_term_groups:
            docs: set[int] = set()
            for term in group:
                docs.update(self.index.posting_docs(term))
            if candidates is None:
                candidates = docs
                if allowed_docs is not None:
                    candidates &= allowed_docs
            else:
                candidates &= docs
            if not candidates:
                notices.append("未找到匹配该通配符模式的新闻。")
                return {"hits": [], "notices": notices, "expanded_terms": segment_terms}

        matched_docs: dict[int, list[str]] = {}
        # 仅在倒排候选内核验，按最长必需片段预筛。编号小的旧报道同样参与排序。
        for row in self.repo.iter_matching_texts(sorted(candidates), segments[0]):
            matches = find_pattern_matches(pattern, row["title"])
            matches.extend(find_pattern_matches(pattern, row["body"]))
            if matches:
                matched_docs[int(row["doc_id"])] = list(dict.fromkeys(matches))
        if not matched_docs:
            notices.append("未找到匹配该通配符模式的新闻。")
            return {"hits": [], "notices": notices, "expanded_terms": []}

        scores = bm25f_scores(self.index, segment_terms, allowed_docs=set(matched_docs))
        hits = rank_hits(scores, matched_docs, ranked=ranked)
        notices.append("该模式跨越中文分词边界，已按受限字符跨度校验原文匹配。")
        return {"hits": hits, "notices": notices, "expanded_terms": segment_terms}
