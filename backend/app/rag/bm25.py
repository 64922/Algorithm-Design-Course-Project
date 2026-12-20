"""本地中文 BM25 关键词索引：构建、校验载荷与受限候选打分。"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.rag.tokenization import TOKENIZER_VERSION

BM25_K1 = 1.5
BM25_B = 0.75
BM25_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class BM25Index:
    num_docs: int
    avgdl: float
    doc_lengths: tuple[int, ...]
    postings: dict[str, tuple[tuple[int, int], ...]]

    @classmethod
    def from_payload(cls, payload: object) -> BM25Index:
        if not isinstance(payload, dict):
            raise ValueError("BM25 索引格式不合法")
        data: dict[str, Any] = payload
        if data.get("schema_version") != BM25_SCHEMA_VERSION:
            raise ValueError("BM25 索引版本不匹配")
        if data.get("tokenizer_version") != TOKENIZER_VERSION:
            raise ValueError("关键词索引分词版本不匹配")
        num_docs = data.get("num_docs")
        avgdl = data.get("avgdl")
        doc_lengths_raw = data.get("doc_lengths")
        postings_raw = data.get("postings")
        if not isinstance(num_docs, int) or isinstance(num_docs, bool) or num_docs < 0:
            raise ValueError("BM25 num_docs 不合法")
        if not isinstance(avgdl, (int, float)) or isinstance(avgdl, bool):
            raise ValueError("BM25 avgdl 不合法")
        avgdl_value = float(avgdl)
        if not math.isfinite(avgdl_value) or avgdl_value < 0:
            raise ValueError("BM25 avgdl 不合法")
        if not isinstance(doc_lengths_raw, list) or len(doc_lengths_raw) != num_docs:
            raise ValueError("BM25 文档长度数量不匹配")
        doc_lengths: list[int] = []
        for value in doc_lengths_raw:
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError("BM25 文档长度不合法")
            doc_lengths.append(value)
        if not isinstance(postings_raw, dict):
            raise ValueError("BM25 postings 不合法")
        postings: dict[str, tuple[tuple[int, int], ...]] = {}
        for term, entries in postings_raw.items():
            if not isinstance(term, str) or not term:
                raise ValueError("BM25 term 不合法")
            if not isinstance(entries, list):
                raise ValueError("BM25 posting 不合法")
            parsed: list[tuple[int, int]] = []
            seen: set[int] = set()
            for entry in entries:
                if (
                    not isinstance(entry, list)
                    or len(entry) != 2
                    or not all(
                        isinstance(item, int) and not isinstance(item, bool)
                        for item in entry
                    )
                ):
                    raise ValueError("BM25 posting 条目不合法")
                index, frequency = int(entry[0]), int(entry[1])
                if not 0 <= index < num_docs or frequency <= 0 or index in seen:
                    raise ValueError("BM25 posting 越界或重复")
                seen.add(index)
                parsed.append((index, frequency))
            if parsed != sorted(parsed, key=lambda item: item[0]):
                raise ValueError("BM25 posting 未按文档顺序排序")
            postings[term] = tuple(parsed)
        return cls(
            num_docs=num_docs,
            avgdl=avgdl_value,
            doc_lengths=tuple(doc_lengths),
            postings=postings,
        )

    def to_payload(self) -> dict[str, object]:
        return {
            "schema_version": BM25_SCHEMA_VERSION,
            "tokenizer_version": TOKENIZER_VERSION,
            "num_docs": self.num_docs,
            "avgdl": self.avgdl,
            "doc_lengths": list(self.doc_lengths),
            "postings": {
                term: [[index, frequency] for index, frequency in entries]
                for term, entries in sorted(self.postings.items())
            },
        }


def build_bm25(tokenized_documents: Sequence[Sequence[str]]) -> BM25Index:
    num_docs = len(tokenized_documents)
    doc_lengths = tuple(len(tokens) for tokens in tokenized_documents)
    total = sum(doc_lengths)
    avgdl = (total / num_docs) if num_docs else 0.0
    term_postings: dict[str, list[tuple[int, int]]] = {}
    for index, tokens in enumerate(tokenized_documents):
        counts = Counter(tokens)
        for term in sorted(counts):
            term_postings.setdefault(term, []).append((index, counts[term]))
    postings = {term: tuple(entries) for term, entries in sorted(term_postings.items())}
    return BM25Index(
        num_docs=num_docs,
        avgdl=avgdl,
        doc_lengths=doc_lengths,
        postings=postings,
    )


def search_bm25(
    index: BM25Index,
    query_tokens: Sequence[str],
    eligible_indices: Sequence[int],
    *,
    top_k: int,
) -> list[tuple[int, float]]:
    """只在过滤后的候选片段中打分并返回前 top_k（分数必须大于 0）。"""

    if index.num_docs == 0 or index.avgdl <= 0:
        return []
    eligible = set(eligible_indices)
    if not eligible:
        return []
    scores: dict[int, float] = {}
    num_docs = index.num_docs
    for term in dict.fromkeys(query_tokens):
        entries = index.postings.get(term)
        if not entries:
            continue
        df = len(entries)
        idf = math.log(1.0 + (num_docs - df + 0.5) / (df + 0.5))
        for doc_index, tf in entries:
            if doc_index not in eligible:
                continue
            doc_length = index.doc_lengths[doc_index]
            denominator = tf + BM25_K1 * (
                1.0 - BM25_B + BM25_B * doc_length / index.avgdl
            )
            score = idf * (tf * (BM25_K1 + 1.0)) / denominator
            scores[doc_index] = scores.get(doc_index, 0.0) + score
    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    return [(doc_index, score) for doc_index, score in ranked if score > 0][:top_k]
