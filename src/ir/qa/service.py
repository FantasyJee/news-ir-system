"""基于 OpenAI 兼容协议的新闻流式问答和多篇综合检索服务。"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from typing import Any, AsyncIterator

import httpx

from ..config import Settings
from ..models import QARequest, QAReference, QAResponse, ReferenceDocument
from ..storage.repository import Repository
from ..text.analyzer import tokenize
from .prompts import (
    build_system_prompt, build_user_message, checked_answer, extract_context,
    parse_citations, source_excerpt,
)


class QAError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400):
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


class QAService:
    def __init__(self, settings: Settings, repo: Repository, client_factory: Any | None = None):
        self.settings = settings
        self.repo = repo
        self.client_factory = client_factory

    @property
    def configured(self) -> bool:
        return self.settings.llm_configured

    def _client(self):
        if self.client_factory is not None:
            return self.client_factory()
        from openai import AsyncOpenAI

        return AsyncOpenAI(
            api_key=self.settings.llm_api_key,
            base_url=self.settings.llm_base_url,
            timeout=self._timeout(),
            max_retries=0,
        )

    def _timeout(self) -> Any:
        """按 SDK 实际使用的 httpx 实现构造超时，避免 httpx 与 httpx2 类型不兼容。"""

        module: Any = httpx
        try:
            import openai._base_client as base_client

            module = (
                getattr(base_client, "httpx2", None)
                or getattr(base_client, "httpx", None)
                or httpx
            )
        except Exception:  # noqa: BLE001
            module = httpx
        return module.Timeout(
            self.settings.llm_read_timeout,
            connect=self.settings.llm_connect_timeout,
            write=self.settings.llm_connect_timeout,
            pool=self.settings.llm_connect_timeout,
        )

    # ------------------------------------------------------------------
    def prepare(self, request: QARequest) -> dict[str, Any]:
        doc_ids = [int(x) for x in request.reference_doc_ids]
        multi_mode = request.mode == "multi_rag" or len(doc_ids) > 1
        # 先校验扩展开关边界，再校验密钥配置，确保未启用多篇问答时稳定返回 400
        if multi_mode and not self.settings.enable_multi_doc_qa:
            raise QAError(
                "MULTI_RAG_DISABLED",
                "多篇综合问答扩展功能未启用（ENABLE_MULTI_DOC_QA=false）。",
                status_code=400,
            )
        if not self.configured:
            raise QAError(
                "LLM_NOT_CONFIGURED",
                "大模型服务未配置 API 密钥，请设置 LLM_API_KEY 后使用问答功能。",
                status_code=503,
            )
        if not request.question.strip():
            raise QAError("EMPTY_QUESTION", "请输入问题。")
        if len(set(doc_ids)) != len(doc_ids):
            raise QAError("DUPLICATE_REFERENCE", "同一篇新闻只能引用一次。")
        rows = self.repo.get_articles_by_ids(doc_ids)
        if len(rows) != len(doc_ids):
            raise QAError("REFERENCE_NOT_FOUND", "参考新闻不存在或已被删除。")

        references: list[ReferenceDocument] = []
        for i, row in enumerate(rows, start=1):
            references.append(
                ReferenceDocument(
                    ref_index=i,
                    doc_id=int(row["doc_id"]),
                    title=row["title"],
                    source_name=row["source_name"],
                    published_at=row["published_at"],
                    url=row["url"],
                    body=row["body"],
                )
            )

        context, truncated, notice = extract_context(
            references, request.question, self.settings.llm_context_max_chars
        )
        terms = {t for t in tokenize(request.question) if len(t) >= 2}
        sources = [
            QAReference(
                ref_index=r.ref_index, doc_id=r.doc_id, title=r.title,
                source_name=r.source_name, published_at=r.published_at, url=r.url,
                excerpt=source_excerpt(r.body, terms),
            )
            for r in references
        ]
        history = self._resolve_history(request, doc_ids, multi_mode)
        system_prompt = build_system_prompt(multi=multi_mode)
        messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
        messages.extend(history)
        messages.append(
            {"role": "user", "content": build_user_message(context, request.question, multi=multi_mode)}
        )
        prepared = {
            "session_id": self._session_for_request(request, doc_ids, multi_mode),
            "references": references,
            "sources": sources,
            "messages": messages,
            "question": request.question,
            "context_truncated": truncated,
            "context_notice": notice,
            "multi_mode": multi_mode,
            "doc_ids": doc_ids,
            "new_session": request.session_id is None,
        }
        return prepared

    def _session_for_request(
        self, request: QARequest, doc_ids: list[int], multi_mode: bool
    ) -> str:
        if request.session_id:
            session = self.repo.get_qa_session(request.session_id)
            if session is None:
                raise QAError("SESSION_NOT_FOUND", "指定的问答会话不存在。")
            if session["reference_doc_ids"] != doc_ids or session["mode"] != (
                "multi_rag" if multi_mode else "single"
            ):
                raise QAError(
                    "SESSION_MISMATCH",
                    "该问答会话绑定的参考新闻或问答模式与当前请求不一致。",
                )
            return request.session_id
        session_id = uuid.uuid4().hex
        self.repo.create_qa_session(
            session_id, "multi_rag" if multi_mode else "single", doc_ids
        )
        return session_id

    def _resolve_history(
        self, request: QARequest, doc_ids: list[int], multi_mode: bool
    ) -> list[dict[str, str]]:
        rounds = self.settings.llm_history_rounds
        if request.session_id:
            stored = self.repo.get_recent_messages(request.session_id, limit=rounds * 2)
            history = [
                {"role": m["role"], "content": m["content"]}
                for m in stored
                if m["role"] in {"user", "assistant"} and m["content"]
            ]
        else:
            history = [
                {"role": m.role, "content": m.content}
                for m in (request.history or [])
            ][-rounds * 2 :]
        # 限制异常客户端传来的超长会话，保留近期有效上下文。
        for message in history:
            message["content"] = message["content"][:1000]
        while history and history[0]["role"] != "user":
            history.pop(0)
        return history

    # ------------------------------------------------------------------
    def _messages_for(self, prepared: dict[str, Any]) -> list[dict[str, str]]:
        return prepared["messages"]

    async def _open_stream(self, prepared: dict[str, Any], client: Any):
        effort = (self.settings.llm_effort or "").strip()
        extra = {}
        if effort:
            extra["effort"] = effort
        if self.settings.llm_enable_thinking is not None:
            extra["chat_template_kwargs"] = {"enable_thinking": self.settings.llm_enable_thinking}
        return await client.chat.completions.create(
            model=self.settings.llm_model,
            messages=self._messages_for(prepared),
            stream=True,
            temperature=0.2,
            extra_body=extra or None,
            max_tokens=self.settings.llm_max_tokens,
        )

    async def stream_prepared(self, prepared: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        references = prepared["references"]
        yield {
            "event": "meta",
            "data": {
                "session_id": prepared["session_id"],
                "references": [r.model_dump() for r in prepared["sources"]],
                "context_truncated": prepared["context_truncated"],
                "context_notice": prepared["context_notice"],
            },
        }
        for doc_id in prepared["doc_ids"]:
            await asyncio.to_thread(self.repo.increment_qa_count, doc_id)

        started = time.perf_counter()
        ttft_ms: float | None = None
        parts: list[str] = []
        client = stream = None
        try:
            # Importing the SDK from network storage must not pause search requests.
            client = await asyncio.to_thread(self._client) if self.client_factory is None else self._client()
            stream = await self._open_stream(prepared, client)
            async for chunk in stream:
                choices = getattr(chunk, "choices", None)
                if not choices:
                    continue
                delta_obj = getattr(choices[0], "delta", None)
                content = getattr(delta_obj, "content", None) if delta_obj is not None else None
                if content:
                    if ttft_ms is None:
                        ttft_ms = round((time.perf_counter() - started) * 1000, 2)
                    parts.append(content)
                    yield {"event": "delta", "data": {"content": content}}
        except asyncio.CancelledError:
            raise
        except Exception:  # 不把供应商返回的凭据或内部地址转发给浏览器
            yield {
                "event": "error",
                "data": {
                    "code": "LLM_ERROR",
                    "message": "暂时无法连接问答模型，请稍后重新提问。",
                },
            }
            return

        finally:
            # 停止生成、离开页面和模型报错时也释放连接，避免后台继续推理。
            if stream is not None and hasattr(stream, "close"):
                with contextlib.suppress(Exception):
                    await stream.close()
            if client is not None and self.client_factory is None:
                with contextlib.suppress(Exception):
                    await client.close()

        answer = checked_answer("".join(parts), len(references))
        if answer:
            citations = parse_citations(answer)
            await asyncio.to_thread(
                self.repo.append_qa_round, prepared["session_id"], prepared["question"], answer, citations
            )
            yield {
                "event": "done",
                "data": {
                    "answer": answer,
                    "citations": citations,
                    "ttft_ms": ttft_ms,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                },
            }
        else:
            yield {
                "event": "error",
                "data": {"code": "EMPTY_ANSWER", "message": "大模型未返回有效回答。"},
            }

    async def answer_prepared(self, prepared: dict[str, Any]) -> QAResponse:
        started = time.perf_counter()
        answer = ""
        citations: list[int] = []
        error: dict[str, Any] | None = None
        async for event in self.stream_prepared(prepared):
            if event["event"] == "done":
                answer = event["data"]["answer"]
                citations = event["data"].get("citations", [])
            elif event["event"] == "error":
                error = event["data"]
        if error is not None:
            raise QAError(error.get("code", "LLM_ERROR"), error.get("message", "问答失败"))
        return QAResponse(
            session_id=prepared["session_id"],
            answer=answer,
            references=prepared["sources"],
            citations=citations,
            context_truncated=prepared["context_truncated"],
            context_notice=prepared["context_notice"],
            elapsed_ms=round((time.perf_counter() - started) * 1000, 2),
        )

    async def answer(self, request: QARequest) -> QAResponse:
        prepared = self.prepare(request)
        return await self.answer_prepared(prepared)
