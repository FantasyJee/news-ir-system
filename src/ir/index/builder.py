"""BSBI 分块索引构建、向量增量编码、版本化快照与独立热度快照复用。"""

from __future__ import annotations

import heapq
import json
import logging
import os
import pickle
import shutil
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import numpy as np

from ..config import Settings
from ..hotness.scorer import run_hotness_pipeline
from ..semantic.embedder import Embedder, EmbeddingUnavailable, HashEmbedder
from ..semantic.vector_store import PhraseVectorStore, VectorStore
from ..storage.repository import Repository, now_iso, ts_to_iso
from ..text.analyzer import analyze_document, normalize_for_phrase
from ..text.channel import CATEGORY_NAMES
from .inverted import (
    DocStatsTable,
    InvertedIndex,
    _read_lexicon,
    read_lexicon_entries,
    write_index_artifacts,
)
from .snapshot import read_current_version, switch_current
from .trie import build_suggest_trie
from .wildcard import build_wildcard_files

logger = logging.getLogger(__name__)
UTC8 = timezone(timedelta(hours=8))


@dataclass
class BuildResult:
    version: str
    manifest: dict[str, Any]
    doc_count: int
    embedded_count: int = 0


def cleanup_tmp_dirs(index_dir: Path) -> list[str]:
    removed: list[str] = []
    index_dir = Path(index_dir)
    if not index_dir.exists():
        return removed
    for p in index_dir.iterdir():
        if p.is_dir() and p.name.startswith("v_") and ".tmp" in p.name:
            try:
                shutil.rmtree(p)
                removed.append(p.name)
            except OSError as exc:
                logger.warning("清理半成品索引目录失败 %s：%s", p, exc)
    return removed


def _unique_version(index_dir: Path) -> str:
    base = datetime.now(UTC8).strftime("v_%Y%m%d_%H%M%S")
    version = base
    n = 1
    while (index_dir / version).exists() or (index_dir / f"{version}.tmp").exists():
        n += 1
        version = f"{base}_{n}"
    return version


def _atomic_rename_dir(src: Path, dst: Path) -> None:
    if dst.exists():
        raise FileExistsError(f"目标索引目录已存在：{dst}")
    os.rename(src, dst)


class _LineReader:
    def __init__(self, path: Path):
        self.f = open(path, "r", encoding="utf-8")
        self.buf = self._read()

    def _read(self) -> dict[str, Any] | None:
        line = self.f.readline()
        if not line:
            return None
        return json.loads(line)

    def advance(self) -> None:
        self.buf = self._read()

    def close(self) -> None:
        self.f.close()


def _count_title_phrases(counter: Counter[str], title: str) -> None:
    """统计标题 3–6 字短语频次，供冷启动自动补齐词典使用。"""

    title_clean = normalize_for_phrase(title)
    for n in range(3, 7):
        for i in range(0, max(0, len(title_clean) - n + 1)):
            counter[title_clean[i : i + n]] += 1


def _merge_blocks(block_paths: list[Path]) -> Iterator[tuple[str, dict[int, tuple[int, int]], dict[int, list[int]]]]:
    readers = [_LineReader(p) for p in block_paths]
    heap: list[tuple[str, int]] = []
    for i, r in enumerate(readers):
        if r.buf is not None:
            heap.append((r.buf["t"], i))
    heapq.heapify(heap)
    while heap:
        term, idx = heapq.heappop(heap)
        group = [idx]
        while heap and heap[0][0] == term:
            group.append(heapq.heappop(heap)[1])
        posting_map: dict[int, tuple[int, int]] = {}
        pos_map: dict[int, list[int]] = {}
        for i in group:
            obj = readers[i].buf
            if obj is None:
                continue
            for doc, tf in obj["p"].items():
                posting_map[int(doc)] = (int(tf[0]), int(tf[1]))
            for doc, positions in obj["o"].items():
                pos_map[int(doc)] = [int(p) for p in positions]
            readers[i].advance()
            if readers[i].buf is not None:
                heapq.heappush(heap, (readers[i].buf["t"], i))
        if posting_map:
            yield term, posting_map, pos_map
    for r in readers:
        r.close()


class IndexBuilder:
    def __init__(self, settings: Settings, repo: Repository, embedder: Any | None = None):
        self.settings = settings
        self.repo = repo
        self.embedder = embedder

    # ------------------------------------------------------------------
    # 全量构建 / 增量更新
    # ------------------------------------------------------------------
    def build(
        self,
        *,
        incremental: bool = False,
        skip_embeddings: bool = False,
        run_hotness: bool = True,
        version: str | None = None,
        use_hash_embedder: bool = False,
    ) -> BuildResult:
        settings = self.settings
        settings.ensure_dirs()
        cleanup_tmp_dirs(settings.index_dir)

        old_version = read_current_version(settings.index_dir)
        old_dir = settings.index_dir / old_version if old_version else None
        old_vectors = VectorStore.load(old_dir) if old_dir and old_dir.exists() else None

        # 增量模式：复用当前版本索引，仅对未入索引文章分词，再与主索引流式合并
        base_dir = old_dir if (incremental and old_dir and old_dir.is_dir()) else None
        if base_dir is not None and self.repo.count_unindexed() == 0:
            if run_hotness:
                try:
                    run_hotness_pipeline(self.repo, settings, old_vectors)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("热度计算失败（索引仍可用）：%s", exc)
            # 无新增文章时直接复用旧版本索引文件，生成仅刷新热度的新快照
            return self.create_derived_snapshot(old_version)

        version = version or _unique_version(settings.index_dir)
        tmp_dir = settings.index_dir / f"{version}.tmp"
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir)
        tmp_dir.mkdir(parents=True, exist_ok=True)

        started = time.time()
        block_paths: list[Path] = []
        stat_rows: list[dict[str, Any]] = []
        title_phrase_counter: Counter[str] = Counter()
        block_size = settings.index_block_size

        for batch in self.repo.iter_articles(
            batch_size=block_size, only_unindexed=base_dir is not None
        ):
            term_map: dict[str, dict[int, tuple[int, int]]] = {}
            pos_map: dict[str, dict[int, list[int]]] = {}
            for row in batch:
                doc_id = int(row["doc_id"])
                analysis = analyze_document(row["title"], row["body"])
                for term in analysis.title_terms:
                    entry = term_map.setdefault(term, {})
                    ttf, btf = entry.get(doc_id, (0, 0))
                    entry[doc_id] = (ttf + 1, btf)
                for term in analysis.body_terms:
                    entry = term_map.setdefault(term, {})
                    ttf, btf = entry.get(doc_id, (0, 0))
                    entry[doc_id] = (ttf, btf + 1)
                for term in set(analysis.title_positions) | set(analysis.body_positions):
                    combined = list(analysis.title_positions.get(term, []))
                    combined += [p + 1_000_000 for p in analysis.body_positions.get(term, [])]
                    pos_map.setdefault(term, {})[doc_id] = combined
                stat_rows.append(
                    {
                        "doc_id": doc_id,
                        "source_id": row["source_id"],
                        "category": row["category"],
                        "is_social": row["is_social"],
                        "published_at_estimated": row["published_at_estimated"],
                        "title_len": analysis.title_len,
                        "body_len": analysis.body_len,
                        "published_ts": row["published_ts"],
                        "hotness_score": row["hotness_score"],
                    }
                )
                if base_dir is None:
                    _count_title_phrases(title_phrase_counter, row["title"])

            block_path = tmp_dir / f"block_{len(block_paths):05d}.jsonl"
            with open(block_path, "w", encoding="utf-8") as f:
                for term in sorted(term_map):
                    obj = {
                        "t": term,
                        "p": {str(d): [v[0], v[1]] for d, v in term_map[term].items()},
                        "o": {str(d): v for d, v in pos_map.get(term, {}).items()},
                    }
                    f.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
            block_paths.append(block_path)
            logger.info("BSBI 分块完成：%d 篇（累计 %d）", len(batch), len(stat_rows))

        if base_dir is not None:
            # 主/辅合并：旧版本 doc_stats 与新增文章 doc_stats 按 doc_id 升序拼接
            base_stats = DocStatsTable.load(base_dir / "doc_stats.bin")
            new_stats = DocStatsTable.from_rows(stat_rows)
            merged_array = np.concatenate([base_stats.array, new_stats.array])
            order = np.argsort(merged_array["doc_id"], kind="stable")
            merged_array = merged_array[order]
            # 按 doc_id 去重：同一文档保留后出现（新增）记录，避免 doc_stats 出现重复行
            if len(merged_array) > 1:
                keep = np.ones(len(merged_array), dtype=bool)
                keep[:-1] = merged_array["doc_id"][:-1] != merged_array["doc_id"][1:]
                merged_array = merged_array[keep]
            doc_stats = DocStatsTable(merged_array)
            # 自动补齐词典需要全库标题短语，增量模式下单独补齐全部标题词频
            for _doc_id, title in self.repo.get_titles_since(0):
                _count_title_phrases(title_phrase_counter, title)
            term_stream = self._merge_with_base(base_dir, block_paths)
        else:
            if not stat_rows:
                # 空语料也允许生成可启动的空索引
                doc_stats = DocStatsTable.from_rows([])
            else:
                doc_stats = DocStatsTable.from_rows(stat_rows)
            term_stream = _merge_blocks(block_paths)

        artifacts = write_index_artifacts(tmp_dir, doc_stats, term_stream)
        for p in block_paths:
            try:
                p.unlink()
            except OSError:
                pass

        terms = (tmp_dir / "lexicon_terms.txt").read_text(encoding="utf-8").splitlines()
        entries = read_lexicon_entries(tmp_dir)
        term_df = {t: e.df for t, e in zip(terms, entries)}
        build_wildcard_files(tmp_dir, terms)

        title_phrases = [
            (p, c)
            for p, c in title_phrase_counter.most_common(3000)
            if c >= 2 and len(p) >= 3
        ]
        history = self.repo.get_query_logs()[:500]
        build_suggest_trie(
            tmp_dir,
            list(term_df.items()),
            title_phrases,
            history,
        )

        # ---- 向量编码 ----
        embeddings_available = False
        embedded_count = 0
        all_doc_ids = [int(d) for d in doc_stats.doc_ids]
        vector_store: VectorStore = VectorStore(
            np.zeros((0, self.settings.embedding_dim), dtype=np.float32),
            np.zeros((0,), dtype=np.int64),
        )

        def _reuse_old() -> VectorStore:
            if old_vectors is None:
                return vector_store
            indexed_ids = set(all_doc_ids)
            keep = [
                i
                for i, d in enumerate(old_vectors.doc_ids)
                if int(d) in indexed_ids
            ]
            if not keep:
                return vector_store
            return VectorStore(old_vectors.embeddings[keep], old_vectors.doc_ids[keep])

        embedder = self.embedder
        try:
            if embedder is None and use_hash_embedder:
                embedder = HashEmbedder(self.settings.embedding_dim)
            elif embedder is None:
                embedder = Embedder(settings)
            available = isinstance(embedder, HashEmbedder) or embedder.available
            if skip_embeddings:
                available = False
            if available:
                missing = [
                    doc_id
                    for doc_id in all_doc_ids
                    if old_vectors is None or old_vectors.row_of(doc_id) is None
                ]
                if missing:
                    missing_set = set(missing)
                    new_vectors: list[np.ndarray] = []
                    new_ids: list[int] = []
                    buffer_texts: list[str] = []
                    buffer_ids: list[int] = []

                    def flush() -> None:
                        if not buffer_texts:
                            return
                        vecs = embedder.encode(buffer_texts)
                        new_vectors.append(vecs)
                        new_ids.extend(buffer_ids)
                        buffer_texts.clear()
                        buffer_ids.clear()

                    for batch in self.repo.iter_articles(batch_size=256):
                        for row in batch:
                            doc_id = int(row["doc_id"])
                            if doc_id not in missing_set:
                                continue
                            buffer_texts.append(f"{row['title']}\n{row['body'][:1200]}")
                            buffer_ids.append(doc_id)
                            if len(buffer_texts) >= 256:
                                flush()
                    flush()
                    embedded_count = len(new_ids)
                    added = (
                        VectorStore(np.vstack(new_vectors), new_ids)
                        if new_vectors
                        else VectorStore(
                            np.zeros((0, self.settings.embedding_dim), dtype=np.float32), []
                        )
                    )
                    vector_store = _reuse_old().append(added.embeddings, added.doc_ids.tolist())
                else:
                    vector_store = _reuse_old()
                embeddings_available = len(vector_store) > 0
                if embeddings_available:
                    vector_store.save(tmp_dir)
            else:
                vector_store = _reuse_old()
                embeddings_available = len(vector_store) > 0
                if embeddings_available:
                    vector_store.save(tmp_dir)
        except EmbeddingUnavailable as exc:
            logger.warning("向量编码降级为复用旧向量：%s", exc)
            vector_store = _reuse_old()
            embeddings_available = len(vector_store) > 0
            if embeddings_available:
                vector_store.save(tmp_dir)
        except Exception as exc:  # noqa: BLE001
            logger.warning("向量编码失败，语义功能降级：%s", exc)

        # ---- 短语向量（相关搜索语义近邻兜底） ----
        try:
            if embeddings_available and embedder is not None and len(term_df) > 0:
                phrases = [p for p, _ in title_phrases[:2000]]
                phrases += [t for t, _ in sorted(term_df.items(), key=lambda x: -x[1])[:1500] if len(t) >= 2]
                phrases = list(dict.fromkeys(phrases))[:3000]
                if phrases:
                    old_phrases = PhraseVectorStore.load(base_dir) if base_dir is not None else None
                    if old_phrases is not None and len(old_phrases) > 0:
                        # 增量模式复用旧短语向量，仅编码新增短语
                        old_map = {t: i for i, t in enumerate(old_phrases.terms)}
                        missing = [p for p in phrases if p not in old_map]
                        new_map: dict[str, np.ndarray] = {}
                        if missing:
                            new_vecs = embedder.encode(missing)
                            new_map = {
                                p: np.asarray(v, dtype=np.float32)
                                for p, v in zip(missing, new_vecs)
                            }
                        pv = np.stack(
                            [
                                np.asarray(old_phrases.embeddings[old_map[p]], dtype=np.float32)
                                if p in old_map
                                else new_map[p]
                                for p in phrases
                            ]
                        )
                    else:
                        pv = embedder.encode(phrases)
                    PhraseVectorStore(phrases, pv).save(tmp_dir)
        except Exception as exc:  # noqa: BLE001
            logger.warning("短语向量构建失败（不影响主功能）：%s", exc)

        # ---- 五维热度与事件聚类 ----
        baseline_info: dict[str, Any] = {}
        if run_hotness and len(stat_rows) > 0:
            try:
                baseline, _scores = run_hotness_pipeline(self.repo, settings, vector_store)
                baseline_info = {
                    "mode": baseline.mode,
                    "baseline_at": baseline.baseline_iso,
                    "window_days": baseline.window_days,
                    "updated_at": baseline.updated_at,
                }
                # 将最新热度与筛选元数据写回 doc_stats.bin
                refreshed = DocStatsTable.load(tmp_dir / "doc_stats.bin")
                self._sync_doc_stats_from_db(refreshed)
                refreshed.save(tmp_dir / "doc_stats.bin")
            except Exception as exc:  # noqa: BLE001
                logger.warning("热度计算失败（索引仍可用）：%s", exc)

        manifest = self._write_manifest(
            tmp_dir,
            version,
            artifacts,
            baseline_info,
            embeddings_available=embeddings_available,
            build_seconds=round(time.time() - started, 2),
            extra={
                "incremental": base_dir is not None,
                "base_version": base_dir.name if base_dir is not None else None,
                "new_docs": len(stat_rows),
            },
        )
        _atomic_rename_dir(tmp_dir, settings.index_dir / version)
        switch_current(settings.index_dir, version)
        self.repo.mark_indexed(version)
        self._cleanup_old_versions(keep=settings.keep_index_versions)
        return BuildResult(version=version, manifest=manifest, doc_count=len(doc_stats), embedded_count=embedded_count)

    def _write_manifest(
        self,
        tmp_dir: Path,
        version: str,
        artifacts: dict[str, Any],
        baseline_info: dict[str, Any],
        *,
        embeddings_available: bool,
        build_seconds: float,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        disk_bytes = sum(p.stat().st_size for p in tmp_dir.rglob("*") if p.is_file())
        manifest = {
            "version": version,
            "created_at": now_iso(),
            "total_docs": artifacts["total_docs"],
            "max_doc_id": artifacts["max_doc_id"],
            "avgdl_title": artifacts["avgdl_title"],
            "avgdl_body": artifacts["avgdl_body"],
            "vocab_size": artifacts["vocab_size"],
            "raw_posting_bytes": artifacts["raw_posting_bytes"],
            "compressed_posting_bytes": artifacts["compressed_posting_bytes"],
            "posting_compression_ratio": artifacts["posting_compression_ratio"],
            "raw_position_bytes": artifacts["raw_position_bytes"],
            "compressed_position_bytes": artifacts["compressed_position_bytes"],
            "position_compression_ratio": artifacts["position_compression_ratio"],
            "index_disk_bytes": disk_bytes,
            "semantic_min_score": self.settings.semantic_min_score,
            "embedding_model": self.settings.embedding_model,
            "embeddings_available": embeddings_available,
            "hotness_baseline": baseline_info,
            "source_ids": artifacts["source_ids"],
            "categories": artifacts["categories"],
            "build_seconds": build_seconds,
        }
        if extra:
            manifest.update(extra)
        manifest_path = tmp_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        manifest["index_disk_bytes"] = disk_bytes + manifest_path.stat().st_size
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return manifest

    def _merge_with_base(
        self, base_dir: Path, block_paths: list[Path]
    ) -> Iterator[tuple[str, dict[int, tuple[int, int]], dict[int, list[int]]]]:
        """将旧版本主索引与新增文章辅索引按词项升序流式合并。

        旧索引倒排/位置记录按需 seek 解码后与辅索引记录合并，再统一重新编码，
        避免增量更新时对全库文章重复分词。
        """

        base = InvertedIndex(base_dir)
        new_stream = _merge_blocks(block_paths)
        pending = next(new_stream, None)
        try:
            for term in base.terms:
                while pending is not None and pending[0] < term:
                    yield pending
                    pending = next(new_stream, None)
                new_obj = None
                if pending is not None and pending[0] == term:
                    new_obj = pending
                    pending = next(new_stream, None)
                posting_map = {
                    p.doc_id: (p.title_tf, p.body_tf) for p in base.postings(term)
                }
                pos_map = base.position_map(term)
                if new_obj is not None:
                    posting_map.update(new_obj[1])
                    pos_map.update(new_obj[2])
                yield term, posting_map, pos_map
            while pending is not None:
                yield pending
                pending = next(new_stream, None)
        finally:
            base.close()

    def _cleanup_old_versions(self, keep: int = 3) -> None:
        current = read_current_version(self.settings.index_dir)
        versions = sorted(
            [
                p
                for p in self.settings.index_dir.iterdir()
                if p.is_dir() and p.name.startswith("v_") and ".tmp" not in p.name
            ],
            key=lambda p: p.name,
            reverse=True,
        )
        for p in versions[keep:]:
            if p.name == current:
                continue
            try:
                shutil.rmtree(p)
            except OSError:
                pass

    def _sync_doc_stats_from_db(self, doc_stats: DocStatsTable) -> None:
        """把数据库中的热度与筛选元数据同步进 doc_stats.bin。

        独立热度重算只重写 doc_stats.bin，因此必须从 SQLite 同步 is_social、category、
        published_ts 与 published_at_estimated，避免快照与数据库出现偏差。
        """

        rows = self.repo.db.query_all(
            "SELECT doc_id, is_social, category, published_ts, published_at_estimated,"
            " hotness_score FROM articles"
        )
        meta = {int(r["doc_id"]): r for r in rows}
        array = doc_stats.array
        default_category = CATEGORY_NAMES.index("综合")
        for i, doc_id in enumerate(doc_stats.doc_ids):
            row = meta.get(int(doc_id))
            if row is None:
                continue
            array["is_social"][i] = 1 if row["is_social"] else 0
            category = row["category"] or "综合"
            array["category_idx"][i] = (
                CATEGORY_NAMES.index(category) if category in CATEGORY_NAMES else default_category
            )
            array["published_ts"][i] = int(row["published_ts"])
            array["published_at_estimated"][i] = 1 if row["published_at_estimated"] else 0
            array["hotness_score"][i] = float(row["hotness_score"])

    # ------------------------------------------------------------------
    # 独立热度重算：复用未变更索引文件生成新快照
    # ------------------------------------------------------------------
    def create_derived_snapshot(self, base_version: str | None = None) -> BuildResult:
        settings = self.settings
        settings.ensure_dirs()
        cleanup_tmp_dirs(settings.index_dir)
        base_version = base_version or read_current_version(settings.index_dir)
        if not base_version:
            raise FileNotFoundError("当前没有可用索引版本，无法执行独立热度重算")
        base_dir = settings.index_dir / base_version
        if not base_dir.is_dir():
            raise FileNotFoundError(f"基础索引版本不存在：{base_dir}")
        version = _unique_version(settings.index_dir)
        tmp_dir = settings.index_dir / f"{version}.tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)

        for p in base_dir.iterdir():
            if p.name in {"doc_stats.bin", "manifest.json"}:
                continue
            dst = tmp_dir / p.name
            try:
                os.link(p, dst)
            except OSError:
                shutil.copy2(p, dst)

        doc_stats = DocStatsTable.load(base_dir / "doc_stats.bin")
        self._sync_doc_stats_from_db(doc_stats)
        doc_stats.save(tmp_dir / "doc_stats.bin")

        base_manifest = {}
        base_manifest_path = base_dir / "manifest.json"
        if base_manifest_path.exists():
            try:
                base_manifest = json.loads(base_manifest_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                base_manifest = {}
        baseline_mode = self.repo.get_meta("hotness_time_baseline_mode", "realtime")
        baseline_at = self.repo.get_meta("hotness_time_baseline_at")
        window_days = int(self.repo.get_meta("hotness_window_days", "7") or 7)
        updated_at = self.repo.get_meta("hotness_updated_at", now_iso())
        disk_bytes = sum(p.stat().st_size for p in tmp_dir.rglob("*") if p.is_file())
        manifest = {
            **base_manifest,
            "version": version,
            "created_at": now_iso(),
            "index_disk_bytes": disk_bytes,
            # 派生快照未重建倒排索引，构建耗时清零以免沿用基础版本数值
            "build_seconds": 0.0,
            "hotness_baseline": {
                "mode": baseline_mode,
                "baseline_at": baseline_at,
                "window_days": window_days,
                "updated_at": updated_at,
            },
            "derived_from": base_version,
            "notes": "独立热度重算快照（硬链接复用未变更索引文件）",
        }
        manifest_path = tmp_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        manifest["index_disk_bytes"] = disk_bytes + manifest_path.stat().st_size
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        _atomic_rename_dir(tmp_dir, settings.index_dir / version)
        switch_current(settings.index_dir, version)
        # 独立热度快照未重新索引正文，仅标记实际存在于本快照的文档，保全断点续建
        self.repo.mark_indexed(version, doc_ids=[int(d) for d in doc_stats.doc_ids])
        self._cleanup_old_versions(keep=settings.keep_index_versions)
        return BuildResult(
            version=version,
            manifest=manifest,
            doc_count=int(manifest.get("total_docs", len(doc_stats))),
        )
