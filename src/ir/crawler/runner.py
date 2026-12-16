"""5 站并发全量/增量采集调度器与 news_sources / ingestion_runs 状态记录。"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..config import Settings
from ..storage.repository import Repository, now_iso
from ..text.analyzer import analyze_document
from ..text.channel import SOURCE_NAMES
from .base import BaseSiteCrawler, Candidate, CircuitOpenError, PoliteHttpClient
from .dedup import DedupChecker, canonicalize_url
from .sites.cctv import CctvCrawler
from .sites.chinanews import ChinanewsCrawler
from .sites.netease import NeteaseCrawler
from .sites.sina import SinaCrawler
from .sites.thepaper import ThepaperCrawler

logger = logging.getLogger(__name__)

CRAWLER_CLASSES: dict[str, type[BaseSiteCrawler]] = {
    "chinanews": ChinanewsCrawler,
    "thepaper": ThepaperCrawler,
    "sina": SinaCrawler,
    "cctv": CctvCrawler,
    "netease": NeteaseCrawler,
}


@dataclass
class SiteResult:
    source_id: str
    source_name: str
    fetched: int = 0
    inserted: int = 0
    duplicate: int = 0
    failed: int = 0
    status: str = "ok"
    error: str | None = None
    last_published_ts: int | None = None

    def as_breakdown(self) -> dict[str, Any]:
        return {
            "source_name": self.source_name,
            "fetched": self.fetched,
            "inserted": self.inserted,
            "duplicate": self.duplicate,
            "failed": self.failed,
            "status": self.status,
            "error": self.error,
        }


@dataclass
class IngestionSummary:
    run_id: int | None
    run_type: str
    status: str
    fetched_count: int = 0
    inserted_count: int = 0
    duplicate_count: int = 0
    failed_count: int = 0
    duration_sec: float = 0.0
    site_results: list[SiteResult] = field(default_factory=list)
    index_version: str | None = None


class CrawlRunner:
    def __init__(self, settings: Settings, repo: Repository, client: PoliteHttpClient | None = None):
        self.settings = settings
        self.repo = repo
        self.client = client or PoliteHttpClient(settings)

    async def aclose(self) -> None:
        await self.client.aclose()

    async def run(
        self,
        *,
        sites: Iterable[str] | None = None,
        target_per_site: int | None = None,
        days: int | None = None,
        run_type: str = "full_crawl",
        notes: str | None = None,
    ) -> IngestionSummary:
        self.settings.ensure_dirs()
        self.repo.ensure_sources()
        selected = list(sites) if sites else list(CRAWLER_CLASSES)
        selected = [s for s in selected if s in CRAWLER_CLASSES]
        target = target_per_site or self.settings.crawl_target_per_site
        days = days or self.settings.crawl_days
        # 预先在主线程完成分词器初始化，避免线程池首并发解析时重复加载词典
        analyze_document("采集预热", "采集预热文本，用于初始化中文分词器。")
        started = time.perf_counter()
        run_id = self.repo.start_run(run_type, notes=notes)
        logger.info("开始采集任务 #%s（%s），站点：%s", run_id, run_type, ",".join(selected))

        results = await asyncio.gather(
            *[
                self._crawl_site(site_id, target_per_site=target, days=days)
                for site_id in selected
            ],
            return_exceptions=True,
        )
        site_results: list[SiteResult] = []
        for site_id, result in zip(selected, results):
            if isinstance(result, SiteResult):
                site_results.append(result)
            else:
                logger.exception("站点采集异常 %s：%s", site_id, result)
                site_results.append(
                    SiteResult(
                        source_id=site_id,
                        source_name=SOURCE_NAMES.get(site_id, site_id),
                        status="failed",
                        error=str(result),
                    )
                )

        fetched = sum(r.fetched for r in site_results)
        inserted = sum(r.inserted for r in site_results)
        duplicate = sum(r.duplicate for r in site_results)
        failed = sum(r.failed for r in site_results)
        # 熔断站点不计入可用站点：全部站点熔断时整次任务必须判为 failed
        ok_sites = sum(1 for r in site_results if r.status in {"ok", "partial"})
        has_error = (
            any(r.status in {"failed", "circuit_open"} for r in site_results)
            or failed > 0
        )
        if ok_sites == 0 and site_results:
            status = "failed"
        elif has_error:
            status = "partial"
        else:
            # 零报错且全部命中去重的增量更新属于正常完成
            status = "completed"

        duration = round(time.perf_counter() - started, 2)
        self.repo.finish_run(
            run_id,
            status,
            fetched_count=fetched,
            inserted_count=inserted,
            duplicate_count=duplicate,
            failed_count=failed,
            site_breakdown={r.source_id: r.as_breakdown() for r in site_results},
            duration_sec=duration,
        )
        return IngestionSummary(
            run_id=run_id,
            run_type=run_type,
            status=status,
            fetched_count=fetched,
            inserted_count=inserted,
            duplicate_count=duplicate,
            failed_count=failed,
            duration_sec=duration,
            site_results=site_results,
        )

    async def _crawl_site(self, site_id: str, *, target_per_site: int, days: int) -> SiteResult:
        crawler_cls = CRAWLER_CLASSES[site_id]
        crawler = crawler_cls(self.settings, self.client)
        result = SiteResult(source_id=site_id, source_name=crawler.source_name)
        checkpoint = DedupChecker(self.repo, site_id, window_days=30)
        pending: list[dict[str, Any]] = []
        batch: list[Candidate] = []
        circuit = False

        def flush_pending() -> None:
            if not pending:
                return
            inserted = self.repo.insert_articles(pending)
            if len(inserted) < len(pending):
                result.duplicate += len(pending) - len(inserted)
                result.inserted -= len(pending) - len(inserted)
            pending.clear()

        async def process_batch() -> bool:
            """并发抓取当前批次；返回是否触发单站熔断。"""

            if not batch:
                return False
            drafts = await asyncio.gather(
                *(crawler.fetch_article(c) for c in batch),
                return_exceptions=True,
            )
            for draft in drafts:
                result.fetched += 1
                if isinstance(draft, CircuitOpenError):
                    batch.clear()
                    return True
                if isinstance(draft, Exception) or draft is None:
                    result.failed += 1
                    continue
                valid, _reason = crawler.validate(draft)
                if not valid:
                    result.failed += 1
                    continue
                if checkpoint.is_duplicate(draft.url_canonical, draft.content_simhash):
                    result.duplicate += 1
                    continue
                checkpoint.add(draft.url_canonical, draft.content_simhash)
                pending.append(draft.to_record())
                result.inserted += 1
                result.last_published_ts = max(
                    result.last_published_ts or 0, draft.published_ts
                )
                if len(pending) >= 20:
                    flush_pending()
            batch.clear()
            return False

        try:
            async for candidate in crawler.iter_candidates(days):
                if result.inserted >= target_per_site:
                    break
                canonical = canonicalize_url(candidate.url)
                if canonical and canonical in checkpoint.urls:
                    result.duplicate += 1
                    continue
                batch.append(candidate)
                if len(batch) >= self.settings.crawl_concurrency:
                    if await process_batch():
                        circuit = True
                        break
            # 候选迭代结束后冲刷末尾不足并发数的候选批次，避免漏采
            if batch and not circuit:
                if await process_batch():
                    circuit = True
            flush_pending()
            result.status = "circuit_open" if circuit else "ok"
        except CircuitOpenError as exc:
            result.status = "circuit_open"
            result.error = str(exc)
            if pending:
                try:
                    flush_pending()
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001
            logger.exception("站点 %s 采集失败：%s", site_id, exc)
            result.status = "failed"
            result.error = str(exc)
            if pending:
                try:
                    flush_pending()
                except Exception:  # noqa: BLE001
                    pass

        article_count = self.repo.count_by_source(site_id)
        self.repo.update_source_status(
            site_id,
            last_status=result.status,
            last_crawled_at=now_iso(),
            last_published_ts=result.last_published_ts,
            consecutive_failures=self.client.failures(site_id),
            last_error=result.error,
            article_count=article_count,
        )
        return result
