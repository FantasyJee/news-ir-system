"""Gap 差值编码与 Variable-Byte（VB）变长字节编解码（课程第 5 讲）。

支持倒排 docID、词项位置序列的无损压缩，并提供压缩前后字节数计量。
"""

from __future__ import annotations

import math
from dataclasses import dataclass


def vb_encode_number(n: int) -> bytes:
    if n < 0:
        raise ValueError("VB 编码只支持非负整数")
    groups = [n & 0x7F]
    n >>= 7
    while n > 0:
        groups.append((n & 0x7F) | 0x80)
        n >>= 7
    groups.reverse()
    return bytes(groups)


def vb_decode_at(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    while True:
        if offset >= len(data):
            raise ValueError("VB 数据不完整")
        b = data[offset]
        offset += 1
        value = (value << 7) | (b & 0x7F)
        if not (b & 0x80):
            return value, offset


def vb_decode_stream(data: bytes, offset: int, count: int) -> tuple[list[int], int]:
    values: list[int] = []
    for _ in range(count):
        v, offset = vb_decode_at(data, offset)
        values.append(v)
    return values, offset


def gap_encode(numbers: list[int] | tuple[int, ...]) -> bytes:
    """对升序非负整数序列做 Gap 差值后 VB 编码。"""

    out = bytearray()
    prev = 0
    for n in numbers:
        if n < prev:
            raise ValueError("Gap 编码要求升序序列")
        out.extend(vb_encode_number(n - prev))
        prev = n
    return bytes(out)


def gap_decode(data: bytes, count: int, start: int = 0) -> list[int]:
    gaps, _ = vb_decode_stream(data, 0, count)
    values: list[int] = []
    prev = start
    for g in gaps:
        prev += g
        values.append(prev)
    return values


def encode_sorted_numbers(numbers: list[int]) -> bytes:
    return gap_encode(numbers)


def decode_sorted_numbers(data: bytes, count: int) -> list[int]:
    return gap_decode(data, count)


# ---------------------------------------------------------------------------
# 倒排记录表与位置表序列化（含跳表检查点）
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Posting:
    doc_id: int
    title_tf: int
    body_tf: int


@dataclass(frozen=True, slots=True)
class DocPositions:
    doc_id: int
    positions: tuple[int, ...]


def _write_vb(out: bytearray, n: int) -> None:
    out.extend(vb_encode_number(n))


def encode_postings(postings: list[Posting]) -> tuple[bytes, int]:
    """编码 (doc_id_gap, title_tf, body_tf)，返回（blob，压缩前字节数）。"""

    count = len(postings)
    step = max(1, math.floor(math.sqrt(count))) if count else 1
    data = bytearray()
    prev = 0
    for i, p in enumerate(postings):
        _write_vb(data, p.doc_id - prev)
        _write_vb(data, p.title_tf)
        _write_vb(data, p.body_tf)
        prev = p.doc_id
    checkpoint_bytes = bytearray()
    checkpoints: list[tuple[int, int]] = []
    if count > step:
        # 重新计算每个检查点对应的字节偏移
        offset = 0
        prev = 0
        for i, p in enumerate(postings):
            if i > 0 and i % step == 0:
                checkpoints.append((p.doc_id, offset))
            _ = p.doc_id - prev
            offset += len(vb_encode_number(p.doc_id - prev))
            offset += len(vb_encode_number(p.title_tf))
            offset += len(vb_encode_number(p.body_tf))
            prev = p.doc_id
    _write_vb(checkpoint_bytes, count)
    _write_vb(checkpoint_bytes, len(checkpoints))
    for doc_id, off in checkpoints:
        _write_vb(checkpoint_bytes, doc_id)
        _write_vb(checkpoint_bytes, off)
    blob = bytes(checkpoint_bytes + data)
    raw_size = count * 12
    return blob, raw_size


def decode_postings(blob: bytes) -> list[Posting]:
    count, offset = vb_decode_at(blob, 0)
    n_ckpt, offset = vb_decode_at(blob, offset)
    for _ in range(n_ckpt):
        _, offset = vb_decode_at(blob, offset)
        _, offset = vb_decode_at(blob, offset)
    postings: list[Posting] = []
    prev = 0
    for _ in range(count):
        gap, offset = vb_decode_at(blob, offset)
        ttf, offset = vb_decode_at(blob, offset)
        btf, offset = vb_decode_at(blob, offset)
        prev += gap
        postings.append(Posting(prev, ttf, btf))
    return postings


def postings_skip_checkpoints(blob: bytes) -> list[tuple[int, int]]:
    _, offset = vb_decode_at(blob, 0)
    n_ckpt, offset = vb_decode_at(blob, offset)
    out: list[tuple[int, int]] = []
    for _ in range(n_ckpt):
        doc_id, offset = vb_decode_at(blob, offset)
        off, offset = vb_decode_at(blob, offset)
        out.append((doc_id, off))
    return out


def encode_positions(entries: list[DocPositions]) -> tuple[bytes, int]:
    """编码 (doc_id_gap, pos_count, pos_gap...)，返回（blob，压缩前字节数）。"""

    count = len(entries)
    step = max(1, math.floor(math.sqrt(count))) if count else 1
    data = bytearray()
    prev_doc = 0
    for e in entries:
        _write_vb(data, e.doc_id - prev_doc)
        _write_vb(data, len(e.positions))
        prev_pos = 0
        for pos in e.positions:
            _write_vb(data, pos - prev_pos)
            prev_pos = pos
        prev_doc = e.doc_id
    checkpoint_bytes = bytearray()
    checkpoints: list[tuple[int, int]] = []
    if count > step:
        offset = 0
        prev_doc = 0
        for i, e in enumerate(entries):
            if i > 0 and i % step == 0:
                checkpoints.append((e.doc_id, offset))
            offset += len(vb_encode_number(e.doc_id - prev_doc))
            offset += len(vb_encode_number(len(e.positions)))
            prev_pos = 0
            for pos in e.positions:
                offset += len(vb_encode_number(pos - prev_pos))
                prev_pos = pos
            prev_doc = e.doc_id
    _write_vb(checkpoint_bytes, count)
    _write_vb(checkpoint_bytes, len(checkpoints))
    for doc_id, off in checkpoints:
        _write_vb(checkpoint_bytes, doc_id)
        _write_vb(checkpoint_bytes, off)
    blob = bytes(checkpoint_bytes + data)
    raw_size = sum(8 + 4 * len(e.positions) for e in entries)
    return blob, raw_size


def decode_positions(blob: bytes) -> list[DocPositions]:
    count, offset = vb_decode_at(blob, 0)
    n_ckpt, offset = vb_decode_at(blob, offset)
    for _ in range(n_ckpt):
        _, offset = vb_decode_at(blob, offset)
        _, offset = vb_decode_at(blob, offset)
    entries: list[DocPositions] = []
    prev_doc = 0
    for _ in range(count):
        gap, offset = vb_decode_at(blob, offset)
        n_pos, offset = vb_decode_at(blob, offset)
        prev_doc += gap
        prev_pos = 0
        positions: list[int] = []
        for _ in range(n_pos):
            pgap, offset = vb_decode_at(blob, offset)
            prev_pos += pgap
            positions.append(prev_pos)
        entries.append(DocPositions(prev_doc, tuple(positions)))
    return entries


def compression_ratio(raw_size: int, compressed_size: int) -> float:
    if compressed_size <= 0:
        return 0.0
    return round(raw_size / compressed_size, 3)
