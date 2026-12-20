"""本地 BGE 编码器/重排器适配：仅从本地目录懒加载，不联网，失败时可控降级。"""

from __future__ import annotations

import os
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

import numpy as np

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

BGE_EMBEDDING_MODEL_ID = "bge-small-zh-v1.5"
BGE_RERANKER_MODEL_ID = "bge-reranker-base"
QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："
QUERY_INSTRUCTION_VERSION = "bge-zh-v1.5-v1"


class ModelRuntimeError(RuntimeError):
    """带脱敏原因码的本地检索模型错误，不携带路径或原始异常文本。"""

    def __init__(self, reason_code: str) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code


class PassageEncoder(Protocol):
    model_id: str

    def encode_documents(self, texts: Sequence[str]) -> np.ndarray: ...


class QueryEncoder(Protocol):
    model_id: str

    @property
    def degraded_reason(self) -> str | None: ...

    def encode_queries(self, texts: Sequence[str]) -> np.ndarray: ...


class Reranker(Protocol):
    model_id: str

    @property
    def degraded_reason(self) -> str | None: ...

    def score(self, query: str, passages: Sequence[str]) -> list[float]: ...


def _quiet_transformers() -> None:
    try:
        from transformers.utils import logging as hf_logging

        hf_logging.set_verbosity_error()  # type: ignore[no-untyped-call]
        if hasattr(hf_logging, "disable_progress_bar"):
            hf_logging.disable_progress_bar()  # type: ignore[no-untyped-call]
    except Exception:
        return


def _has_tokenizer(directory: Path) -> bool:
    return (directory / "tokenizer_config.json").is_file() and (
        (directory / "tokenizer.json").is_file() or (directory / "vocab.txt").is_file()
    )


def _has_weights(directory: Path) -> bool:
    return (directory / "model.safetensors").is_file() or (
        directory / "pytorch_model.bin"
    ).is_file()


def _require_local_model_dir(model_dir: Path) -> Path:
    directory = Path(model_dir)
    if not directory.is_dir():
        raise ModelRuntimeError("MODEL_MISSING")
    if not (
        (directory / "config.json").is_file()
        and _has_tokenizer(directory)
        and _has_weights(directory)
    ):
        raise ModelRuntimeError("MODEL_MISSING")
    return directory


def _load_runtime() -> tuple[Any, Any, Any, Any]:
    try:
        _quiet_transformers()
        import torch
        from transformers import AutoModel, AutoModelForSequenceClassification, AutoTokenizer
    except Exception as error:
        raise ModelRuntimeError("RUNTIME_UNAVAILABLE") from error
    return torch, AutoModel, AutoModelForSequenceClassification, AutoTokenizer


class BgeEncoder:
    """BGE-small-zh-v1.5 编码器：查询加检索指令，CLS 池化后 L2 归一化。"""

    model_id = BGE_EMBEDDING_MODEL_ID
    query_instruction_version = QUERY_INSTRUCTION_VERSION

    def __init__(
        self,
        model_dir: Path,
        *,
        prefer_gpu: bool = True,
        batch_size: int = 16,
        max_length: int = 512,
    ) -> None:
        self._model_dir = Path(model_dir)
        self._prefer_gpu = prefer_gpu
        self._batch_size = max(1, batch_size)
        self._max_length = max_length
        self._lock = threading.Lock()
        self._loaded: dict[str, Any] | None = None
        self._load_error: ModelRuntimeError | None = None
        self._degraded_reason: str | None = None

    @property
    def degraded_reason(self) -> str | None:
        return self._degraded_reason

    @property
    def device(self) -> str | None:
        if self._loaded is None:
            return None
        return str(self._loaded["device"])

    def _ensure_loaded_locked(self) -> dict[str, Any]:
        if self._loaded is not None:
            return self._loaded
        if self._load_error is not None:
            raise self._load_error
        try:
            directory = _require_local_model_dir(self._model_dir)
            torch, auto_model, _auto_seq, auto_tokenizer = _load_runtime()
            try:
                tokenizer = auto_tokenizer.from_pretrained(
                    str(directory), local_files_only=True, use_fast=True
                )
                model = auto_model.from_pretrained(
                    str(directory), local_files_only=True, use_kernels=False
                )
                model.eval()
                device = torch.device("cpu")
                if self._prefer_gpu:
                    if bool(torch.cuda.is_available()):
                        try:
                            model.to(torch.device("cuda"))
                            device = torch.device("cuda")
                        except Exception:
                            try:
                                torch.cuda.empty_cache()
                            except Exception:
                                pass
                            del model
                            model = auto_model.from_pretrained(
                                str(directory), local_files_only=True, use_kernels=False
                            )
                            model.eval()
                            self._degraded_reason = (
                                "GPU 模型加载失败，已降级到 CPU 运行检索模型"
                            )
                    else:
                        self._degraded_reason = (
                            "未检测到可用的 CUDA GPU，已使用 CPU 运行检索模型"
                        )
            except ModelRuntimeError:
                raise
            except Exception as error:
                raise ModelRuntimeError("MODEL_LOAD_FAILED") from error
        except ModelRuntimeError as error:
            self._load_error = error
            raise
        loaded: dict[str, Any] = {
            "torch": torch,
            "tokenizer": tokenizer,
            "model": model,
            "device": device,
        }
        self._loaded = loaded
        return loaded

    def _encode_batch(
        self, loaded: dict[str, Any], texts: Sequence[str], prefix: str
    ) -> np.ndarray:
        torch = loaded["torch"]
        tokenizer = loaded["tokenizer"]
        model = loaded["model"]
        device = loaded["device"]
        encoded = tokenizer(
            [f"{prefix}{text}" for text in texts],
            padding=True,
            truncation=True,
            max_length=self._max_length,
            return_tensors="pt",
        )
        moved = {key: value.to(device) for key, value in encoded.items()}
        with torch.no_grad():
            outputs = model(**moved)
            cls = outputs.last_hidden_state[:, 0, :].float()
            normalized = torch.nn.functional.normalize(cls, p=2, dim=1)
            array = normalized.detach().cpu().numpy().astype(np.float32, copy=False)
        if not bool(np.all(np.isfinite(array))):
            raise ModelRuntimeError("MODEL_INFERENCE_FAILED")
        return np.asarray(array, dtype=np.float32)

    def _run_all(
        self, loaded: dict[str, Any], texts: Sequence[str], prefix: str
    ) -> np.ndarray:
        batches: list[np.ndarray] = []
        for start in range(0, len(texts), self._batch_size):
            batches.append(
                self._encode_batch(loaded, texts[start : start + self._batch_size], prefix)
            )
        return np.concatenate(batches, axis=0).astype(np.float32, copy=False)

    def _encode(self, texts: Sequence[str], *, is_query: bool) -> np.ndarray:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        prefix = QUERY_INSTRUCTION if is_query else ""
        with self._lock:
            loaded = self._ensure_loaded_locked()
            try:
                try:
                    return self._run_all(loaded, texts, prefix)
                except ModelRuntimeError:
                    raise
                except Exception:
                    if str(loaded["device"]) == "cuda":
                        try:
                            loaded["torch"].cuda.empty_cache()
                            loaded["model"].to(loaded["torch"].device("cpu"))
                            loaded["device"] = loaded["torch"].device("cpu")
                            self._degraded_reason = (
                                "GPU 推理失败或显存不足，已降级到 CPU 运行检索模型"
                            )
                            return self._run_all(loaded, texts, prefix)
                        except Exception as retry_error:
                            raise ModelRuntimeError("MODEL_INFERENCE_FAILED") from retry_error
                    raise
            except ModelRuntimeError:
                raise
            except Exception as error:
                raise ModelRuntimeError("MODEL_INFERENCE_FAILED") from error

    def encode_queries(self, texts: Sequence[str]) -> np.ndarray:
        return self._encode(texts, is_query=True)

    def encode_documents(self, texts: Sequence[str]) -> np.ndarray:
        return self._encode(texts, is_query=False)


class BgeReranker:
    """BGE-reranker-base 交叉编码器：逐对(query, passage)打分并排序。"""

    model_id = BGE_RERANKER_MODEL_ID

    def __init__(
        self,
        model_dir: Path,
        *,
        prefer_gpu: bool = True,
        batch_size: int = 8,
        max_length: int = 512,
    ) -> None:
        self._model_dir = Path(model_dir)
        self._prefer_gpu = prefer_gpu
        self._batch_size = max(1, batch_size)
        self._max_length = max_length
        self._lock = threading.Lock()
        self._loaded: dict[str, Any] | None = None
        self._load_error: ModelRuntimeError | None = None
        self._degraded_reason: str | None = None

    @property
    def degraded_reason(self) -> str | None:
        return self._degraded_reason

    @property
    def device(self) -> str | None:
        if self._loaded is None:
            return None
        return str(self._loaded["device"])

    def _ensure_loaded_locked(self) -> dict[str, Any]:
        if self._loaded is not None:
            return self._loaded
        if self._load_error is not None:
            raise self._load_error
        try:
            directory = _require_local_model_dir(self._model_dir)
            torch, _auto_model, auto_seq, auto_tokenizer = _load_runtime()
            try:
                tokenizer = auto_tokenizer.from_pretrained(
                    str(directory), local_files_only=True, use_fast=True
                )
                model = auto_seq.from_pretrained(
                    str(directory), local_files_only=True, use_kernels=False
                )
                model.eval()
                device = torch.device("cpu")
                if self._prefer_gpu:
                    if bool(torch.cuda.is_available()):
                        try:
                            model.to(torch.device("cuda"))
                            device = torch.device("cuda")
                        except Exception:
                            try:
                                torch.cuda.empty_cache()
                            except Exception:
                                pass
                            del model
                            model = auto_seq.from_pretrained(
                                str(directory), local_files_only=True, use_kernels=False
                            )
                            model.eval()
                            self._degraded_reason = (
                                "GPU 模型加载失败，已降级到 CPU 运行重排模型"
                            )
                    else:
                        self._degraded_reason = (
                            "未检测到可用的 CUDA GPU，已使用 CPU 运行重排模型"
                        )
            except ModelRuntimeError:
                raise
            except Exception as error:
                raise ModelRuntimeError("MODEL_LOAD_FAILED") from error
        except ModelRuntimeError as error:
            self._load_error = error
            raise
        loaded: dict[str, Any] = {
            "torch": torch,
            "tokenizer": tokenizer,
            "model": model,
            "device": device,
        }
        self._loaded = loaded
        return loaded

    def _score_batch(
        self, loaded: dict[str, Any], query: str, passages: Sequence[str]
    ) -> list[float]:
        torch = loaded["torch"]
        tokenizer = loaded["tokenizer"]
        model = loaded["model"]
        device = loaded["device"]
        encoded = tokenizer(
            [query] * len(passages),
            passages,
            padding=True,
            truncation=True,
            max_length=self._max_length,
            return_tensors="pt",
        )
        moved = {key: value.to(device) for key, value in encoded.items()}
        with torch.no_grad():
            outputs = model(**moved)
            logits = outputs.logits.float()
            if logits.ndim == 2 and logits.shape[1] == 1:
                values = logits[:, 0]
            elif logits.ndim == 2:
                values = logits[:, -1]
            else:
                values = logits.reshape(-1)
            scores = [float(value) for value in values.detach().cpu().tolist()]
        if len(scores) != len(passages) or not all(np.isfinite(scores)):
            raise ModelRuntimeError("MODEL_INFERENCE_FAILED")
        return scores

    def _run_all(
        self, loaded: dict[str, Any], query: str, passages: Sequence[str]
    ) -> list[float]:
        scores: list[float] = []
        for start in range(0, len(passages), self._batch_size):
            scores.extend(
                self._score_batch(
                    loaded, query, passages[start : start + self._batch_size]
                )
            )
        return scores

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        if not passages:
            return []
        with self._lock:
            loaded = self._ensure_loaded_locked()
            try:
                try:
                    return self._run_all(loaded, query, passages)
                except ModelRuntimeError:
                    raise
                except Exception:
                    if str(loaded["device"]) == "cuda":
                        try:
                            loaded["torch"].cuda.empty_cache()
                            loaded["model"].to(loaded["torch"].device("cpu"))
                            loaded["device"] = loaded["torch"].device("cpu")
                            self._degraded_reason = (
                                "GPU 推理失败或显存不足，已降级到 CPU 运行重排模型"
                            )
                            return self._run_all(loaded, query, passages)
                        except Exception as retry_error:
                            raise ModelRuntimeError("MODEL_INFERENCE_FAILED") from retry_error
                    raise
            except ModelRuntimeError:
                raise
            except Exception as error:
                raise ModelRuntimeError("MODEL_INFERENCE_FAILED") from error
