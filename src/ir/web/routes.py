"""`/api/v1/*` 全部 REST 与 SSE 端点。"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ..hotness.scorer import hotness_breakdown_from_row
from ..models import ErrorResponse, QARequest
from ..qa.service import QAError
from ..search.service import SearchError
from ..status import build_status
from ..storage.repository import ts_to_iso
from ..text.analyzer import split_sentences

router = APIRouter(prefix="/api/v1")


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=ErrorResponse(code=code, message=message).model_dump(),
    )


def _loopback(request: Request) -> bool:
    """仅放行本机回环地址，避免局域网来源触发索引热重载。"""

    host = request.client.host if request.client else ""
    return host in {"127.0.0.1", "::1"}


# ---------------------------------------------------------------------------
@router.get("/search")
def search(
    request: Request,
    q: str = "",
    mode: str = "keyword",
    sort: str = "relevance",
    scorer: str = "bm25f",
    page: int = 1,
    page_size: int = 10,
    source: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    category: str | None = None,
    social_only: bool = False,
) -> Any:
    service = request.app.state.search_service
    try:
        return service.search(
            q,
            mode=mode,
            sort=sort,
            scorer=scorer,
            page=page,
            page_size=page_size,
            source=source,
            date_from=date_from,
            date_to=date_to,
            category=category,
            social_only=social_only,
        )
    except SearchError as exc:
        return _error(400, exc.code, exc.message)


@router.get("/suggest")
def suggest(request: Request, q: str = "", limit: int = 8) -> Any:
    service = request.app.state.search_service
    query = (q or "").strip()
    if not query:
        return _error(400, "MISSING_QUERY", "补齐查询参数 q 不能为空")
    if len(query) > 50:
        return _error(400, "QUERY_TOO_LONG", "补齐查询长度不能超过 50 个字符")
    limit = max(1, min(10, int(limit or 8)))
    return service.suggest(query, limit=limit)


@router.get("/hot-social")
def hot_social(request: Request, limit: int = 15) -> Any:
    repo = request.app.state.repo
    settings = request.app.state.settings
    limit = max(1, min(50, int(limit or 15)))
    mode = repo.get_meta("hotness_time_baseline_mode", "realtime") or "realtime"
    baseline_at = repo.get_meta("hotness_time_baseline_at")
    window_days = int(repo.get_meta("hotness_window_days", "7") or 7)
    updated_at = repo.get_meta("hotness_updated_at") or ts_to_iso(0)
    baseline_ts = None
    if baseline_at:
        try:
            from datetime import datetime

            baseline_ts = int(datetime.fromisoformat(baseline_at).timestamp())
        except Exception:  # noqa: BLE001
            baseline_ts = None
    if baseline_ts is None:
        from datetime import datetime, timedelta, timezone

        baseline_ts = int(datetime.now(timezone(timedelta(hours=8))).timestamp())
    min_latest_ts = baseline_ts - window_days * 86400
    rows = repo.get_hot_clusters(limit, min_latest_ts)
    items = []
    for rank, row in enumerate(rows, start=1):
        body = (row["body"] or "").strip()
        summary = ""
        if body:
            sentences = split_sentences(body)
            summary = sentences[0] if sentences else body[:120]
            if len(summary) > 120:
                summary = summary[:120] + "…"
        items.append(
            {
                "rank": rank,
                "doc_id": int(row["rep_doc_id"]),
                "title": row["title"],
                "summary": summary,
                "source_id": row["source_id"],
                "source_name": row["source_name"],
                "published_at": row["published_at"],
                "hotness_score": float(row["hotness_score"] or 0.0),
                "hotness_breakdown": hotness_breakdown_from_row(row),
                "cluster_source_count": int(row["source_count"]),
                "cluster_doc_count": int(row["doc_count"]),
            }
        )
    return {
        "updated_at": updated_at,
        "time_baseline_mode": mode,
        "time_baseline_at": baseline_at or ts_to_iso(baseline_ts),
        "window_days": window_days,
        "items": items,
    }


@router.get("/articles/{doc_id}")
def article_detail(request: Request, doc_id: int) -> Any:
    service = request.app.state.search_service
    detail = service.article_detail(doc_id)
    if detail is None:
        return _error(404, "ARTICLE_NOT_FOUND", "新闻不存在")
    return detail


@router.get("/articles/{doc_id}/similar")
def article_similar(request: Request, doc_id: int, limit: int = 5) -> Any:
    repo = request.app.state.repo
    if repo.get_article(doc_id) is None:
        return _error(404, "ARTICLE_NOT_FOUND", "基准新闻不存在")
    limit = max(1, min(10, int(limit or 5)))
    service = request.app.state.search_service
    return service.similar(doc_id, limit=limit)


# ---------------------------------------------------------------------------
def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/qa/ask")
async def qa_ask(request: Request, payload: QARequest) -> Any:
    service = request.app.state.qa_service
    try:
        prepared = await asyncio.to_thread(service.prepare, payload)
    except QAError as exc:
        return _error(exc.status_code, exc.code, exc.message)

    if not payload.stream:
        try:
            response = await service.answer_prepared(prepared)
            return response.model_dump()
        except QAError as exc:
            return _error(exc.status_code, exc.code, exc.message)

    async def event_stream():
        async for event in service.stream_prepared(prepared):
            yield _sse(event["event"], event["data"])

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
@router.get("/status")
def status(request: Request) -> Any:
    repo = request.app.state.repo
    settings = request.app.state.settings
    manager = request.app.state.engine_manager
    return build_status(repo, settings, manager).model_dump()


@router.post("/admin/reload-index")
def reload_index(request: Request) -> Any:
    if not _loopback(request):
        return _error(403, "FORBIDDEN", "仅允许本机回环地址访问索引热重载接口")
    manager = request.app.state.engine_manager
    try:
        result = manager.reload()
        return result
    except Exception as exc:  # noqa: BLE001
        return _error(500, "RELOAD_FAILED", f"索引热重载失败：{exc}")
