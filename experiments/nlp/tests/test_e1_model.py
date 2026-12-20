import json
import socket

import pytest
import torch
from e1.model import (
    JointIntentSlotModel,
    build_joint_model,
    load_artifact_model,
    save_model_artifact,
)
from e1_helpers import build_tiny_base_model_dir
from risawoz.labels import BIO_LABELS, INTENT_LABELS

SAMPLES = ["上海到北京票价", "那这趟呢"]


def _make_model(tmp_path):
    base_dir, tokenizer = build_tiny_base_model_dir(tmp_path / "base", texts=SAMPLES)
    torch.manual_seed(20261220)
    model, base_info = build_joint_model(str(base_dir))
    model.eval()
    return model, tokenizer, base_info, base_dir


def test_joint_model_shapes_and_cls_position_zero_intent_head(tmp_path):
    model, tokenizer, base_info, _ = _make_model(tmp_path)
    encoded = tokenizer(
        SAMPLES,
        padding=True,
        truncation=False,
        return_tensors="pt",
        return_offsets_mapping=True,
    )
    input_ids = encoded["input_ids"]
    attention_mask = encoded["attention_mask"]
    token_type_ids = encoded["token_type_ids"]
    with torch.no_grad():
        outputs = model(
            input_ids=input_ids,
            attention_mask=attention_mask,
            token_type_ids=token_type_ids,
        )
        hidden = model.encoder(
            input_ids=input_ids,
            attention_mask=attention_mask,
            token_type_ids=token_type_ids,
        ).last_hidden_state
        expected_intent = model.intent_head(hidden[:, 0, :])
        expected_slot = model.slot_head(hidden)
    assert outputs["intent_logits"].shape == (2, len(INTENT_LABELS))
    assert outputs["slot_logits"].shape == (2, input_ids.shape[1], len(BIO_LABELS))
    assert torch.allclose(outputs["intent_logits"], expected_intent, atol=1e-6)
    assert torch.allclose(outputs["slot_logits"], expected_slot, atol=1e-6)
    mean_pooled = model.intent_head(hidden.mean(dim=1))
    assert not torch.allclose(outputs["intent_logits"], mean_pooled, atol=1e-6)
    assert base_info["add_pooling_layer"] is False
    assert base_info["hidden_size"] == 16
    assert base_info["local_files_only"] is True
    assert getattr(model.encoder, "pooler", None) is None
    # Hub kernel auto-fetch must be disabled so offline train() never touches the network.
    assert getattr(model.encoder, "use_kernels", None) is False
    model.train()
    model.eval()


def test_save_load_artifact_roundtrip_offline_and_outputs_match(tmp_path, monkeypatch):
    model, tokenizer, _, _ = _make_model(tmp_path)
    thresholds = {label: 0.1 + 0.1 * index for index, label in enumerate(INTENT_LABELS)}
    metadata = {
        "schema_version": "e1-model-artifact-v1",
        "model_version": "e1-macbert-joint-v1",
        "experiment_id": "nlp-e1",
        "seed": 20261220,
        "base_model": {"name": "tiny-local"},
        "best_epoch": 3,
        "training": {"max_length": 64, "epochs": 3},
    }
    model_dir = tmp_path / "saved_model"
    save_model_artifact(
        model_dir,
        model,
        tokenizer,
        thresholds=thresholds,
        metadata=metadata,
    )
    for name in (
        "config.json",
        "model.safetensors",
        "heads.safetensors",
        "tokenizer.json",
        "vocab.txt",
        "labels.json",
        "thresholds.json",
        "metadata.json",
    ):
        assert (model_dir / name).is_file(), name
    assert not (model_dir / "pytorch_model.bin").exists()

    labels = json.loads((model_dir / "labels.json").read_text(encoding="utf-8"))
    assert labels["intent_label_version"] == "risawoz-train-intent-v1"
    assert labels["bio_label_version"] == "risawoz-train-bio-v1"
    assert labels["intent_labels"] == list(INTENT_LABELS)
    assert labels["bio_labels"] == list(BIO_LABELS)
    saved_thresholds = json.loads(
        (model_dir / "thresholds.json").read_text(encoding="utf-8")
    )
    assert saved_thresholds["thresholds"] == thresholds

    def fail_network(*args, **kwargs):
        raise AssertionError("network access attempted while loading E1 artifact")

    monkeypatch.setattr(socket.socket, "connect", fail_network)
    monkeypatch.setattr(socket, "create_connection", fail_network)
    loaded = load_artifact_model(model_dir, device="cpu")
    loaded_model = loaded["model"]
    loaded_tokenizer = loaded["tokenizer"]
    assert loaded["thresholds"] == pytest.approx(thresholds)
    assert loaded["metadata"] == metadata
    assert not loaded_model.training
    assert loaded_tokenizer.is_fast
    assert getattr(loaded_model.encoder, "use_kernels", None) is False
    loaded_model.train()
    loaded_model.eval()

    probe = ["上海到北京票价", "完全未见过"]
    original = tokenizer(
        probe,
        padding=True,
        truncation=False,
        return_tensors="pt",
        return_offsets_mapping=True,
    )
    reloaded = loaded_tokenizer(
        probe,
        padding=True,
        truncation=False,
        return_tensors="pt",
        return_offsets_mapping=True,
    )
    assert original["input_ids"].tolist() == reloaded["input_ids"].tolist()

    def _as_list(value):
        return value.tolist() if hasattr(value, "tolist") else value

    assert _as_list(original["offset_mapping"]) == _as_list(reloaded["offset_mapping"])
    with torch.no_grad():
        outputs_a = model(
            input_ids=original["input_ids"],
            attention_mask=original["attention_mask"],
            token_type_ids=original["token_type_ids"],
        )
        outputs_b = loaded_model(
            input_ids=reloaded["input_ids"],
            attention_mask=reloaded["attention_mask"],
            token_type_ids=reloaded["token_type_ids"],
        )
    assert torch.allclose(outputs_a["intent_logits"], outputs_b["intent_logits"], atol=1e-6)
    assert torch.allclose(outputs_a["slot_logits"], outputs_b["slot_logits"], atol=1e-6)


def test_load_artifact_rejects_label_version_or_mapping_mismatch(tmp_path):
    model, tokenizer, _, _ = _make_model(tmp_path)
    thresholds = {label: 0.5 for label in INTENT_LABELS}
    metadata = {"schema_version": "e1-model-artifact-v1", "model_version": "v1"}
    model_dir = tmp_path / "saved"
    save_model_artifact(model_dir, model, tokenizer, thresholds=thresholds, metadata=metadata)

    labels_path = model_dir / "labels.json"
    original = labels_path.read_text(encoding="utf-8")

    wrong_version = json.loads(original)
    wrong_version["intent_label_version"] = "other-version"
    labels_path.write_text(json.dumps(wrong_version), encoding="utf-8")
    with pytest.raises(ValueError):
        load_artifact_model(model_dir, device="cpu")

    wrong_order = json.loads(original)
    wrong_order["intent_labels"] = list(reversed(INTENT_LABELS))
    labels_path.write_text(json.dumps(wrong_order), encoding="utf-8")
    with pytest.raises(ValueError):
        load_artifact_model(model_dir, device="cpu")

    missing_label = json.loads(original)
    missing_label["bio_labels"] = list(BIO_LABELS[:-1])
    labels_path.write_text(json.dumps(missing_label), encoding="utf-8")
    with pytest.raises(ValueError):
        load_artifact_model(model_dir, device="cpu")

    labels_path.write_text(original, encoding="utf-8")
    thresholds_path = model_dir / "thresholds.json"
    bad_thresholds = {"thresholds": {label: 0.5 for label in INTENT_LABELS if label != "GENERAL"}}
    thresholds_path.write_text(json.dumps(bad_thresholds), encoding="utf-8")
    with pytest.raises(ValueError):
        load_artifact_model(model_dir, device="cpu")

    metadata_path = model_dir / "metadata.json"
    thresholds_path.write_text(
        json.dumps({"thresholds": thresholds}, ensure_ascii=False), encoding="utf-8"
    )
    bad_meta = json.loads(metadata_path.read_text(encoding="utf-8"))
    bad_meta["schema_version"] = "wrong"
    metadata_path.write_text(json.dumps(bad_meta), encoding="utf-8")
    with pytest.raises(ValueError):
        load_artifact_model(model_dir, device="cpu")


def test_joint_model_is_exported_class():
    assert issubclass(JointIntentSlotModel, torch.nn.Module)
