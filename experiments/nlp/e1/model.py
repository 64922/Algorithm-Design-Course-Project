"""Shared MacBERT encoder, intent/slot linear heads, and offline artifact IO."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any

import torch
from risawoz.labels import BIO_LABELS, INTENT_LABELS
from safetensors.torch import load_file, save_file
from transformers import AutoModel, AutoTokenizer

from e1.config import MODEL_ARTIFACT_SCHEMA_VERSION, labels_payload

os.environ.setdefault("HF_HUB_OFFLINE", "1")


def _quiet_transformers() -> None:
    try:
        from transformers.utils import logging as hf_logging

        hf_logging.set_verbosity_error()
        if hasattr(hf_logging, "disable_progress_bar"):
            hf_logging.disable_progress_bar()
    except Exception:
        pass


class JointIntentSlotModel(torch.nn.Module):
    """Shared encoder with a CLS intent multi-label head and a token BIO head."""

    def __init__(
        self,
        encoder: torch.nn.Module,
        *,
        num_intent_labels: int = len(INTENT_LABELS),
        num_bio_labels: int = len(BIO_LABELS),
    ):
        super().__init__()
        self.encoder = encoder
        hidden_size = int(encoder.config.hidden_size)
        self.intent_head = torch.nn.Linear(hidden_size, num_intent_labels)
        self.slot_head = torch.nn.Linear(hidden_size, num_bio_labels)

    def forward(
        self,
        *,
        input_ids: torch.Tensor,
        attention_mask: torch.Tensor | None = None,
        token_type_ids: torch.Tensor | None = None,
    ) -> dict[str, torch.Tensor]:
        encoder_kwargs: dict[str, Any] = {
            "input_ids": input_ids,
            "return_dict": True,
        }
        if attention_mask is not None:
            encoder_kwargs["attention_mask"] = attention_mask
        if token_type_ids is not None:
            encoder_kwargs["token_type_ids"] = token_type_ids
        outputs = self.encoder(**encoder_kwargs)
        hidden = outputs.last_hidden_state
        cls_vector = hidden[:, 0, :]
        return {
            "intent_logits": self.intent_head(cls_vector),
            "slot_logits": self.slot_head(hidden),
        }


def load_tokenizer(model_name_or_path: str | Path) -> Any:
    """Load a fast tokenizer strictly offline (offsets require fast tokenizer)."""
    _quiet_transformers()
    tokenizer = AutoTokenizer.from_pretrained(
        str(model_name_or_path), local_files_only=True, use_fast=True
    )
    if not bool(getattr(tokenizer, "is_fast", False)):
        raise RuntimeError(
            "E1 requires a fast tokenizer with offset mapping; got a slow tokenizer"
        )
    return tokenizer


def build_joint_model(base_model: str | Path) -> tuple[JointIntentSlotModel, dict[str, Any]]:
    """Load the base encoder offline and attach deterministic linear heads."""
    _quiet_transformers()
    encoder = AutoModel.from_pretrained(
        str(base_model),
        local_files_only=True,
        add_pooling_layer=False,
        use_kernels=False,
    )
    model = JointIntentSlotModel(encoder)
    config = encoder.config
    base_info = {
        "name": str(base_model),
        "name_or_path": str(getattr(encoder, "name_or_path", base_model)),
        "model_type": getattr(config, "model_type", None),
        "vocab_size": getattr(config, "vocab_size", None),
        "hidden_size": getattr(config, "hidden_size", None),
        "num_hidden_layers": getattr(config, "num_hidden_layers", None),
        "num_attention_heads": getattr(config, "num_attention_heads", None),
        "intermediate_size": getattr(config, "intermediate_size", None),
        "max_position_embeddings": getattr(config, "max_position_embeddings", None),
        "hidden_dropout_prob": getattr(config, "hidden_dropout_prob", None),
        "attention_probs_dropout_prob": getattr(
            config, "attention_probs_dropout_prob", None
        ),
        "add_pooling_layer": False,
        "local_files_only": True,
    }
    return model, base_info


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def normalize_thresholds(thresholds: dict[str, float] | list[float]) -> dict[str, float]:
    if isinstance(thresholds, dict):
        if set(thresholds) != set(INTENT_LABELS):
            raise ValueError("thresholds keys do not match frozen intent labels")
        result = {label: float(thresholds[label]) for label in INTENT_LABELS}
    else:
        values = [float(value) for value in thresholds]
        if len(values) != len(INTENT_LABELS):
            raise ValueError("threshold count does not match frozen intent labels")
        result = {label: value for label, value in zip(INTENT_LABELS, values, strict=True)}
    for value in result.values():
        if not math.isfinite(value):
            raise ValueError("threshold values must be finite")
    return result


def save_model_artifact(
    model_dir: str | Path,
    model: JointIntentSlotModel,
    tokenizer: Any,
    *,
    thresholds: dict[str, float] | list[float],
    metadata: dict[str, Any],
) -> Path:
    """Save encoder (safetensors), tokenizer, heads, labels, thresholds, and metadata."""
    directory = Path(model_dir)
    directory.mkdir(parents=True, exist_ok=True)
    if not isinstance(metadata, dict) or "schema_version" not in metadata:
        raise ValueError("model metadata must include schema_version")
    threshold_map = normalize_thresholds(thresholds)
    _quiet_transformers()
    encoder_state = {
        name: tensor.detach().cpu().contiguous()
        for name, tensor in model.encoder.state_dict().items()
    }
    model.encoder.save_pretrained(
        str(directory), state_dict=encoder_state, safe_serialization=True
    )
    head_state = {
        name: tensor.detach().cpu().contiguous()
        for name, tensor in model.state_dict().items()
        if name.startswith(("intent_head.", "slot_head."))
    }
    save_file(head_state, str(directory / "heads.safetensors"))
    tokenizer.save_pretrained(str(directory))
    vocab = tokenizer.get_vocab()
    ordered_vocab = [
        token for token, _index in sorted(vocab.items(), key=lambda item: item[1])
    ]
    (directory / "vocab.txt").write_text(
        "\n".join(ordered_vocab) + "\n", encoding="utf-8", newline="\n"
    )
    _write_json(directory / "labels.json", labels_payload())
    _write_json(
        directory / "thresholds.json",
        {"thresholds": threshold_map, "intent_labels": list(INTENT_LABELS)},
    )
    _write_json(directory / "metadata.json", metadata)
    return directory


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _validate_saved_labels(labels: Any) -> dict[str, Any]:
    expected = labels_payload()
    if not isinstance(labels, dict):
        raise ValueError("labels.json must be a JSON object")
    for key in (
        "intent_label_version",
        "bio_label_version",
        "intent_labels",
        "bio_labels",
        "entity_types",
    ):
        if labels.get(key) != expected[key]:
            raise ValueError(
                f"saved label mapping mismatch for {key}: "
                f"{labels.get(key)!r} != {expected[key]!r}"
            )
    return labels


def load_artifact_model(
    model_dir: str | Path, *, device: str | torch.device = "cpu"
) -> dict[str, Any]:
    """Load the frozen E1 artifact offline and validate frozen label versions."""
    directory = Path(model_dir)
    if not directory.is_dir():
        raise FileNotFoundError(f"model directory not found: {directory}")
    labels_path = directory / "labels.json"
    thresholds_path = directory / "thresholds.json"
    metadata_path = directory / "metadata.json"
    heads_path = directory / "heads.safetensors"
    for required in (labels_path, thresholds_path, metadata_path, heads_path):
        if not required.is_file():
            raise FileNotFoundError(f"missing E1 model artifact file: {required}")

    labels = _validate_saved_labels(_read_json(labels_path))
    thresholds_raw = _read_json(thresholds_path)
    if not isinstance(thresholds_raw, dict) or "thresholds" not in thresholds_raw:
        raise ValueError("thresholds.json must contain a 'thresholds' object")
    thresholds = normalize_thresholds(thresholds_raw["thresholds"])
    metadata = _read_json(metadata_path)
    if not isinstance(metadata, dict):
        raise ValueError("metadata.json must be a JSON object")
    if metadata.get("schema_version") != MODEL_ARTIFACT_SCHEMA_VERSION:
        raise ValueError(
            f"unexpected model metadata schema_version: {metadata.get('schema_version')!r}"
        )
    if "labels" in metadata:
        _validate_saved_labels(metadata["labels"])

    _quiet_transformers()
    tokenizer = load_tokenizer(directory)
    encoder = AutoModel.from_pretrained(
        str(directory),
        local_files_only=True,
        add_pooling_layer=False,
        use_kernels=False,
    )
    model = JointIntentSlotModel(
        encoder,
        num_intent_labels=len(labels["intent_labels"]),
        num_bio_labels=len(labels["bio_labels"]),
    )
    heads = load_file(str(heads_path))
    expected_keys = {
        "intent_head.weight",
        "intent_head.bias",
        "slot_head.weight",
        "slot_head.bias",
    }
    if set(heads) != expected_keys:
        raise ValueError(
            f"heads.safetensors keys mismatch: {sorted(heads)} != {sorted(expected_keys)}"
        )
    try:
        model.intent_head.load_state_dict(
            {
                "weight": heads["intent_head.weight"],
                "bias": heads["intent_head.bias"],
            },
            strict=True,
        )
        model.slot_head.load_state_dict(
            {"weight": heads["slot_head.weight"], "bias": heads["slot_head.bias"]},
            strict=True,
        )
    except RuntimeError as exc:
        raise ValueError(f"failed to load joint heads: {exc}") from exc
    resolved_device = torch.device(device)
    model.to(resolved_device)
    model.eval()
    return {
        "model": model,
        "tokenizer": tokenizer,
        "labels": labels,
        "thresholds": thresholds,
        "metadata": metadata,
        "device": str(resolved_device),
        "model_dir": str(directory),
    }
