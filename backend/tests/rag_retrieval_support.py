from __future__ import annotations

import hashlib
import math
import re
import uuid
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.rag.importer import import_knowledge
from app.rag.schema import DEFAULT_SOURCE_DIR, chunk_id_for, document_id_for

_TOKEN_RE = re.compile(r"[\u3400-\u9fff]+|[a-z0-9]+", re.IGNORECASE)

FIXED_STUDENT_URL = "https://kyfw.12306.cn/otn/gonggao/student.html"
FIXED_REGULATION_URL = "https://kyfw.12306.cn/otn/gonggao/saleTicketMeans.html"
FIXED_REFUND_URL = "https://kyfw.12306.cn/otn/gonggao/windowRefund.html"


def fake_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for match in _TOKEN_RE.findall(text.casefold()):
        if match[0].isascii():
            tokens.append(match)
            continue
        if len(match) == 1:
            tokens.append(match)
        else:
            tokens.extend(match[index : index + 2] for index in range(len(match) - 1))
    return tokens


class HashingEncoder:
    """确定性本地假编码器：按中文二元组哈希成单位向量，不加载任何模型。"""

    model_id = "fake-hash-encoder-v1"

    def __init__(
        self,
        *,
        dim: int = 128,
        model_id: str | None = None,
        fail: Exception | None = None,
        degraded_reason: str | None = None,
    ) -> None:
        self.dim = dim
        if model_id is not None:
            self.model_id = model_id
        self.fail = fail
        self.degraded_reason = degraded_reason
        self.queries: list[str] = []
        self.documents: list[str] = []

    def _encode_one(self, text: str) -> np.ndarray:
        vector = np.zeros(self.dim, dtype=np.float32)
        tokens = fake_tokens(text)
        if not tokens:
            tokens = ["<empty>"]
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
        if self.fail is not None:
            raise self.fail
        self.queries.extend(texts)
        return np.stack([self._encode_one(text) for text in texts]).astype(np.float32)

    def encode_documents(self, texts: Sequence[str]) -> np.ndarray:
        if self.fail is not None:
            raise self.fail
        self.documents.extend(texts)
        return np.stack([self._encode_one(text) for text in texts]).astype(np.float32)


class WeightedReranker:
    """确定性假重排器：按片段包含的关键词权重求和。"""

    def __init__(
        self,
        weights: Sequence[tuple[str, float]] = (),
        *,
        fail: Exception | None = None,
        degraded_reason: str | None = None,
    ) -> None:
        self.weights = list(weights)
        self.fail = fail
        self.degraded_reason = degraded_reason
        self.calls: list[tuple[str, list[str]]] = []

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        if self.fail is not None:
            raise self.fail
        self.calls.append((query, list(passages)))
        scores: list[float] = []
        for passage in passages:
            score = 0.0
            for keyword, weight in self.weights:
                if keyword in passage:
                    score += weight
            scores.append(float(score))
        return scores


class FixedIndexReranker(WeightedReranker):
    pass


def prepare_fixed_database(settings: Settings) -> Database:
    upgrade_database(settings.database_url)
    database = Database(settings)
    summary = import_knowledge(DEFAULT_SOURCE_DIR, database)
    assert summary.ok
    return database


def prepare_corpus_database(settings: Settings, source_dir: Path) -> Database:
    upgrade_database(settings.database_url)
    database = Database(settings)
    summary = import_knowledge(source_dir, database)
    assert summary.ok
    return database


def fixed_chunk_id(source_url: str, version: str, position: int) -> uuid.UUID:
    return chunk_id_for(document_id_for(source_url, version), position)


def fixed_document_id(source_url: str, version: str) -> uuid.UUID:
    return document_id_for(source_url, version)


def unit(vector: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vector))
    assert norm > 0 and math.isfinite(norm)
    return vector / norm
