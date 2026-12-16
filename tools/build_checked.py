"""Build an isolated incremental index; never publish missing or partial vectors."""
import json
import os
from pathlib import Path

from fastembed import TextEmbedding
import numpy as np

from ir.config import Settings
from ir.index.builder import IndexBuilder
from ir.index.snapshot import SearchEngineSnapshot
from ir.semantic.embedder import Embedder
from ir.storage.db import Database
from ir.storage.repository import Repository


def build():
    settings = Settings()
    repo = Repository(Database(settings.db_path))
    encoder = Embedder(settings)
    encoder._model = TextEmbedding(
        model_name=settings.embedding_model, cache_dir=str(settings.models_dir),
        threads=4, providers=["CPUExecutionProvider"], cuda=False,
    )
    print("build", repo.count_articles(), repo.count_unindexed(), flush=True)
    result = IndexBuilder(settings, repo, embedder=encoder).build(incremental=True, run_hotness=True)
    snap = SearchEngineSnapshot(settings.index_dir / result.version)
    try:
        if (snap.total_docs != repo.count_articles() or snap.vectors is None
                or len(snap.vectors) != snap.total_docs
                or not np.array_equal(np.sort(snap.vectors.doc_ids), snap.inverted.doc_stats.doc_ids)
                or not np.isfinite(snap.vectors.embeddings).all()
                or snap.wildcard is None or snap.trie is None
                or not result.manifest.get("hotness_baseline")):
            raise RuntimeError("incomplete snapshot, publication cancelled")
        print(json.dumps({"version": result.version, "articles": snap.total_docs,
              "indexed": len(snap.vectors), "added": result.embedded_count,
              "baseline": result.manifest.get("hotness_baseline")}), flush=True)
        return result
    finally:
        snap.close()


if __name__ == "__main__":
    build()
