"""端到端冒烟：小语料建索引 -> 三模式检索 -> 页面与状态接口。"""

from __future__ import annotations

import json

import httpx
import pytest

from ir.index.builder import IndexBuilder
from ir.semantic.embedder import HashEmbedder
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


class _FakeCompletions:
    def __init__(self, parts):
        self.parts = list(parts)
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return _Stream(self.parts)


class _FakeClient:
    def __init__(self, parts):
        self.completions = _FakeCompletions(parts)
        self.chat = type("_Chat", (), {"completions": self.completions})()


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.strip().split("\n\n"):
        event = None
        data = None
        for line in block.splitlines():
            if line.startswith("event: "):
                event = line[len("event: ") :]
            elif line.startswith("data: "):
                data = json.loads(line[len("data: ") :])
        if event is not None:
            events.append((event, data or {}))
    return events


def test_index_and_search(ctx):
    assert ctx.snapshot is not None
    assert ctx.snapshot.total_docs == 12
    assert ctx.snapshot.vocab_size > 20
    assert ctx.snapshot.trie is not None
    assert ctx.snapshot.wildcard is not None
    assert ctx.snapshot.vectors is not None

    kw = ctx.service.search("大运会", mode="keyword")
    assert kw["total"] >= 2
    assert kw["items"]
    assert any("大运会" in item["title"] for item in kw["items"])

    wc = ctx.service.search("大运*", mode="wildcard")
    assert wc["total"] >= 1

    sem = ctx.service.search("人工智能大模型", mode="semantic")
    assert sem["total"] >= 1


@pytest.mark.asyncio
async def test_pages_and_status(ctx):
    app = create_app(
        ctx.settings, embedder=HashEmbedder(ctx.settings.embedding_dim)
    )
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for path, marker in (
            ("/", "社会热点"),
            ("/search.html", "相关搜索"),
            ("/article.html", "问这篇新闻"),
            ("/status.html", "验收目标"),
        ):
            response = await client.get(path)
            assert response.status_code == 200
            assert marker in response.text

        status = await client.get("/api/v1/status")
        assert status.status_code == 200
        data = status.json()
        assert data["total_articles"] == 12
        assert data["active_index_version"]
        assert data["vocab_size"] > 0

        hot = await client.get("/api/v1/hot-social")
        assert hot.status_code == 200
        hot_data = hot.json()
        assert "items" in hot_data


@pytest.mark.asyncio
async def test_full_chain_derived_hotness_and_multi_round_qa(ctx):
    base_version = ctx.snapshot.version
    builder = IndexBuilder(ctx.settings, ctx.repo, embedder=ctx.embedder)
    result = builder.create_derived_snapshot(base_version)
    assert result.version != base_version
    assert result.manifest.get("derived_from") == base_version
    ctx.manager.reload()
    derived = ctx.manager.snapshot
    assert derived.version == result.version
    # 旧快照对象保持不可变，独立热度重算未原地修改
    assert ctx.snapshot.version == base_version

    fake = _FakeClient(["要点", "回答", "[1]"])
    settings = ctx.settings.model_copy(update={"llm_api_key": "sk-test"})
    app = create_app(settings, embedder=ctx.embedder, qa_client_factory=lambda: fake)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        hot = (await client.get("/api/v1/hot-social")).json()
        assert hot["items"]

        for mode, query, minimum in (
            ("keyword", "大运会", 2),
            ("wildcard", "大运*", 1),
            ("semantic", "人工智能大模型", 1),
        ):
            response = await client.get(
                "/api/v1/search", params={"q": query, "mode": mode}
            )
            assert response.status_code == 200
            assert response.json()["total"] >= minimum

        base = (await client.get("/api/v1/search", params={"q": "大运会"})).json()
        assert base["related_queries"]
        for sort in ("time", "hotness"):
            sorted_data = (
                await client.get(
                    "/api/v1/search", params={"q": "大运会", "sort": sort}
                )
            ).json()
            assert sorted_data["total"] == base["total"]

        suggest = (await client.get("/api/v1/suggest", params={"q": "大运"})).json()
        assert suggest["suggestions"]

        similar = (
            await client.get(f"/api/v1/articles/{ctx.doc_ids[0]}/similar")
        ).json()
        assert similar["doc_id"] == ctx.doc_ids[0]

        detail = (await client.get(f"/api/v1/articles/{ctx.doc_ids[0]}")).json()
        assert detail["body"]

        question = "这届大运会开幕式有什么亮点？"
        first = await client.post(
            "/api/v1/qa/ask",
            json={
                "reference_doc_ids": [ctx.doc_ids[0]],
                "question": question,
                "stream": True,
            },
        )
        events = _parse_sse(first.text)
        names = [event for event, _ in events]
        assert "meta" in names and "delta" in names and "done" in names
        session_id = next(data["session_id"] for event, data in events if event == "meta")

        second = await client.post(
            "/api/v1/qa/ask",
            json={
                "session_id": session_id,
                "reference_doc_ids": [ctx.doc_ids[0]],
                "question": "继续追问",
                "stream": True,
            },
        )
        second_names = [event for event, _ in _parse_sse(second.text)]
        assert "done" in second_names
        assert len(fake.completions.calls) == 2
        history = [m["content"] for m in fake.completions.calls[-1]["messages"]]
        assert question in history
        assert any("要点回答" in content for content in history)
