"""US5 详情阅读与流式问答接口集成：详情契约、计数、503 与 Mock SSE。"""

from __future__ import annotations

import httpx
import pytest

from ir.web.app import create_app


class _Delta:
    def __init__(self, content):
        self.content = content


class _Choice:
    def __init__(self, content):
        self.delta = _Delta(content)


class _Chunk:
    def __init__(self, content):
        self.choices = [_Choice(content)]


class _Stream:
    def __init__(self, parts):
        self.parts = list(parts)

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for part in self.parts:
            yield _Chunk(part)


class _Completions:
    def __init__(self, parts):
        self.parts = list(parts)
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return _Stream(self.parts)


class _FakeClient:
    def __init__(self, parts=("参考", "回答", "[1]")):
        self.completions = _Completions(parts)
        self.chat = type("_Chat", (), {"completions": self.completions})()


def _app(ctx, *, with_key: bool = False, client=None):
    settings = (
        ctx.settings.model_copy(update={"llm_api_key": "sk-test"})
        if with_key
        else ctx.settings
    )
    return create_app(
        settings,
        embedder=ctx.embedder,
        qa_client_factory=(lambda: client) if client is not None else None,
    )


async def _get(app, path: str, **params):
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 4100))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, params=params)


async def _post(app, path: str, payload: dict):
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 4100))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(path, json=payload)


@pytest.mark.asyncio
async def test_article_detail_contract_and_click_count(ctx):
    doc_id = ctx.doc_ids[0]
    response = await _get(_app(ctx), f"/api/v1/articles/{doc_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["doc_id"] == doc_id
    assert data["title"]
    assert data["body"]
    assert data["source_id"]
    assert data["url"].startswith("https://")
    assert data["hotness_breakdown"]["local_refresh_note"]
    assert data["llm_configured"] is False
    assert len(data["quick_questions"]) >= 4
    row = ctx.repo.get_article(doc_id)
    assert int(row["local_clicks"]) == 1


@pytest.mark.asyncio
async def test_article_detail_missing_404(ctx):
    response = await _get(_app(ctx), "/api/v1/articles/999999")
    assert response.status_code == 404
    assert response.json()["code"] == "ARTICLE_NOT_FOUND"


@pytest.mark.asyncio
async def test_qa_unconfigured_503(ctx):
    response = await _post(
        _app(ctx),
        "/api/v1/qa/ask",
        {
            "reference_doc_ids": [ctx.doc_ids[0]],
            "question": "这篇新闻讲了什么？",
            "stream": False,
        },
    )
    assert response.status_code == 503
    assert response.json()["code"] == "LLM_NOT_CONFIGURED"


@pytest.mark.asyncio
async def test_qa_answer_persists_and_uses_server_history(ctx):
    fake = _FakeClient()
    app = _app(ctx, with_key=True, client=fake)
    first = await _post(
        app,
        "/api/v1/qa/ask",
        {
            "reference_doc_ids": [ctx.doc_ids[0]],
            "question": "第一问",
            "stream": False,
        },
    )
    assert first.status_code == 200
    body = first.json()
    assert body["answer"] == "参考回答[1]"
    assert body["citations"] == [1]
    assert body["context_truncated"] is False
    session_id = body["session_id"]
    assert session_id

    stored = ctx.repo.get_recent_messages(session_id, limit=10)
    assert [m["role"] for m in stored] == ["user", "assistant"]

    second = await _post(
        app,
        "/api/v1/qa/ask",
        {
            "session_id": session_id,
            "reference_doc_ids": [ctx.doc_ids[0]],
            "question": "第二问",
            "stream": False,
        },
    )
    assert second.status_code == 200
    assert len(fake.completions.calls) == 2
    messages = fake.completions.calls[-1]["messages"]
    contents = [m["content"] for m in messages]
    assert "第一问" in contents
    assert any("参考回答" in c for c in contents)
    row = ctx.repo.get_article(ctx.doc_ids[0])
    assert int(row["local_qa_count"]) >= 2


@pytest.mark.asyncio
async def test_qa_stream_sse_events(ctx):
    fake = _FakeClient(parts=("流式", "回答"))
    app = _app(ctx, with_key=True, client=fake)
    response = await _post(
        app,
        "/api/v1/qa/ask",
        {
            "reference_doc_ids": [ctx.doc_ids[0]],
            "question": "流式提问",
            "stream": True,
        },
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    text = response.text
    assert "event: meta" in text
    assert "event: delta" in text
    assert "event: done" in text
    assert "流式" in text and "回答" in text


@pytest.mark.asyncio
async def test_qa_session_errors_and_multi_disabled(ctx):
    fake = _FakeClient()
    app = _app(ctx, with_key=True, client=fake)

    unknown = await _post(
        app,
        "/api/v1/qa/ask",
        {
            "session_id": "not-a-session",
            "reference_doc_ids": [ctx.doc_ids[0]],
            "question": "问题",
            "stream": False,
        },
    )
    assert unknown.status_code == 400
    assert unknown.json()["code"] == "SESSION_NOT_FOUND"

    first = (
        await _post(
            app,
            "/api/v1/qa/ask",
            {
                "reference_doc_ids": [ctx.doc_ids[0]],
                "question": "问题",
                "stream": False,
            },
        )
    ).json()

    mismatch = await _post(
        app,
        "/api/v1/qa/ask",
        {
            "session_id": first["session_id"],
            "reference_doc_ids": [ctx.doc_ids[1]],
            "question": "换一篇",
            "stream": False,
        },
    )
    assert mismatch.status_code == 400
    assert mismatch.json()["code"] == "SESSION_MISMATCH"

    multi = await _post(
        app,
        "/api/v1/qa/ask",
        {
            "mode": "multi_rag",
            "reference_doc_ids": [ctx.doc_ids[0], ctx.doc_ids[1]],
            "question": "综合比较",
            "stream": False,
        },
    )
    assert multi.status_code == 400
    assert multi.json()["code"] == "MULTI_RAG_DISABLED"
