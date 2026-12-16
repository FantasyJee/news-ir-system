"""内存只读倒排索引视图、定长紧凑 doc_stats 与胜者表访问（课程第 6、9 讲）。"""

from __future__ import annotations

import math
import struct
import threading
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

import numpy as np

from ..text.channel import CATEGORY_NAMES, SOURCE_NAMES
from .compression import (
    DocPositions,
    Posting,
    compression_ratio,
    decode_positions,
    decode_postings,
    encode_positions,
    encode_postings,
)

DOC_STATS_MAGIC = b"IRDOCST1"
LEXICON_MAGIC = b"IRLEXIC1"
SOURCE_IDS = tuple(SOURCE_NAMES.keys())

DOC_STATS_DTYPE = np.dtype(
    [
        ("doc_id", "<i8"),
        ("source_idx", "<i4"),
        ("category_idx", "<i4"),
        ("is_social", "<i1"),
        ("published_at_estimated", "<i1"),
        ("title_len", "<i4"),
        ("body_len", "<i4"),
        ("vsm_norm", "<f4"),
        ("published_ts", "<i8"),
        ("hotness_score", "<f4"),
    ]
)


@dataclass(frozen=True, slots=True)
class TermEntry:
    df: int
    posting_offset: int
    posting_len: int
    pos_offset: int
    pos_len: int
    champion_offset: int
    champion_len: int


class _PackedLexicon(Mapping[str, TermEntry]):
    """直接保留磁盘定长记录，按需解包，避免创建数十万个常驻 Python 对象。"""

    record = struct.Struct("<7q")

    def __init__(self, terms: list[str], path: Path):
        self._blob = path.read_bytes()
        if len(self._blob) < 12 or self._blob[:8] != LEXICON_MAGIC:
            raise ValueError(f"lexicon.bin 格式错误：{path}")
        count, = struct.unpack_from("<I", self._blob, 8)
        if count != len(terms) or len(self._blob) != 12 + count * self.record.size:
            raise ValueError("词典词项数与词典记录数不一致")
        self._offsets = {t: 12 + i * self.record.size for i, t in enumerate(terms)}

    def __len__(self):
        return len(self._offsets)

    def __iter__(self):
        return iter(self._offsets)

    def __getitem__(self, term: str) -> TermEntry:
        return TermEntry(*self.record.unpack_from(self._blob, self._offsets[term]))

    def df(self, term: str) -> int:
        offset = self._offsets.get(term)
        return struct.unpack_from("<q", self._blob, offset)[0] if offset is not None else 0


class DocStatsTable:
    """定长紧凑文档统计表，支持 O(1) 内存读取与布尔掩码筛选。"""

    def __init__(self, array: np.ndarray):
        self.array = array
        self._index: dict[int, int] = {int(d): i for i, d in enumerate(array["doc_id"])}

    @classmethod
    def from_rows(cls, rows: Iterable[Any], vsm_norms: np.ndarray | None = None) -> "DocStatsTable":
        rows = list(rows)
        arr = np.zeros(len(rows), dtype=DOC_STATS_DTYPE)
        for i, row in enumerate(rows):
            arr["doc_id"][i] = int(row["doc_id"])
            sid = row["source_id"]
            arr["source_idx"][i] = SOURCE_IDS.index(sid) if sid in SOURCE_IDS else -1
            cat = row["category"] if "category" in row.keys() else "综合"
            arr["category_idx"][i] = (
                CATEGORY_NAMES.index(cat) if cat in CATEGORY_NAMES else CATEGORY_NAMES.index("综合")
            )
            arr["is_social"][i] = 1 if row["is_social"] else 0
            arr["published_at_estimated"][i] = 1 if row["published_at_estimated"] else 0
            arr["title_len"][i] = int(row["title_len"])
            arr["body_len"][i] = int(row["body_len"])
            arr["published_ts"][i] = int(row["published_ts"])
            arr["hotness_score"][i] = float(row["hotness_score"] if "hotness_score" in row.keys() else 0.0)
        if vsm_norms is not None:
            arr["vsm_norm"] = vsm_norms.astype("<f4")
        return cls(arr)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            f.write(DOC_STATS_MAGIC)
            f.write(struct.pack("<II", len(self.array), DOC_STATS_DTYPE.itemsize))
            f.write(self.array.tobytes())

    @classmethod
    def load(cls, path: Path) -> "DocStatsTable":
        with open(path, "rb") as f:
            magic = f.read(8)
            if magic != DOC_STATS_MAGIC:
                raise ValueError(f"doc_stats.bin 格式错误：{path}")
            count, item_size = struct.unpack("<II", f.read(8))
            if item_size != DOC_STATS_DTYPE.itemsize:
                raise ValueError("doc_stats.bin 记录长度不匹配")
            array = np.frombuffer(f.read(count * item_size), dtype=DOC_STATS_DTYPE).copy()
        return cls(array)

    def __len__(self) -> int:
        return len(self.array)

    @property
    def doc_ids(self) -> np.ndarray:
        return self.array["doc_id"]

    @property
    def published_ts(self) -> np.ndarray:
        return self.array["published_ts"]

    @property
    def hotness(self) -> np.ndarray:
        return self.array["hotness_score"]

    @property
    def title_len(self) -> np.ndarray:
        return self.array["title_len"]

    @property
    def body_len(self) -> np.ndarray:
        return self.array["body_len"]

    @property
    def is_social(self) -> np.ndarray:
        return self.array["is_social"]

    @property
    def estimated(self) -> np.ndarray:
        return self.array["published_at_estimated"]

    @property
    def source_idx(self) -> np.ndarray:
        return self.array["source_idx"]

    @property
    def category_idx(self) -> np.ndarray:
        return self.array["category_idx"]

    @property
    def vsm_norm(self) -> np.ndarray:
        return self.array["vsm_norm"]

    def index_of(self, doc_id: int) -> int | None:
        return self._index.get(int(doc_id))

    def row(self, doc_id: int) -> np.void | None:
        i = self.index_of(doc_id)
        return None if i is None else self.array[i]

    def avgdl(self) -> tuple[float, float]:
        if len(self) == 0:
            return 0.0, 0.0
        return float(self.title_len.mean()), float(self.body_len.mean())

    def filter_mask(
        self,
        *,
        source_indices: set[int] | None = None,
        category_index: int | None = None,
        social_only: bool = False,
        min_ts: int | None = None,
        max_ts: int | None = None,
    ) -> np.ndarray:
        mask = np.ones(len(self), dtype=bool)
        if source_indices:
            mask &= np.isin(self.source_idx, list(source_indices))
        if category_index is not None:
            mask &= self.category_idx == category_index
        if social_only:
            mask &= self.is_social == 1
        if min_ts is not None:
            mask &= self.published_ts >= min_ts
        if max_ts is not None:
            mask &= self.published_ts <= max_ts
        return mask


# ---------------------------------------------------------------------------
# 索引文件写入
# ---------------------------------------------------------------------------
def _write_lexicon(path: Path, entries: list[TermEntry]) -> None:
    with open(path, "wb") as f:
        f.write(LEXICON_MAGIC)
        f.write(struct.pack("<I", len(entries)))
        for e in entries:
            f.write(
                struct.pack(
                    "<7q",
                    e.df,
                    e.posting_offset,
                    e.posting_len,
                    e.pos_offset,
                    e.pos_len,
                    e.champion_offset,
                    e.champion_len,
                )
            )


def read_lexicon_entries(version_dir: Path) -> list[TermEntry]:
    return _read_lexicon(Path(version_dir) / "lexicon.bin")


def _read_lexicon(path: Path) -> list[TermEntry]:
    with open(path, "rb") as f:
        if f.read(8) != LEXICON_MAGIC:
            raise ValueError(f"lexicon.bin 格式错误：{path}")
        (count,) = struct.unpack("<I", f.read(4))
        entries = []
        for _ in range(count):
            values = struct.unpack("<7q", f.read(56))
            entries.append(TermEntry(*values))
    return entries


def write_index_artifacts(
    out_dir: Path,
    doc_stats: DocStatsTable,
    term_stream: Iterator[tuple[str, dict[int, tuple[int, int]], dict[int, list[int]]]],
    *,
    champion_df_threshold: int = 500,
    champion_size: int = 500,
) -> dict[str, Any]:
    """按词项升序流式写入倒排、位置、胜者表与词典，并计算 VSM 范数。"""

    out_dir.mkdir(parents=True, exist_ok=True)
    n_docs = len(doc_stats)
    doc_id_to_index = doc_stats._index
    vsm_sq = np.zeros(n_docs, dtype=np.float64)
    entries: list[TermEntry] = []
    terms: list[str] = []
    raw_posting_bytes = 0
    compressed_posting_bytes = 0
    raw_position_bytes = 0
    compressed_position_bytes = 0
    avg_title, avg_body = doc_stats.avgdl()
    avg_title = max(avg_title, 1e-6)
    avg_body = max(avg_body, 1e-6)

    def _champion_weight(p: Posting) -> float:
        """单项 BM25F 权重：标题域 3.0、正文域 1.0，并做域长度归一化。"""

        row = doc_stats.row(p.doc_id)
        if row is None:
            return 0.0
        t_norm = 0.5 + 0.5 * (float(row["title_len"]) / avg_title)
        b_norm = 0.25 + 0.75 * (float(row["body_len"]) / avg_body)
        tf_weighted = (
            3.0 * p.title_tf / max(t_norm, 1e-6) + p.body_tf / max(b_norm, 1e-6)
        )
        return tf_weighted * (1.5 + 1.0) / (tf_weighted + 1.5)

    with (
        open(out_dir / "postings.vb", "wb") as postings_f,
        open(out_dir / "positions.vb", "wb") as positions_f,
        open(out_dir / "champions.bin", "wb") as champions_f,
    ):
        for term, posting_map, position_map in term_stream:
            pairs = [
                Posting(doc_id, int(tfs[0]), int(tfs[1]))
                for doc_id, tfs in sorted(posting_map.items())
            ]
            if not pairs:
                continue
            df = len(pairs)
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5)) if n_docs else 0.0

            blob, raw = encode_postings(pairs)
            p_offset = postings_f.tell()
            postings_f.write(blob)
            p_len = len(blob)
            raw_posting_bytes += raw
            compressed_posting_bytes += p_len

            pos_entries = [
                DocPositions(doc_id, tuple(sorted(set(position_map.get(doc_id, [])))))
                for doc_id in sorted(position_map)
            ]
            pos_blob, raw_pos = encode_positions(pos_entries)
            pos_offset = positions_f.tell()
            positions_f.write(pos_blob)
            pos_len = len(pos_blob)
            raw_position_bytes += raw_pos
            compressed_position_bytes += pos_len

            champ_offset = champions_f.tell()
            champ_len = 0
            if df > champion_df_threshold:
                ranked = sorted(
                    pairs,
                    key=lambda p: (_champion_weight(p), -p.doc_id),
                    reverse=True,
                )[:champion_size]
                champ_ids = np.array([p.doc_id for p in ranked], dtype="<u4")
                champ_data = champ_ids.tobytes()
                champions_f.write(champ_data)
                champ_len = len(champ_data)

            # VSM 文档范数：tf 采用 1 + log(tf)，标题域权重 3.0
            for p in pairs:
                idx = doc_id_to_index.get(p.doc_id)
                if idx is None:
                    continue
                t_weight = 3.0 * (1.0 + math.log(p.title_tf)) if p.title_tf > 0 else 0.0
                b_weight = 1.0 * (1.0 + math.log(p.body_tf)) if p.body_tf > 0 else 0.0
                w = idf * (t_weight + b_weight)
                vsm_sq[idx] += w * w

            entries.append(TermEntry(df, p_offset, p_len, pos_offset, pos_len, champ_offset, champ_len))
            terms.append(term)

    (out_dir / "lexicon_terms.txt").write_text("\n".join(terms), encoding="utf-8")
    _write_lexicon(out_dir / "lexicon.bin", entries)

    doc_stats.array["vsm_norm"] = np.sqrt(vsm_sq).astype("<f4")
    doc_stats.save(out_dir / "doc_stats.bin")

    avg_title, avg_body = doc_stats.avgdl()
    return {
        "vocab_size": len(entries),
        "total_docs": n_docs,
        "max_doc_id": int(doc_stats.doc_ids.max()) if n_docs else 0,
        "avgdl_title": round(avg_title, 4),
        "avgdl_body": round(avg_body, 4),
        "raw_posting_bytes": raw_posting_bytes,
        "compressed_posting_bytes": compressed_posting_bytes,
        "posting_compression_ratio": compression_ratio(raw_posting_bytes, compressed_posting_bytes),
        "raw_position_bytes": raw_position_bytes,
        "compressed_position_bytes": compressed_position_bytes,
        "position_compression_ratio": compression_ratio(raw_position_bytes, compressed_position_bytes),
        "source_ids": list(SOURCE_IDS),
        "categories": list(CATEGORY_NAMES),
    }


# ---------------------------------------------------------------------------
# 只读索引
# ---------------------------------------------------------------------------
class InvertedIndex:
    """内存只读倒排索引视图（含胜者表与位置表按需 seek 读取）。"""

    def __init__(self, version_dir: Path):
        self.version_dir = Path(version_dir)
        self.doc_stats = DocStatsTable.load(self.version_dir / "doc_stats.bin")
        terms = (self.version_dir / "lexicon_terms.txt").read_text(encoding="utf-8").splitlines()
        self.terms = terms
        self.lexicon = _PackedLexicon(terms, self.version_dir / "lexicon.bin")
        self._postings_file = open(self.version_dir / "postings.vb", "rb")
        self._positions_file = open(self.version_dir / "positions.vb", "rb")
        self._champions_file = open(self.version_dir / "champions.bin", "rb")
        # 网络盘随机 seek 的开销远大于解码。小索引顺序预读，超预算仍按需读取。
        self._posting_blob = (
            self._postings_file.read()
            if (self.version_dir / "postings.vb").stat().st_size <= 48 * 1024**2 else None
        )
        self._cached_postings = self._cached_positions = 0
        self._posting_cache: OrderedDict[str, list[Posting]] = OrderedDict()
        self._position_cache: OrderedDict[str, list[DocPositions]] = OrderedDict()
        self._cache_limit = 2048
        # 多线程同时检索时共享文件句柄的 seek/read 与 LRU 缓存需加锁保护
        self._io_lock = threading.Lock()
        avg_title, avg_body = self.doc_stats.avgdl()
        self.avgdl_title = avg_title
        self.avgdl_body = avg_body
        # 预先转为 Python 标量，避免每次对全部命中逐字段读取结构化数组。
        stats = self.doc_stats
        self.sort_values = dict(zip(stats.doc_ids.tolist(),
                                    zip(stats.published_ts.tolist(), stats.hotness.tolist())))

    @property
    def total_docs(self) -> int:
        return len(self.doc_stats)

    @property
    def vocab_size(self) -> int:
        return len(self.lexicon)

    def close(self) -> None:
        for f in (self._postings_file, self._positions_file, self._champions_file):
            try:
                f.close()
            except Exception:  # noqa: BLE001
                pass

    def df(self, term: str) -> int:
        return self.lexicon.df(term)

    def postings(self, term: str) -> list[Posting]:
        key = term
        with self._io_lock:
            if key in self._posting_cache:
                self._posting_cache.move_to_end(key)
                return self._posting_cache[key]
            entry = self.lexicon.get(term)
            if entry is None:
                return []
            if self._posting_blob is None:
                self._postings_file.seek(entry.posting_offset)
                blob = self._postings_file.read(entry.posting_len)
            else:
                blob = self._posting_blob[entry.posting_offset:entry.posting_offset + entry.posting_len]
            postings = decode_postings(blob)
            self._posting_cache[key] = postings
            self._cached_postings += len(postings)
            while len(self._posting_cache) > self._cache_limit or self._cached_postings > 500_000:
                _, evicted = self._posting_cache.popitem(last=False)
                self._cached_postings -= len(evicted)
            return postings

    def positions(self, term: str) -> list[DocPositions]:
        key = term
        with self._io_lock:
            if key in self._position_cache:
                self._position_cache.move_to_end(key)
                return self._position_cache[key]
            entry = self.lexicon.get(term)
            if entry is None:
                return []
            self._positions_file.seek(entry.pos_offset)
            blob = self._positions_file.read(entry.pos_len)
            entries = decode_positions(blob)
            self._position_cache[key] = entries
            self._cached_positions += entry.pos_len
            while len(self._position_cache) > self._cache_limit or self._cached_positions > 2_000_000:
                evicted, _ = self._position_cache.popitem(last=False)
                self._cached_positions -= self.lexicon[evicted].pos_len
            return entries

    def position_map(self, term: str) -> dict[int, tuple[int, ...]]:
        return {e.doc_id: e.positions for e in self.positions(term)}

    def champion_ids(self, term: str) -> list[int]:
        entry = self.lexicon.get(term)
        if entry is None or entry.champion_len == 0:
            return []
        with self._io_lock:
            self._champions_file.seek(entry.champion_offset)
            data = self._champions_file.read(entry.champion_len)
        return np.frombuffer(data, dtype="<u4").astype(int).tolist()

    def posting_docs(self, term: str) -> list[int]:
        return [p.doc_id for p in self.postings(term)]

    def iter_terms(self) -> Iterator[str]:
        return iter(self.terms)

    def match_prefix(self, prefix: str, limit: int = 50) -> list[str]:
        """词典前缀匹配（利用排序词项列表 + 二分查找）。"""

        import bisect

        i = bisect.bisect_left(self.terms, prefix)
        out: list[str] = []
        while i < len(self.terms) and self.terms[i].startswith(prefix):
            out.append(self.terms[i])
            i += 1
            if len(out) >= limit:
                break
        return out
