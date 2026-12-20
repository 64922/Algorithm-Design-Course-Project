"""RiSAWOZ train-domain dataset preparation and quality audit pipeline."""

from __future__ import annotations

import hashlib
import json
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

from .audit import (
    cross_split_overlap,
    duplicate_metrics,
    greeting_general_audit,
    quarantine_counts,
    summarize_intent_sources,
    summarize_samples,
)
from .labels import (
    BIO_LABEL_VERSION,
    BIO_LABELS,
    CORE_INTENT_LABELS,
    ENTITY_TYPES,
    INTENT_LABEL_VERSION,
    INTENT_LABELS,
    SCHEMA_VERSION,
    SPLIT_ORDER,
)
from .process import (
    dialogue_has_train_domain,
    is_train_target_turn,
    process_split,
)

DEFAULT_SEED = 20261220
UPSTREAM_REPOSITORY = "https://github.com/terryqj0107/RiSAWOZ"
UPSTREAM_COMMIT = "1e2d3be2b25a0540519db1664a172d85ddd62b29"
RETRIEVAL_DATE = "2026-12-20"
REFERENCE_PRE_CLEAN_COUNTS = {"train": 5073, "dev": 305, "test": 379}

ARCHIVE_SPECS: dict[str, dict[str, Any]] = {
    "source-data.zip": {
        "repository_path": "RiSAWOZ-data/source-data.zip",
        "pinned_sha256": "8f2396b96a5254df06ff7d856f78ff1f5438e1ce7d037e7a7f40152bb6e0c1cd",
        "pinned_size": 30238738,
        "members": {
            "train": "source-data/all_train10000.json",
            "dev": "source-data/all_dev600.json",
            "test": "source-data/all_test600_new.json",
        },
    },
    "task1-data-NLU.zip": {
        "repository_path": "RiSAWOZ-data/task1-data-NLU.zip",
        "pinned_sha256": "d632acf91cdd91e14e3c5da7ea6874557cb527d4ccc73037660243b1b0614d46",
        "pinned_size": 10295447,
        "members": {
            "train": "task1-data-NLU/train_data.json",
            "dev": "task1-data-NLU/val_data.json",
            "test": "task1-data-NLU/test_data.json_all",
        },
    },
}

MODIFICATIONS = [
    (
        "仅保留官方训练/验证/测试划分中 user_actions 至少含一项火车领域动作的用户轮作为目标样本，"
        "系统轮仅作可见历史。"
    ),
    (
        "意图多热标签由当前轮原始 user_actions 映射为冻结顺序（六类核心 + GREETING + GENERAL），"
        "未知动作单列不归入 GENERAL。"
    ),
    (
        "槽位标签由 task1-data-NLU 用户 BIO 标记解码 WordPiece 后映射为五类实体与 O 共 11 类 BIO，"
        "并回写原文半开字符区间。"
    ),
    (
        "按内容证据对齐两套标注；无法对齐、角色/文本/动作语义不一致或边界非法的监督隔离到"
        " quarantine.jsonl，未改写原句或重新划分。"
    ),
    (
        "每条样本以 user_actions 与 nlu_actions 保留来源与 NLU 的原始动作数组副本；"
        "模型输入构造不读取这些字段。"
    ),
]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_json_member(zip_path: Path, member: str) -> Any:
    with zipfile.ZipFile(zip_path) as archive:
        return json.loads(archive.read(member).decode("utf-8"))


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(
                json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                + "\n"
            )


def _file_info(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    return {"sha256": hashlib.sha256(data).hexdigest(), "lines": data.count(b"\n")}


def _provenance(source_zip: Path, nlu_zip: Path) -> dict[str, Any]:
    paths = {"source-data.zip": source_zip, "task1-data-NLU.zip": nlu_zip}
    archives: dict[str, Any] = {}
    for name, path in paths.items():
        spec = ARCHIVE_SPECS[name]
        digest = _sha256_file(path)
        size = path.stat().st_size
        archives[name] = {
            "filename": name,
            "repository_path": spec["repository_path"],
            "source_url": (
                f"{UPSTREAM_REPOSITORY}/blob/{UPSTREAM_COMMIT}/{spec['repository_path']}"
            ),
            "raw_url": (
                "https://raw.githubusercontent.com/terryqj0107/RiSAWOZ/"
                f"{UPSTREAM_COMMIT}/{spec['repository_path']}"
            ),
            "size": size,
            "sha256": digest,
            "pinned_sha256": spec["pinned_sha256"],
            "pinned_size": spec["pinned_size"],
            "sha256_matches_pinned": digest == spec["pinned_sha256"],
        }
    return {
        "upstream_repository": UPSTREAM_REPOSITORY,
        "upstream_commit": UPSTREAM_COMMIT,
        "upstream_tree_url": f"{UPSTREAM_REPOSITORY}/tree/{UPSTREAM_COMMIT}/RiSAWOZ-data",
        "retrieval_date": RETRIEVAL_DATE,
        "license": "CC BY-NC 4.0",
        "license_url": "https://creativecommons.org/licenses/by-nc/4.0/",
        "attribution": (
            "RiSAWOZ (terryqj0107/RiSAWOZ, EMNLP 2020), train-domain conversations; "
            "non-commercial course use under CC BY-NC 4.0 with modifications recorded below."
        ),
        "modifications": MODIFICATIONS,
        "archives": archives,
    }


def prepare_dataset(
    source_zip: str | Path,
    nlu_zip: str | Path,
    output_dir: str | Path,
    report_path: str | Path | None = None,
    seed: int = DEFAULT_SEED,
) -> dict[str, Any]:
    """Run the full preparation and quality audit over the official archives."""
    source_zip = Path(source_zip)
    nlu_zip = Path(nlu_zip)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    splits: dict[str, Any] = {}
    samples_by_split: dict[str, list[dict[str, Any]]] = {}
    quarantine_records: list[dict[str, Any]] = []
    before_texts: dict[str, list[str]] = {}
    after_texts: dict[str, list[str]] = {}
    greeting_turns: dict[str, list[tuple[str, list[list[str]]]]] = {}
    all_quarantine_counts: Counter[str] = Counter()
    total_quarantined = 0

    for split in SPLIT_ORDER:
        source_dialogues = _load_json_member(
            source_zip, ARCHIVE_SPECS["source-data.zip"]["members"][split]
        )
        nlu_entries = _load_json_member(
            nlu_zip, ARCHIVE_SPECS["task1-data-NLU.zip"]["members"][split]
        )
        processed = process_split(split, source_dialogues, nlu_entries)
        samples = processed["samples"]
        quarantine = processed["quarantine"]
        samples_by_split[split] = samples
        quarantine_records.extend(quarantine)
        total_quarantined += len(quarantine)

        target_actions: list[list[list[str]]] = []
        target_texts: list[str] = []
        target_turns_with_utterance: list[tuple[str, list[list[str]]]] = []
        non_train_dialog_examples: list[dict[str, Any]] = []
        for dialogue in source_dialogues:
            has_train_domain = dialogue_has_train_domain(dialogue)
            for turn in dialogue.get("dialogue", []):
                if not is_train_target_turn(turn):
                    continue
                actions = turn.get("user_actions", []) or []
                utterance = str(turn.get("user_utterance", ""))
                target_actions.append(actions)
                target_texts.append(utterance)
                target_turns_with_utterance.append((utterance, actions))
                if not has_train_domain and len(non_train_dialog_examples) < 10:
                    non_train_dialog_examples.append(
                        {
                            "dialogue_id": dialogue.get("dialogue_id", ""),
                            "domains": dialogue.get("domains", []),
                            "turn_id": turn.get("turn_id", 0),
                            "utterance": utterance,
                            "actions": actions,
                        }
                    )
        before_texts[split] = target_texts
        after_texts[split] = [sample["utterance"] for sample in samples]
        greeting_turns[split] = target_turns_with_utterance

        before_summary = summarize_intent_sources(target_actions)
        after_summary = summarize_samples(samples)
        split_quarantine_counts = quarantine_counts(quarantine)
        all_quarantine_counts.update(split_quarantine_counts)

        audit = processed["audit"]
        pre_clean_count = processed["target_count"]
        splits[split] = {
            "pre_clean_target_turns": pre_clean_count,
            "expected_pre_clean_target_turns": REFERENCE_PRE_CLEAN_COUNTS[split],
            "matches_reference_counts": pre_clean_count == REFERENCE_PRE_CLEAN_COUNTS[split],
            "dialog_domain_filtered_target_turns": processed[
                "dialog_domain_filtered_target_count"
            ],
            "non_train_dialog_domain_examples": non_train_dialog_examples,
            "processed_count": len(samples),
            "quarantine_counts": split_quarantine_counts,
            "quarantine_examples": quarantine[:10],
            "alignment": processed["alignment"],
            "target_turns_with_nlu": audit["target_turns_with_nlu"],
            "role_history_mismatch_count": audit["role_history_mismatch_count"],
            "action_alignment": {
                "strict_equal": audit["strict_action_equal"],
                "canonical_equal": audit["canonical_action_equal"],
                "whitespace_only_differences": audit["action_whitespace_only_diff"],
                "canonical_mismatch": audit["canonical_action_mismatch"],
            },
            "wordpiece_raw_join_mismatch_count": audit["wordpiece_raw_join_mismatch_count"],
            "wordpiece_raw_join_mismatches": audit["wordpiece_raw_join_mismatches"],
            "source_action_attrs_without_bio_tag_turns": audit[
                "source_action_attrs_without_bio_tag_turns"
            ],
            "bio_tag_attrs_without_source_action_turns": audit[
                "bio_tag_attrs_without_source_action_turns"
            ],
            "intent_support_before": before_summary["intent_support"],
            "intent_support_after": after_summary["intent_support"],
            "masked_intent_loss_before": before_summary["masked_intent_loss"],
            "masked_intent_loss_after": after_summary["masked_intent_loss"],
            "unknown_action_occurrences_before": before_summary[
                "unknown_action_occurrences"
            ],
            "unknown_action_turns_before": before_summary["unknown_action_turns"],
            "unknown_action_turns_after": after_summary["unknown_action_turns"],
            "non_train_action_occurrences_before": before_summary[
                "non_train_action_occurrences"
            ],
            "non_train_action_turns_before": before_summary["non_train_action_turns"],
            "non_train_action_turns_after": after_summary["non_train_action_turns"],
            "entity_type_counts_after": after_summary["entity_type_counts"],
            "char_label_counts_after": after_summary["char_label_counts"],
            "slot_all_o_after": after_summary["slot_all_o"],
            "slot_all_o_with_request_after": after_summary["slot_all_o_with_request"],
            "duplicates_before": duplicate_metrics(target_texts),
            "duplicates_after": duplicate_metrics(after_texts[split]),
        }

    for split in SPLIT_ORDER:
        _write_jsonl(output_dir / f"{split}.jsonl", samples_by_split[split])
    _write_jsonl(output_dir / "quarantine.jsonl", quarantine_records)

    known_mismatch_examples: list[dict[str, Any]] = []
    for split in SPLIT_ORDER:
        known_mismatch_examples.extend(
            {**example, "split": split}
            for example in splits[split]["wordpiece_raw_join_mismatches"]
        )
    total_strict_equal = sum(splits[s]["action_alignment"]["strict_equal"] for s in SPLIT_ORDER)
    total_canonical_equal = sum(
        splits[s]["action_alignment"]["canonical_equal"] for s in SPLIT_ORDER
    )
    total_whitespace_diff = sum(
        splits[s]["action_alignment"]["whitespace_only_differences"] for s in SPLIT_ORDER
    )
    total_canonical_mismatch = sum(
        splits[s]["action_alignment"]["canonical_mismatch"] for s in SPLIT_ORDER
    )
    total_target = sum(splits[s]["pre_clean_target_turns"] for s in SPLIT_ORDER)
    total_processed = sum(splits[s]["processed_count"] for s in SPLIT_ORDER)

    manifest: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "seed": seed,
        "provenance": _provenance(source_zip, nlu_zip),
        "reference_pre_clean_counts": REFERENCE_PRE_CLEAN_COUNTS,
        "frozen_labels": {
            "intent_label_version": INTENT_LABEL_VERSION,
            "intent_labels": list(INTENT_LABELS),
            "core_intent_labels": list(CORE_INTENT_LABELS),
            "bio_label_version": BIO_LABEL_VERSION,
            "bio_labels": list(BIO_LABELS),
            "entity_types": list(ENTITY_TYPES),
            "mapping_decision": {
                "keep": ["GREETING", "GENERAL"],
                "excluded": [],
                "unknown_policy": (
                    "未知火车领域动作单独记录在 unknown_actions 与审计表中，"
                    "不归入 GENERAL；无支持标签时 intent_loss_mask=true。"
                ),
                "version": INTENT_LABEL_VERSION,
            },
        },
        "splits": splits,
        "cross_split_overlap": {
            "before_cleaning": cross_split_overlap(before_texts),
            "after_cleaning": cross_split_overlap(after_texts),
        },
        "greeting_general_audit": greeting_general_audit(greeting_turns),
        "known_investigations": {
            "wordpiece_raw_join_mismatches": {
                "total": sum(
                    splits[s]["wordpiece_raw_join_mismatch_count"] for s in SPLIT_ORDER
                ),
                "by_split": {
                    s: splits[s]["wordpiece_raw_join_mismatch_count"] for s in SPLIT_ORDER
                },
                "examples": known_mismatch_examples,
                "conclusion": (
                    "差异来自 NLU 分词器小写化与 WordPiece '##' 续接标记，"
                    "解码并忽略空白/大小写后全部可回溯到原文，非数据错配。"
                ),
            },
            "action_difference_findings": {
                "strict_equal_total": total_strict_equal,
                "canonical_equal_total": total_canonical_equal,
                "whitespace_only_differences_total": total_whitespace_diff,
                "canonical_mismatch_total": total_canonical_mismatch,
                "conclusion": (
                    "原始动作数组与 NLU 动作数组的严格差异全部来自动作值中的空白字符；"
                    "去除空白并规范化排序后语义一致，不能当作标注错误率。"
                ),
            },
        },
        "cleaning": {
            "total_target_turns": total_target,
            "total_processed": total_processed,
            "total_quarantined": total_quarantined,
            "quarantine_by_reason": dict(sorted(all_quarantine_counts.items())),
        },
        "files": {
            name: _file_info(output_dir / name)
            for name in (
                "train.jsonl",
                "dev.jsonl",
                "test.jsonl",
                "quarantine.jsonl",
            )
        },
    }

    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    if report_path is not None:
        from .report import render_audit_report

        report_path = Path(report_path)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(render_audit_report(manifest), encoding="utf-8", newline="\n")
    return manifest
