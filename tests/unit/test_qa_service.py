"""大模型问答：流式事件、会话历史、多篇开关、超长截断、取消不持久化测试。"""

from __future__ import annotations

import copy
import time

import pytest

from ir.models import QAHistoryMessage, QARequest
from ir.qa.service import QAError, QAService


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
    def __init__(self, parts, error=None):
        self.parts = parts
        self.error = error

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for part in self.parts:
            yield _Chunk(part)
        if self.error:
            raise RuntimeError(self.error)


class _Completions:
    def __init__(self, parts, error=None):
        self.parts = parts
        self.error = error
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return _Stream(self.parts, self.error)


class _Chat:
    def __init__(self, completions):
        self.completions = completions


class _FakeClient:
    def __init__(self, parts, error=None):
        self.completions = _Completions(parts, error)
        self.chat = _Chat(self.completions)


def _service(ctx, parts=("参考", "回答", "[1]"), error=None, settings=None):
    client = _FakeClient(list(parts), error)
    service = QAService(settings or ctx.settings, ctx.repo, client_factory=lambda: client)
    return service, client


def _settings_with_key(ctx):
    return ctx.settings.model_copy(update={"llm_api_key": "sk-test"})


@pytest.mark.asyncio
async def test_single_doc_answer_persists_round(ctx):
    settings = _settings_with_key(ctx)
    service, client = _service(ctx, settings=settings)
    response = await service.answer(
        QARequest(
            mode="single",
            reference_doc_ids=[ctx.doc_ids[0]],
            question="这篇新闻的主要事实是什么？",
            stream=False,
        )
    )
    assert response.answer == "参考回答[1]"
    assert response.citations == [1]
    assert response.references[0].doc_id == ctx.doc_ids[0]
    messages = ctx.repo.get_recent_messages(response.session_id, limit=10)
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["content"] == "参考回答[1]"
    call = client.completions.calls[0]
    assert call["model"] == settings.llm_model
    assert call["messages"][0]["role"] == "system"
    assert "这篇新闻的主要事实" in call["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_followup_session_includes_history(ctx):
    settings = _settings_with_key(ctx)
    service, client = _service(ctx, settings=settings)
    first = await service.answer(
        QARequest(reference_doc_ids=[ctx.doc_ids[0]], question="第一个问题", stream=False)
    )
    second = await service.answer(
        QARequest(
            session_id=first.session_id,
            reference_doc_ids=[ctx.doc_ids[0]],
            question="第二个问题",
            stream=False,
        )
    )
    assert second.session_id == first.session_id
    messages = client.completions.calls[-1]["messages"]
    roles = [m["role"] for m in messages]
    assert roles[0] == "system"
    assert roles[-1] == "user"
    assert any(m["content"] == "第一个问题" for m in messages)
    assert any(m["content"] == "参考回答[1]" for m in messages)
    stored = ctx.repo.get_recent_messages(first.session_id, limit=10)
    assert len(stored) == 4


@pytest.mark.asyncio
async def test_stream_events_meta_delta_done(ctx):
    settings = _settings_with_key(ctx)
    service, _client = _service(ctx, settings=settings)
    prepared = service.prepare(
        QARequest(reference_doc_ids=[ctx.doc_ids[0]], question="问题", stream=True)
    )
    events = [event async for event in service.stream_prepared(prepared)]
    assert [e["event"] for e in events] == ["meta", "delta", "delta", "delta", "done"]
    assert events[0]["data"]["session_id"]
    assert events[-1]["data"]["answer"] == "参考回答[1]"


@pytest.mark.asyncio
async def test_multi_rag_disabled_returns_error(ctx):
    settings = _settings_with_key(ctx)
    service, _client = _service(ctx, settings=settings)
    with pytest.raises(QAError) as exc:
        service.prepare(
            QARequest(
                mode="multi_rag",
                reference_doc_ids=[ctx.doc_ids[0], ctx.doc_ids[1]],
                question="综合比较",
            )
        )
    assert exc.value.code == "MULTI_RAG_DISABLED"
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_unconfigured_llm_returns_503(ctx):
    settings = ctx.settings.model_copy(update={"llm_api_key": ""})
    service, _client = _service(ctx, settings=settings)
    with pytest.raises(QAError) as exc:
        service.prepare(QARequest(reference_doc_ids=[ctx.doc_ids[0]], question="问题"))
    assert exc.value.code == "LLM_NOT_CONFIGURED"
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_long_context_truncation_notice(ctx):
    settings = _settings_with_key(ctx).model_copy(update={"llm_context_max_chars": 90})
    service, _client = _service(ctx, settings=settings)
    prepared = service.prepare(
        QARequest(reference_doc_ids=[ctx.doc_ids[0]], question="大运会")
    )
    assert prepared["context_truncated"] is True
    assert prepared["context_notice"] == "超长正文已按问题智能抽取重点段落"
    user_content = prepared["messages"][-1]["content"]
    context = user_content.split("以下是参考新闻：\n\n", 1)[1].split("\n\n用户问题：", 1)[0]
    # 抽取后的上下文必须严格不超过上限，且保留首尾段省略标记
    assert len(context) <= 90
    assert "……" in context


@pytest.mark.asyncio
async def test_context_never_exceeds_max_chars(ctx):
    settings = _settings_with_key(ctx).model_copy(update={"llm_context_max_chars": 20})
    service, _client = _service(ctx, settings=settings)
    prepared = service.prepare(
        QARequest(reference_doc_ids=[ctx.doc_ids[0]], question="大运会")
    )
    user_content = prepared["messages"][-1]["content"]
    context = user_content.split("以下是参考新闻：\n\n", 1)[1].split("\n\n用户问题：", 1)[0]
    # 标题头本身已超出预算时，整体上下文仍须严格封顶
    assert len(context) <= 20


@pytest.mark.asyncio
async def test_cancel_before_done_does_not_persist(ctx):
    settings = _settings_with_key(ctx)
    service, _client = _service(ctx, settings=settings)
    prepared = service.prepare(
        QARequest(reference_doc_ids=[ctx.doc_ids[0]], question="问题", stream=True)
    )
    generator = service.stream_prepared(prepared)
    event = await generator.__anext__()
    assert event["event"] == "meta"
    await generator.aclose()
    assert ctx.repo.get_recent_messages(prepared["session_id"], limit=10) == []


@pytest.mark.asyncio
async def test_llm_error_does_not_persist(ctx):
    settings = _settings_with_key(ctx)
    service, _client = _service(ctx, settings=settings, error="connection timeout")
    with pytest.raises(QAError) as exc:
        await service.answer(
            QARequest(reference_doc_ids=[ctx.doc_ids[0]], question="问题", stream=False)
        )
    assert exc.value.code == "LLM_ERROR"
    assert ctx.repo.get_recent_messages(exc.value.__dict__.get("session_id", ""), limit=10) == []


@pytest.mark.asyncio
async def test_session_mismatch_and_not_found(ctx):
    settings = _settings_with_key(ctx)
    service, _client = _service(ctx, settings=settings)
    first = await service.answer(
        QARequest(reference_doc_ids=[ctx.doc_ids[0]], question="问题", stream=False)
    )
    with pytest.raises(QAError) as exc:
        service.prepare(
            QARequest(
                session_id=first.session_id,
                reference_doc_ids=[ctx.doc_ids[1]],
                question="另一个问题",
            )
        )
    assert exc.value.code == "SESSION_MISMATCH"
    with pytest.raises(QAError) as exc2:
        service.prepare(
            QARequest(session_id="not-exists", reference_doc_ids=[ctx.doc_ids[0]], question="问题")
        )
    assert exc2.value.code == "SESSION_NOT_FOUND"


@pytest.mark.asyncio
async def test_missing_reference_doc(ctx):
    settings = _settings_with_key(ctx)
    service, _client = _service(ctx, settings=settings)
    with pytest.raises(QAError) as exc:
        service.prepare(QARequest(reference_doc_ids=[999999], question="问题"))
    assert exc.value.code == "REFERENCE_NOT_FOUND"
