import numpy as np
import pytest
from e0.config import THRESHOLD_GRID
from e0.intent import fit_intent_model, select_thresholds, train_and_select_intent
from risawoz.labels import INTENT_LABELS

VECTORIZER = {
    "analyzer": "char",
    "ngram_range": [1, 3],
    "min_df": 1,
    "max_df": 1.0,
    "max_features": None,
    "lowercase": True,
    "sublinear_tf": True,
    "norm": "l2",
    "use_idf": True,
    "smooth_idf": True,
    "binary": False,
}
CLASSIFIER = {
    "C": 4.0,
    "class_weight": None,
    "type": "one_vs_rest_independent_logistic_regression",
    "solver": "lbfgs",
    "max_iter": 1000,
    "tol": 0.0001,
    "fit_intercept": True,
}


def make_record(utterance, intents=(), mask=False):
    labels = [label for label in INTENT_LABELS if label in set(intents)]
    return {
        "utterance": utterance,
        "history": [],
        "intent_labels": labels,
        "intent_multi_hot": [1 if label in intents else 0 for label in INTENT_LABELS],
        "intent_loss_mask": mask or not labels,
    }


def training_records():
    return [
        make_record("帮我查一下高铁车次", ["REQUEST_TRAIN", "INFORM_CONSTRAINT"]),
        make_record("票价多少钱", ["REQUEST_PRICE"]),
        make_record("几点出发的", ["REQUEST_DEPARTURE_TIME"]),
        make_record("什么时候到达", ["REQUEST_ARRIVAL_TIME"]),
        make_record("路上要多久", ["REQUEST_DURATION"]),
        make_record("你好", ["GREETING"]),
        make_record("杭州到厦门", ["INFORM_CONSTRAINT"]),
        make_record("票价和车次都告诉我", ["REQUEST_PRICE", "REQUEST_TRAIN"]),
        make_record("好的谢谢", ["GENERAL"]),
    ]


def test_fit_is_deterministic_and_respects_frozen_label_order():
    records = training_records()
    model_a = fit_intent_model(
        records, vectorizer_params=VECTORIZER, classifier_params=CLASSIFIER, seed=123
    )
    model_b = fit_intent_model(
        records, vectorizer_params=VECTORIZER, classifier_params=CLASSIFIER, seed=123
    )
    probes = ["查一下高铁票价", "你好吗", "多久能到"]
    probs_a = model_a.predict_proba_texts(probes)
    probs_b = model_b.predict_proba_texts(probes)
    assert probs_a.shape == (3, len(INTENT_LABELS))
    assert np.allclose(probs_a, probs_b, atol=1e-12)
    assert list(model_a.vectorizer.get_feature_names_out()) == list(
        model_b.vectorizer.get_feature_names_out()
    )
    assert len(model_a.classifiers) == len(INTENT_LABELS)
    predicted_a, _ = model_a.predict_multi_hot(probes)
    predicted_b, _ = model_b.predict_multi_hot(probes)
    assert predicted_a == predicted_b


def test_intent_loss_mask_samples_do_not_participate_in_intent_fitting():
    records = training_records()
    masked = make_record("独特令牌甲乙丙", [], mask=True)
    model_with_masked = fit_intent_model(
        records + [masked],
        vectorizer_params=VECTORIZER,
        classifier_params=CLASSIFIER,
        seed=7,
    )
    model_without_masked = fit_intent_model(
        records,
        vectorizer_params=VECTORIZER,
        classifier_params=CLASSIFIER,
        seed=7,
    )
    assert list(model_with_masked.vectorizer.get_feature_names_out()) == list(
        model_without_masked.vectorizer.get_feature_names_out()
    )
    assert "独特" not in model_with_masked.vectorizer.get_feature_names_out()
    probes = ["独特令牌甲乙丙", "查一下高铁票价", "你好"]
    assert np.allclose(
        model_with_masked.predict_proba_texts(probes),
        model_without_masked.predict_proba_texts(probes),
        atol=1e-12,
    )


def test_masked_dev_samples_do_not_change_threshold_selection():
    train = training_records()
    dev = [
        make_record("高铁票价", ["REQUEST_TRAIN", "REQUEST_PRICE"]),
        make_record("票价多少", ["REQUEST_PRICE"]),
        make_record("你好", ["GREETING"]),
    ]
    masked_dev = make_record("高铁票价", [], mask=True)
    config = {
        "seed": 11,
        "candidate_grid": [
            {"candidate_id": "only", "vectorizer": VECTORIZER, "classifier": CLASSIFIER}
        ],
        "selection": {"threshold_grid": list(THRESHOLD_GRID)},
    }
    result_a = train_and_select_intent(train, dev + [masked_dev], config)
    result_b = train_and_select_intent(train, dev, config)
    assert result_a["selection"]["selected_thresholds"] == result_b["selection"][
        "selected_thresholds"
    ]
    assert result_a["selection"]["candidates"][0]["dev_metrics_tuned"] == result_b[
        "selection"
    ]["candidates"][0]["dev_metrics_tuned"]


def test_select_thresholds_hand_example_and_tie_break():
    labels = [INTENT_LABELS[2]]
    gold = [[1], [0], [0], [0]]
    probabilities = np.array([[0.9], [0.2], [0.1], [0.05]])
    result = select_thresholds(gold, probabilities, [0.1, 0.5, 0.9], label_names=labels)
    assert result["thresholds"] == [0.5]
    assert result["labels"][labels[0]]["threshold"] == 0.5
    assert result["labels"][labels[0]]["f1"] == pytest.approx(1.0)

    zero_gold = [[0], [0]]
    zero_probs = np.array([[0.2], [0.1]])
    zero_result = select_thresholds(
        zero_gold, zero_probs, [0.1, 0.5, 0.9], label_names=labels
    )
    assert zero_result["thresholds"] == [0.5]


def test_degenerate_labels_and_threshold_application_handle_all_o_and_multilabel():
    records = [
        make_record("票价多少", ["REQUEST_PRICE"]),
        make_record("票价和车次", ["REQUEST_PRICE", "REQUEST_TRAIN"]),
        make_record("票价贵不贵", ["REQUEST_PRICE"]),
    ]
    model = fit_intent_model(
        records,
        vectorizer_params=VECTORIZER,
        classifier_params={**CLASSIFIER, "max_iter": 500},
        seed=0,
    )
    probs = model.predict_proba_texts(["票价", "完全没见过的句子"])
    # Labels with no training positives are constant zero probabilities.
    assert probs[:, INTENT_LABELS.index("GREETING")].tolist() == [0.0, 0.0]
    assert probs[:, INTENT_LABELS.index("GENERAL")].tolist() == [0.0, 0.0]

    model.thresholds = [0.0] * len(INTENT_LABELS)
    all_ones, _ = model.predict_multi_hot(["票价"])
    assert all_ones == [[1] * len(INTENT_LABELS)]
    model.thresholds = [1.1] * len(INTENT_LABELS)
    all_zeros, _ = model.predict_multi_hot(["票价"])
    assert all_zeros == [[0] * len(INTENT_LABELS)]

    model.thresholds = [0.5] * len(INTENT_LABELS)
    predicted, returned_probs = model.predict_multi_hot(["票价", "完全没见过的句子"])
    assert np.allclose(returned_probs, probs)
    for row_index, row in enumerate(returned_probs):
        assert predicted[row_index] == [1 if value >= 0.5 else 0 for value in row]
