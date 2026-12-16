"""测试共享夹具：临时数据目录、小型语料、索引与服务。"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("IR_DATA_DIR", "/tmp/ir_pytest_default")

from ir.config import Settings  # noqa: E402
from ir.crawler.dedup import canonicalize_url, simhash64  # noqa: E402
from ir.index.builder import IndexBuilder  # noqa: E402
from ir.index.snapshot import EngineManager  # noqa: E402
from ir.search.service import SearchService  # noqa: E402
from ir.semantic.embedder import HashEmbedder  # noqa: E402
from ir.storage.db import Database  # noqa: E402
from ir.storage.repository import Repository  # noqa: E402
from ir.text.analyzer import analyze_document  # noqa: E402
from ir.text.channel import classify_channel  # noqa: E402

UTC8 = timezone(timedelta(hours=8))

CORPUS = [
    ("chinanews", "中新网", "社会", "成都大运会开幕式举行", "成都大运会开幕式今晚举行，现场观众热情高涨。大运会开幕式展示了城市形象。", "社会"),
    ("sina", "新浪新闻", "社会", "成都大运会开幕式隆重举行", "成都大运会开幕式隆重举行，多个代表团入场。大运会开幕式吸引众多观众。", "社会"),
    ("thepaper", "澎湃新闻", "社会", "成都大运会志愿者服务获赞", "成都大运会志愿者在赛场内外提供服务，获得观众称赞。大运会志愿者成为城市名片。", "社会"),
    ("cctv", "央视网", "科技", "人工智能大模型推动产业升级", "人工智能大模型正在推动制造业升级。大模型技术在多个行业落地，提升生产效率。", "科技"),
    ("netease", "网易新闻", "科技", "人工智能大模型技术进展", "人工智能大模型技术持续进展，多家企业发布新版本。大模型应用场景不断扩展。", "科技"),
    ("sina", "新浪新闻", "财经", "新能源汽车销量创新高", "新能源汽车销量创新高，市场渗透率持续提升。新能源汽车产业链保持增长。", "财经"),
    ("chinanews", "中新网", "国际", "国际油价震荡上行", "国际油价震荡上行，市场关注供应变化。油价波动影响物流成本。", "国际"),
    ("cctv", "央视网", "社会", "全国多地迎来降温天气", "全国多地迎来降温天气，气象部门发布提醒。降温天气影响出行，请注意保暖。", "社会"),
    ("thepaper", "澎湃新闻", "社会", "城市地铁新线路开通", "城市地铁新线路今日开通，沿线居民出行更加便利。地铁新线路设置多个换乘站。", "社会"),
    ("netease", "网易新闻", "科技", "量子计算研究取得进展", "量子计算研究取得新进展，科研团队完成实验验证。量子计算仍处早期阶段。", "科技"),
    ("chinanews", "中新网", "社会", "教育医疗改革新举措", "教育医疗改革推出新举措，覆盖多个城市。改革聚焦教育和医疗资源配置。", "社会"),
    ("sina", "新浪新闻", "体育", "体育赛事精彩瞬间", "体育赛事精彩瞬间回顾，运动员表现亮眼。体育赛事吸引大量观众关注。体育产业持续发展。", "体育"),
]


@dataclass
class Context:
    settings: Settings
    repo: Repository
    manager: EngineManager
    service: SearchService
    doc_ids: list[int]
    snapshot: Any
    embedder: HashEmbedder


def _make_records(now_ts: int) -> list[dict[str, Any]]:
    records = []
    for i, (sid, sname, category, title, body, channel) in enumerate(CORPUS):
        published = now_ts - i * 6 * 3600
        dt = datetime.fromtimestamp(published, UTC8)
        analysis = analyze_document(title, body)
        info = classify_channel(channel)
        records.append(
            {
                "url": f"https://example.com/{sid}/article-{i}",
                "url_canonical": canonicalize_url(f"https://example.com/{sid}/article-{i}"),
                "source_id": sid,
                "source_name": sname,
                "title": title,
                "body": body,
                "category": category,
                "raw_channel": channel,
                "is_social": info.is_social,
                "published_at": dt.isoformat(timespec="seconds"),
                "published_ts": published,
                "published_at_estimated": 1 if i == 7 else 0,
                "crawled_at": dt.isoformat(timespec="seconds"),
                "crawled_ts": published,
                "content_simhash": simhash64(f"{title}\n{body}"),
                "raw_views": 1000 + i * 137,
                "raw_comments": 20 + i,
                "raw_likes": None,
                "raw_shares": None,
                "title_len": analysis.title_len,
                "body_len": analysis.body_len,
            }
        )
    return records


def _build_context(tmp_path: Path, *, llm_key: str = "") -> Context:
    settings = Settings(
        ir_data_dir=tmp_path / "data",
        llm_api_key=llm_key,
        enable_multi_doc_qa=False,
        semantic_min_score=0.05,
        similar_min_score=0.55,
        hotness_min_social_events=1,
        index_block_size=3,
    )
    settings.ensure_dirs()
    db = Database(settings.db_path)
    db.initialize()
    repo = Repository(db)
    repo.ensure_sources()
    now_ts = int(time.time())
    repo.insert_articles(_make_records(now_ts))
    doc_ids = [
        int(r["doc_id"])
        for r in repo.db.query_all("SELECT doc_id FROM articles ORDER BY doc_id")
    ]
    embedder = HashEmbedder(settings.embedding_dim)
    builder = IndexBuilder(settings, repo, embedder=embedder)
    builder.build(run_hotness=True)
    manager = EngineManager(settings)
    manager.load_current()
    service = SearchService(repo, manager, settings, embedder)
    return Context(
        settings=settings,
        repo=repo,
        manager=manager,
        service=service,
        doc_ids=doc_ids,
        snapshot=manager.snapshot,
        embedder=embedder,
    )


@pytest.fixture()
def ctx(tmp_path: Path) -> Context:
    return _build_context(tmp_path)


@pytest.fixture()
def empty_ctx(tmp_path: Path) -> Context:
    settings = Settings(ir_data_dir=tmp_path / "empty", semantic_min_score=0.05)
    settings.ensure_dirs()
    db = Database(settings.db_path)
    db.initialize()
    repo = Repository(db)
    repo.ensure_sources()
    builder = IndexBuilder(settings, repo, embedder=HashEmbedder(settings.embedding_dim))
    builder.build(run_hotness=False)
    manager = EngineManager(settings)
    manager.load_current()
    return Context(
        settings=settings,
        repo=repo,
        manager=manager,
        service=SearchService(repo, manager, settings, HashEmbedder(settings.embedding_dim)),
        doc_ids=[],
        snapshot=manager.snapshot,
        embedder=HashEmbedder(settings.embedding_dim),
    )
