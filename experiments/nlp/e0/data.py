"""Processed RiSAWOZ loading, integrity checks, and strict current-utterance input."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from risawoz.labels import (
    BIO_LABEL_VERSION,
    BIO_LABELS,
    ENTITY_TYPES,
    INTENT_LABEL_VERSION,
    INTENT_LABELS,
    build_model_input,
)

from .lexicon import entities_to_char_labels


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(processed_dir: Path) -> dict[str, Any]:
    manifest_path = processed_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"processed manifest not found: {manifest_path}")
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def verify_processed_dataset(
    processed_dir: Path, splits: tuple[str, ...] = ("train", "dev", "test")
) -> dict[str, Any]:
    """Verify frozen labels, split files, manifest hashes, and line counts."""
    manifest = load_manifest(processed_dir)
    frozen = manifest.get("frozen_labels", {})
    expected = {
        "intent_label_version": INTENT_LABEL_VERSION,
        "bio_label_version": BIO_LABEL_VERSION,
        "intent_labels": list(INTENT_LABELS),
        "bio_labels": list(BIO_LABELS),
        "entity_types": list(ENTITY_TYPES),
    }
    for key, value in expected.items():
        if frozen.get(key) != value:
            raise ValueError(
                f"processed manifest frozen label mismatch for {key}: "
                f"{frozen.get(key)!r} != {value!r}"
            )
    files_meta = manifest.get("files", {})
    split_meta = manifest.get("splits", {})
    for split in splits:
        filename = f"{split}.jsonl"
        path = processed_dir / filename
        if not path.is_file():
            raise FileNotFoundError(f"processed split file not found: {path}")
        file_info = files_meta.get(filename)
        if not file_info:
            raise ValueError(f"manifest missing file metadata for {filename}")
        actual_sha = sha256_file(path)
        if actual_sha != file_info.get("sha256"):
            raise ValueError(
                f"sha256 mismatch for {filename}: {actual_sha} != {file_info.get('sha256')}"
            )
        data = path.read_bytes()
        line_count = data.count(b"\n")
        if line_count != int(file_info.get("lines", -1)):
            raise ValueError(
                f"line count mismatch for {filename}: {line_count} != {file_info.get('lines')}"
            )
        processed_count = split_meta.get(split, {}).get("processed_count")
        if processed_count is not None and int(processed_count) != line_count:
            raise ValueError(
                f"processed_count mismatch for {split}: {processed_count} != {line_count}"
            )
    return manifest


def validate_record(record: dict[str, Any], split: str, index: int) -> None:
    """Validate one processed record against frozen labels and half-open spans."""
    sample_id = record.get("sample_id", f"{split}:{index}")
    try:
        if record.get("split") != split:
            raise ValueError(f"record split {record.get('split')!r} != {split!r}")
        utterance = record["utterance"]
        if not isinstance(utterance, str):
            raise ValueError("utterance must be a string")
        multi_hot = record["intent_multi_hot"]
        if len(multi_hot) != len(INTENT_LABELS):
            raise ValueError("intent_multi_hot length does not match frozen labels")
        if any(int(value) not in (0, 1) for value in multi_hot):
            raise ValueError("intent_multi_hot must be binary")
        expected_labels = [
            label for label, bit in zip(INTENT_LABELS, multi_hot, strict=True) if int(bit)
        ]
        if list(record["intent_labels"]) != expected_labels:
            raise ValueError("intent_labels does not match frozen multi-hot column order")
        if bool(record["intent_loss_mask"]) != (not expected_labels):
            raise ValueError("intent_loss_mask inconsistent with intent labels")
        entities = list(record["entities"])
        labels = list(record["char_labels"])
        if len(labels) != len(utterance) or any(label not in BIO_LABELS for label in labels):
            raise ValueError("char_labels outside frozen BIO schema or wrong length")
        encoded = entities_to_char_labels(utterance, entities)
        if encoded != labels:
            raise ValueError("char_labels does not match half-open entity spans")
        if bool(record.get("slot_all_o", False)) != (not entities):
            raise ValueError("slot_all_o inconsistent with entities")
    except Exception as exc:
        raise ValueError(f"invalid processed record {sample_id}: {exc}") from exc


def load_split(processed_dir: Path, split: str) -> list[dict[str, Any]]:
    """Load and validate one processed split from official files."""
    path = processed_dir / f"{split}.jsonl"
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            record = json.loads(line)
            validate_record(record, split, line_number - 1)
            records.append(record)
    return records


def model_input_utterance(record: dict[str, Any]) -> str:
    """Return only the current utterance through the shared model-input builder.

    History, system replies, future messages, states, actions, and labels are
    deliberately never read here; E0 is a current-sentence baseline.
    """
    view = build_model_input(record)
    utterance = view["utterance"]
    if not isinstance(utterance, str):
        raise ValueError("model input utterance must be a string")
    return utterance


def build_data_version(
    processed_dir: Path,
    manifest: dict[str, Any],
    project_root: Path | None = None,
) -> dict[str, Any]:
    """Collect reproducible data/version/hash metadata for artifacts."""
    manifest_path = processed_dir / "manifest.json"
    processed_display = processed_dir.as_posix()
    if project_root is not None:
        try:
            processed_display = processed_dir.resolve().relative_to(
                project_root.resolve()
            ).as_posix()
        except ValueError:
            processed_display = processed_dir.as_posix()
    provenance = manifest.get("provenance", {})
    archives: dict[str, Any] = {}
    for name, info in sorted(provenance.get("archives", {}).items()):
        archives[name] = {
            "sha256": info.get("sha256"),
            "pinned_sha256": info.get("pinned_sha256"),
            "size": info.get("size"),
            "sha256_matches_pinned": info.get("sha256_matches_pinned"),
        }
    split_versions: dict[str, Any] = {}
    for split in ("train", "dev", "test"):
        path = processed_dir / f"{split}.jsonl"
        stats = manifest.get("splits", {}).get(split, {})
        split_versions[split] = {
            "path": f"{split}.jsonl",
            "sha256": sha256_file(path) if path.is_file() else None,
            "lines": manifest.get("files", {}).get(f"{split}.jsonl", {}).get("lines"),
            "processed_count": stats.get("processed_count"),
            "quarantine_counts": stats.get("quarantine_counts"),
            "masked_intent_loss_after": stats.get("masked_intent_loss_after"),
            "slot_all_o_after": stats.get("slot_all_o_after"),
            "entity_type_counts_after": stats.get("entity_type_counts_after"),
        }
    return {
        "processed_dir": processed_display,
        "manifest_sha256": sha256_file(manifest_path),
        "manifest_schema_version": manifest.get("schema_version"),
        "manifest_seed": manifest.get("seed"),
        "upstream_repository": provenance.get("upstream_repository"),
        "upstream_commit": provenance.get("upstream_commit"),
        "license": provenance.get("license"),
        "archives": archives,
        "label_versions": {
            "intent": INTENT_LABEL_VERSION,
            "bio": BIO_LABEL_VERSION,
        },
        "intent_labels": list(INTENT_LABELS),
        "bio_labels": list(BIO_LABELS),
        "entity_types": list(ENTITY_TYPES),
        "splits": split_versions,
    }
