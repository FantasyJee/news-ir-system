"""FastAPI 应用工厂：静态页面、REST API、索引快照加载与可选定时增量调度。"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from ..config import Settings, get_settings
from ..crawler.runner import CrawlRunner
from ..index.builder import IndexBuilder, cleanup_tmp_dirs
from ..index.snapshot import EngineManager
from ..models import ErrorResponse
from ..qa.service import QAService
from ..search.service import SearchService
from ..semantic.embedder import Embedder
from ..storage.db import Database
from ..storage.lock import IngestionLock, LockBusyError
from ..storage.repository import Repository
from .routes import router

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).parent / "static"


def _scheduler_update(settings: Settings, manager: EngineManager) -> None:
    repo = Repository(Database(settings.db_path))
    repo.db.initialize()
    repo.ensure_sources()
    lock = IngestionLock(settings.data_dir)
    try:
        lock.acquire("scheduled_update")
    except LockBusyError:
        run_id = repo.start_run("incremental", notes="定时增量更新：锁冲突跳过")
        repo.finish_run(run_id, "skipped_locked", notes="定时增量更新：已有采集/建索引任务运行中")
        return
    try:
        cleanup_tmp_dirs(settings.index_dir)
        summary = asyncio.run(_run_scheduled_async(settings, repo, manager))
        logger.info("定时增量更新完成：%s", summary)
    except Exception:  # noqa: BLE001
        logger.exception("定时增量更新失败")
    finally:
        lock.release()


async def _run_scheduled_async(settings: Settings, repo: Repository, manager: EngineManager) -> dict[str, Any]:
    runner = CrawlRunner(settings, repo)
    try:
        summary = await runner.run(
            run_type="incremental", days=1, notes="定时增量更新"
        )
    finally:
        await runner.aclose()
    site_breakdown = {r.source_id: r.as_breakdown() for r in summary.site_results}
    try:
        builder = IndexBuilder(settings, repo)
        result = builder.build(incremental=True, run_hotness=True)
    except Exception as exc:  # noqa: BLE001
        repo.finish_run(
            summary.run_id or 0,
            "failed",
            fetched_count=summary.fetched_count,
            inserted_count=summary.inserted_count,
            duplicate_count=summary.duplicate_count,
            failed_count=summary.failed_count,
            site_breakdown=site_breakdown,
            notes=f"定时增量更新索引构建失败：{exc}",
        )
        raise
    repo.finish_run(
        summary.run_id or 0,
        summary.status if summary.status in {"completed", "partial", "failed"} else "completed",
        fetched_count=summary.fetched_count,
        inserted_count=summary.inserted_count,
        duplicate_count=summary.duplicate_count,
        failed_count=summary.failed_count,
        site_breakdown=site_breakdown,
        index_version=result.version,
        notes="定时增量更新",
    )
    try:
        manager.reload()
    except Exception:  # noqa: BLE001
        logger.warning("定时更新后索引热加载失败，将在下次请求或重启时生效", exc_info=True)
    return {"run_id": summary.run_id, "inserted": summary.inserted_count, "version": result.version}


async def _scheduler_loop(app: FastAPI) -> None:
    settings: Settings = app.state.settings
    interval = max(60.0, settings.scheduler_interval_hours * 3600.0)
    while True:
        await asyncio.sleep(interval)
        await asyncio.to_thread(_scheduler_update, settings, app.state.engine_manager)


async def _watch_index(manager: EngineManager) -> None:
    """外部定时任务在独立进程中建索引，通过 CURRENT 文件交接同一只读快照。"""
    while True:
        await asyncio.sleep(15)
        try:
            version = await asyncio.to_thread(manager.current_version)
            snapshot = manager.snapshot
            if version and (snapshot is None or version != snapshot.version):
                result = await asyncio.to_thread(manager.reload)
                logger.info("定时索引已加载：%s", result)
        except Exception:
            logger.exception("保留旧快照，稍后重试加载新索引")


def create_app(
    settings: Settings | None = None,
    *,
    embedder: Any | None = None,
    qa_client_factory: Any | None = None,
    enable_scheduler: bool = False,
) -> FastAPI:
    settings = settings or get_settings()
    settings.ensure_dirs()
    cleanup_tmp_dirs(settings.index_dir)

    repo = Repository(Database(settings.db_path))
    repo.db.initialize()
    repo.ensure_sources()

    manager = EngineManager(settings)
    try:
        manager.load_current()
    except Exception:  # noqa: BLE001
        logger.warning("启动时加载索引快照失败，检索将返回空结果提示", exc_info=True)

    if embedder is None:
        embedder = Embedder(settings)
    search_service = SearchService(repo, manager, settings, embedder)
    qa_service = QAService(settings, repo, qa_client_factory)

    async def warm_qa() -> None:
        # Load the SDK and chat resources on a worker without sending any news.
        try:
            client = await asyncio.to_thread(qa_service._client)
            try:
                await asyncio.to_thread(lambda: client.chat.completions)
            finally:
                await client.close()
        except Exception:
            logger.warning("问答客户端预热失败，首次请求时将重新尝试")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        tasks = []
        if settings.llm_configured and qa_client_factory is None:
            tasks.append(asyncio.create_task(warm_qa()))
        if enable_scheduler:
            tasks.append(asyncio.create_task(_scheduler_loop(app)))
            logger.info("已启用定时增量更新，间隔 %.1f 小时", settings.scheduler_interval_hours)
        elif settings.watch_index:
            tasks.append(asyncio.create_task(_watch_index(manager)))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(title="中文新闻信息检索系统", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.repo = repo
    app.state.engine_manager = manager
    app.state.search_service = search_service
    app.state.qa_service = qa_service
    app.state.embedder = embedder

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """统一参数校验失败响应，避免 FastAPI 默认 422 破坏接口契约。"""

        details = []
        for err in exc.errors()[:3]:
            loc = ".".join(str(p) for p in err.get("loc", ()) if p != "query")
            details.append(f"{loc or '参数'}：{err.get('msg', '校验失败')}")
        return JSONResponse(
            status_code=400,
            content=ErrorResponse(
                code="INVALID_PARAMETERS",
                message="请求参数校验失败：" + "；".join(details),
            ).model_dump(),
        )

    app.include_router(router)
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

        def _page(filename: str):
            def handler() -> FileResponse:
                return FileResponse(STATIC_DIR / filename)

            return handler

        for path, filename in (
            ("/", "index.html"),
            ("/search", "search.html"),
            ("/search.html", "search.html"),
            ("/article", "article.html"),
            ("/article.html", "article.html"),
            ("/status", "status.html"),
            ("/status.html", "status.html"),
        ):
            app.add_api_route(path, _page(filename), include_in_schema=False, methods=["GET"])
    return app


# 不在模块导入期创建应用：create_app() 会加载索引快照，
# 导入期再创建一份会造成双倍内存占用，由 `uv run ir serve` 显式调用即可。
