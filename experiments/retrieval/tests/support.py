from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence

import numpy as np

_TOKEN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+|[a-z0-9]+", re.IGNORECASE)


def _tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for match in _TOKEN_RE.findall(text.casefold()):
        if match[0].isascii():
            tokens.append(match)
        elif len(match) == 1:
            tokens.append(match)
        else:
            tokens.extend(match[index : index + 2] for index in range(len(match) - 1))
    return tokens


class FakeEncoder:
    """确定性离线假编码器：中文二元组哈希成 L2 归一化向量。"""

    model_id = "offline-fake-encoder-v1"
    query_instruction_version = "offline-fake-instruction-v1"

    def __init__(self, dim: int = 128) -> None:
        self.dim = dim
        self.degraded_reason: str | None = None

    def _encode(self, text: str) -> np.ndarray:
        vector = np.zeros(self.dim, dtype=np.float32)
        tokens = _tokens(text) or ["<empty>"]
        for token in tokens:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign
        norm = float(np.linalg.norm(vector))
        if norm <= 0.0:
            return vector
        return np.asarray(vector / norm, dtype=np.float32)

    def encode_queries(self, texts: Sequence[str]) -> np.ndarray:
        return np.stack([self._encode(text) for text in texts]).astype(np.float32)

    def encode_documents(self, texts: Sequence[str]) -> np.ndarray:
        return np.stack([self._encode(text) for text in texts]).astype(np.float32)


class FakeOverlapReranker:
    """确定性离线假重排器：查询与片段共享词元数越多分越高。"""

    model_id = "offline-fake-reranker-v1"

    def __init__(self) -> None:
        self.degraded_reason: str | None = None

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        query_tokens = set(_tokens(query))
        scores: list[float] = []
        for passage in passages:
            passage_tokens = set(_tokens(passage))
            scores.append(float(len(query_tokens & passage_tokens)))
        return scores
