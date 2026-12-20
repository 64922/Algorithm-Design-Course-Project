from __future__ import annotations

import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pytest

from experiments.retrieval.questions import (
    CATEGORIES,
    SPLITS,
    QuestionValidationError,
    load_questions,
)

ROOT = Path(__file__).resolve().parents[3]


def test_default_question_set_is_balanced_by_category_and_split() -> None:
    question_set = load_questions()

    assert len(question_set.questions) == 30
    ids = [item.id for item in question_set.questions]
    assert len(set(ids)) == 30
    counts = {category: 0 for category in CATEGORIES}
    split_counts = {(category, split): 0 for category in CATEGORIES for split in SPLITS}
    for item in question_set.questions:
        counts[item.category] += 1
        split_counts[(item.category, item.split)] += 1
    assert counts == {category: 6 for category in CATEGORIES}
    assert split_counts == {
        (category, split): 3 for category in CATEGORIES for split in SPLITS
    }


def test_question_records_history_completion_expected_behavior_and_official_evidence() -> None:
    question_set = load_questions()

    for item in question_set.questions:
        assert item.resolved_query.strip()
        assert item.expected_conclusion.strip()
        if item.category == "follow_up":
            assert item.history
        if item.category == "no_evidence":
            assert item.expected_behavior == "refuse"
            assert item.expected_status == "NO_RESULT"
            assert item.expected_sufficiency == "NONE"
            assert item.acceptable_evidence == []
            assert item.required_evidence_groups == []
            assert item.expected_expansion_groups == []
        else:
            assert item.expected_behavior in ("answer", "clarify")
            assert item.acceptable_evidence
            assert item.required_evidence_groups
            acceptable_ids = {ref.chunk_id for ref in item.acceptable_evidence}
            for group in item.required_evidence_groups:
                assert group
                assert {ref.chunk_id for ref in group} <= acceptable_ids
        for ref in item.all_refs():
            resolved = question_set.resolve(ref)
            assert resolved.chunk_id == ref.chunk_id
            assert resolved.version == ref.version
            assert resolved.location == ref.location


def test_known_refs_resolve_to_official_deterministic_chunk_ids() -> None:
    question_set = load_questions()
    item = next(q for q in question_set.questions if q.id == "EX-01")
    ref = item.required_evidence_groups[0][0]

    namespace = uuid5(NAMESPACE_URL, "railmind:knowledge:v1")
    document_id = uuid5(
        namespace,
        "document:https://kyfw.12306.cn/otn/gonggao/windowRefund.html:2026-12-20",
    )
    assert ref.document_key == "12306-window-refund"
    assert ref.chunk_key == "qa-5"
    assert ref.chunk_id == uuid5(namespace, f"chunk:{document_id}:5")


def test_loader_rejects_unknown_chunk_or_wrong_version(tmp_path: Path) -> None:
    questions_path = ROOT / "experiments" / "retrieval" / "questions.json"
    source = json.loads(questions_path.read_text(encoding="utf-8"))
    broken = json.loads(json.dumps(source))
    ref = broken["questions"][0]["required_evidence_groups"][0][0]
    ref["chunk_key"] = "qa-does-not-exist"
    path = tmp_path / "broken.json"
    path.write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(QuestionValidationError):
        load_questions(path, enforce_counts=False)

    wrong_version = json.loads(json.dumps(source))
    wrong_version["questions"][0]["required_evidence_groups"][0][0]["version"] = "1999-01-01"
    path.write_text(json.dumps(wrong_version, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(QuestionValidationError):
        load_questions(path, enforce_counts=False)
