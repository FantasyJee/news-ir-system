"""Compare first-pass and repeat requests on an isolated copy of the live DB.

Run from the project root with PYTHONPATH=src. No external QA API is used.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import tempfile
import time
from pathlib import Path

from fastembed import TextEmbedding
from ir.config import Settings
from ir.eval.benchmark import evaluate, load_qrels, load_queries, run_latency_suite, _percentile
from ir.index.snapshot import EngineManager
from ir.search.service import SearchService
from ir.semantic.embedder import Embedder
from ir.storage.db import Database
from ir.storage.repository import Repository
from ir.text.analyzer import tokenize


def run(settings: Settings, scratch: Path, repeat: int) -> dict:
    # Benchmarks update query counts. Use an independent, consistent copy.
    db_path = scratch / "bench.db"
    with sqlite3.connect(settings.db_path.as_uri() + "?mode=ro", uri=True) as old:
        with sqlite3.connect(db_path) as new:
            old.backup(new)
    old.close()
    new.close()
    db = Database(db_path)
    repo = Repository(db)
    manager = EngineManager(settings)
    snap = manager.load_current()
    if snap is None or snap.vectors is None:
        raise RuntimeError("需要完整索引和离线语义模型")
    encoder = Embedder(settings)
    encoder._model = TextEmbedding(model_name=settings.embedding_model,
                                   cache_dir=str(settings.models_dir), threads=2,
                                   providers=["CPUExecutionProvider"], cuda=False)
    service = SearchService(repo, manager, settings, encoder)
    queries = load_queries(settings.eval_dir / "queries.json")
    qrels = load_qrels(settings.eval_dir / "qrels.json")
    tokenize("检索预热")
    encoder.encode(["检索预热"], is_query=True)
    print("ready", snap.version, snap.total_docs, flush=True)
    result = evaluate(service, queries, qrels)
    if any("error" in r for r in result["details"]) or result["evaluated_queries"] != len(queries):
        raise RuntimeError("存在未成功评测的查询，请检查索引和标注")
    result.update(version=snap.version, total_docs=snap.total_docs, first_pass={})
    for mode in ("keyword", "wildcard", "semantic"):
        rows = [r for r in result["details"] if r["mode"] == mode and r["scorer"] != "vsm"]
        times = [r["latency_ms"] for r in rows]
        if not times:
            continue
        result["first_pass"][mode] = dict(n=len(times), p50_ms=_percentile(times, 50),
                                          p95_ms=_percentile(times, 95), max_ms=max(times))
    print(result["overall_precision_at_5"], result["first_pass"], flush=True)
    result["repeat"] = [run_latency_suite(service, queries) for _ in range(repeat)]
    print(result["repeat"][-1], flush=True)
    snap.close()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    with tempfile.TemporaryDirectory() as tmp:
        report = run(Settings(), Path(tmp), args.repeat)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
