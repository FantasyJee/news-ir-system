"""181 daily ingestion and verified publication. The web service keeps serving its current snapshot."""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request

from ir.index.snapshot import read_current_version, switch_current
from ir.storage.lock import IngestionLock

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT.parent
LIVE = Path(os.environ["IR_DATA_DIR"]).resolve()
INDEX = (PROJECT / "data/index").resolve()
STATUS = ROOT / "management/update-status.json"
ZONE = timezone(timedelta(hours=8))
VERSIONS = re.compile(r"v_\d{8}_\d{6}(?:_\d+)?")
HOT_FIELDS = ("cluster_id", "hotness_score", "hotness_cross_score", "hotness_fresh_score",
              "hotness_burst_score", "hotness_raw_score", "hotness_local_score", "indexed_version")


def db(path):
    return contextlib.closing(sqlite3.connect(str(path), timeout=30))


def atomic_copy(src, dest):
    temp = dest.with_name(dest.name + ".upload")
    with src.open("rb") as source, temp.open("wb") as out:
        shutil.copyfileobj(source, out, 1024**2)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temp, dest)


def log(**fields):
    fields["time"] = datetime.now(ZONE).isoformat(timespec="seconds")
    message = json.dumps(fields, ensure_ascii=False)
    print(message, flush=True)
    temp = STATUS.with_suffix(".next")
    temp.write_text(message + "\n", encoding="utf-8")
    os.replace(temp, STATUS)


def prepare(work, old):
    snapshot = work / "index" / old
    shutil.copytree(INDEX / old, snapshot)
    switch_current(work / "index", old)
    (work / "models").symlink_to(PROJECT / "data/models", target_is_directory=True)
    with db(LIVE / "news.db") as live, db(work / "news.db") as staged:
        live.backup(staged)
    env = dict(os.environ, IR_DATA_DIR=str(work), HF_HUB_OFFLINE="1",
               HF_HUB_CACHE=str(PROJECT / "data/models/fastembed"))
    subprocess.run([str(PROJECT / ".venv/bin/ir"), "crawl", "--days", "2",
                    "--target-per-site", "100", "--run-type", "incremental",
                    "--timeout", "10", "--max-retries", "1", "--circuit-threshold", "8"],
                   check=True, env=env, timeout=1800)
    subprocess.run([sys.executable, str(PROJECT / "tools/build_checked.py")],
                   check=True, env=env, timeout=3600)


def validate(work, old):
    new = read_current_version(work / "index")
    if not new or not VERSIONS.fullmatch(new) or new == old:
        raise ValueError("No new version")
    src = work / "index" / new
    manifest = json.loads((src / "manifest.json").read_text())
    parent = manifest.get("derived_from") or manifest.get("base_version")
    if parent != old:
        raise ValueError("Index changed during build")
    now = time.time()
    hot = manifest["hotness_baseline"]
    if (manifest["version"] != new or hot["mode"] != "realtime"
            or not -300 <= now - datetime.fromisoformat(hot["updated_at"]).timestamp() <= 7200):
        raise RuntimeError("Missing or stale hotness results")
    import numpy as np
    with db(work / "news.db") as staged:
        ids = [r[0] for r in staged.execute("SELECT doc_id FROM articles ORDER BY doc_id")]
        latest = staged.execute("SELECT MAX(published_ts) FROM articles WHERE published_at_estimated=0").fetchone()[0]
        run = staged.execute("SELECT run_id,status,inserted_count,failed_count FROM ingestion_runs ORDER BY run_id DESC LIMIT 1").fetchone()
        if (run[1] not in ("partial", "completed") or not latest or time.time()-latest > 86400
                or latest > time.time()+300 or staged.execute("PRAGMA quick_check").fetchone()[0] != "ok"):
            raise RuntimeError("Bad crawl, stale publications or damaged database")
        if (staged.execute("SELECT COUNT(*) FROM articles WHERE indexed_version IS NOT ?", (new,)).fetchone()[0]
                or len(ids) != manifest["total_docs"] or not manifest["embeddings_available"]
                or not np.array_equal(np.sort(np.load(src/"embed_doc_ids.npy")), ids)
                or np.load(src/"embeddings.npy", mmap_mode="r").shape[0] != len(ids)
                or not staged.execute("SELECT COUNT(*) FROM event_clusters WHERE is_social=1").fetchone()[0]):
            raise RuntimeError("Incomplete index or no current hot events")
        with staged:
            staged.execute("UPDATE ingestion_runs SET index_version=?,notes=? WHERE run_id=?",
                           (new,"五站滚动更新，48 小时回溯，已校验索引、向量和热点",run[0]))
    return new, run, latest, len(ids)


def merge(db_path, incoming, old, new):
    # Only import the new articles and computed fields. Retain concurrent clicks,
    # query logs, QA history and counters on the running database.
    with db(db_path) as con:
        con.execute("ATTACH DATABASE ? AS incoming", (str(incoming),))
        with con:
            con.execute("BEGIN IMMEDIATE")
            mismatch = con.execute("""SELECT 1 FROM main.articles a LEFT JOIN incoming.articles b
                 ON a.doc_id=b.doc_id WHERE b.doc_id IS NULL OR a.url_canonical<>b.url_canonical LIMIT 1""").fetchone()
            if mismatch or read_current_version(INDEX) != old:
                raise RuntimeError("Live article IDs or index changed, refusing stale merge")
            con.execute("""INSERT INTO main.articles SELECT * FROM incoming.articles b WHERE NOT EXISTS
                          (SELECT 1 FROM main.articles a WHERE a.doc_id=b.doc_id)""")
            cols = ",".join(HOT_FIELDS)
            con.execute(f"""UPDATE main.articles AS a SET ({cols}) =
                          (SELECT {cols} FROM incoming.articles b WHERE b.doc_id=a.doc_id)""")
            con.execute("DELETE FROM main.event_clusters")
            for table in ("event_clusters", "news_sources", "system_meta"):
                con.execute(f"INSERT OR REPLACE INTO main.{table} SELECT * FROM incoming.{table}")
            con.execute("""INSERT OR IGNORE INTO main.ingestion_runs SELECT * FROM incoming.ingestion_runs""")
            if con.execute("SELECT count(*) FROM main.articles WHERE indexed_version IS NOT ?",(new,)).fetchone()[0]:
                raise RuntimeError("Unindexed articles after merge")


def publish(work, old):
    new, run, latest, n = validate(work, old)
    path = INDEX / new
    if path.exists():
        raise FileExistsError(path)
    transfer = INDEX / (new + ".upload")
    shutil.copytree(work / "index" / new, transfer)
    for src in (work / "index" / new).iterdir():
        if not src.is_file() or (transfer / src.name).stat().st_size != src.stat().st_size:
            raise ValueError("Incomplete transfer")
    (transfer / ".course-update").touch()
    os.replace(transfer, path)
    # Prepare a standalone copy without reader sessions or user query history.
    portable = work / "portable.db"
    with db(work / "news.db") as src, db(portable) as target:
        src.backup(target)
        with target:
            for table in ("qa_messages","qa_sessions","query_logs"):
                target.execute("DELETE FROM " + table)
            target.execute("UPDATE articles SET local_clicks=0,local_qa_count=0")
        target.execute("PRAGMA journal_mode=DELETE")
        target.execute("VACUUM")
    merge(LIVE / "news.db", work / "news.db", old, new)
    subprocess.run(["/usr/bin/python3", str(ROOT / "management/backup_database.py")], check=True)
    atomic_copy(portable, PROJECT / "data/news.db")
    switch_current(INDEX, new)
    # Only expire versions created here. Keep the three newest plus all original data.
    snapshots = sorted(p for p in INDEX.iterdir() if VERSIONS.fullmatch(p.name)
                       and not p.is_symlink() and (p / ".course-update").is_file())
    for previous in snapshots[:-3]:
        if previous != path and previous.resolve().parent == INDEX:
            shutil.rmtree(previous)
    return dict(version=new, articles=n, run=run[0], crawl=run[1], inserted=run[2],
                failed_pages=run[3], latest=datetime.fromtimestamp(latest,ZONE).isoformat())


def wait_for_web(version):
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(30):
        try:
            with client.open("http://192.168.2.181:18080/api/v1/status",timeout=6) as r:
                if json.load(r)["active_index_version"] == version:
                    return
        except (OSError, ValueError):
            pass
        time.sleep(4)
    raise RuntimeError("Web service has not loaded the new snapshot")


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepared", type=Path, help="Use an existing validated staging area")
    parser.add_argument("--initial", action="store_true", help="Deploy before first web service restart")
    args = parser.parse_args()
    if not (LIVE / "news.db").is_file() or (LIVE / "index").resolve() != INDEX:
        raise RuntimeError("Live storage mismatch")
    old = read_current_version(INDEX)
    if not old or not VERSIONS.fullmatch(old):
        raise RuntimeError("Missing active snapshot")
    with IngestionLock(LIVE) as lock:
        lock.acquire("incremental")
        log(stage="starting", previous=old)
        with tempfile.TemporaryDirectory(dir=LIVE.parent, prefix="news-update-") as temp:
            work = args.prepared or Path(temp)
            if not args.prepared:
                prepare(work, old)
            result = publish(work, old)
            if not args.initial:
                wait_for_web(result["version"])
            log(stage="published", **result)


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        log(stage="failed", reason=str(exc)[:400])
        raise
