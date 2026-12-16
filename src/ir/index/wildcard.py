"""轮排索引（Permuterm）+ 2-gram 词典索引 + 跨分词边界受限原文校验（课程第 3 讲）。"""

from __future__ import annotations

import bisect
import fnmatch
import heapq
import json
import re
import struct
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterable

PERMUTERM_FILE = "permuterm.bin"
BIGRAM_FILE = "bigram_index.bin"

_END = "$"
_BOUNDARY_CHAR = r"[^，。！？；：、,.!?;:\s]"
_MAX_GAP = 8
_GAP = re.compile(_BOUNDARY_CHAR + "*")


def _write_str(f, s: str) -> None:
    data = s.encode("utf-8")
    f.write(struct.pack("<I", len(data)))
    f.write(data)


def _read_str(f) -> str:
    (length,) = struct.unpack("<I", f.read(4))
    return f.read(length).decode("utf-8")


def build_rotations(terms: Iterable[str]) -> list[tuple[str, str]]:
    rotations: list[tuple[str, str]] = []
    for term in terms:
        if not term:
            continue
        padded = term + _END
        for i in range(len(padded)):
            rotations.append((padded[i:] + padded[:i], term))
    rotations.sort(key=lambda x: x[0])
    return rotations


def permutation_query(pattern: str) -> str | None:
    """将单 ``*`` 通配模式旋转为轮排前缀查询串。"""

    if pattern.count("*") != 1:
        return None
    left, right = pattern.split("*")
    if left and right:
        return right + _END + left
    if left:
        return _END + left
    return right + _END


@lru_cache(maxsize=256)
def normalize_pattern(pattern: str) -> str:
    """相邻星号等价于一个星号，不能借此突破跨词最大跨度。"""

    return re.sub(r"\*+", "*", pattern.strip().lower().replace("＊", "*").replace("？", "?"))


@lru_cache(maxsize=256)
def _compile_term_regex(pattern: str) -> re.Pattern[str]:
    # fnmatch 的原子组避免多星号逐层回溯。仅 * 和 ? 有特殊含义。
    return re.compile(fnmatch.translate(pattern.replace("[", "[[]")))


@lru_cache(maxsize=256)
def compile_boundary_regex(pattern: str) -> re.Pattern[str]:
    """跨分词边界受限正则：``?`` 匹配 1 个字符，``*`` 最多跨 8 个非标点字符。"""

    parts: list[str] = []
    for ch in pattern:
        if ch == "*":
            parts.append(_BOUNDARY_CHAR + f"{{0,{_MAX_GAP}}}")
        elif ch == "?":
            parts.append(_BOUNDARY_CHAR)
        else:
            parts.append(re.escape(ch))
    flags = re.IGNORECASE if pattern.lower() != pattern.upper() else 0
    return re.compile("".join(parts), flags)


def literal_segments(pattern: str) -> list[str]:
    return [seg for seg in re.split(r"[*?]+", pattern) if seg]


def has_valid_literal(pattern: str) -> bool:
    return any(re.search(r"[\w\u4e00-\u9fff]", seg) for seg in literal_segments(pattern))


@lru_cache(maxsize=256)
def _gap_blocks(pattern: str) -> tuple[tuple[re.Pattern[str], int, int, int], ...]:
    """把 *??* 等连续通配符合并为空隙，返回从右往左的固定宽度片段与右侧间距。"""

    pieces = re.split(r"(\*(?:\?+\*)*)", pattern)
    pieces.append("")
    blocks = []
    for part, gap in zip(pieces[::2], pieces[1::2]):
        fixed = compile_boundary_regex(part)
        overlapping = re.compile(f"(?={fixed.pattern})", fixed.flags)
        low = gap.count("?")
        high = low + gap.count("*") * _MAX_GAP
        blocks.append((overlapping, len(part), low, high))
    return tuple(reversed(blocks))


def _multi_gap_matches(pattern: str, text: str) -> list[str]:
    """从右向左合并可达的固定长度片段，二分定位最远的有效后继。

    保留每段的重叠命中及最贪心的可行后继，最终输出与 finditer 一样互不重叠。
    避免长重复文本上的多重 {0,8} 组合回溯。
    """

    ends: dict[int, int] = {}
    for overlapping, width, low, high in _gap_blocks(pattern):
        starts = list(ends)
        current: dict[int, int] = {}
        for match in overlapping.finditer(text):
            start = match.start()
            end = start + width
            if not ends:
                current[start] = end
                continue
            # 不允许间距跨标点。_GAP 可匹配空串，因此 match 总是成功。
            limit = _GAP.match(text, end, end + high).end()
            idx = bisect.bisect_right(starts, limit) - 1
            if idx >= 0 and starts[idx] >= end + low:
                current[start] = ends[starts[idx]]
        if not current:
            return []
        ends = current
    matches = []
    cursor = 0
    for start, end in ends.items():
        if start >= cursor:
            matches.append(text[start:end])
            cursor = end
    return matches


def find_pattern_matches(pattern: str, text: str) -> list[str]:
    # 无锚点的原文查找中，首尾星号取空串不影响是否命中。这样也避免把前后
    # 无关的八个字一起高亮，并让正则引擎可以直接定位固定前缀。
    pattern = normalize_pattern(pattern).strip("*")
    if not pattern or not text:
        return []
    stars = pattern.count("*")
    if len(pattern) - stars > len(text):
        return []
    # 两个及以内的空隙最多 9² 种组合，直接用 C 实现的匹配器更快。
    if stars > 2:
        return _multi_gap_matches(pattern, text)
    return compile_boundary_regex(pattern).findall(text)


class WildcardIndex:
    def __init__(self, terms: list[str], rotations: list[tuple[str, str]], bigrams: dict[str, list[int]]):
        self.terms = terms
        # 轮排键与原词引用分列保存，同一原词由多次轮排共享。
        self.rotation_keys = [key for key, _ in rotations]
        self._rotation_terms = [term for _, term in rotations]
        self.bigrams = bigrams

    @property
    def vocab_size(self) -> int:
        return len(self.terms)

    def permuterm_expand(self, pattern: str) -> list[str]:
        query = permutation_query(pattern)
        if query is None:
            return []
        return self._rotation_prefix(query)

    def _rotation_prefix(self, query: str) -> list[str]:
        i = bisect.bisect_left(self.rotation_keys, query)
        out: list[str] = []
        seen: set[str] = set()
        while i < len(self.rotation_keys) and self.rotation_keys[i].startswith(query):
            term = self._rotation_terms[i]
            if term not in seen:
                seen.add(term)
                out.append(term)
            i += 1
        return out

    def bigram_candidates(self, pattern: str) -> list[str]:
        # 建索引时已有首尾 $，例如“大?会”可直接取 $大 与 会$ 的交集。
        grams = {
            seg[i : i + 2]
            for seg in literal_segments(_END + pattern + _END)
            for i in range(len(seg) - 1)
        }
        if not grams:
            # *中*、?中? 等单字模式也能在轮排表里直接定位，避免整词表扫描。
            segments = literal_segments(pattern)
            if segments:
                return self._rotation_prefix(segments[0])
            return list(self.terms)
        groups: list[list[int]] = []
        for g in grams:
            ids = self.bigrams.get(g)
            if not ids:
                return []
            groups.append(ids)
        groups.sort(key=len)
        candidate_ids = set(groups[0])
        for group in groups[1:]:
            candidate_ids.intersection_update(group)
            if not candidate_ids:
                return []
        return [self.terms[i] for i in candidate_ids]

    def expand(
        self,
        pattern: str,
        *,
        df_of: Callable[[str], int] | None = None,
        max_terms: int = 200,
    ) -> tuple[list[str], bool]:
        """返回（匹配词项，是否发生截断）。"""

        pattern = normalize_pattern(pattern)
        if _END in pattern:
            return [], False  # 轮排表使用的哨兵字符不属于真实词项
        stars = pattern.count("*")
        if stars == 1 and "?" not in pattern:
            candidates = self.permuterm_expand(pattern)
        elif stars == 2 and pattern.startswith("*") and pattern.endswith("*") and "?" not in pattern:
            candidates = self._rotation_prefix(pattern[1:-1])
        else:
            regex = _compile_term_regex(pattern)
            candidates = [t for t in self.bigram_candidates(pattern) if regex.match(t)]
        truncated = len(candidates) > max_terms
        key = (lambda t: (-df_of(t), t)) if df_of is not None else None
        if truncated:
            return heapq.nsmallest(max_terms, candidates, key=key), True
        candidates.sort(key=key)
        return candidates, False

    def save(self, out_dir: Path) -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        with open(out_dir / PERMUTERM_FILE, "wb") as f:
            f.write(struct.pack("<I", len(self.rotation_keys)))
            for rotated, term in zip(self.rotation_keys, self._rotation_terms):
                _write_str(f, rotated)
                _write_str(f, term)
        with open(out_dir / BIGRAM_FILE, "wb") as f:
            f.write(struct.pack("<I", len(self.bigrams)))
            for gram, ids in sorted(self.bigrams.items()):
                _write_str(f, gram)
                f.write(struct.pack("<I", len(ids)))
                f.write(struct.pack(f"<{len(ids)}I", *ids))
        (out_dir / "wildcard_terms.json").write_text(
            json.dumps(self.terms, ensure_ascii=False), encoding="utf-8"
        )

    @classmethod
    def load(cls, out_dir: Path) -> "WildcardIndex | None":
        base = Path(out_dir)
        term_path = base / "wildcard_terms.json"
        if not term_path.exists():
            return None
        terms = json.loads(term_path.read_text(encoding="utf-8"))
        # 每个词项有多次轮排，共享同一个原词字符串。
        originals = {term: term for term in terms}
        index = cls(terms, [], {})
        with open(base / PERMUTERM_FILE, "rb") as f:
            (count,) = struct.unpack("<I", f.read(4))
            for _ in range(count):
                index.rotation_keys.append(_read_str(f))
                index._rotation_terms.append(originals[_read_str(f)])
        bigrams: dict[str, list[int]] = {}
        with open(base / BIGRAM_FILE, "rb") as f:
            (count,) = struct.unpack("<I", f.read(4))
            for _ in range(count):
                gram = _read_str(f)
                (n,) = struct.unpack("<I", f.read(4))
                bigrams[gram] = list(struct.unpack(f"<{n}I", f.read(4 * n)))
        index.bigrams = bigrams
        return index


def build_wildcard_files(out_dir: Path, terms: list[str]) -> WildcardIndex:
    terms = sorted(set(terms))
    rotations = build_rotations(terms)
    bigrams: dict[str, list[int]] = {}
    for i, term in enumerate(terms):
        padded = _END + term + _END
        for j in range(len(padded) - 1):
            gram = padded[j : j + 2]
            bigrams.setdefault(gram, []).append(i)
    index = WildcardIndex(terms, rotations, bigrams)
    index.save(out_dir)
    return index
