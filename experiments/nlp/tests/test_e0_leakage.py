import copy
import hashlib
import json
import shutil

import joblib
import pytest
from e0.config import build_config
from e0.data import model_input_utterance, validate_record
from e0.experiment import run_e0_experiment
from e0.intent import fit_intent_model
from e0.lexicon import SlotExtractor, build_slot_lexicon
from e0_helpers import prepare_synthetic_processed, tiny_config
from fixtures import build_nlu_for_dialogue, two_turn_dialogue
from risawoz.labels import INTENT_LABELS
from risawoz.pipeline import process_split

SEED = 20261220
FIXED_TIME = "2026-12-20T00:00:00+00:00"


def _find_sample(result, turn_id):
    for sample in result["samples"]:
        if sample["turn_id"] == turn_id:
            return sample
    raise AssertionError(f"sample turn {turn_id} not found")


def test_future_replies_state_history_and_labels_do_not_change_e0_input_or_prediction():
    dialogue, _ = two_turn_dialogue()
    spans = {
        (0, "user"): [("下周六", "日期"), ("杭州", "出发地"), ("厦门", "目的地")],
        (1, "user"): [("杭州", "出发地"), ("厦门", "目的地")],
    }
    base_result = process_split(
        "train", [dialogue], build_nlu_for_dialogue(dialogue, span_map=spans)
    )
    base_sample = _find_sample(base_result, 0)
    base_utterance = model_input_utterance(base_sample)
    assert base_utterance == "你好，我下周六从杭州去厦门"

    mutated = copy.deepcopy(dialogue)
    mutated["dialogue"][1]["user_utterance"] = "FUTURE_USER_SENTINEL"
    mutated["dialogue"][1]["system_utterance"] = "FUTURE_SYSTEM_SENTINEL"
    mutated["dialogue"][1]["user_actions"] = [["Inform", "火车", "日期", "明天"]]
    mutated["dialogue"][0]["belief_state"] = {
        "inform slot-values": {"secret_state": "CURRENT_STATE_SENTINEL"}
    }
    mutated["dialogue"][0]["system_utterance"] = "CURRENT_REPLY_SENTINEL"
    mutated["goal"] = "GOAL_SENTINEL"
    mutated["dialogue"][0]["user_actions"] = [
        ["Inform", "火车", "目的地", "厦门"],
        ["Request", "火车", "票价", ""],
    ]
    mutated_result = process_split(
        "train",
        [mutated],
        build_nlu_for_dialogue(mutated, span_map={(0, "user"): [("厦门", "目的地")]}),
    )
    mutated_sample = _find_sample(mutated_result, 0)
    assert mutated_sample["intent_labels"] != base_sample["intent_labels"]
    assert model_input_utterance(mutated_sample) == base_utterance

    # Extra direct record mutations (history/system reply/unknown fields/labels) do not
    # affect the E0 utterance view, slot extraction, or fitted model prediction.
    record_copy = copy.deepcopy(base_sample)
    record_copy["history"] = [
        {"turn_id": 99, "role": "system", "text": "HISTORY_SENTINEL"}
    ]
    record_copy["system_reply"] = "CURRENT_REPLY_SENTINEL"
    record_copy["belief_state"] = {"secret": "CURRENT_STATE_SENTINEL"}
    record_copy["future_messages"] = ["FUTURE_SYSTEM_SENTINEL"]
    record_copy["intent_labels"] = ["GENERAL"]
    record_copy["intent_multi_hot"] = [1 if label == "GENERAL" else 0 for label in INTENT_LABELS]
    record_copy["entities"] = []
    record_copy["char_labels"] = ["O"] * len(record_copy["utterance"])
    assert model_input_utterance(record_copy) == base_utterance

    train_records = [base_sample, mutated_sample, record_copy] + [
        {
            **base_sample,
            "sample_id": f"probe_{index}",
            "utterance": text,
            "intent_labels": ["REQUEST_PRICE"],
            "intent_multi_hot": [
                1 if label == "REQUEST_PRICE" else 0 for label in INTENT_LABELS
            ],
            "intent_loss_mask": False,
            "entities": [],
            "char_labels": ["O"] * len(text),
            "slot_all_o": True,
        }
        for index, text in enumerate(["票价多少", "查一下票价", "上海到北京票价"])
    ]
    config = build_config(SEED)
    candidate = config["candidate_grid"][0]
    model = fit_intent_model(
        train_records,
        vectorizer_params={**candidate["vectorizer"], "min_df": 1, "ngram_range": (1, 2)},
        classifier_params={**candidate["classifier"], "C": 1.0},
        seed=SEED,
    )
    lexicon = build_slot_lexicon(train_records)
    extractor = SlotExtractor(lexicon)
    base_probabilities = model.predict_proba_texts([base_utterance])
    mutated_probabilities = model.predict_proba_texts(
        [model_input_utterance(mutated_sample)]
    )
    assert (base_probabilities == mutated_probabilities).all()
    assert extractor.extract(base_utterance) == extractor.extract(
        model_input_utterance(record_copy)
    )


def _write_test_mutation(processed_dir, destination, *, mutate_text):
    shutil.copytree(processed_dir, destination)
    test_path = destination / "test.jsonl"
    records = [
        json.loads(line)
        for line in test_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    for record in records:
        if mutate_text:
            suffix = "（仅测试文本变动）"
            record["utterance"] = record["utterance"] + suffix
            record["char_labels"] = list(record["char_labels"]) + ["O"] * len(suffix)
        flipped = [1 - int(value) for value in record["intent_multi_hot"]]
        labels = [
            label for label, bit in zip(INTENT_LABELS, flipped, strict=True) if bit
        ]
        record["intent_multi_hot"] = flipped
        record["intent_labels"] = labels
        record["intent_loss_mask"] = not labels
    with test_path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(
                json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                + "\n"
            )
    manifest_path = destination / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    data = test_path.read_bytes()
    manifest["files"]["test.jsonl"] = {
        "sha256": hashlib.sha256(data).hexdigest(),
        "lines": data.count(b"\n"),
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _write_test_grouping_mutation(processed_dir, destination):
    shutil.copytree(processed_dir, destination)
    test_path = destination / "test.jsonl"
    records = [
        json.loads(line)
        for line in test_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    for record in records:
        record["user_actions"] = []
        record["nlu_actions"] = []
    with test_path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(
                json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                + "\n"
            )
    manifest_path = destination / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    data = test_path.read_bytes()
    manifest["files"]["test.jsonl"] = {
        "sha256": hashlib.sha256(data).hexdigest(),
        "lines": data.count(b"\n"),
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _run_experiment(processed_dir, project_root, output_dir):
    return run_e0_experiment(
        processed_dir,
        output_dir,
        seed=SEED,
        config=tiny_config(SEED),
        project_root=project_root,
        created_at=FIXED_TIME,
    )


@pytest.mark.parametrize("mutate_text", [False, True])
def test_test_split_labels_and_text_do_not_change_frozen_model_or_dev_decisions(
    tmp_path, mutate_text
):
    processed_dir, _ = prepare_synthetic_processed(tmp_path)
    mutated_dir = tmp_path / "processed_mutated"
    _write_test_mutation(processed_dir, mutated_dir, mutate_text=mutate_text)

    root_base = tmp_path / "base_project"
    root_mutated = tmp_path / "mutated_project"
    root_base.mkdir()
    root_mutated.mkdir()
    result_base = _run_experiment(
        processed_dir,
        root_base,
        root_base / "artifacts" / "experiments" / "nlp" / "e0",
    )
    result_mutated = _run_experiment(
        mutated_dir,
        root_mutated,
        root_mutated / "artifacts" / "experiments" / "nlp" / "e0",
    )

    assert result_mutated["dev_selection"] == result_base["dev_selection"]
    assert result_mutated["config"]["selected"] == result_base["config"]["selected"]
    assert (
        result_mutated["config"]["data_version"]["splits"]["test"]["sha256"]
        != result_base["config"]["data_version"]["splits"]["test"]["sha256"]
    )
    assert (
        result_mutated["config"]["data_version"]["splits"]["train"]
        == result_base["config"]["data_version"]["splits"]["train"]
    )
    out_base = root_base / "artifacts" / "experiments" / "nlp" / "e0"
    out_mutated = root_mutated / "artifacts" / "experiments" / "nlp" / "e0"
    for name in (
        "dev_selection.json",
        "lexicon.json",
        "predictions_dev.jsonl",
        "error_cases_dev.jsonl",
    ):
        assert (out_mutated / name).read_bytes() == (out_base / name).read_bytes(), name

    model_base = joblib.load(out_base / "model.joblib")
    model_mutated = joblib.load(out_mutated / "model.joblib")
    assert model_mutated["thresholds"] == model_base["thresholds"]
    assert list(model_mutated["intent_model"].vectorizer.get_feature_names_out()) == list(
        model_base["intent_model"].vectorizer.get_feature_names_out()
    )
    probes = ["杭州到厦门票价", "那这趟呢", "全新未见过句子"]
    probabilities_base = model_base["intent_model"].predict_proba_texts(probes)
    probabilities_mutated = model_mutated["intent_model"].predict_proba_texts(probes)
    assert (probabilities_base == probabilities_mutated).all()
    for probe in probes:
        assert model_mutated["slot_extractor"].extract(probe) == model_base[
            "slot_extractor"
        ].extract(probe)

    if not mutate_text:
        predictions_base = [
            json.loads(line)
            for line in (out_base / "predictions_test.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        predictions_mutated = [
            json.loads(line)
            for line in (out_mutated / "predictions_test.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        assert [item["predicted_intent_labels"] for item in predictions_mutated] == [
            item["predicted_intent_labels"] for item in predictions_base
        ]
        assert [item["predicted_entities"] for item in predictions_mutated] == [
            item["predicted_entities"] for item in predictions_base
        ]


def test_prediction_path_reads_only_utterances_without_labels_or_group_metadata(
    monkeypatch,
):
    import numpy as np
    from e0 import evaluation
    from e0.evaluation import predict_utterances

    class _IntentModel:
        def __init__(self):
            self.seen = []

        def predict_multi_hot(self, utterances):
            self.seen.append(list(utterances))
            rows = []
            for text in utterances:
                row = [0] * len(INTENT_LABELS)
                if "票价" in text:
                    row[INTENT_LABELS.index("REQUEST_PRICE")] = 1
                rows.append(row)
            probabilities = np.zeros((len(utterances), len(INTENT_LABELS)))
            return rows, probabilities

        def threshold_map(self):
            return {label: 0.5 for label in INTENT_LABELS}

    class _SlotExtractor:
        def extract(self, utterance):
            return []

    def _forbidden_group_read(*args, **kwargs):
        raise AssertionError("group metadata must not be read during prediction")

    monkeypatch.setattr(evaluation, "group_memberships", _forbidden_group_read)
    model = _IntentModel()
    predictions = predict_utterances(
        ["票价多少", "你好"],
        intent_model=model,
        slot_extractor=_SlotExtractor(),
    )
    assert model.seen == [["票价多少", "你好"]]
    assert predictions[0]["utterance"] == "票价多少"
    assert predictions[0]["predicted_intent_labels"] == ["REQUEST_PRICE"]
    for prediction in predictions:
        assert set(prediction) == {
            "utterance",
            "predicted_intent_labels",
            "predicted_intent_multi_hot",
            "intent_probabilities",
            "intent_thresholds",
            "predicted_entities",
            "predicted_char_labels",
        }
        assert "groups" not in prediction
        assert "gold_intent_labels" not in prediction
        assert "user_actions" not in prediction


def test_test_grouping_truth_does_not_change_model_thresholds_predictions_or_main_metrics(
    tmp_path,
):
    processed_dir, _ = prepare_synthetic_processed(tmp_path)
    mutated_dir = tmp_path / "processed_grouping_mutated"
    _write_test_grouping_mutation(processed_dir, mutated_dir)

    root_base = tmp_path / "base_project"
    root_mutated = tmp_path / "mutated_project"
    root_base.mkdir()
    root_mutated.mkdir()
    out_base = root_base / "artifacts" / "experiments" / "nlp" / "e0"
    out_mutated = root_mutated / "artifacts" / "experiments" / "nlp" / "e0"
    result_base = _run_experiment(processed_dir, root_base, out_base)
    result_mutated = _run_experiment(mutated_dir, root_mutated, out_mutated)

    assert result_base["metrics"]["groups"]["multi_attribute"]["sample_count"] >= 1
    assert result_mutated["metrics"]["groups"]["multi_attribute"]["sample_count"] == 0
    assert result_mutated["config"]["selected"] == result_base["config"]["selected"]
    assert result_mutated["dev_selection"] == result_base["dev_selection"]
    assert (out_mutated / "dev_selection.json").read_bytes() == (
        out_base / "dev_selection.json"
    ).read_bytes()
    assert (out_mutated / "predictions_dev.jsonl").read_bytes() == (
        out_base / "predictions_dev.jsonl"
    ).read_bytes()

    metrics_base = {
        key: value
        for key, value in result_base["metrics"].items()
        if key not in ("groups", "latency")
    }
    metrics_mutated = {
        key: value
        for key, value in result_mutated["metrics"].items()
        if key not in ("groups", "latency")
    }
    assert metrics_mutated == metrics_base
    assert result_mutated["metrics"]["sample_count"] == result_base["metrics"]["sample_count"]
    assert result_mutated["dev_metrics"] == result_base["dev_metrics"]

    predictions_base = [
        json.loads(line)
        for line in (out_base / "predictions_test.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    predictions_mutated = [
        json.loads(line)
        for line in (out_mutated / "predictions_test.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert len(predictions_mutated) == len(predictions_base)
    for base_row, mutated_row in zip(predictions_base, predictions_mutated, strict=True):
        assert mutated_row["sample_id"] == base_row["sample_id"]
        assert mutated_row["utterance"] == base_row["utterance"]
        assert mutated_row["predicted_intent_labels"] == base_row["predicted_intent_labels"]
        assert mutated_row["predicted_entities"] == base_row["predicted_entities"]
        assert mutated_row["intent_probabilities"] == base_row["intent_probabilities"]

    model_base = joblib.load(out_base / "model.joblib")
    model_mutated = joblib.load(out_mutated / "model.joblib")
    assert model_mutated["thresholds"] == model_base["thresholds"]
    assert list(model_mutated["intent_model"].vectorizer.get_feature_names_out()) == list(
        model_base["intent_model"].vectorizer.get_feature_names_out()
    )
    probes = ["杭州到厦门票价", "那这趟呢", "全新未见过句子"]
    assert (
        model_mutated["intent_model"].predict_proba_texts(probes)
        == model_base["intent_model"].predict_proba_texts(probes)
    ).all()


def test_processed_record_validation_rejects_label_or_bio_inconsistency(tmp_path):
    processed_dir, _ = prepare_synthetic_processed(tmp_path)
    record = json.loads(
        (processed_dir / "test.jsonl").read_text(encoding="utf-8").splitlines()[0]
    )
    validate_record(record, "test", 0)

    bad_bio = copy.deepcopy(record)
    bad_bio["char_labels"][0] = "B-DATE" if bad_bio["char_labels"][0] == "O" else "O"
    with pytest.raises(ValueError):
        validate_record(bad_bio, "test", 0)

    bad_intent = copy.deepcopy(record)
    bad_intent["intent_multi_hot"][0] = 1 - int(bad_intent["intent_multi_hot"][0])
    with pytest.raises(ValueError):
        validate_record(bad_intent, "test", 0)

    bad_span = copy.deepcopy(record)
    if bad_span["entities"]:
        bad_span["entities"][0]["text"] = "错字"
        with pytest.raises(ValueError):
            validate_record(bad_span, "test", 0)
    else:
        bad_span["entities"] = [
            {"type": "DATE", "start": 0, "end": 99, "text": "越界"}
        ]
        with pytest.raises(ValueError):
            validate_record(bad_span, "test", 0)
