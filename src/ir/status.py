"""系统状态概览聚合（供 GET /api/v1/status 与 ir stats 共用）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import Settings
from .index.snapshot import EngineManager, read_current_version
from .models import (
    AcceptanceStatus,
    HotnessBaselineInfo,
    IngestionRunSummary,
    SiteCount,
    SystemStatus,
)
from .storage.repository import Repository, now_iso


def _run_summary(row: dict[str, Any]) -> IngestionRunSummary:
    return IngestionRunSummary(
        run_id=int(row["run_id"]),
        run_type=row["run_type"],
        status=row["status"],
        started_at=row["started_at"],
        finished_at=row.get("finished_at"),
        duration_sec=row.get("duration_sec"),
        fetched_count=int(row.get("fetched_count") or 0),
        inserted_count=int(row.get("inserted_count") or 0),
        duplicate_count=int(row.get("duplicate_count") or 0),
        failed_count=int(row.get("failed_count") or 0),
        index_version=row.get("index_version"),
        notes=row.get("notes"),
    )


def _manifest_from_disk(settings: Settings) -> dict[str, Any]:
    version = read_current_version(settings.index_dir)
    if not version:
        return {}
    path = settings.index_dir / version / "manifest.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data.setdefault("version", version)
        return data
    except Exception:  # noqa: BLE001
        return {"version": version}


def build_status(
    repo: Repository,
    settings: Settings,
    manager: EngineManager | None = None,
    *,
    recent_runs_limit: int = 10,
) -> SystemStatus:
    stats = repo.corpus_stats()
    site_counts_raw = stats["site_counts"]
    sites = [
        SiteCount(
            source_id=s["source_id"],
            source_name=s["source_name"],
            count=int(s["count"] or 0),
            last_crawled_at=s.get("last_crawled_at"),
            last_status=s.get("last_status") or "idle",
            consecutive_failures=int(s.get("consecutive_failures") or 0),
        )
        for s in site_counts_raw
    ]
    active_sites = sum(1 for s in sites if s.count > 0)
    total = int(stats["total_articles"])
    rate = float(stats["published_time_valid_rate"])
    acceptance = AcceptanceStatus(
        meets_min_sites=active_sites >= 4,
        meets_min_articles=total > 30000,
        meets_time_valid_rate=rate >= 0.95,
        all_passed=(active_sites >= 4 and total > 30000 and rate >= 0.95),
    )

    meta = repo.get_meta_many(
        [
            "hotness_time_baseline_mode",
            "hotness_time_baseline_at",
            "hotness_window_days",
            "hotness_updated_at",
        ]
    )
    baseline = HotnessBaselineInfo(
        mode=meta.get("hotness_time_baseline_mode", "realtime"),  # type: ignore[arg-type]
        baseline_at=meta.get("hotness_time_baseline_at"),
        window_days=int(meta.get("hotness_window_days", "7") or 7),
        updated_at=meta.get("hotness_updated_at"),
    )

    snapshot = manager.snapshot if manager is not None else None
    if snapshot is not None:
        version = snapshot.version
        vocab_size = snapshot.vocab_size
        disk_bytes = snapshot.disk_bytes
        manifest = snapshot.manifest
    else:
        manifest = _manifest_from_disk(settings)
        version = manifest.get("version") if manifest else None
        vocab_size = int(manifest.get("vocab_size") or 0) if manifest else 0
        disk_bytes = int(manifest.get("index_disk_bytes") or 0) if manifest else 0
    compression_ratio = float(manifest.get("posting_compression_ratio") or 0.0) if manifest else 0.0

    recent = [_run_summary(r) for r in repo.recent_runs(limit=max(10, recent_runs_limit))]
    last_crawl = repo.last_crawl_run()
    _ = now_iso()
    return SystemStatus(
        total_articles=total,
        social_articles=int(stats["social_articles"]),
        active_site_count=active_sites,
        site_counts=sites,
        published_time_valid_rate=round(rate, 4),
        acceptance=acceptance,
        hotness_baseline=baseline,
        active_index_version=version,
        vocab_size=vocab_size,
        index_disk_bytes=disk_bytes,
        index_compression_ratio=compression_ratio,
        llm_configured=settings.llm_configured,
        multi_rag_enabled=settings.enable_multi_doc_qa,
        last_crawl_run=_run_summary(last_crawl) if last_crawl else None,
        recent_runs=recent,
    )
