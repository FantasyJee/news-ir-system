"""统一只读检索引擎快照与线程安全内存原子切换管理器。"""

from __future__ import annotations

import gc
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

from ..config import Settings
from ..semantic.vector_store import PhraseVectorStore, VectorStore
from .inverted import InvertedIndex
from .trie import TrieIndex
from .wildcard import WildcardIndex

logger = logging.getLogger(__name__)

CURRENT_FILE = "CURRENT"


def read_current_version(index_dir: Path) -> str | None:
    current = Path(index_dir) / CURRENT_FILE
    if not current.exists():
        return None
    try:
        value = current.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def switch_current(index_dir: Path, version: str) -> None:
    index_dir = Path(index_dir)
    index_dir.mkdir(parents=True, exist_ok=True)
    tmp = index_dir / f"CURRENT.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(version)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, index_dir / CURRENT_FILE)


class SearchEngineSnapshot:
    """一个不可变索引版本的内存只读视图。"""

    def __init__(self, version_dir: Path):
        self.version_dir = Path(version_dir)
        self.version = self.version_dir.name
        manifest_path = self.version_dir / "manifest.json"
        self.manifest: dict[str, Any] = {}
        if manifest_path.exists():
            try:
                self.manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                self.manifest = {}
        self.inverted = InvertedIndex(self.version_dir)
        self.wildcard = WildcardIndex.load(self.version_dir)
        self.trie = TrieIndex.load(self.version_dir)
        self.vectors = VectorStore.load(self.version_dir)
        self.phrases = PhraseVectorStore.load(self.version_dir)
        if not self.manifest:
            self.manifest = {
                "version": self.version,
                "total_docs": self.inverted.total_docs,
                "vocab_size": self.inverted.vocab_size,
            }
        self.disk_bytes = self._disk_usage()
        self.closed = False

    def _disk_usage(self) -> int:
        total = 0
        for p in self.version_dir.rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        return total

    @property
    def total_docs(self) -> int:
        return self.inverted.total_docs

    @property
    def vocab_size(self) -> int:
        return self.inverted.vocab_size

    def close(self) -> None:
        if not self.closed:
            self.inverted.close()
            self.closed = True


class EngineManager:
    """线程安全快照管理器：加载新版本校验成功后单次引用替换。"""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._snapshot: SearchEngineSnapshot | None = None
        self._lock = threading.RLock()
        self._load_error: str | None = None

    @property
    def snapshot(self) -> SearchEngineSnapshot | None:
        return self._snapshot

    @property
    def load_error(self) -> str | None:
        return self._load_error

    def current_version(self) -> str | None:
        return read_current_version(self.settings.index_dir)

    def load_current(self) -> SearchEngineSnapshot | None:
        version = self.current_version()
        if not version:
            return None
        return self.load_version(version)

    def load_version(self, version: str) -> SearchEngineSnapshot:
        path = self.settings.index_dir / version
        if not path.is_dir():
            raise FileNotFoundError(f"索引版本目录不存在：{path}")
        snapshot = SearchEngineSnapshot(path)
        # 大词典反序列化会积累一代临时对象。初次启动时先完成回收，避免首批
        # 检索请求承担整代扫描成本；在线热切换不主动触发全进程回收。
        if self._snapshot is None and snapshot.vocab_size >= 100_000:
            gc.collect()
        with self._lock:
            self._snapshot = snapshot
            self._load_error = None
        return snapshot

    def reload(self) -> dict[str, Any]:
        version = self.current_version()
        if not version:
            raise FileNotFoundError("当前没有可用索引版本（data/index/CURRENT 不存在）")
        with self._lock:
            previous = self._snapshot.version if self._snapshot else None
        snapshot = SearchEngineSnapshot(self.settings.index_dir / version)
        with self._lock:
            old = self._snapshot
            self._snapshot = snapshot
            self._load_error = None
        # 旧快照保留引用以免影响正在处理的请求，由 GC 在请求结束后回收
        _ = old
        return {
            "previous_version": previous,
            "current_version": snapshot.version,
            "total_docs": snapshot.total_docs,
        }
