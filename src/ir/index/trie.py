"""自动补齐前缀树（Trie）与轻量内存热词加权（课程第 3 讲）。"""

from __future__ import annotations

import heapq
import json
import threading
import unicodedata
from collections import OrderedDict
from collections.abc import Iterator
from pathlib import Path

TRIE_FILE = "suggest_trie.bin"

SOURCE_ORDER = {"history": 4, "title_phrase": 3, "corpus_term": 2, "memory_hot": 1}
_CACHE_LIMIT = 512


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").strip().lower()


class _Node:
    __slots__ = ("children", "weight", "source", "is_word")

    def __init__(self):
        self.children: dict[str, "_Node"] = {}
        self.weight = 0.0
        self.source = "corpus_term"
        self.is_word = False


class TrieIndex:
    def __init__(self, root: _Node | None = None, max_depth: int = 40):
        self.root = root or _Node()
        self.max_depth = max_depth
        self._hot_words: dict[str, float] = {}
        self._cache: OrderedDict[str, list[tuple[str, str]]] = OrderedDict()
        # 在线检索并发读取与热词写入共用同一棵树，需加可重入锁保护
        self._lock = threading.RLock()

    def insert(self, text: str, weight: float, source: str = "corpus_term") -> None:
        text = _normalize(text)
        if not text or len(text) > self.max_depth:
            return
        with self._lock:
            node = self.root
            for depth, ch in enumerate(text, 1):
                if self._cache:
                    self._cache.pop(text[:depth], None)
                if ch not in node.children:
                    node.children[ch] = _Node()
                node = node.children[ch]
            node.is_word = True
            if weight > node.weight:
                node.weight = weight
            if SOURCE_ORDER.get(source, 0) >= SOURCE_ORDER.get(node.source, 0):
                node.source = source

    def add_hot_word(self, text: str, boost: float = 1.0) -> None:
        text = _normalize(text)
        if not text or len(text) > self.max_depth:
            return
        with self._lock:
            self._hot_words[text] = self._hot_words.get(text, 0.0) + boost
            # 新热词需实际入树，否则仅加权已存在的节点会导致新查询无法被补齐
            self.insert(text, max(1.0, self._hot_words[text]), "memory_hot")

    def _collect(self, node: _Node, prefix: str) -> Iterator[tuple[str, float, str]]:
        if node.is_word and prefix:
            hot = self._hot_words.get(prefix, 0.0)
            score = node.weight * (1.0 + 0.6 * hot)
            yield prefix, score, "memory_hot" if hot > 0 else node.source
        for ch, child in node.children.items():
            yield from self._collect(child, prefix + ch)

    def _walk(self, prefix: str) -> _Node | None:
        node = self.root
        for ch in prefix:
            node = node.children.get(ch)
            if node is None:
                return None
        return node

    def suggest(self, prefix: str, limit: int = 10) -> list[tuple[str, str]]:
        prefix = _normalize(prefix)
        if not prefix or len(prefix) > self.max_depth or limit <= 0:
            return []
        with self._lock:
            if prefix in self._cache:
                self._cache.move_to_end(prefix)
                return self._cache[prefix][:limit]
            node = self._walk(prefix)
            if node is None:
                return []
            # 每个词仅有一条树路径。优先补全，避免原样回显占用首个候选位。
            best = heapq.nsmallest(
                10, self._collect(node, prefix),
                key=lambda x: (x[0] == prefix, -x[1], len(x[0]), x[0]),
            )
            out = [(text, source) for text, _, source in best]
            self._cache[prefix] = out
            if len(self._cache) > _CACHE_LIMIT:
                self._cache.popitem(last=False)
            return out[:limit]

    def save(self, out_dir: Path) -> None:
        out_dir.mkdir(parents=True, exist_ok=True)

        def dump(node: _Node) -> dict:
            return {
                "w": round(node.weight, 3),
                "s": node.source,
                "e": node.is_word,
                "c": {ch: dump(child) for ch, child in node.children.items()},
            }

        with self._lock:
            payload = json.dumps(dump(self.root), ensure_ascii=False)
        (out_dir / TRIE_FILE).write_text(payload, encoding="utf-8")

    @classmethod
    def load(cls, out_dir: Path) -> "TrieIndex | None":
        path = Path(out_dir) / TRIE_FILE
        if not path.exists():
            return None

        def build(data: dict) -> _Node:
            node = _Node()
            node.weight = float(data.get("w", 0.0))
            node.source = data.get("s", "corpus_term")
            node.is_word = bool(data.get("e"))
            for ch, child in data.get("c", {}).items():
                node.children[ch] = build(child)
            return node

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None
        return cls(build(data))


def build_suggest_trie(
    out_dir: Path,
    terms_with_df: list[tuple[str, int]],
    title_phrases: list[tuple[str, int]],
    history_queries: list[tuple[str, int]],
    limit_terms: int = 60000,
) -> TrieIndex:
    trie = TrieIndex()
    for term, df in sorted(terms_with_df, key=lambda x: -x[1])[:limit_terms]:
        if len(term) >= 1:
            trie.insert(term, float(df), "corpus_term")
    for phrase, freq in title_phrases:
        trie.insert(phrase, float(freq) * 1.2, "title_phrase")
    for query, freq in history_queries:
        trie.insert(query, float(freq) * 5.0, "history")
    trie.save(out_dir)
    return trie
