import numpy as np
import pytest
from e0.config import THRESHOLD_GRID as E0_THRESHOLD_GRID
from e0.intent import select_thresholds
from e1.config import (
    DEFAULT_BASE_MODEL,
    DEFAULT_EPOCHS,
    build_config,
)
from e1.training import select_best_trial_index
from risawoz.labels import (
    BIO_LABEL_VERSION,
    BIO_LABELS,
    INTENT_LABEL_VERSION,
    INTENT_LABELS,
)


def test_default_config_matches_issue9_starting_spec_and_frozen_labels():
    config = build_config(20261220)
    assert config["experiment_id"] == "nlp-e1"
    assert config["experiment_group"] == "nlp"
    assert config["seed"] == 20261220
    assert config["base_model"]["name"] == DEFAULT_BASE_MODEL == "hfl/chinese-macbert-base"
    assert config["base_model"]["local_files_only"] is True
    assert config["base_model"]["add_pooling_layer"] is False
    assert config["labels"] == {
        "intent_label_version": INTENT_LABEL_VERSION,
        "bio_label_version": BIO_LABEL_VERSION,
        "intent_labels": list(INTENT_LABELS),
        "bio_labels": list(BIO_LABELS),
        "entity_types": ["DEPARTURE", "DESTINATION", "DATE", "TRAIN_TYPE", "SEAT_TYPE"],
    }
    training = config["training"]
    assert training["max_length"] == 128
    assert training["precision"] == "fp16_amp_cuda"
    assert training["use_amp"] is True
    assert training["micro_batch_size"] == 4
    assert training["gradient_accumulation_steps"] == 4
    assert training["effective_batch_size"] == 16
    assert training["epochs"] == DEFAULT_EPOCHS == 8
    assert training["optimizer"]["type"] == "AdamW"
    assert training["optimizer"]["lr"] == 2e-5
    assert training["optimizer"]["weight_decay"] == 0.01
    assert training["scheduler"]["type"] == "none"
    assert training["loss"]["combination"].startswith("intent + slot")
    selection = config["selection"]
    assert selection["split"] == "dev"
    assert selection["primary_metric"] == "dev_intent_macro_f1_tuned"
    assert selection["tie_break"] == [
        "dev_intent_macro_f1_tuned",
        "dev_entity_strict_micro_f1",
        "dev_intent_exact_match_rate_tuned",
        "smaller_epoch",
    ]
    assert selection["threshold_grid"] == E0_THRESHOLD_GRID
    assert len(selection["threshold_grid"]) == 17
    assert selection["threshold_grid"][0] == 0.1
    assert selection["threshold_grid"][-1] == 0.9
    assert selection["threshold_tie_break"] == [
        "higher_f1",
        "closer_to_0.5",
        "lower_threshold",
    ]
    assert config["input_policy"]["visible_fields"] == ["utterance"]
    assert config["input_policy"]["history_used"] is False
    assert config["input_policy"]["offline"] is True
    assert config["input_policy"]["deepseek_enabled"] is False


def test_config_rejects_epochs_outside_3_to_8_and_accepts_3_to_8():
    for epochs in (3, 5, 8):
        config = build_config(1, epochs=epochs, model_name="local-model")
        assert config["training"]["epochs"] == epochs
        assert config["base_model"]["name"] == "local-model"
    for epochs in (0, 2, 9, 12):
        with pytest.raises(ValueError):
            build_config(1, epochs=epochs, model_name="local-model")


def _trial(epoch, macro, entity_micro, exact):
    return {
        "epoch": epoch,
        "dev_metrics_tuned": {
            "intent_macro_f1": macro,
            "entity_strict_micro_f1": entity_micro,
            "intent_exact_match_rate": exact,
        },
    }


def test_select_best_trial_follows_documented_tie_break_order():
    trials = [
        _trial(1, 0.70, 0.90, 0.80),
        _trial(2, 0.80, 0.70, 0.80),
        _trial(3, 0.80, 0.75, 0.70),
    ]
    # Higher tuned intent macro F1 wins first; tie on macro -> entity micro wins.
    assert select_best_trial_index(trials) == 2

    # Tie on macro F1 -> higher entity strict micro F1 wins.
    trials_entity = [
        _trial(1, 0.80, 0.70, 0.90),
        _trial(2, 0.80, 0.75, 0.60),
    ]
    assert select_best_trial_index(trials_entity) == 1

    # Tie on macro and entity -> higher tuned exact match rate wins.
    trials_exact = [
        _trial(1, 0.80, 0.75, 0.70),
        _trial(2, 0.80, 0.75, 0.80),
    ]
    assert select_best_trial_index(trials_exact) == 1

    # Full tie -> smaller epoch wins regardless of trial order.
    trials_epoch = [
        _trial(4, 0.80, 0.75, 0.80),
        _trial(2, 0.80, 0.75, 0.80),
        _trial(3, 0.80, 0.75, 0.80),
    ]
    assert select_best_trial_index(trials_epoch) == 1
    with pytest.raises(ValueError):
        select_best_trial_index([])


def test_threshold_selection_uses_e0_grid_and_per_label_tie_break():
    labels = [INTENT_LABELS[2]]
    gold = [[1], [0], [0], [0]]
    probabilities = np.array([[0.9], [0.2], [0.1], [0.05]])
    result = select_thresholds(
        gold, probabilities, E0_THRESHOLD_GRID, label_names=labels
    )
    assert result["thresholds"] == [0.5]
    assert result["labels"][labels[0]]["f1"] == pytest.approx(1.0)
    # All-negative label yields F1=0 everywhere; tie-break chooses 0.5.
    zero = select_thresholds(
        [[0], [0]], np.array([[0.2], [0.1]]), E0_THRESHOLD_GRID, label_names=labels
    )
    assert zero["thresholds"] == [0.5]
