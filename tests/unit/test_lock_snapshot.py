"""排他锁、半成品目录清理、原子 CURRENT 切换与快照重载测试。"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from ir.index.builder import cleanup_tmp_dirs
from ir.index.snapshot import EngineManager, read_current_version, switch_current
from ir.storage.lock import IngestionLock, LockBusyError


def test_ingestion_lock_is_exclusive_and_metadata_readable(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    first = IngestionLock(data_dir)
    second = IngestionLock(data_dir)
    first.acquire("full_crawl")
    assert first.held is True
    assert first.read_meta()["task_type"] == "full_crawl"
    with pytest.raises(LockBusyError) as exc:
        second.acquire("incremental")
    assert exc.value.meta["task_type"] == "full_crawl"
    first.release()
    assert first.held is False
    assert not (data_dir / ".ingestion.lock.meta.json").exists()
    second.acquire("incremental")
    second.release()


def test_lock_released_on_context_exit(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    with IngestionLock(data_dir) as lock:
        lock.acquire("build_index")
        assert lock.held
    again = IngestionLock(data_dir)
    again.acquire("build_index")
    again.release()


def test_cleanup_tmp_dirs_removes_only_half_built(tmp_path):
    index_dir = tmp_path / "index"
    index_dir.mkdir()
    stale = index_dir / "v_20260101_000000.tmp"
    stale.mkdir()
    (stale / "manifest.json").write_text("{}", encoding="utf-8")
    keep = index_dir / "v_20260101_000000"
    keep.mkdir()
    removed = cleanup_tmp_dirs(index_dir)
    assert "v_20260101_000000.tmp" in removed
    assert not stale.exists()
    assert keep.exists()


def test_current_switch_and_manager_reload(ctx):
    index_dir = ctx.settings.index_dir
    versions = sorted(
        p.name for p in index_dir.iterdir() if p.is_dir() and p.name.startswith("v_")
    )
    assert versions
    switch_current(index_dir, versions[-1])
    assert read_current_version(index_dir) == versions[-1]
    manager = EngineManager(ctx.settings)
    snapshot = manager.load_current()
    assert snapshot is not None
    assert snapshot.version == versions[-1]
    result = manager.reload()
    assert result["current_version"] == versions[-1]
    assert result["total_docs"] == 12


def test_reload_missing_current_raises(ctx):
    current = ctx.settings.current_file
    if current.exists():
        current.unlink()
    manager = EngineManager(ctx.settings)
    with pytest.raises(FileNotFoundError):
        manager.reload()
    assert manager.load_current() is None


def test_snapshot_load_rejects_corrupt_manifest_record(tmp_path):
    version_dir = tmp_path / "v_bad"
    version_dir.mkdir()
    (version_dir / "doc_stats.bin").write_bytes(b"BADMAGIC")
    from ir.index.snapshot import SearchEngineSnapshot

    with pytest.raises(Exception):
        SearchEngineSnapshot(version_dir)
