"""`uv run ir` 命令行入口：采集、更新、建索引、热度重算、启动服务、状态与评测。"""

from __future__ import annotations

import asyncio
import json
import math
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

import httpx
import typer

from .config import Settings, get_settings
from .crawler.runner import CrawlRunner
from .eval.benchmark import (
    build_markdown,
    evaluate,
    export_pool,
    load_qrels,
    load_queries,
    load_report_inputs,
    pool_stats,
    run_latency_suite,
    run_qa_benchmark,
    summarize_manual_checks,
)
from .hotness.scorer import run_hotness_pipeline
from .index.builder import IndexBuilder, cleanup_tmp_dirs
from .index.snapshot import EngineManager, read_current_version
from .search.service import SearchService
from .semantic.embedder import Embedder
from .semantic.vector_store import VectorStore
from .status import build_status
from .storage.db import Database
from .storage.lock import IngestionLock, LockBusyError
from .storage.repository import Repository

app = typer.Typer(no_args_is_help=True, add_completion=False, help="中文新闻信息检索系统命令行工具")

UTC8_HOURS = 8


def _repo(settings: Settings) -> Repository:
    settings.ensure_dirs()
    repo = Repository(Database(settings.db_path))
    repo.db.initialize()
    repo.ensure_sources()
    return repo


@contextmanager
def _locked(
    settings: Settings,
    task_type: str,
    repo: Repository | None = None,
    run_type: str | None = None,
) -> Iterator[None]:
    lock = IngestionLock(settings.data_dir)
    try:
        lock.acquire(task_type)
    except LockBusyError as exc:
        if repo is not None:
            # 抢锁冲突也要留痕，便于在状态页与运行记录中复查
            try:
                run_id = repo.start_run(run_type or task_type, notes="抢锁冲突，已跳过本次任务")
                repo.finish_run(run_id, "skipped_locked", notes=str(exc))
            except Exception:  # noqa: BLE001
                pass
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc
    try:
        yield
    finally:
        lock.release()


def _notify_server(url: str | None) -> None:
    if not url:
        return
    parsed = urlsplit(url)
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        typer.secho(f"跳过通知非本机地址：{url}", fg=typer.colors.YELLOW, err=True)
        return
    endpoint = url.rstrip("/") + "/api/v1/admin/reload-index"
    try:
        response = httpx.post(endpoint, timeout=10.0)
        response.raise_for_status()
        typer.echo(f"已通知服务热加载新索引：{response.json().get('current_version')}")
    except Exception as exc:  # noqa: BLE001
        typer.secho(f"索引已切换，但通知服务热加载失败（可重启服务）：{exc}", fg=typer.colors.YELLOW, err=True)


def _print_summary(title: str, payload: dict[str, Any]) -> None:
    typer.echo(f"== {title} ==")
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))


def _parse_sites(value: str) -> list[str] | None:
    """解析 --sites 参数；``all`` 或留空表示全部站点。"""

    tokens = [s.strip() for s in (value or "").split(",") if s.strip()]
    if not tokens or any(t.lower() == "all" for t in tokens):
        return None
    return tokens


# ---------------------------------------------------------------------------
@app.command()
def crawl(
    sites: str = typer.Option("", "--sites", help="逗号分隔站点 ID；留空或 all 表示全部 5 站"),
    target_per_site: int = typer.Option(0, "--target-per-site", help="每站目标新增文章数，0 表示使用配置"),
    days: int = typer.Option(0, "--days", help="回溯天数，0 表示使用配置"),
    run_type: str = typer.Option("full_crawl", "--run-type", help="full_crawl 或 incremental"),
    concurrency: int = typer.Option(0, "--concurrency", help="单站并发上限，默认读取配置（4）"),
    min_interval: float = typer.Option(0.0, "--min-interval", help="同站请求最小间隔秒数，默认读取配置（0.3）"),
    timeout: float = typer.Option(0.0, "--timeout", help="单请求超时秒数，默认读取配置（15）"),
    max_retries: int = typer.Option(-1, "--max-retries", help="指数退避最大重试次数，默认读取配置（2）"),
    circuit_threshold: int = typer.Option(0, "--circuit-threshold", help="单站连续失败熔断阈值，默认读取配置（20）"),
) -> None:
    """执行多站并发采集（只写 SQLite，不重建索引）。"""

    overrides: dict[str, Any] = {}
    if concurrency > 0:
        overrides["crawl_concurrency"] = concurrency
    if min_interval > 0:
        overrides["crawl_min_interval"] = min_interval
    if timeout > 0:
        overrides["crawl_timeout"] = timeout
    if max_retries >= 0:
        overrides["crawl_max_retries"] = max_retries
    if circuit_threshold > 0:
        overrides["crawl_circuit_threshold"] = circuit_threshold
    settings = get_settings().model_copy(update=overrides) if overrides else get_settings()
    repo = _repo(settings)
    site_list = _parse_sites(sites)

    async def _run() -> Any:
        runner = CrawlRunner(settings, repo)
        try:
            return await runner.run(
                sites=site_list,
                target_per_site=target_per_site or None,
                days=days or None,
                run_type=run_type,
            )
        finally:
            await runner.aclose()

    with _locked(settings, run_type, repo, run_type):
        summary = asyncio.run(_run())
    payload = {
        "run_id": summary.run_id,
        "status": summary.status,
        "fetched_count": summary.fetched_count,
        "inserted_count": summary.inserted_count,
        "duplicate_count": summary.duplicate_count,
        "failed_count": summary.failed_count,
        "duration_sec": summary.duration_sec,
        "sites": {r.source_id: r.as_breakdown() for r in summary.site_results},
    }
    _print_summary("采集完成", payload)
    if summary.status == "failed":
        raise typer.Exit(code=1)


@app.command()
def update(
    sites: str = typer.Option("", "--sites", help="逗号分隔站点 ID；留空或 all 表示全部 5 站"),
    lookback_hours: int = typer.Option(24, "--lookback-hours", help="增量回溯小时数"),
    target_per_site: int = typer.Option(0, "--target-per-site", help="每站目标新增文章数"),
    skip_embeddings: bool = typer.Option(False, "--skip-embeddings", help="跳过新增向量编码"),
    notify_server: str = typer.Option("", "--notify-server", help="本机服务地址，如 http://127.0.0.1:8000"),
) -> None:
    """增量采集 + 增量向量编码 + 新快照原子切换。"""

    settings = get_settings()
    repo = _repo(settings)
    site_list = _parse_sites(sites)
    days = max(1, math.ceil(lookback_hours / 24))
    with _locked(settings, "incremental", repo, "incremental"):
        cleanup_tmp_dirs(settings.index_dir)

        async def _crawl() -> Any:
            runner = CrawlRunner(settings, repo)
            try:
                return await runner.run(
                    sites=site_list,
                    target_per_site=target_per_site or None,
                    days=days,
                    run_type="incremental",
                    notes=f"增量回溯 {lookback_hours} 小时",
                )
            finally:
                await runner.aclose()

        summary = asyncio.run(_crawl())
        builder = IndexBuilder(settings, repo)
        try:
            result = builder.build(
                incremental=True, skip_embeddings=skip_embeddings, run_hotness=True
            )
        except Exception as exc:  # noqa: BLE001
            repo.finish_run(
                summary.run_id or 0,
                "failed",
                fetched_count=summary.fetched_count,
                inserted_count=summary.inserted_count,
                duplicate_count=summary.duplicate_count,
                failed_count=summary.failed_count,
                site_breakdown={r.source_id: r.as_breakdown() for r in summary.site_results},
                notes=f"索引构建失败：{exc}",
            )
            typer.secho(f"索引构建失败：{exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc
        repo.finish_run(
            summary.run_id or 0,
            summary.status if summary.status in {"completed", "partial", "failed"} else "completed",
            fetched_count=summary.fetched_count,
            inserted_count=summary.inserted_count,
            duplicate_count=summary.duplicate_count,
            failed_count=summary.failed_count,
            site_breakdown={r.source_id: r.as_breakdown() for r in summary.site_results},
            index_version=result.version,
            notes=f"增量回溯 {lookback_hours} 小时",
        )
    _notify_server(notify_server)
    payload = {
        "run_id": summary.run_id,
        "status": summary.status,
        "inserted_count": summary.inserted_count,
        "duplicate_count": summary.duplicate_count,
        "index_version": result.version,
        "total_docs": result.doc_count,
        "embedded_count": result.embedded_count,
        "duration_sec": round(summary.duration_sec + result.manifest.get("build_seconds", 0), 2),
    }
    _print_summary("增量更新完成", payload)
    if summary.status == "failed":
        raise typer.Exit(code=1)


@app.command("build-index")
def build_index(
    skip_embeddings: bool = typer.Option(False, "--skip-embeddings", help="跳过向量编码（语义与相似功能降级）"),
    skip_hotness: bool = typer.Option(False, "--skip-hotness", help="跳过事件聚类与热度计算"),
    block_size: int = typer.Option(0, "--block-size", help="BSBI 分块大小，默认读取配置（5000）"),
    batch_size: int = typer.Option(0, "--batch-size", help="向量编码批大小，默认读取配置（64）"),
    notify_server: str = typer.Option("", "--notify-server", help="本机服务地址"),
) -> None:
    """全量重建倒排、通配符、Trie、向量与热度，并原子切换 CURRENT。"""

    overrides: dict[str, Any] = {}
    if block_size > 0:
        overrides["index_block_size"] = block_size
    if batch_size > 0:
        overrides["embed_batch_size"] = batch_size
    settings = get_settings().model_copy(update=overrides) if overrides else get_settings()
    repo = _repo(settings)
    with _locked(settings, "build_index", repo, "reindex"):
        cleanup_tmp_dirs(settings.index_dir)
        run_id = repo.start_run("reindex", notes="全量索引重建")
        builder = IndexBuilder(settings, repo)
        try:
            result = builder.build(
                skip_embeddings=skip_embeddings, run_hotness=not skip_hotness
            )
        except Exception as exc:  # noqa: BLE001
            repo.finish_run(run_id, "failed", notes=f"索引构建失败：{exc}")
            typer.secho(f"索引构建失败：{exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc
        repo.finish_run(run_id, "completed", index_version=result.version)
    _notify_server(notify_server)
    _print_summary(
        "索引构建完成",
        {
            "version": result.version,
            "total_docs": result.doc_count,
            "embedded_count": result.embedded_count,
            "manifest": result.manifest,
        },
    )


@app.command("recompute-hotness")
def recompute_hotness(
    notify_server: str = typer.Option("", "--notify-server", help="本机服务地址"),
) -> None:
    """独立重算事件聚类与五维热度，生成复用旧索引文件的独立快照。"""

    settings = get_settings()
    repo = _repo(settings)
    with _locked(settings, "recompute_hotness", repo, "reindex"):
        current = read_current_version(settings.index_dir)
        if not current:
            typer.secho("当前没有可用索引，请先运行 uv run ir build-index", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1)
        vectors = VectorStore.load(settings.index_dir / current)
        run_id = repo.start_run("reindex", notes="独立热度重算")
        try:
            baseline, scores = run_hotness_pipeline(repo, settings, vectors)
            builder = IndexBuilder(settings, repo)
            result = builder.create_derived_snapshot(current)
        except Exception as exc:  # noqa: BLE001
            repo.finish_run(run_id, "failed", notes=f"独立热度重算失败：{exc}")
            typer.secho(f"独立热度重算失败：{exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=1) from exc
        repo.finish_run(run_id, "completed", index_version=result.version, notes="独立热度重算")
    _notify_server(notify_server)
    _print_summary(
        "热度重算完成",
        {
            "version": result.version,
            "baseline_mode": baseline.mode,
            "baseline_at": baseline.baseline_iso,
            "window_days": baseline.window_days,
            "scored_docs": len(scores),
        },
    )


@app.command()
def serve(
    host: str = typer.Option("", "--host", help="监听地址，默认读取配置"),
    port: int = typer.Option(0, "--port", help="监听端口，默认读取配置"),
    enable_scheduler: bool = typer.Option(False, "--enable-scheduler", help="启用定时增量更新"),
    update_interval_hours: float = typer.Option(0.0, "--update-interval-hours", help="定时增量更新间隔小时数，默认读取配置（6）"),
) -> None:
    """启动 Web 服务（API + 四个页面）。"""

    import uvicorn

    from .web.app import create_app

    settings = (
        get_settings().model_copy(update={"scheduler_interval_hours": update_interval_hours})
        if update_interval_hours > 0
        else get_settings()
    )
    uvicorn.run(
        create_app(settings, enable_scheduler=enable_scheduler),
        host=host or settings.serve_host,
        port=port or settings.serve_port,
    )


@app.command()
def stats(
    json_output: bool = typer.Option(False, "--json", help="以 JSON 输出契约统计字段"),
    recent_runs: int = typer.Option(10, "--recent-runs", help="输出最近运行记录条数（不少于 10 条）"),
) -> None:
    """打印本地语料、索引、站点与验收状态。"""

    settings = get_settings()
    repo = _repo(settings)
    manager = EngineManager(settings)
    try:
        manager.load_current()
    except Exception:  # noqa: BLE001
        pass
    status = build_status(repo, settings, manager, recent_runs_limit=max(10, recent_runs))
    if status.total_articles == 0 and not status.active_index_version:
        typer.secho(
            "本地暂无采集数据与索引，请先运行 `uv run ir crawl` 与 `uv run ir build-index`。",
            fg=typer.colors.YELLOW,
            err=True,
        )
        raise typer.Exit(code=2)

    if json_output:
        payload = {
            "total_articles": status.total_articles,
            "social_articles": status.social_articles,
            "active_site_count": status.active_site_count,
            "site_counts": [s.model_dump(mode="json") for s in status.site_counts],
            "acceptance": status.acceptance.model_dump(mode="json"),
            "completeness": repo.completeness(),
            "hotness_baseline": status.hotness_baseline.model_dump(mode="json"),
            "index": {
                "active_version": status.active_index_version,
                "vocab_size": status.vocab_size,
                "disk_bytes": status.index_disk_bytes,
                "compression_ratio": status.index_compression_ratio,
            },
            "last_crawl_run": (
                status.last_crawl_run.model_dump(mode="json")
                if status.last_crawl_run
                else None
            ),
            "recent_runs": [r.model_dump(mode="json") for r in status.recent_runs],
            "llm_configured": status.llm_configured,
            "multi_rag_enabled": status.multi_rag_enabled,
        }
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    def mark(ok: bool) -> str:
        return "达标" if ok else "未达标"

    completeness = repo.completeness()
    typer.echo("== 语料与索引统计 ==")
    typer.echo(
        f"文章总数：{status.total_articles}（社会新闻 {status.social_articles} 篇）"
        f" · 活跃站点：{status.active_site_count}"
    )
    for site in status.site_counts:
        typer.echo(
            f"  - {site.source_name}（{site.source_id}）：{site.count} 篇"
            f" · 最近状态 {site.last_status} · 连续失败 {site.consecutive_failures}"
        )
    typer.echo(
        f"验收：站点≥4 {mark(status.acceptance.meets_min_sites)}"
        f" · 总数>30000 {mark(status.acceptance.meets_min_articles)}"
        f" · 发布时间有效率≥95% {mark(status.acceptance.meets_time_valid_rate)}"
        f" · 综合 {mark(status.acceptance.all_passed)}"
    )
    typer.echo(
        "完整率：标题 {:.2%} · 正文 {:.2%} · 来源 {:.2%} · 链接 {:.2%} · 发布时间有效 {:.2%}".format(
            completeness["title_rate"],
            completeness["body_rate"],
            completeness["source_rate"],
            completeness["url_rate"],
            completeness["published_time_valid_rate"],
        )
    )
    baseline = status.hotness_baseline
    typer.echo(
        f"热点时间基准：{baseline.mode}"
        f" · {baseline.baseline_at or '—'} · 近 {baseline.window_days} 天"
    )
    typer.echo(
        f"索引：版本 {status.active_index_version or '尚未构建'}"
        f" · 词表 {status.vocab_size} · 体积 {status.index_disk_bytes} 字节"
        f" · 压缩比 {status.index_compression_ratio:.3f}"
    )
    if status.last_crawl_run:
        crawl_run = status.last_crawl_run
        typer.echo(
            f"最近采集：#{crawl_run.run_id} {crawl_run.run_type} {crawl_run.status}"
            f" · 新增 {crawl_run.inserted_count} · 去重 {crawl_run.duplicate_count}"
        )
    typer.echo(f"最近运行记录（{len(status.recent_runs)} 条）：")
    for run in status.recent_runs:
        typer.echo(
            f"  - #{run.run_id} {run.run_type} {run.status}"
            f" · 抓取 {run.fetched_count} · 新增 {run.inserted_count}"
            f" · 耗时 {run.duration_sec if run.duration_sec is not None else '—'}s"
        )


@app.command("eval")
def eval_command(
    queries_file: str = typer.Option(
        "", "--queries", help="查询池 JSON 路径，默认 data/eval/queries.json"
    ),
    qrels_file: str = typer.Option(
        "", "--qrels", help="人工标注 qrels JSON 路径，默认 data/eval/qrels.json"
    ),
    export_pool_path: str = typer.Option(
        "", "--export-pool", help="导出 Top-10 池化标注模板的路径"
    ),
    output: str = typer.Option(
        "", "--output", help="Markdown 评测报告路径，默认 data/eval/report.md"
    ),
    include_qa: bool = typer.Option(
        False, "--include-qa", help="抽样新闻执行大模型流式问答评测"
    ),
    regenerate_report: bool = typer.Option(
        False,
        "--regenerate-report",
        help="不重跑评测，直接用已留存的 benchmark_result.json 与 qa_samples.json 重新生成报告",
    ),
    qa_samples: int = typer.Option(20, "--qa-samples", help="问答抽样篇数"),
    k: int = typer.Option(5, "--k", help="Precision@K 与 Recall@K 的 K"),
    ndcg_k: int = typer.Option(10, "--ndcg-k", help="NDCG@K 的 K"),
) -> None:
    """导出 Top-10 池化标注模板，或运行检索质量、P50/P95 延迟与问答评测。"""

    settings = get_settings()
    settings.ensure_dirs()
    repo = _repo(settings)

    if regenerate_report:
        try:
            summary, qa_result = load_report_inputs(settings.eval_dir)
        except FileNotFoundError as exc:
            typer.secho(str(exc), fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2) from exc
        report_path = Path(output) if output else settings.eval_dir / "report.md"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            build_markdown(summary, qa=qa_result), encoding="utf-8"
        )
        _print_summary(
            "报告已重新生成",
            {
                "report": str(report_path),
                "manual_check": summarize_manual_checks(qa_result),
            },
        )
        return

    queries_path = Path(queries_file) if queries_file else settings.eval_dir / "queries.json"
    if not queries_path.exists():
        template = Path(__file__).parent / "eval" / "queries_template.json"
        queries_path.parent.mkdir(parents=True, exist_ok=True)
        queries_path.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
        typer.echo(f"已复制查询模板到：{queries_path}")
    queries = load_queries(queries_path)
    stats = pool_stats(queries)
    typer.echo(json.dumps({"query_pool": stats}, ensure_ascii=False, indent=2))

    manager = EngineManager(settings)
    if manager.load_current() is None:
        typer.secho(
            "无可加载索引，请先运行 uv run ir build-index", fg=typer.colors.RED, err=True
        )
        raise typer.Exit(code=1)
    embedder = Embedder(settings)
    if not embedder.available:
        from .semantic.embedder import HashEmbedder

        typer.secho(
            "本地 BGE 模型不可用，评测降级使用 HashEmbedder（语义指标仅供参考）。",
            fg=typer.colors.YELLOW,
            err=True,
        )
        embedder = HashEmbedder(settings.embedding_dim)
    service = SearchService(repo, manager, settings, embedder)

    if export_pool_path:
        pool = export_pool(service, queries, Path(export_pool_path))
        typer.echo(
            json.dumps(
                {
                    "output": export_pool_path,
                    "k": pool["k"],
                    "pool_stats": pool["pool_stats"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    qrels_path = Path(qrels_file) if qrels_file else settings.eval_dir / "qrels.json"
    if not qrels_path.exists():
        template = [
            {
                "query": item["query"],
                "mode": item["mode"],
                "relevant_doc_ids": [],
            }
            for item in queries
        ]
        qrels_path.write_text(
            json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        typer.secho(
            f"缺少人工标注，已生成 qrels 模板：{qrels_path}；填写 relevant_doc_ids 后重试。",
            fg=typer.colors.YELLOW,
            err=True,
        )
        raise typer.Exit(code=2)

    qrels = load_qrels(qrels_path)
    summary = evaluate(service, queries, qrels, k=k, ndcg_k=ndcg_k)
    summary["latency"] = run_latency_suite(service, queries)
    qa_result = (
        run_qa_benchmark(settings, repo, samples=max(1, qa_samples))
        if include_qa
        else None
    )
    if qa_result is not None:
        summary["qa"] = qa_result
        qa_path = settings.eval_dir / "qa_samples.json"
        qa_path.write_text(
            json.dumps(qa_result, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    out_json = settings.eval_dir / "benchmark_result.json"
    out_json.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report_path = Path(output) if output else settings.eval_dir / "report.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        build_markdown(summary, qa=qa_result), encoding="utf-8"
    )
    typer.echo(
        json.dumps(
            {
                "evaluated_queries": summary["evaluated_queries"],
                "quality": summary["quality"],
                "latency": summary["latency"],
                "benchmark_result": str(out_json),
                "report": str(report_path),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if summary["evaluated_queries"] == 0:
        typer.secho(
            "没有可评测的有效查询（请填写 relevant_doc_ids）",
            fg=typer.colors.YELLOW,
            err=True,
        )
        raise typer.Exit(code=2)


if __name__ == "__main__":
    app()
