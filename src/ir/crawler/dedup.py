"""两级去重：URL 规范化精确去重 + 同站近 30 天 64 位 SimHash 近似去重。"""

from __future__ import annotations

import hashlib
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..storage.repository import Repository
from ..text.analyzer import normalize_text, tokenize

TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "spm",
    "from",
    "share",
    "share_token",
    "scene",
    "clicktime",
    "enterid",
    "weibo_id",
    "tt_from",
    "promote",
}
TRACKING_PREFIXES = ("utm_", "spm", "share_")


def canonicalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    parts = urlsplit(url)
    scheme = "https"
    host = (parts.hostname or "").lower()
    if not host:
        return url
    port = parts.port
    if port in (80, 443):
        port = None
    netloc = host
    if port:
        netloc = f"{host}:{port}"
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    query_pairs = []
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        k_lower = k.lower()
        if k_lower in TRACKING_PARAMS or any(k_lower.startswith(p) for p in TRACKING_PREFIXES):
            continue
        query_pairs.append((k, v))
    query_pairs.sort()
    return urlunsplit((scheme, netloc, path, urlencode(query_pairs), ""))


def _hash64(token: str) -> int:
    digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big")


def simhash64(text: str) -> int:
    """计算 64 位 SimHash，返回有符号整数以适配 SQLite INTEGER。"""

    normalized = normalize_text(text)
    tokens = tokenize(normalized, drop_stopwords=False)
    if not tokens:
        return 0
    weights: dict[str, int] = {}
    for token in tokens:
        if len(token) < 2:
            continue
        weights[token] = weights.get(token, 0) + 1
    compact = "".join(normalized.split())
    for i in range(len(compact) - 1):
        bigram = compact[i : i + 2]
        weights[bigram] = weights.get(bigram, 0) + 1
    bit_sums = [0] * 64
    for feature, weight in weights.items():
        h = _hash64(feature)
        for bit in range(64):
            if (h >> bit) & 1:
                bit_sums[bit] += weight
            else:
                bit_sums[bit] -= weight
    fingerprint = 0
    for bit in range(64):
        if bit_sums[bit] > 0:
            fingerprint |= 1 << bit
    if fingerprint >= 1 << 63:
        fingerprint -= 1 << 64
    return fingerprint


def hamming_distance(a: int, b: int) -> int:
    return ((a & 0xFFFFFFFFFFFFFFFF) ^ (b & 0xFFFFFFFFFFFFFFFF)).bit_count()


class DedupChecker:
    """按站点维护规范化 URL 集合与近 30 天 SimHash 指纹。"""

    def __init__(self, repo: Repository, source_id: str, *, window_days: int = 30):
        self.repo = repo
        self.source_id = source_id
        self.urls = repo.get_canonical_urls(source_id)
        self.simhashes = repo.get_recent_simhashes(
            source_id, int(time.time()) - window_days * 86400
        )

    def is_duplicate(self, url_canonical: str, content_simhash: int) -> bool:
        if url_canonical in self.urls:
            return True
        for _doc_id, fingerprint in self.simhashes:
            if hamming_distance(fingerprint, content_simhash) <= 3:
                return True
        return False

    def add(self, url_canonical: str, content_simhash: int, doc_id: int | None = None) -> None:
        self.urls.add(url_canonical)
        self.simhashes.append((doc_id or -1, content_simhash))
