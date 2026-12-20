"""已交付 E1 冻结产物的严格离线懒加载与推理适配。"""

from __future__ import annotations

import json
import math
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app.nlp.labels import (
    BIO_LABEL_VERSION,
    FROZEN_BIO_LABELS,
    FROZEN_ENTITY_TYPES,
    FROZEN_SUPERVISOR_INTENT_LABELS,
    INTENT_LABEL_VERSION,
    MODEL_ARTIFACT_SCHEMA_VERSION,
)

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

_REQUIRED_FILES = (
    "labels.json",
    "thresholds.json",
    "metadata.json",
    "heads.safetensors",
    "config.json",
    "tokenizer.json",
)
_FROZEN_LABELS_PAYLOAD = {
    "intent_label_version": INTENT_LABEL_VERSION,
    "bio_label_version": BIO_LABEL_VERSION,
    "intent_labels": list(FROZEN_SUPERVISOR_INTENT_LABELS),
    "bio_labels": list(FROZEN_BIO_LABELS),
    "entity_types": list(FROZEN_ENTITY_TYPES),
}


class LocalModelError(RuntimeError):
    """带脱敏原因码的本地模型错误，不携带路径或原始异常文本。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class LocalModelMissingError(LocalModelError):
    pass


class LocalModelLoadError(LocalModelError):
    pass


class LocalModelInferenceError(LocalModelError):
    pass


class OverlongUtteranceError(LocalModelError):
    def __init__(self, token_length: int, max_length: int) -> None:
        super().__init__("OVERLONG_UTTERANCE")
        self.token_length = token_length
        self.max_length = max_length


@dataclass(frozen=True)
class LocalEntity:
    type: str
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class LocalPrediction:
    intent_labels: tuple[str, ...]
    probabilities: dict[str, float]
    thresholds: dict[str, float]
    entities: tuple[LocalEntity, ...] = ()
    input_token_count: int | None = None
    device: str | None = None
    artifact_version: str | None = None


class LocalNluPredictor(Protocol):
    def predict(self, text: str) -> LocalPrediction: ...


def resolve_artifact_dir(model_dir: Path) -> Path | None:
    """默认目录可能在 e1/ 子目录；解析失败不报路径给外部。"""

    if not model_dir.exists() or not model_dir.is_dir():
        return None
    nested = model_dir / "e1"
    if nested.is_dir():
        return nested
    return model_dir


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _validate_labels(labels: Any) -> None:
    if not isinstance(labels, dict):
        raise LocalModelLoadError("MODEL_LABELS_INVALID")
    for key, expected in _FROZEN_LABELS_PAYLOAD.items():
        if labels.get(key) != expected:
            raise LocalModelLoadError("MODEL_LABELS_MISMATCH")


def _validate_thresholds(raw: Any) -> dict[str, float]:
    if not isinstance(raw, dict) or not isinstance(raw.get("thresholds"), dict):
        raise LocalModelLoadError("MODEL_THRESHOLDS_INVALID")
    if raw.get("intent_labels") != list(FROZEN_SUPERVISOR_INTENT_LABELS):
        raise LocalModelLoadError("MODEL_THRESHOLDS_INVALID")
    values = raw["thresholds"]
    if set(values) != set(FROZEN_SUPERVISOR_INTENT_LABELS):
        raise LocalModelLoadError("MODEL_THRESHOLDS_INVALID")
    result: dict[str, float] = {}
    for label in FROZEN_SUPERVISOR_INTENT_LABELS:
        number = values[label]
        if not isinstance(number, (int, float)) or isinstance(number, bool):
            raise LocalModelLoadError("MODEL_THRESHOLDS_INVALID")
        parsed = float(number)
        if not math.isfinite(parsed):
            raise LocalModelLoadError("MODEL_THRESHOLDS_INVALID")
        result[label] = parsed
    return result


def _quiet_transformers() -> None:
    try:
        from transformers.utils import logging as hf_logging

        hf_logging.set_verbosity_error()  # type: ignore[no-untyped-call]
        if hasattr(hf_logging, "disable_progress_bar"):
            hf_logging.disable_progress_bar()  # type: ignore[no-untyped-call]
    except Exception:
        return


def _flatten_single(value: Any) -> list[Any]:
    if isinstance(value, list) and value and isinstance(value[0], list):
        return list(value[0])
    return list(value)


def _decode_entities(
    utterance: str,
    offsets: list[tuple[int, int]],
    special_mask: list[int],
    token_label_ids: list[int],
) -> tuple[LocalEntity, ...]:
    length = len(utterance)
    entities: list[list[Any]] = []
    active: list[Any] | None = None

    def flush() -> None:
        nonlocal active
        if active is not None:
            entity_type, start, end = active
            if 0 <= start < end <= length:
                entities.append([entity_type, start, end, utterance[start:end]])
            active = None

    for is_special, raw_offsets, raw_label_id in zip(
        special_mask, offsets, token_label_ids, strict=True
    ):
        if int(is_special):
            continue
        start, end = raw_offsets
        if not (0 <= start < end <= length):
            continue
        label_id = int(raw_label_id)
        if not 0 <= label_id < len(FROZEN_BIO_LABELS):
            raise LocalModelInferenceError("INFERENCE_ERROR")
        label = FROZEN_BIO_LABELS[label_id]
        if label == "O":
            flush()
            continue
        prefix, entity_type = label.split("-", 1)
        if prefix == "B":
            flush()
            active = [entity_type, start, end]
            continue
        if active is not None and active[0] == entity_type and active[2] <= start:
            active[2] = max(active[2], end)
        else:
            flush()
            active = [entity_type, start, end]
    flush()
    return tuple(
        LocalEntity(type=str(item[0]), start=int(item[1]), end=int(item[2]), text=str(item[3]))
        for item in entities
    )


class E1LocalNluPredictor:
    """线程安全懒加载；加载与推理严格离线，设备按实际可用选择。"""

    def __init__(self, model_dir: Path, *, device: str | None = None) -> None:
        self._model_dir = Path(model_dir)
        self._requested_device = device
        self._lock = threading.Lock()
        self._loaded: dict[str, Any] | None = None

    def predict(self, text: str) -> LocalPrediction:
        with self._lock:
            loaded = self._load()
            try:
                return self._infer(loaded, text)
            except LocalModelError:
                raise
            except Exception as error:
                raise LocalModelInferenceError("INFERENCE_ERROR") from error

    def _load(self) -> dict[str, Any]:
        if self._loaded is not None:
            return self._loaded
        directory = resolve_artifact_dir(self._model_dir)
        if directory is None:
            raise LocalModelMissingError("MODEL_NOT_FOUND")
        if not all((directory / name).is_file() for name in _REQUIRED_FILES):
            raise LocalModelMissingError("MODEL_ARTIFACT_INCOMPLETE")
        try:
            labels = _read_json(directory / "labels.json")
            _validate_labels(labels)
            thresholds = _validate_thresholds(_read_json(directory / "thresholds.json"))
            metadata = _read_json(directory / "metadata.json")
            if not isinstance(metadata, dict):
                raise LocalModelLoadError("MODEL_METADATA_INVALID")
            if metadata.get("schema_version") != MODEL_ARTIFACT_SCHEMA_VERSION:
                raise LocalModelLoadError("MODEL_METADATA_INVALID")
            if "labels" in metadata:
                _validate_labels(metadata["labels"])
        except LocalModelError:
            raise
        except Exception as error:
            raise LocalModelLoadError("MODEL_ARTIFACT_INVALID") from error

        try:
            _quiet_transformers()
            import torch
            from safetensors.torch import load_file
            from transformers import AutoModel, AutoTokenizer
        except Exception as error:
            raise LocalModelLoadError("MODEL_RUNTIME_UNAVAILABLE") from error

        try:
            requested = self._requested_device
            if requested is None:
                requested = "cuda" if torch.cuda.is_available() else "cpu"
            device = torch.device(requested)
            tokenizer = AutoTokenizer.from_pretrained(
                str(directory), local_files_only=True, use_fast=True
            )
            if not bool(getattr(tokenizer, "is_fast", False)):
                raise LocalModelLoadError("MODEL_TOKENIZER_INVALID")
            encoder = AutoModel.from_pretrained(
                str(directory),
                local_files_only=True,
                add_pooling_layer=False,
                use_kernels=False,
            )
            model = _JointIntentSlotModel(encoder, torch=torch)
            heads = load_file(str(directory / "heads.safetensors"))
            model.intent_head.load_state_dict(
                {"weight": heads["intent_head.weight"], "bias": heads["intent_head.bias"]},
                strict=True,
            )
            model.slot_head.load_state_dict(
                {"weight": heads["slot_head.weight"], "bias": heads["slot_head.bias"]},
                strict=True,
            )
            model.to(device)
            model.eval()
            max_length = metadata.get("max_length", 128)
            if not isinstance(max_length, int) or max_length < 1:
                raise LocalModelLoadError("MODEL_METADATA_INVALID")
            self._loaded = {
                "torch": torch,
                "tokenizer": tokenizer,
                "model": model,
                "thresholds": thresholds,
                "device": device,
                "max_length": max_length,
                "model_version": str(metadata.get("model_version", "e1")),
                "artifact_version": MODEL_ARTIFACT_SCHEMA_VERSION,
            }
            return self._loaded
        except LocalModelError:
            raise
        except Exception as error:
            raise LocalModelLoadError("MODEL_LOAD_FAILED") from error

    def _infer(self, loaded: dict[str, Any], text: str) -> LocalPrediction:
        torch = loaded["torch"]
        tokenizer = loaded["tokenizer"]
        model = loaded["model"]
        device = loaded["device"]
        max_length = int(loaded["max_length"])
        encoded = tokenizer(
            text,
            add_special_tokens=True,
            truncation=False,
            return_offsets_mapping=True,
            return_special_tokens_mask=True,
            return_attention_mask=True,
        )
        input_ids = [int(value) for value in _flatten_single(encoded["input_ids"])]
        if len(input_ids) > max_length:
            raise OverlongUtteranceError(len(input_ids), max_length)
        offsets_raw = encoded.get("offset_mapping")
        if offsets_raw is None:
            offsets_raw = encoded.get("offsets_mapping")
        if offsets_raw is None:
            raise LocalModelInferenceError("INFERENCE_ERROR")
        offsets = [(int(pair[0]), int(pair[1])) for pair in _flatten_single(list(offsets_raw))]
        special_raw = encoded.get("special_tokens_mask")
        if special_raw is None:
            special_raw = tokenizer.get_special_tokens_mask(
                input_ids, already_has_special_tokens=True
            )
        special = [int(value) for value in _flatten_single(list(special_raw))]
        attention = [int(value) for value in _flatten_single(encoded["attention_mask"])]
        token_type_raw = encoded.get("token_type_ids")
        if token_type_raw is None:
            token_types = [0] * len(input_ids)
        else:
            token_types = [int(value) for value in _flatten_single(list(token_type_raw))]

        with torch.no_grad():
            input_tensor = torch.tensor([input_ids], dtype=torch.long, device=device)
            attention_tensor = torch.tensor([attention], dtype=torch.long, device=device)
            type_tensor = torch.tensor([token_types], dtype=torch.long, device=device)
            outputs = model(
                input_ids=input_tensor,
                attention_mask=attention_tensor,
                token_type_ids=type_tensor,
            )
            probabilities_row = torch.sigmoid(outputs["intent_logits"].float())[0].cpu().tolist()
            slot_ids = outputs["slot_logits"].argmax(dim=-1)[0].cpu().tolist()

        thresholds: dict[str, float] = loaded["thresholds"]
        probabilities = {
            label: float(probabilities_row[index])
            for index, label in enumerate(FROZEN_SUPERVISOR_INTENT_LABELS)
        }
        labels = tuple(
            label
            for label in FROZEN_SUPERVISOR_INTENT_LABELS
            if probabilities[label] >= thresholds[label]
        )
        entities = _decode_entities(text, offsets, special, slot_ids)
        return LocalPrediction(
            intent_labels=labels,
            probabilities=probabilities,
            thresholds=dict(thresholds),
            entities=entities,
            input_token_count=len(input_ids),
            device=str(device),
            artifact_version=str(loaded["model_version"]),
        )


def _make_joint_model_class(torch: Any) -> type[Any]:
    class JointIntentSlotModel(torch.nn.Module):  # type: ignore[misc]
        def __init__(self, encoder: Any) -> None:
            super().__init__()
            self.encoder = encoder
            hidden_size = int(encoder.config.hidden_size)
            self.intent_head = torch.nn.Linear(
                hidden_size, len(FROZEN_SUPERVISOR_INTENT_LABELS)
            )
            self.slot_head = torch.nn.Linear(hidden_size, len(FROZEN_BIO_LABELS))

        def forward(
            self,
            *,
            input_ids: Any,
            attention_mask: Any = None,
            token_type_ids: Any = None,
        ) -> dict[str, Any]:
            kwargs: dict[str, Any] = {"input_ids": input_ids, "return_dict": True}
            if attention_mask is not None:
                kwargs["attention_mask"] = attention_mask
            if token_type_ids is not None:
                kwargs["token_type_ids"] = token_type_ids
            outputs = self.encoder(**kwargs)
            hidden = outputs.last_hidden_state
            return {
                "intent_logits": self.intent_head(hidden[:, 0, :]),
                "slot_logits": self.slot_head(hidden),
            }

    return JointIntentSlotModel


_JOINT_MODEL_CLASS: Any | None = None


def _JointIntentSlotModel(encoder: Any, *, torch: Any) -> Any:  # noqa: N802
    global _JOINT_MODEL_CLASS
    if _JOINT_MODEL_CLASS is None:
        _JOINT_MODEL_CLASS = _make_joint_model_class(torch)
    return _JOINT_MODEL_CLASS(encoder)


__all__ = [
    "E1LocalNluPredictor",
    "LocalEntity",
    "LocalModelError",
    "LocalModelInferenceError",
    "LocalModelLoadError",
    "LocalModelMissingError",
    "LocalNluPredictor",
    "LocalPrediction",
    "OverlongUtteranceError",
    "resolve_artifact_dir",
]
