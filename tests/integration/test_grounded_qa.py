"""单篇与多篇新闻问答的证据、模型请求和会话契约。"""

from types import SimpleNamespace

import httpx
import pytest

from ir.qa.prompts import checked_answer, source_excerpt
from ir.web.app import create_app


class FakeChat:
    def __init__(self, *messages):
        self.messages = messages
        self.calls = []
        self.chat = SimpleNamespace(completions=self)

    async def create(self, **kwargs):
        self.calls.append(kwargs)

        async def generate():
            for text in self.messages:
                delta = SimpleNamespace(content=text)
                yield SimpleNamespace(choices=[SimpleNamespace(delta=delta)])
        return generate()


def client_for(ctx, fake):
    settings = ctx.settings.model_copy(update={
        "llm_api_key": "local-test", "llm_effort": "", "llm_enable_thinking": False,
        "llm_max_tokens": 256, "enable_multi_doc_qa": True,
    })
    app = create_app(settings, embedder=ctx.embedder, qa_client_factory=lambda: fake)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_multi_source_references_and_follow_up(ctx):
    model = FakeChat("两家媒体都报道了成都大运会开幕式", "【1，2】[99]。")
    ids = [ctx.doc_ids[1], ctx.doc_ids[0]]
    payload = dict(mode="multi_rag", reference_doc_ids=ids, question="共同报道了什么？", stream=False)
    async with client_for(ctx, model) as client:
        first = await client.post("/api/v1/qa/ask", json=payload)
        assert first.status_code == 200
        result = first.json()
        assert result["citations"] == [1, 2]
        assert result["answer"].endswith("[1][2]。")
        assert [r["doc_id"] for r in result["references"]] == ids
        for ref in result["references"]:
            body = ctx.repo.get_article(ref["doc_id"])["body"]
            assert ref["excerpt"] and ref["excerpt"] in body
            assert ref["published_at"]
        assert model.calls[0]["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}
        assert model.calls[0]["max_tokens"] == 256
        payload.update(session_id=result["session_id"], question="报道有哪些差异？", stream=True)
        follow = await client.post("/api/v1/qa/ask", json=payload)
        assert "event: done" in follow.text and "excerpt" in follow.text
        assert model.calls[1]["messages"][-2]["content"] == result["answer"]
        payload.update(reference_doc_ids=ids[::-1])
        mismatch = await client.post("/api/v1/qa/ask", json=payload)
        assert mismatch.json()["code"] == "SESSION_MISMATCH"


async def test_single_doc_no_fabricated_citation(ctx):
    model = FakeChat("该篇新闻未提及相关信息")
    async with client_for(ctx, model) as client:
        response = await client.post("/api/v1/qa/ask", json={
            "question": "报道是否提及招生人数？", "reference_doc_ids": [ctx.doc_ids[0]],
            "stream": False,
        })
        data = response.json()
        assert data["citations"] == []
        assert data["answer"] == "该篇新闻未提及相关信息"
        assert data["references"][0]["excerpt"] in ctx.repo.get_article(ctx.doc_ids[0])["body"]


@pytest.mark.parametrize(("empty", "code"), [(True, "EMPTY_QUESTION"), (False, "DUPLICATE_REFERENCE")])
async def test_reject_invalid_requests_before_model(ctx, empty, code):
    model = FakeChat("回答")
    async with client_for(ctx, model) as client:
        response = await client.post("/api/v1/qa/ask", json={
            "question": "  " if empty else "综合阅读",
            "reference_doc_ids": [ctx.doc_ids[0]] * (1 if empty else 2),
        })
        assert response.status_code == 400
        assert response.json()["code"] == code
        assert model.calls == []


def test_citation_and_evidence_are_bounded():
    assert checked_answer("甲【1，2】乙[3][0]。", 2) == "甲[1][2]乙。"
    assert checked_answer("[1] 该篇新闻未提及相关信息。", 1) == "该篇新闻未提及相关信息"
    assert checked_answer("这些新闻均未提及相关信息[2]。", 2) == "这些新闻均未提及相关信息"
    assert checked_answer("[1] 报道给出了总量，未提及起薪。", 1).startswith("[1]")
    body = "开头。" + "正文" * 200 + "成都志愿者积极参与。"
    excerpt = source_excerpt(body, {"成都", "志愿者"})
    assert len(excerpt) <= 128 and excerpt in body and "志愿者" in excerpt
