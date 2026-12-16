"""基于 fastembed（ONNX Runtime）+ BAAI/bge-small-zh-v1.5 的本地离线句向量编码器。

模型缓存固定绑定 data/models/fastembed/，断网亦可加载；输出 L2 归一化 float32 向量。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import numpy as np

from ..config import Settings

logger = logging.getLogger(__name__)

QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


class EmbeddingUnavailable(RuntimeError):
    """本地向量模型不可用（未下载且无法联网，或运行环境缺少依赖）。"""


class Embedder:
    def __init__(self, settings: Settings, model_name: str | None = None):
        self.settings = settings
        self.model_name = model_name or settings.embedding_model
        self.cache_dir = Path(settings.models_dir)
        self._model = None
        self._failed_reason: str | None = None

    @property
    def available(self) -> bool:
        try:
            self._ensure_model()
            return True
        except EmbeddingUnavailable:
            return False

    def _ensure_model(self):
        if self._model is not None:
            return self._model
        if self._failed_reason is not None:
            raise EmbeddingUnavailable(self._failed_reason)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        if self.settings.hf_endpoint:
            os.environ.setdefault("HF_ENDPOINT", self.settings.hf_endpoint)
        os.environ.setdefault("HF_HUB_CACHE", str(self.cache_dir))
        try:
            from fastembed import TextEmbedding

            self._model = TextEmbedding(model_name=self.model_name, cache_dir=str(self.cache_dir))
        except Exception as exc:  # noqa: BLE001
            self._failed_reason = f"本地句向量模型加载失败：{exc}"
            logger.warning(self._failed_reason)
            raise EmbeddingUnavailable(self._failed_reason) from exc
        return self._model

    def encode(
        self,
        texts: list[str],
        *,
        batch_size: int | None = None,
        is_query: bool = False,
    ) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.settings.embedding_dim), dtype=np.float32)
        model = self._ensure_model()
        payload = [f"{QUERY_PREFIX}{t}" for t in texts] if is_query else list(texts)
        try:
            vectors = list(model.embed(payload, batch_size=batch_size or self.settings.embed_batch_size))
        except TypeError:
            vectors = list(model.embed(payload))
        arr = np.asarray(vectors, dtype=np.float32)
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return (arr / norms).astype(np.float32)

    def encode_one(self, text: str, *, is_query: bool = False) -> np.ndarray:
        return self.encode([text], is_query=is_query)[0]


class HashEmbedder:
    """确定性哈希向量编码器：用于离线测试与模型不可用时的可运行降级。

    通过字符/词项哈希构造固定维度向量，不依赖外部模型，但语义能力有限。
    """

    def __init__(self, dim: int = 512):
        self.dim = dim

    def encode(
        self,
        texts: list[str],
        *,
        batch_size: int | None = None,
        is_query: bool = False,
    ) -> np.ndarray:
        import zlib

        from ..text.analyzer import tokenize, char_bigrams

        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            features: list[str] = []
            features.extend(tokenize(text))
            features.extend(char_bigrams(text))
            for feat in features:
                # 内置 hash() 每个进程随机化，改用 CRC32 保证跨进程确定性
                h = zlib.crc32(feat.encode("utf-8")) & 0x7FFFFFFF
                bucket = h % self.dim
                sign = 1.0 if (h >> 8) & 1 else -1.0
                out[i, bucket] += sign
        norms = np.linalg.norm(out, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return (out / norms).astype(np.float32)

    def encode_one(self, text: str, *, is_query: bool = False) -> np.ndarray:
        return self.encode([text], is_query=is_query)[0]
