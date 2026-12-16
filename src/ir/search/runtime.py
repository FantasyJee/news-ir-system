"""按索引快照隔离的候选缓存和按需排序。只缓存召回，不缓存响应和行为日志。"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from threading import Lock
from typing import Any
from weakref import WeakKeyDictionary

from .scoring import SearchHit


@dataclass
class Candidates:
    hits: list[SearchHit]
    notices: list[str]
    expanded: list[str]
    vector: Any = None
    _orders: dict[str, list[SearchHit]] = field(default_factory=dict)
    _lock: Any = field(default_factory=Lock)

    def ordered(self, index, sort: str, limit: int) -> list[SearchHit]:
        # 候选总数保持原值。只保存可翻页区间和推荐所需前 15 条。
        with self._lock:
            if sort not in self._orders:
                fields = index.sort_values

                def key(hit: SearchHit):
                    ts, hot = fields.get(hit.doc_id, (0, 0.0))
                    if sort == "time":
                        return ts, hit.score, hit.doc_id
                    if sort == "hotness":
                        return hot, hit.score, hit.doc_id
                    return hit.score, ts, hit.doc_id

                self._orders[sort] = sorted(self.hits, key=key, reverse=True)[:max(15, limit)]
            return self._orders[sort]


class RecallCache:
    """同一服务内复用翻页、切换排序的候选。弱引用不阻止旧快照释放。"""

    def __init__(self):
        self._by_snapshot = WeakKeyDictionary()
        self._lock = Lock()

    def get(self, snapshot, key: tuple) -> Candidates | None:
        with self._lock:
            entries = self._by_snapshot.get(snapshot)
            if entries and key in entries:
                entries.move_to_end(key)
                return entries[key][0]
        return None

    def put(self, snapshot, key: tuple, value: Candidates) -> None:
        if not value.hits:
            return  # 编码器短时故障等零结果不缓存
        weight = len(value.hits) + sum(len(h.matched_terms) for h in value.hits)
        if weight > 200_000:
            return
        with self._lock:
            entries = self._by_snapshot.setdefault(snapshot, OrderedDict())
            entries[key] = value, weight
            entries.move_to_end(key)
            total = sum(w for _, w in entries.values())
            while len(entries) > 128 or total > 200_000:
                _, (_, removed) = entries.popitem(last=False)
                total -= removed


class SentenceCache:
    """每个服务实例单独缓存正文句向量，保持查询和文档编码的前缀区分。"""

    def __init__(self):
        self._vectors = OrderedDict()
        self._lock = Lock()

    def scorer(self, encoder, query_vector, sentences: list[str]):
        with self._lock:
            vectors = {}
            for sentence in dict.fromkeys(sentences):
                if sentence in self._vectors:
                    self._vectors.move_to_end(sentence)
                    vectors[sentence] = self._vectors[sentence]
            missing = [s for s in dict.fromkeys(sentences) if s not in vectors]
        if missing:
            # 不持锁执行推理。单条请求中所有文档的候选句只做一次批量编码。
            batch = encoder.encode(missing)
            fresh = {s: v.copy() for s, v in zip(missing, batch, strict=True)}
            vectors.update(fresh)
            with self._lock:
                self._vectors.update(fresh)
                while len(self._vectors) > 2048:
                    self._vectors.popitem(last=False)
        scores = {s: float(v @ query_vector) for s, v in vectors.items()}
        return lambda window: [scores[s] for s in window]
