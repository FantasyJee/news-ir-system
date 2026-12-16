"""跨平台（Linux / macOS / Windows）排他文件锁。

基于 ``filelock`` 实现，持锁任务元数据写入伴生 JSON 文件，
便于冲突方在不读取被锁字节的情况下安全获知当前运行任务。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout


class LockBusyError(RuntimeError):
    """锁已被其他任务占用。"""

    def __init__(self, meta: dict[str, Any] | None):
        self.meta = meta or {}
        task = self.meta.get("task_type", "unknown")
        pid = self.meta.get("pid", "unknown")
        started = self.meta.get("started_at", "unknown")
        super().__init__(
            f"已有任务正在运行（任务类型={task}，进程={pid}，开始时间={started}），"
            "请等待其完成后再试。"
        )


class IngestionLock:
    """排他锁上下文管理器。"""

    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / ".ingestion.lock"
        self.meta_path = self.data_dir / ".ingestion.lock.meta.json"
        self._lock = FileLock(str(self.path), timeout=0)
        self._held = False

    @property
    def held(self) -> bool:
        return self._held

    def acquire(self, task_type: str, extra: dict[str, Any] | None = None) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._lock.acquire(timeout=0)
        except Timeout as exc:
            raise LockBusyError(self.read_meta()) from exc
        self._held = True
        meta = {
            "pid": os.getpid(),
            "task_type": task_type,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        if extra:
            meta.update(extra)
        self._write_meta(meta)

    def _write_meta(self, meta: dict[str, Any]) -> None:
        tmp = self.meta_path.with_suffix(f".meta.tmp.{os.getpid()}")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.meta_path)

    def read_meta(self) -> dict[str, Any] | None:
        try:
            return json.loads(self.meta_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return None

    def release(self) -> None:
        if not self._held:
            return
        try:
            if self.meta_path.exists():
                self.meta_path.unlink()
        except OSError:
            pass
        try:
            self._lock.release()
        finally:
            self._held = False

    def __enter__(self) -> "IngestionLock":
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()
