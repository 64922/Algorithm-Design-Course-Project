"""E0 configuration, frozen model/lexicon versions, and search space."""

from __future__ import annotations

import copy
import re
from typing import Any

DEFAULT_SEED = 20261220
EXPERIMENT_ID = "nlp-e0"
EXPERIMENT_GROUP = "nlp"
MODEL_VERSION = "e0-char-tfidf-ovr-lr-v1"
LEXICON_VERSION = "e0-slot-lexicon-v1"
CONFIG_SCHEMA_VERSION = "e0-config-v1"
SELECTION_SCHEMA_VERSION = "e0-dev-selection-v1"
METRICS_SCHEMA_VERSION = "e0-metrics-v1"

GROUP_ORDER = ("short_answer", "multi_attribute", "reference")

REFERENCE_CUES = (
    "这",
    "那",
    "它",
    "他们",
    "她们",
    "它们",
    "该",
    "此",
    "刚才",
    "刚刚",
    "上面",
    "前面",
    "同样",
    "照旧",
)

GROUPING_CONFIG: dict[str, Any] = {
    "short_answer": {
        "max_chars": 6,
        "length_measure": "len(utterance with whitespace removed)",
        "description": "去除空白后字符数不超过 6 的当前句（短答/省略句分组）。",
    },
    "multi_attribute": {
        "min_distinct_request_attrs": 2,
        "source": (
            "预测完成后的评估阶段读取当前轮原始 user_actions 中 act=Request 且 "
            "domain=火车 的不同属性数；仅作评测分组元数据"
        ),
        "description": (
            "同轮至少两个不同的火车领域 Request 槽位（多属性请求分组）；"
            "仅在预测完成后的评估报告阶段计算，不参与特征、训练、选模、阈值或样本筛选。"
        ),
    },
    "reference": {
        "cues": list(REFERENCE_CUES),
        "pattern": "|".join(re.escape(cue) for cue in REFERENCE_CUES),
        "match": "在当前句原文中查找固定指代线索列表中的任意一项",
        "description": "当前句含固定指示/代词线索（指代/上下文依赖分组）。",
    },
}

# Search space is fixed before evaluation. The dev split chooses the candidate
# and per-label decision thresholds; the test split never participates.
VECTORIZER_DEFAULTS: dict[str, Any] = {
    "analyzer": "char",
    "max_df": 1.0,
    "max_features": None,
    "lowercase": True,
    "norm": "l2",
    "use_idf": True,
    "smooth_idf": True,
    "binary": False,
}

CLASSIFIER_DEFAULTS: dict[str, Any] = {
    "type": "one_vs_rest_independent_logistic_regression",
    "solver": "lbfgs",
    "max_iter": 1000,
    "tol": 0.0001,
    "fit_intercept": True,
}


def _candidate(
    candidate_id: str,
    ngram_range: tuple[int, int],
    min_df: int,
    c_value: float,
    sublinear_tf: bool,
    class_weight: str | None = None,
) -> dict[str, Any]:
    vectorizer = {
        **VECTORIZER_DEFAULTS,
        "ngram_range": list(ngram_range),
        "min_df": min_df,
        "sublinear_tf": sublinear_tf,
    }
    classifier = {
        "C": c_value,
        "class_weight": class_weight,
        **{k: v for k, v in CLASSIFIER_DEFAULTS.items() if k != "C"},
    }
    return {
        "candidate_id": candidate_id,
        "vectorizer": vectorizer,
        "classifier": classifier,
    }


CANDIDATE_GRID: list[dict[str, Any]] = [
    _candidate("c13_df2_C1_sub", (1, 3), 2, 1.0, True),
    _candidate("c13_df2_C4_sub", (1, 3), 2, 4.0, True),
    _candidate("c13_df1_C4_sub", (1, 3), 1, 4.0, True),
    _candidate("c12_df2_C1_sub", (1, 2), 2, 1.0, True),
    _candidate("c12_df1_C4_sub", (1, 2), 1, 4.0, True),
    _candidate("c13_df2_C4_plain", (1, 3), 2, 4.0, False),
    _candidate("c13_df2_C1_balanced", (1, 3), 2, 1.0, True, class_weight="balanced"),
]

THRESHOLD_GRID: list[float] = [round(0.10 + 0.05 * index, 2) for index in range(17)]


def build_config(seed: int = DEFAULT_SEED) -> dict[str, Any]:
    """Return the complete mutable E0 configuration skeleton."""
    return {
        "schema_version": CONFIG_SCHEMA_VERSION,
        "experiment_id": EXPERIMENT_ID,
        "experiment_group": EXPERIMENT_GROUP,
        "seed": seed,
        "model_version": MODEL_VERSION,
        "lexicon_version": LEXICON_VERSION,
        "input_policy": {
            "builder": "risawoz.labels.build_model_input",
            "visible_fields": ["utterance"],
            "ignored_fields": [
                "history",
                "system_reply",
                "future_messages",
                "belief_state",
                "goal",
                "user_actions",
                "nlu_actions",
                "labels",
            ],
            "history_used": False,
            "offline": True,
            "deepseek_enabled": False,
        },
        "vectorizer_defaults": copy.deepcopy(VECTORIZER_DEFAULTS),
        "classifier_defaults": copy.deepcopy(CLASSIFIER_DEFAULTS),
        "candidate_grid": copy.deepcopy(CANDIDATE_GRID),
        "selection": {
            "split": "dev",
            "threshold_grid": list(THRESHOLD_GRID),
            "primary_metric": "intent_macro_f1",
            "threshold_objective": "per_label_f1",
            "threshold_tie_break": [
                "higher_f1",
                "closer_to_0.5",
                "lower_threshold",
            ],
            "candidate_tie_break": [
                "higher_dev_macro_f1_tuned",
                "higher_dev_exact_match_rate_tuned",
                "higher_dev_macro_f1_at_0_5",
                "lower_candidate_index",
            ],
            "masked_policy": "intent_loss_mask=true 的样本不参与意图拟合与意图评估",
        },
        "grouping": copy.deepcopy(GROUPING_CONFIG),
        "latency": {
            "unit": "ms",
            "timer": "time.perf_counter",
            "warmup_calls": 20,
            "measured_split": "test",
            "boundary": (
                "单样本推理计时包含当前句 TF-IDF 变换、8 个逻辑回归概率计算、"
                "阈值判定与词典规则槽位抽取；不含模型加载、语料读取、指标计算与产物写出。"
            ),
            "warmup_source": "train 前若干条当前句（不含测试标签）",
        },
        "data_version": None,
        "selected": None,
    }
