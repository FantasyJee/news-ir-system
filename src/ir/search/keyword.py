"""关键词检索：软合取、显式布尔、双引号短语与 BM25F/VSM 评分。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Sequence

from ..index.inverted import InvertedIndex
from ..text.analyzer import contains_phrase, raw_tokens, tokenize
from .scoring import bm25f_scores, rank_hits, vsm_scores

# 布尔运算符允许紧邻括号，便于支持 ``(NOT 体育)`` 等写法
_QUERY_TOKEN_RE = re.compile(
    r'"[^"]+"|\(|\)|(?<=[\s(])(?:AND|OR|NOT)(?=[\s)]|$)|[^\s()"]+'
)
_BOOLEAN_DETECT_RE = re.compile(r"(^|[\s(])(?:AND|OR|NOT)(?=[\s)]|$)")
_BOOLEAN_STRIP_RE = re.compile(r"(^|[\s(])(?:AND|OR|NOT)(?=[\s)]|$)")
_OPERATORS = {"AND", "OR", "NOT"}


@dataclass
class ParsedQuery:
    terms: list[str] = field(default_factory=list)
    phrases: list[str] = field(default_factory=list)
    ast: Any = None
    is_boolean: bool = False
    scoring_phrases: list[str] = field(default_factory=list)


def _strip_quotes(token: str) -> str:
    return token[1:-1] if token.startswith('"') and token.endswith('"') else token


def _fallback_terms(raw: str) -> list[str]:
    """解析失败时回退软合取，并剔除 AND/OR/NOT 运算符。"""

    cleaned = re.sub(r'"[^"]+"', " ", raw)
    cleaned = _BOOLEAN_STRIP_RE.sub(" ", cleaned)
    return list(dict.fromkeys(tokenize(cleaned)))


def parse_query(query: str) -> ParsedQuery:
    raw = query.strip().translate(str.maketrans('“”（）', '""()'))
    phrase_texts = re.findall(r'"([^"]+)"', raw)
    has_boolean = bool(_BOOLEAN_DETECT_RE.search(raw))
    if not has_boolean:
        terms = _fallback_terms(raw)
        return ParsedQuery(
            terms=terms, phrases=phrase_texts, scoring_phrases=phrase_texts
        )

    tokens = _QUERY_TOKEN_RE.findall(" " + raw)
    pos = 0

    def peek() -> str | None:
        return tokens[pos] if pos < len(tokens) else None

    def consume() -> str:
        nonlocal pos
        tok = tokens[pos]
        pos += 1
        return tok

    def parse_or():
        node = parse_and()
        nodes = [node]
        while peek() == "OR":
            consume()
            nodes.append(parse_and())
        return node if len(nodes) == 1 else ("or", nodes)

    def parse_and():
        node = parse_not()
        nodes = [node]
        while True:
            tok = peek()
            if tok == "AND":
                consume()
                nodes.append(parse_not())
            elif tok == "NOT":
                # 支持 ``A NOT B`` 隐式合取写法（等价于 A AND NOT B）
                nodes.append(parse_not())
            elif tok is not None and tok not in {"OR", ")"}:
                # 布尔式中空格分隔的相邻操作数按隐式合取处理
                nodes.append(parse_not())
            else:
                break
        return node if len(nodes) == 1 else ("and", nodes)

    def parse_not():
        if peek() == "NOT":
            consume()
            return ("not", parse_not())
        return parse_primary()

    def parse_primary():
        tok = peek()
        if tok is None:
            raise ValueError("查询表达式不完整")
        if tok == "(":
            consume()
            node = parse_or()
            if peek() != ")":
                raise ValueError("缺少右括号")
            consume()
            return node
        if tok in _OPERATORS:
            raise ValueError("布尔运算符位置非法")
        consume()
        if tok.startswith('"'):
            return ("phrase", _strip_quotes(tok))
        terms = tokenize(tok)
        if not terms:
            return ("empty",)
        if len(terms) == 1:
            return ("term", terms[0])
        # 中文多词操作数不能被截断为首词：拆成词项合取
        return ("and", [("term", t) for t in terms])

    try:
        ast = parse_or()
        if pos != len(tokens):
            raise ValueError("查询表达式存在多余内容")
    except ValueError:
        # 解析失败时回退软合取，保证用户仍能得到结果
        return ParsedQuery(
            terms=_fallback_terms(raw),
            phrases=phrase_texts,
            scoring_phrases=phrase_texts,
        )

    def _collect_ast_terms(node: Any, out: list[str]) -> None:
        """收集正向子树中的真实检索词项，排除 AND/OR/NOT 运算符与 NOT 子树。"""

        kind = node[0]
        if kind == "term":
            out.append(node[1])
        elif kind == "phrase":
            out.extend(tokenize(node[1]))
        elif kind in {"and", "or"}:
            for child in node[1]:
                _collect_ast_terms(child, out)
        # NOT 子树仅用于排除文档，不参与评分与高亮

    def _collect_ast_phrases(node: Any, out: list[str]) -> None:
        kind = node[0]
        if kind == "phrase":
            out.append(node[1])
        elif kind in {"and", "or"}:
            for child in node[1]:
                _collect_ast_phrases(child, out)

    ast_terms: list[str] = []
    _collect_ast_terms(ast, ast_terms)
    ast_phrases: list[str] = []
    _collect_ast_phrases(ast, ast_phrases)
    # 布尔查询的检索词项完全来自语法树正向子树，杜绝运算符泄漏进评分与高亮词表
    return ParsedQuery(
        terms=list(dict.fromkeys(ast_terms)),
        phrases=phrase_texts,
        scoring_phrases=list(dict.fromkeys(ast_phrases)),
        ast=ast,
        is_boolean=True,
    )


class KeywordEngine:
    def __init__(self, index: InvertedIndex, repo: Any | None = None):
        self.index = index
        self.repo = repo

    # ------------------------------------------------------------------
    def _all_docs(self) -> set[int]:
        return set(self.index.doc_stats.doc_ids.tolist())

    def _phrase_docs(self, phrase: str, allowed_docs: set[int] | None = None) -> set[int]:
        terms = tokenize(phrase)
        if not terms:
            return set()
        raw_all = raw_tokens(phrase, drop_stopwords=False)
        has_stopwords = len(raw_all) != len(terms)
        candidates: set[int] = set()
        if len(terms) == 1 and not has_stopwords and self.index.df(terms[0]):
            # 单词短语的索引词本身保证出现，避免对高频词逐篇回表。
            ids = set(self.index.posting_docs(terms[0]))
            ids = ids if allowed_docs is None else ids & allowed_docs
            if contains_phrase(terms[0], phrase):
                return ids
            return self._verify_phrase_candidates(phrase, ids)
        if not has_stopwords:
            positional: dict[str, dict[int, tuple[int, ...]]] = {}
            for t in terms:
                positional[t] = self.index.position_map(t)
            if positional and all(positional.values()):
                # 逐文档检查位置相邻
                candidates = set(positional[terms[0]])
                for t in terms[1:]:
                    candidates &= set(positional[t])
                matched: set[int] = set()
                for doc_id in candidates:
                    positions = positional[terms[0]].get(doc_id, ())
                    if len(terms) == 1:
                        matched.add(doc_id)
                        continue
                    others = [set(positional[t].get(doc_id, ())) for t in terms[1:]]
                    for start in positions:
                        if all((start + i + 1) in others[i] for i in range(len(others))):
                            matched.add(doc_id)
                            break
                candidates = matched
        if not candidates:
            # 位置倒排无法判定（含虚词短语）时退回倒排交集候选
            posting_sets = [set(self.index.posting_docs(t)) for t in terms if self.index.df(t) > 0]
            if not posting_sets:
                return set()
            posting_sets.sort(key=len)
            candidates = posting_sets[0]
            for s in posting_sets[1:]:
                candidates &= s
        if allowed_docs is not None:
            candidates &= allowed_docs
        if not candidates:
            return set()
        # 所有双引号短语都在筛选后执行原文片段二次核对
        return self._verify_phrase_candidates(phrase, candidates)

    def _verify_phrase_candidates(self, phrase: str, candidates: set[int]) -> set[int]:
        if self.repo is None:
            return set(candidates)
        matched: set[int] = set()
        # 分批原文复核全部候选。截取最大的 5000 个编号会漏掉早期报道。
        ids = sorted(candidates)
        fetch = getattr(self.repo, "get_article_texts", None) or self.repo.get_articles_by_ids
        for start in range(0, len(ids), 800):
            for row in fetch(ids[start:start + 800]):
                if contains_phrase(row["title"], phrase) or contains_phrase(row["body"], phrase):
                    matched.add(int(row["doc_id"]))
        return matched

    def _eval(self, node: Any, allowed_docs: set[int] | None = None) -> set[int]:
        kind = node[0]
        if kind == "term":
            return set(self.index.posting_docs(node[1]))
        if kind == "phrase":
            return self._phrase_docs(node[1], allowed_docs)
        if kind == "empty":
            return set()
        if kind == "not":
            universe = allowed_docs if allowed_docs is not None else self._all_docs()
            return universe - self._eval(node[1], allowed_docs)
        if kind == "and":
            parts = [self._eval(n, allowed_docs) for n in node[1]]
            if any(not p for p in parts):
                return set()
            parts.sort(key=len)
            result = parts[0]
            for p in parts[1:]:
                result.intersection_update(p)
                if not result:
                    break
            return result
        if kind == "or":
            return set().union(*(self._eval(n, allowed_docs) for n in node[1]))
        return set()

    # ------------------------------------------------------------------
    def search(
        self,
        query: str,
        *,
        scorer: str = "bm25f",
        ranked: bool = True,
        allowed_docs: set[int] | None = None,
    ) -> dict[str, Any]:
        parsed = parse_query(query)
        notices: list[str] = []

        empty_phrases = [p for p in parsed.phrases if not tokenize(p)]
        if empty_phrases:
            notices.append(
                "双引号短语仅包含停用词或无有效词元，无法执行短语检索，请换用实义关键词。"
            )
            return {"hits": [], "notices": notices, "expanded_terms": [], "effective_terms": []}

        # 普通软合取评分时已遍历所有正向倒排，无需先构造相同的并集。
        candidates = allowed_docs
        if parsed.ast is not None:
            candidates = self._eval(parsed.ast, allowed_docs)
            if allowed_docs is not None:
                candidates &= allowed_docs
        elif parsed.phrases:
            for phrase in parsed.phrases:
                candidates = self._phrase_docs(phrase, candidates)
                if not candidates:
                    break
            if parsed.terms and candidates:
                extra = set().union(*(self.index.posting_docs(t) for t in parsed.terms))
                candidates &= extra

        scoring_terms = list(
            dict.fromkeys(
                parsed.terms + [t for p in parsed.scoring_phrases for t in tokenize(p)]
            )
        )
        if not scoring_terms and not parsed.scoring_phrases and not parsed.is_boolean:
            notices.append("查询仅包含停用词或无有效词元，请换用具体实义关键词。")
            return {"hits": [], "notices": notices, "expanded_terms": [], "effective_terms": []}

        if candidates is not None and not candidates:
            return {
                "hits": [],
                "notices": notices,
                "expanded_terms": [],
                "effective_terms": scoring_terms,
            }

        matched: dict[int, list[str]] = {}
        if scorer == "vsm":
            scores = vsm_scores(self.index, scoring_terms, allowed_docs=candidates, matched_out=matched)
        else:
            scores = bm25f_scores(self.index, scoring_terms, allowed_docs=candidates, matched_out=matched)
        # 纯否定（如 ``NOT 体育``）或 OR NOT 场景下，未命中任何正向词项的文档
        # 仍属于布尔结果集，需以 0 分保留，避免结果被误归零
        if (parsed.is_boolean or parsed.phrases) and candidates:
            for doc_id in candidates:
                scores.setdefault(doc_id, 0.0)
        elif scorer == "bm25f" and len(scoring_terms) > 1:
            # 软合取保留部分匹配，在相近分数时优先覆盖多个独立查询词的报道。
            count = len(scoring_terms)
            for doc_id, words in matched.items():
                scores[doc_id] *= 1 + 0.025 * (len(words) - 1) / (count - 1)

        hits = rank_hits(scores, matched, ranked=ranked)
        return {
            "hits": hits,
            "notices": notices,
            "expanded_terms": scoring_terms,
            "effective_terms": scoring_terms,
        }
