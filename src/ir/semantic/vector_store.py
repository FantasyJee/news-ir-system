"""基于 NumPy 归一化矩阵的本地向量存储、增量追加与精确余弦 Top-K 检索。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np


class VectorStore:
    def __init__(self, embeddings: np.ndarray, doc_ids: np.ndarray | list[int]):
        emb = np.asarray(embeddings, dtype=np.float32)
        if emb.ndim == 1:
            emb = emb.reshape(1, -1)
        self.embeddings = emb
        self.doc_ids = np.asarray(doc_ids, dtype=np.int64)
        self._row_of = {int(d): i for i, d in enumerate(self.doc_ids)}

    def __len__(self) -> int:
        return int(self.embeddings.shape[0])

    @property
    def dim(self) -> int:
        return int(self.embeddings.shape[1]) if self.embeddings.ndim == 2 else 0

    def row_of(self, doc_id: int) -> int | None:
        return self._row_of.get(int(doc_id))

    def vector_of(self, doc_id: int) -> np.ndarray | None:
        i = self.row_of(doc_id)
        return None if i is None else self.embeddings[i]

    def save(self, out_dir: Path) -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        np.save(out_dir / "embeddings.npy", self.embeddings)
        np.save(out_dir / "embed_doc_ids.npy", self.doc_ids)

    @classmethod
    def load(cls, out_dir: Path) -> "VectorStore | None":
        emb_path = Path(out_dir) / "embeddings.npy"
        ids_path = Path(out_dir) / "embed_doc_ids.npy"
        if not emb_path.exists() or not ids_path.exists():
            return None
        emb = np.load(emb_path, allow_pickle=False)
        ids = np.load(ids_path, allow_pickle=False)
        if emb.shape[0] != ids.shape[0]:
            raise ValueError("向量矩阵与 doc_id 映射数量不一致")
        return cls(emb, ids)

    def append(self, embeddings: np.ndarray, doc_ids: list[int]) -> "VectorStore":
        new_emb = np.asarray(embeddings, dtype=np.float32)
        if len(doc_ids) == 0:
            return self
        if self.embeddings.size == 0:
            merged = new_emb
        else:
            merged = np.vstack([self.embeddings, new_emb])
        merged_ids = np.concatenate([self.doc_ids, np.asarray(doc_ids, dtype=np.int64)])
        return VectorStore(merged, merged_ids)

    def search(
        self,
        query_vector: np.ndarray,
        *,
        top_k: int = 200,
        min_score: float = 0.0,
        allowed_rows: np.ndarray | None = None,
    ) -> list[tuple[int, float]]:
        """精确余弦相似度检索，返回 [(doc_id, score)] 按分数降序。"""

        if len(self) == 0 or top_k <= 0:
            return []
        q = np.asarray(query_vector, dtype=np.float32).reshape(-1)
        if q.shape[0] != self.dim:
            raise ValueError("查询向量维度与索引向量维度不一致")
        if allowed_rows is not None and not allowed_rows.any():
            return []
        # 先在连续矩阵上做一次点积，再筛分数，避免筛选时复制整个向量子矩阵。
        values = self.embeddings @ q
        ids = self.doc_ids
        valid = values >= min_score
        if allowed_rows is not None:
            valid &= allowed_rows
        candidates = np.flatnonzero(valid)
        if not len(candidates):
            return []
        if len(candidates) > top_k:
            # 分界线相同余弦分数时按 doc_id 降序选入，避免 argpartition 随机截断。
            scores = values[candidates]
            boundary = np.partition(scores, -top_k)[-top_k]
            better = candidates[scores > boundary]
            tied = candidates[scores == boundary]
            if len(tied) > top_k - len(better):
                tied = tied[np.argsort(-ids[tied])[:top_k - len(better)]]
            candidates = np.concatenate((better, tied))
        order = candidates[np.lexsort((-ids[candidates], -values[candidates]))]
        out: list[tuple[int, float]] = []
        for i in order:
            score = float(values[i])
            if score < min_score:
                continue
            out.append((int(ids[i]), score))
        return out


class PhraseVectorStore:
    """高频短语向量表，用于相关搜索的“语义近邻词”兜底。"""

    def __init__(self, terms: list[str], embeddings: np.ndarray):
        self.terms = terms
        self.embeddings = np.asarray(embeddings, dtype=np.float32)
        if self.embeddings.ndim == 1 and len(terms):
            self.embeddings = self.embeddings.reshape(1, -1)

    def __len__(self) -> int:
        return len(self.terms)

    def save(self, out_dir: Path) -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        np.save(out_dir / "phrase_vectors.npy", self.embeddings)
        (out_dir / "phrase_terms.json").write_text(
            json.dumps(self.terms, ensure_ascii=False), encoding="utf-8"
        )

    @classmethod
    def load(cls, out_dir: Path) -> "PhraseVectorStore | None":
        base = Path(out_dir)
        vec_path = base / "phrase_vectors.npy"
        term_path = base / "phrase_terms.json"
        if not vec_path.exists() or not term_path.exists():
            return None
        try:
            terms = json.loads(term_path.read_text(encoding="utf-8"))
            emb = np.load(vec_path, allow_pickle=False)
        except Exception:  # noqa: BLE001
            return None
        if len(terms) != len(emb):
            return None
        return cls(terms, emb)

    def nearest(self, query_vector: np.ndarray, k: int = 8) -> list[tuple[str, float]]:
        if len(self) == 0:
            return []
        scores = self.embeddings @ np.asarray(query_vector, dtype=np.float32).reshape(-1)
        k = min(k, len(scores))
        idx = np.argpartition(-scores, k - 1)[:k] if k < len(scores) else np.arange(len(scores))
        order = idx[np.argsort(-scores[idx], kind="stable")]
        return [(self.terms[int(i)], float(scores[int(i)])) for i in order]
