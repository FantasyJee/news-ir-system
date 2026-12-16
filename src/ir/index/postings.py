"""带跳表指针的倒排记录表合并与位置倒排短语检查（课程第 2 讲）。

跳表步长取 ``floor(sqrt(L))``，用于 AND 交集、OR 并集、NOT 差集与位置相邻合并。
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from typing import Iterable, Sequence


def build_skip_index(ids: Sequence[int]) -> tuple[int, dict[int, int]]:
    """返回（步长，检查点位置 -> 目标 doc_id）。"""

    n = len(ids)
    if n == 0:
        return 1, {}
    step = max(1, math.floor(math.sqrt(n)))
    skips: dict[int, int] = {}
    for i in range(step, n, step):
        skips[i] = ids[i]
    return step, skips


def skip_intersection(ids_a: Sequence[int], ids_b: Sequence[int]) -> list[int]:
    """使用跳表指针求两个升序 docID 序列的交集（检查点直接定位，避免逐项扫描）。"""

    step, skips = build_skip_index(ids_a)
    if not skips:
        if len(ids_a) <= len(ids_b):
            other = set(ids_b)
            return [x for x in ids_a if x in other]
        other = set(ids_a)
        return [x for x in ids_b if x in other]
    skip_positions = list(range(step, len(ids_a), step))
    skip_targets = [ids_a[i] for i in skip_positions]
    result: list[int] = []
    i = j = 0
    while i < len(ids_a) and j < len(ids_b):
        a, b = ids_a[i], ids_b[j]
        if a == b:
            result.append(a)
            i += 1
            j += 1
        elif a < b:
            # 二分定位最后一个目标值 <= b 的检查点，O(1) 完成一次跨步跳转
            k = bisect.bisect_right(skip_targets, b) - 1
            if k >= 0 and skip_positions[k] > i:
                i = skip_positions[k]
            else:
                i += 1
        else:
            j += 1
    return result


def intersect_many(lists: Iterable[Sequence[int]]) -> list[int]:
    lists = [list(x) for x in lists if x is not None]
    if not lists:
        return []
    lists.sort(key=len)
    result = list(lists[0])
    for other in lists[1:]:
        if not result:
            break
        result = skip_intersection(result, other)
    return result


def union_many(lists: Iterable[Sequence[int]]) -> list[int]:
    merged: set[int] = set()
    for lst in lists:
        merged.update(lst)
    return sorted(merged)


def difference(ids_a: Sequence[int], ids_b: Sequence[int]) -> list[int]:
    exclude = set(ids_b)
    return [x for x in ids_a if x not in exclude]


# ---------------------------------------------------------------------------
# 位置倒排与短语检查
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PositionalTerm:
    term: str
    positions_by_doc: dict[int, tuple[int, ...]]


def find_phrase_positions(
    term_positions: dict[str, Sequence[int]], terms: Sequence[str]
) -> list[int]:
    """返回短语起始位置列表（要求词项位置严格相邻）。"""

    if not terms:
        return []
    for t in terms:
        if t not in term_positions or not term_positions[t]:
            return []
    first = term_positions[terms[0]]
    if len(terms) == 1:
        return list(first)
    followers = [set(term_positions[t]) for t in terms[1:]]
    matches: list[int] = []
    for start in first:
        if all((start + offset + 1) in followers[offset] for offset in range(len(followers))):
            matches.append(start)
    return matches


def phrase_docs(
    positional_index: dict[str, dict[int, tuple[int, ...]]],
    terms: Sequence[str],
) -> dict[int, list[int]]:
    """跨多个词项位置表求短语命中：返回 doc_id -> 起始位置列表。"""

    if not terms:
        return {}
    first_term = terms[0]
    if first_term not in positional_index:
        return {}
    result: dict[int, list[int]] = {}
    for doc_id, positions in positional_index[first_term].items():
        matched: list[int] = []
        for start in positions:
            ok = True
            for offset, term in enumerate(terms[1:], start=1):
                doc_positions = positional_index.get(term, {}).get(doc_id)
                if doc_positions is None or (start + offset) not in doc_positions:
                    ok = False
                    break
            if ok:
                matched.append(start)
        if matched:
            result[doc_id] = matched
    return result


def merge_positional_candidates(
    docs_a: dict[int, list[int]], docs_b: dict[int, list[int]]
) -> list[int]:
    return sorted(set(docs_a) & set(docs_b))
