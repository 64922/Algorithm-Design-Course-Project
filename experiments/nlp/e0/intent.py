"""Character TF-IDF + one-vs-rest logistic regression intent baseline."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from typing import Any

import numpy as np
from risawoz.labels import INTENT_LABELS
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression

from .config import SELECTION_SCHEMA_VERSION, THRESHOLD_GRID
from .data import model_input_utterance
from .metrics import compute_intent_metrics


class IntentModel:
    """Eight independent binary logistic models over shared char TF-IDF features."""

    def __init__(
        self,
        vectorizer: TfidfVectorizer,
        classifiers: list[Any],
        constant_probabilities: list[float | None],
        thresholds: Sequence[float] | None = None,
    ):
        self.vectorizer = vectorizer
        self.classifiers = classifiers
        self.constant_probabilities = constant_probabilities
        self.thresholds = (
            [float(value) for value in thresholds]
            if thresholds is not None
            else [0.5] * len(INTENT_LABELS)
        )

    def set_thresholds(self, thresholds: dict[str, float] | Sequence[float]) -> None:
        if isinstance(thresholds, dict):
            values = [float(thresholds[label]) for label in INTENT_LABELS]
        else:
            values = [float(value) for value in thresholds]
        if len(values) != len(INTENT_LABELS):
            raise ValueError("threshold count does not match frozen intent labels")
        self.thresholds = values

    def threshold_map(self) -> dict[str, float]:
        return {
            label: float(value)
            for label, value in zip(INTENT_LABELS, self.thresholds, strict=True)
        }

    def predict_proba_texts(self, texts: Sequence[str]) -> np.ndarray:
        texts = list(texts)
        if not texts:
            return np.zeros((0, len(INTENT_LABELS)), dtype=float)
        matrix = self.vectorizer.transform(texts)
        columns: list[np.ndarray] = []
        for index, classifier in enumerate(self.classifiers):
            if classifier is None:
                constant = float(self.constant_probabilities[index] or 0.0)
                columns.append(np.full(matrix.shape[0], constant, dtype=float))
            else:
                proba = classifier.predict_proba(matrix)
                positive_index = list(classifier.classes_).index(1)
                columns.append(np.asarray(proba[:, positive_index], dtype=float))
        return np.column_stack(columns)

    def predict_multi_hot(
        self, texts: Sequence[str]
    ) -> tuple[list[list[int]], np.ndarray]:
        probabilities = self.predict_proba_texts(texts)
        predicted = [
            [
                1 if float(probabilities[row, col]) >= self.thresholds[col] else 0
                for col in range(len(INTENT_LABELS))
            ]
            for row in range(probabilities.shape[0])
        ]
        return predicted, probabilities


def fit_intent_model(
    train_records: Sequence[dict[str, Any]],
    *,
    vectorizer_params: dict[str, Any],
    classifier_params: dict[str, Any],
    seed: int,
) -> IntentModel:
    """Fit char TF-IDF and one binary logistic regression per frozen intent label.

    Samples with intent_loss_mask=true are excluded entirely from fitting
    (neither vectorizer vocabulary nor classifiers see them).
    """
    texts: list[str] = []
    rows: list[list[int]] = []
    for record in train_records:
        if bool(record.get("intent_loss_mask", False)):
            continue
        multi_hot = [int(value) for value in record["intent_multi_hot"]]
        if len(multi_hot) != len(INTENT_LABELS):
            raise ValueError("intent_multi_hot length does not match frozen intent labels")
        texts.append(model_input_utterance(record))
        rows.append(multi_hot)
    if not texts:
        raise ValueError("no unmasked training samples available for intent fitting")

    vectorizer_kwargs = dict(vectorizer_params)
    if isinstance(vectorizer_kwargs.get("ngram_range"), list):
        vectorizer_kwargs["ngram_range"] = tuple(vectorizer_kwargs["ngram_range"])
    vectorizer = TfidfVectorizer(**vectorizer_kwargs)
    features = vectorizer.fit_transform(texts)
    logistic_kwargs = {
        key: value
        for key, value in classifier_params.items()
        if key not in {"type", "random_state"}
    }
    classifiers: list[Any] = []
    constants: list[float | None] = []
    for column in range(len(INTENT_LABELS)):
        target = np.array([row[column] for row in rows], dtype=int)
        if int(target.min()) == int(target.max()):
            classifiers.append(None)
            constants.append(float(target[0]))
            continue
        classifier = LogisticRegression(**logistic_kwargs, random_state=seed)
        classifier.fit(features, target)
        classifiers.append(classifier)
        constants.append(None)
    return IntentModel(vectorizer, classifiers, constants)


def multi_hot_to_labels(multi_hot: Sequence[int]) -> list[str]:
    return [
        label
        for label, bit in zip(INTENT_LABELS, multi_hot, strict=True)
        if int(bit)
    ]


def select_thresholds(
    gold_multi_hot: Sequence[Sequence[int]],
    probabilities: np.ndarray,
    threshold_grid: Sequence[float] = THRESHOLD_GRID,
    label_names: Sequence[str] = INTENT_LABELS,
) -> dict[str, Any]:
    """Pick one decision threshold per label by dev per-label F1."""
    gold = np.asarray(gold_multi_hot, dtype=int)
    probs = np.asarray(probabilities, dtype=float)
    if gold.shape[0] != probs.shape[0]:
        raise ValueError("gold and probability rows must have equal length")
    if gold.ndim != 2 or gold.shape[1] != len(label_names):
        raise ValueError("gold multi-hot shape does not match frozen intent labels")
    if probs.ndim != 2 or probs.shape[1] != len(label_names):
        raise ValueError("probability shape does not match frozen intent labels")
    grid = sorted({float(value) for value in threshold_grid})
    thresholds: list[float] = []
    per_label: dict[str, dict[str, Any]] = {}
    for column, label in enumerate(label_names):
        y_true = gold[:, column]
        y_prob = probs[:, column]
        best_key: tuple[float, float, float] | None = None
        best_result: dict[str, Any] | None = None
        for threshold in grid:
            y_pred = (y_prob >= threshold).astype(int)
            tp = int(np.sum((y_true == 1) & (y_pred == 1)))
            fp = int(np.sum((y_true == 0) & (y_pred == 1)))
            fn = int(np.sum((y_true == 1) & (y_pred == 0)))
            precision = tp / (tp + fp) if (tp + fp) else 0.0
            recall = tp / (tp + fn) if (tp + fn) else 0.0
            f1 = (2 * tp / (2 * tp + fp + fn)) if (2 * tp + fp + fn) else 0.0
            key = (f1, -abs(threshold - 0.5), -threshold)
            if best_key is None or key > best_key:
                best_key = key
                best_result = {
                    "threshold": threshold,
                    "f1": f1,
                    "precision": precision,
                    "recall": recall,
                    "tp": tp,
                    "fp": fp,
                    "fn": fn,
                }
        assert best_result is not None
        thresholds.append(float(best_result["threshold"]))
        per_label[label] = best_result
    return {"thresholds": thresholds, "labels": per_label}


def _intent_summary(metrics: dict[str, Any]) -> dict[str, Any]:
    return {
        "sample_count": metrics["sample_count"],
        "macro_f1": metrics["macro_f1"],
        "micro_precision": metrics["micro_precision"],
        "micro_recall": metrics["micro_recall"],
        "micro_f1": metrics["micro_f1"],
        "exact_match_count": metrics["exact_match_count"],
        "exact_match_rate": metrics["exact_match_rate"],
    }


def train_and_select_intent(
    train_records: Sequence[dict[str, Any]],
    dev_records: Sequence[dict[str, Any]],
    config: dict[str, Any],
) -> dict[str, Any]:
    """Fit each candidate on train only, choose config/thresholds on dev only."""
    dev_unmasked = [
        record for record in dev_records if not bool(record.get("intent_loss_mask", False))
    ]
    dev_texts = [model_input_utterance(record) for record in dev_unmasked]
    dev_gold = [record["intent_multi_hot"] for record in dev_unmasked]
    threshold_grid = config.get("selection", {}).get("threshold_grid", list(THRESHOLD_GRID))
    candidate_records: list[dict[str, Any]] = []
    best_index: int | None = None
    best_model: IntentModel | None = None
    best_tuned_metrics: dict[str, Any] | None = None
    best_untuned_metrics: dict[str, Any] | None = None
    best_score: tuple[float, float, float] | None = None

    for index, candidate in enumerate(config["candidate_grid"]):
        model = fit_intent_model(
            train_records,
            vectorizer_params=candidate["vectorizer"],
            classifier_params=candidate["classifier"],
            seed=int(config["seed"]),
        )
        probabilities = model.predict_proba_texts(dev_texts)
        untuned_pred = [
            [1 if float(probabilities[row, col]) >= 0.5 else 0 for col in range(len(INTENT_LABELS))]
            for row in range(probabilities.shape[0])
        ]
        untuned_metrics = compute_intent_metrics(dev_gold, untuned_pred)
        threshold_result = select_thresholds(
            dev_gold, probabilities, threshold_grid=threshold_grid
        )
        model.set_thresholds(threshold_result["thresholds"])
        tuned_pred = [
            [
                1 if float(probabilities[row, col]) >= model.thresholds[col] else 0
                for col in range(len(INTENT_LABELS))
            ]
            for row in range(probabilities.shape[0])
        ]
        tuned_metrics = compute_intent_metrics(dev_gold, tuned_pred)
        score = (
            float(tuned_metrics["macro_f1"]),
            float(tuned_metrics["exact_match_rate"]),
            float(untuned_metrics["macro_f1"]),
        )
        candidate_records.append(
            {
                "candidate_index": index,
                "candidate_id": candidate.get("candidate_id", f"candidate_{index}"),
                "vectorizer": copy.deepcopy(candidate["vectorizer"]),
                "classifier": copy.deepcopy(candidate["classifier"]),
                "dev_untuned_at_0_5": _intent_summary(untuned_metrics),
                "selected_thresholds": model.threshold_map(),
                "threshold_selection": threshold_result["labels"],
                "dev_metrics_tuned": _intent_summary(tuned_metrics),
                "selection_score": list(score),
                "selected": False,
            }
        )
        if best_score is None or score > best_score:
            best_score = score
            best_index = index
            best_model = model
            best_tuned_metrics = tuned_metrics
            best_untuned_metrics = untuned_metrics

    assert best_model is not None and best_index is not None
    assert best_tuned_metrics is not None and best_untuned_metrics is not None
    candidate_records[best_index]["selected"] = True
    selected = candidate_records[best_index]
    selection_record = {
        "schema_version": SELECTION_SCHEMA_VERSION,
        "split": "dev",
        "seed": int(config["seed"]),
        "primary_metric": config.get("selection", {}).get(
            "primary_metric", "intent_macro_f1"
        ),
        "threshold_objective": config.get("selection", {}).get(
            "threshold_objective", "per_label_f1"
        ),
        "threshold_grid": [float(value) for value in threshold_grid],
        "threshold_tie_break": config.get("selection", {}).get(
            "threshold_tie_break", ["higher_f1", "closer_to_0.5", "lower_threshold"]
        ),
        "candidate_tie_break": config.get("selection", {}).get(
            "candidate_tie_break",
            [
                "higher_dev_macro_f1_tuned",
                "higher_dev_exact_match_rate_tuned",
                "higher_dev_macro_f1_at_0_5",
                "lower_candidate_index",
            ],
        ),
        "masked_policy": config.get("selection", {}).get(
            "masked_policy", "intent_loss_mask=true 的样本不参与意图拟合与意图评估"
        ),
        "dev_unmasked_sample_count": len(dev_unmasked),
        "dev_masked_excluded_count": len(dev_records) - len(dev_unmasked),
        "candidates": candidate_records,
        "selected_candidate_index": best_index,
        "selected_candidate_id": selected["candidate_id"],
        "selected_vectorizer": copy.deepcopy(selected["vectorizer"]),
        "selected_classifier": copy.deepcopy(selected["classifier"]),
        "selected_thresholds": copy.deepcopy(selected["selected_thresholds"]),
        "best_score": {
            "dev_macro_f1_tuned": best_score[0],
            "dev_exact_match_rate_tuned": best_score[1],
            "dev_macro_f1_at_0_5": best_score[2],
        },
    }
    return {
        "model": best_model,
        "selection": selection_record,
        "dev_metrics_tuned": best_tuned_metrics,
        "dev_metrics_untuned": best_untuned_metrics,
    }
