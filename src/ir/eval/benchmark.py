"""课程第 10 讲检索质量、P50/P95 延迟与 20 篇问答评测工具。"""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..config import Settings
from ..models import QARequest
from ..qa.service import QAService
from ..search.service import SearchError, SearchService
from ..storage.repository import Repository

UTC8 = timezone(timedelta(hours=8))
MODES = ("keyword", "wildcard", "semantic")
MODE_LABELS = {"keyword": "关键词", "wildcard": "通配符", "semantic": "语义"}
MIN_PER_MODE = 10

QA_QUESTIONS = (
    ("这篇新闻的主要事实是什么？", "事实查询"),
    ("请用三句话概括这篇新闻的要点。", "要点归纳"),
    ("这篇新闻是否提到了火星移民计划？如果没有，请明确说明未提及。", "未提及拒答"),
)

# SC-006：事实性问题准确率与未提及问题拒答率均需不低于 90%
MANUAL_PASS_THRESHOLD = 0.9
MANUAL_GROUPS = {
    "factual": ("事实查询", "faithful_to_source"),
    "refusal": ("未提及拒答", "refusal_correct"),
}


def _now_iso() -> str:
    return datetime.now(UTC8).isoformat(timespec="seconds")


def load_queries(path: Path) -> list[dict[str, str]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("查询模板必须是 JSON 数组")
    queries: list[dict[str, str]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        query = str(item.get("query") or "").strip()
        mode = str(item.get("mode") or "keyword").strip()
        if not query or mode not in MODES:
            continue
        queries.append({"query": query, "mode": mode, "note": str(item.get("note") or "")})
    return queries


def pool_stats(queries: list[dict[str, str]]) -> dict[str, Any]:
    counts = {mode: 0 for mode in MODES}
    for item in queries:
        counts[item["mode"]] += 1
    return {
        "total": len(queries),
        **counts,
        "meets_minimum": all(counts[mode] >= MIN_PER_MODE for mode in MODES),
    }


def export_pool(
    service: SearchService,
    queries: list[dict[str, str]],
    out_path: Path,
    *,
    k: int = 10,
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for entry in queries:
        record: dict[str, Any] = {
            "query": entry["query"],
            "mode": entry["mode"],
            "note": entry["note"],
            "results": [],
        }
        try:
            result = service.search(
                entry["query"], mode=entry["mode"], page=1, page_size=k
            )
        except SearchError as exc:
            record["error"] = f"{exc.code}: {exc.message}"
            items.append(record)
            continue
        record["results"] = [
            {
                "doc_id": item["doc_id"],
                "title": item["title"],
                "source_name": item["source_name"],
                "published_at": item["published_at"],
                "url": item["url"],
                "relevant": False,
            }
            for item in result["items"]
        ]
        items.append(record)
    payload = {
        "generated_at": _now_iso(),
        "k": k,
        "pool_stats": pool_stats(queries),
        "items": items,
    }
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return payload


def load_qrels(path: Path) -> dict[str, list[int]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict) and not isinstance(data.get("items"), list):
        raw = data.get("qrels", data)
        if not isinstance(raw, dict):
            return {}
        return {
            str(query): [int(x) for x in doc_ids]
            for query, doc_ids in raw.items()
            if isinstance(doc_ids, list)
        }
    # 列表格式与 export_pool() 导出的 {"items": [...]} 池化标注模板
    entries = data["items"] if isinstance(data, dict) else data
    qrels: dict[str, list[int]] = {}
    if isinstance(entries, list):
        for item in entries:
            if not isinstance(item, dict):
                continue
            query = str(item.get("query") or "").strip()
            if not query:
                continue
            doc_ids = item.get("relevant_doc_ids") or []
            if not doc_ids and isinstance(item.get("results"), list):
                # 兼容 Top-10 池化标注模板：仅收录 relevant=True 的文档
                doc_ids = [
                    result.get("doc_id")
                    for result in item["results"]
                    if isinstance(result, dict) and result.get("relevant")
                ]
            if isinstance(doc_ids, list):
                qrels[query] = [int(x) for x in doc_ids if x is not None]
    return qrels


def _precision_at_k(returned: list[int], relevant: set[int], k: int) -> float:
    top = returned[:k]
    hits = sum(1 for doc_id in top if doc_id in relevant)
    # P@K 的规范分母是 K（结果不足 K 条时按 K 计），而非实际返回条数
    return hits / max(1, k)


def _recall_at_k(returned: list[int], relevant: set[int], k: int) -> float:
    if not relevant:
        return 0.0
    hits = sum(1 for doc_id in returned[:k] if doc_id in relevant)
    return hits / len(relevant)


def _average_precision(returned: list[int], relevant: set[int]) -> float:
    if not relevant:
        return 0.0
    hits = 0
    precision_sum = 0.0
    for rank, doc_id in enumerate(returned, start=1):
        if doc_id in relevant:
            hits += 1
            precision_sum += hits / rank
    return precision_sum / len(relevant)


def _ndcg_at_k(returned: list[int], relevant: set[int], k: int) -> float:
    dcg = 0.0
    for rank, doc_id in enumerate(returned[:k], start=1):
        if doc_id in relevant:
            dcg += 1.0 / math.log2(rank + 1)
    ideal_hits = min(len(relevant), k)
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
    return dcg / idcg if idcg else 0.0


def _reciprocal_rank(returned: list[int], relevant: set[int]) -> float:
    for rank, doc_id in enumerate(returned, start=1):
        if doc_id in relevant:
            return 1.0 / rank
    return 0.0


def _average(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def _aggregate(rows: list[dict[str, Any]], k: int, ndcg_k: int) -> dict[str, Any]:
    precision = _average([r["precision"] for r in rows])
    recall = _average([r["recall"] for r in rows])
    ndcg = _average([r["ndcg"] for r in rows])
    return {
        "evaluated_queries": len(rows),
        "precision_at_k": precision,
        "recall_at_k": recall,
        "ndcg_at_k": ndcg,
        f"precision_at_{k}": precision,
        f"recall_at_{k}": recall,
        f"ndcg_at_{ndcg_k}": ndcg,
        "map": _average([r["ap"] for r in rows]),
        "mrr": _average([r["rr"] for r in rows]),
        "avg_latency_ms": _average([r["latency_ms"] for r in rows]),
    }


def evaluate(
    service: SearchService,
    queries: list[dict[str, str]],
    qrels: dict[str, list[int]],
    *,
    k: int = 5,
    ndcg_k: int = 10,
) -> dict[str, Any]:
    grouped: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    details: list[dict[str, Any]] = []
    for entry in queries:
        query = entry["query"]
        relevant = set(qrels.get(query, []))
        if not relevant:
            continue
        mode = entry["mode"]
        scorers = ["bm25f", "vsm"] if mode == "keyword" else ["default"]
        for scorer in scorers:
            try:
                result = service.search(
                    query,
                    mode=mode,
                    scorer="bm25f" if scorer == "default" else scorer,
                    page=1,
                    page_size=max(k, ndcg_k),
                )
            except SearchError as exc:
                details.append(
                    {
                        "query": query,
                        "mode": mode,
                        "scorer": scorer,
                        "error": f"{exc.code}: {exc.message}",
                    }
                )
                continue
            returned = [int(item["doc_id"]) for item in result["items"]]
            row = {
                "query": query,
                "mode": mode,
                "scorer": scorer,
                "returned": returned,
                "precision": _precision_at_k(returned, relevant, k),
                "recall": _recall_at_k(returned, relevant, k),
                "ap": _average_precision(returned, relevant),
                "ndcg": _ndcg_at_k(returned, relevant, ndcg_k),
                "rr": _reciprocal_rank(returned, relevant),
                "latency_ms": float(result["elapsed_ms"]),
            }
            grouped[mode][scorer].append(row)
            details.append(row)

    quality: dict[str, dict[str, Any]] = {}
    for mode in MODES:
        if not grouped.get(mode):
            continue
        quality[mode] = {
            scorer: _aggregate(rows, k, ndcg_k)
            for scorer, rows in grouped[mode].items()
        }

    keyword_rows = grouped.get("keyword", {})
    scorer_comparison = {
        scorer: _aggregate(keyword_rows.get(scorer, []), k, ndcg_k)
        for scorer in ("bm25f", "vsm")
    }
    evaluated_rows = [row for row in details if "error" not in row]
    # 整体 Precision@5 只统计正式评分器，剔除仅作对照基线的 vsm
    overall_rows = [row for row in evaluated_rows if row.get("scorer") != "vsm"]
    overall_precision_at_5 = _average(
        [
            _precision_at_k(row["returned"], set(qrels.get(row["query"], [])), 5)
            for row in overall_rows
        ]
    )
    return {
        "generated_at": _now_iso(),
        "pool_stats": pool_stats(queries),
        "k": k,
        "ndcg_k": ndcg_k,
        "evaluated_queries": len(
            {
                (row["query"], row["mode"])
                for row in evaluated_rows
            }
        ),
        "overall_precision_at_5": overall_precision_at_5,
        "quality": quality,
        "scorer_comparison": scorer_comparison,
        "details": details,
    }


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = (len(ordered) - 1) * percentile / 100.0
    lower = math.floor(index)
    upper = math.ceil(index)
    if lower == upper:
        return round(ordered[lower], 2)
    weight = index - lower
    return round(ordered[lower] * (1 - weight) + ordered[upper] * weight, 2)


def run_latency_suite(
    service: SearchService,
    queries: list[dict[str, str]],
    *,
    limit: int = 10,
) -> dict[str, Any]:
    samples: dict[str, list[float]] = defaultdict(list)
    doc_ids: list[int] = []

    def record(label: str, **kwargs: Any) -> None:
        try:
            result = service.search(kwargs.pop("query"), page_size=limit, **kwargs)
        except SearchError:
            return
        samples[label].append(float(result["elapsed_ms"]))
        if label == "keyword_bm25f":
            for item in result["items"][:2]:
                if item["doc_id"] not in doc_ids and len(doc_ids) < 6:
                    doc_ids.append(int(item["doc_id"]))

    keyword_queries = [q["query"] for q in queries if q["mode"] == "keyword"][:10]
    wildcard_queries = [q["query"] for q in queries if q["mode"] == "wildcard"][:10]
    semantic_queries = [q["query"] for q in queries if q["mode"] == "semantic"][:10]

    for query in keyword_queries:
        record("keyword_bm25f", query=query, scorer="bm25f")
        record("keyword_vsm", query=query, scorer="vsm")
        record("sort_time", query=query, sort="time")
        record("sort_hotness", query=query, sort="hotness")
    for query in wildcard_queries:
        record("wildcard", query=query, mode="wildcard")
    for query in semantic_queries:
        record("semantic", query=query, mode="semantic")
    for query in keyword_queries[:5]:
        started = time.perf_counter()
        service.suggest(query[:2], limit=8)
        samples["suggest"].append(round((time.perf_counter() - started) * 1000, 2))
    for doc_id in doc_ids:
        started = time.perf_counter()
        service.similar(doc_id, limit=5)
        samples["similar"].append(round((time.perf_counter() - started) * 1000, 2))

    return {
        label: {
            "samples": len(values),
            "p50_ms": _percentile(values, 50),
            "p95_ms": _percentile(values, 95),
            "max_ms": round(max(values), 2),
        }
        for label, values in samples.items()
        if values
    }


def run_qa_benchmark(
    settings: Settings,
    repo: Repository,
    *,
    samples: int = 20,
) -> dict[str, Any]:
    if not settings.llm_configured:
        return {
            "enabled": False,
            "reason": "LLM_API_KEY 未配置，跳过问答抽样评测",
            "items": [],
        }
    rows = repo.db.query_all(
        "SELECT doc_id, title FROM articles ORDER BY RANDOM() LIMIT ?", (samples,)
    )
    if not rows:
        return {"enabled": True, "reason": "语料为空，无问答样本", "items": []}

    qa_service = QAService(settings, repo)
    items: list[dict[str, Any]] = []

    async def _run() -> None:
        for index, row in enumerate(rows):
            doc_id = int(row["doc_id"])
            question, question_type = QA_QUESTIONS[index % len(QA_QUESTIONS)]
            started = time.perf_counter()
            ttft_ms: float | None = None
            parts: list[str] = []
            status = "ok"
            error = None
            try:
                prepared = qa_service.prepare(
                    QARequest(
                        reference_doc_ids=[doc_id],
                        question=question,
                        stream=True,
                    )
                )
                async for event in qa_service.stream_prepared(prepared):
                    if event["event"] == "delta":
                        if ttft_ms is None:
                            ttft_ms = round((time.perf_counter() - started) * 1000, 2)
                        parts.append(event["data"].get("content", ""))
                    elif event["event"] == "error":
                        status = "error"
                        error = event["data"].get("message")
            except Exception as exc:  # noqa: BLE001
                status = "error"
                error = str(exc)
            total_ms = round((time.perf_counter() - started) * 1000, 2)
            answer = "".join(parts).strip()
            if status == "ok" and not answer:
                status = "empty"
            items.append(
                {
                    "doc_id": doc_id,
                    "title": row["title"],
                    "question": question,
                    "question_type": question_type,
                    "status": status,
                    "error": error,
                    "ttft_ms": ttft_ms,
                    "total_ms": total_ms,
                    "answer": answer,
                    "answer_chars": len(answer),
                    "manual_check": {
                        "checked": False,
                        "faithful_to_source": None,
                        "refusal_correct": None,
                        "note": "",
                    },
                }
            )

    asyncio.run(_run())
    ttfts = [item["ttft_ms"] for item in items if item["ttft_ms"] is not None]
    totals = [item["total_ms"] for item in items if item["status"] == "ok"]
    return {
        "enabled": True,
        "samples": len(items),
        "ttft_p50_ms": _percentile(ttfts, 50),
        "ttft_p95_ms": _percentile(ttfts, 95),
        "total_p50_ms": _percentile(totals, 50),
        "total_p95_ms": _percentile(totals, 95),
        "items": items,
    }


def _manual_verdict(item: dict[str, Any]) -> str:
    """把单题人工核验结论渲染为表格文案。"""

    manual = item.get("manual_check") or {}
    if not manual.get("checked"):
        return "待核对"
    if item.get("question_type") == "未提及拒答":
        return "拒答正确" if manual.get("refusal_correct") else "拒答有误"
    return "忠实原文" if manual.get("faithful_to_source") else "存在偏差"


def summarize_manual_checks(qa: dict[str, Any] | None) -> dict[str, Any]:
    """按 ``manual_check`` 汇总事实性问题准确率与未提及问题拒答率。"""

    items = (qa or {}).get("items") or []
    summary: dict[str, Any] = {
        "total": len(items),
        "checked": sum(
            1 for item in items if (item.get("manual_check") or {}).get("checked")
        ),
    }
    summary["pending"] = summary["total"] - summary["checked"]
    for key, (question_type, field) in MANUAL_GROUPS.items():
        group = [item for item in items if item.get("question_type") == question_type]
        checked = [
            item
            for item in group
            if (item.get("manual_check") or {}).get("checked")
            and (item.get("manual_check") or {}).get(field) is not None
        ]
        correct = [item for item in checked if (item.get("manual_check") or {}).get(field)]
        rate = len(correct) / len(checked) if checked else None
        summary[key] = {
            "question_type": question_type,
            "total": len(group),
            "checked": len(checked),
            "correct": len(correct),
            "rate": round(rate, 4) if rate is not None else None,
            "threshold": MANUAL_PASS_THRESHOLD,
            "meets": rate is not None and rate >= MANUAL_PASS_THRESHOLD,
        }
    return summary


def load_report_inputs(eval_dir: Path) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """读取已留存的评测结果与人工核验问答样本，用于不重跑评测直接重生报告。"""

    eval_dir = Path(eval_dir)
    summary_path = eval_dir / "benchmark_result.json"
    if not summary_path.exists():
        raise FileNotFoundError(f"缺少已留存的评测结果：{summary_path}")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    qa_path = eval_dir / "qa_samples.json"
    # 人工核验结论留存在 qa_samples.json，优先于评测结果内的原始快照
    qa = (
        json.loads(qa_path.read_text(encoding="utf-8"))
        if qa_path.exists()
        else summary.get("qa")
    )
    return summary, qa


def build_markdown(
    summary: dict[str, Any],
    *,
    qa: dict[str, Any] | None = None,
) -> str:
    lines: list[str] = [
        "# 中文新闻信息检索系统评测报告",
        "",
        f"- 生成时间：{summary.get('generated_at', _now_iso())}",
        f"- 查询池规模：{summary['pool_stats']['total']} 组"
        f"（关键词 {summary['pool_stats']['keyword']} / "
        f"通配符 {summary['pool_stats']['wildcard']} / "
        f"语义 {summary['pool_stats']['semantic']}）",
        f"- 池化覆盖达标：{'是' if summary['pool_stats']['meets_minimum'] else '否'}",
        f"- 有效评测查询：{summary.get('evaluated_queries', 0)} 组",
        f"- 全体查询整体 Precision@5：{summary.get('overall_precision_at_5', 0):.4f}",
        "",
        "## 检索质量",
        "",
        "| 模式 | 评分器 | P@K | MAP | NDCG@K | MRR | 查询数 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for mode, scorers in summary.get("quality", {}).items():
        for scorer, metrics in scorers.items():
            lines.append(
                f"| {MODE_LABELS.get(mode, mode)} | {scorer} | "
                f"{metrics.get('precision_at_k', 0):.4f} | "
                f"{metrics.get('map', 0):.4f} | "
                f"{metrics.get('ndcg_at_k', 0):.4f} | "
                f"{metrics.get('mrr', 0):.4f} | "
                f"{metrics.get('evaluated_queries', 0)} |"
            )
    lines += [
        "",
        "## BM25F vs VSM（关键词查询）",
        "",
        "| 评分器 | P@K | MAP | NDCG@K | MRR | 平均延迟(ms) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for scorer, metrics in summary.get("scorer_comparison", {}).items():
        lines.append(
            f"| {scorer} | {metrics.get('precision_at_k', 0):.4f} | "
            f"{metrics.get('map', 0):.4f} | "
            f"{metrics.get('ndcg_at_k', 0):.4f} | "
            f"{metrics.get('mrr', 0):.4f} | "
            f"{metrics.get('avg_latency_ms', 0):.2f} |"
        )
    lines += [
        "",
        "## 服务端完整耗时（P50 / P95）",
        "",
        "| 场景 | 样本数 | P50(ms) | P95(ms) | 最大(ms) |",
        "| --- | --- | --- | --- | --- |",
    ]
    for label, metrics in summary.get("latency", {}).items():
        lines.append(
            f"| {label} | {metrics['samples']} | {metrics['p50_ms']:.2f} | "
            f"{metrics['p95_ms']:.2f} | {metrics['max_ms']:.2f} |"
        )
    if qa is not None:
        lines += ["", "## 问答抽样评测", ""]
        if not qa.get("enabled"):
            lines.append(f"- {qa.get('reason', '未启用')}")
        else:
            manual = summarize_manual_checks(qa)
            lines += [
                f"- 抽样篇数：{qa.get('samples', 0)}",
                f"- TTFT P50/P95：{qa.get('ttft_p50_ms', 0):.2f} / {qa.get('ttft_p95_ms', 0):.2f} ms",
                f"- 完整回答 P50/P95：{qa.get('total_p50_ms', 0):.2f} / {qa.get('total_p95_ms', 0):.2f} ms",
                "",
                "### 人工核验汇总（对照原文逐题核验）",
                "",
                "| 指标 | 题目数 | 已核对 | 正确 | 比例 | 目标 | 结论 |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
            labels = {
                "factual": "事实性问题回答准确率",
                "refusal": "未提及问题正确拒答率",
            }
            for key, label in labels.items():
                metrics = manual[key]
                rate = metrics["rate"]
                if rate is None:
                    rate_text, verdict = "—", "待核对"
                else:
                    rate_text = f"{rate * 100:.2f}%"
                    verdict = "达标" if metrics["meets"] else "未达标"
                lines.append(
                    f"| {label} | {metrics['total']} | {metrics['checked']} | "
                    f"{metrics['correct']} | {rate_text} | "
                    f"≥ {metrics['threshold'] * 100:.0f}% | {verdict} |"
                )
            lines += [
                "",
                f"- 人工核对进度：已核对 {manual['checked']} 题 · 待核对 {manual['pending']} 题",
                "",
                "| doc_id | 问题类型 | 状态 | TTFT(ms) | 总耗时(ms) | 答案字数 | 核对结论 | 问题 |",
                "| --- | --- | --- | --- | --- | --- | --- | --- |",
            ]
            for item in qa.get("items", []):
                ttft = item.get("ttft_ms")
                lines.append(
                    f"| {item['doc_id']} | {item.get('question_type', '-')} | "
                    f"{item['status']} | "
                    f"{ttft if ttft is not None else '-'} | "
                    f"{item['total_ms']:.2f} | {item['answer_chars']} | "
                    f"{_manual_verdict(item)} | "
                    f"{item['question']} |"
                )
    lines += ["", "---", "", "评测口径：服务端完整处理耗时（含摘要、相关搜索与日志写入）。"]
    return "\n".join(lines) + "\n"
