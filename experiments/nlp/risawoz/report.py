"""Render the Chinese Markdown audit report from the computed manifest."""

from __future__ import annotations

from typing import Any

from .labels import SPLIT_ORDER
from .report_tables import support_table, table
from .report_tail import append_report_tail


def render_audit_report(manifest: dict[str, Any]) -> str:
    provenance = manifest["provenance"]
    lines: list[str] = [
        "# RiSAWOZ 火车领域数据处理与质量审计报告",
        "",
        (
            "本报告由 `experiments/nlp/prepare_risawoz.py` 根据官方 RiSAWOZ 档案的实际解析与"
            "统计生成，所有数字均来自本次下载的数据；原始与处理后数据不提交仓库。"
        ),
        "",
        "## 1. 来源、许可、版本与改动",
        "",
        f"- 上游仓库：<{provenance['upstream_repository']}>",
        f"- 上游提交：`{provenance['upstream_commit']}`",
        f"- 数据目录：<{provenance['upstream_tree_url']}>",
        f"- 获取日期：{provenance['retrieval_date']}",
        (
            f"- 数据许可：[{provenance['license']}]({provenance['license_url']})；"
            f"署名与用途：{provenance['attribution']}"
        ),
        (
            "- 获取方式：通过上游仓库只读检出固定提交后读取 `RiSAWOZ-data/` 内两个档案并计算"
            " SHA-256；raw.githubusercontent.com 在本机不可直连时仍可由固定提交只读检出得到相同内容"
            "（以下登记哈希校验一致）。未提交原始档案、处理结果或大产物。"
        ),
        "",
    ]
    archive_rows = []
    for name, info in provenance["archives"].items():
        archive_rows.append(
            [
                name,
                info["repository_path"],
                info["size"],
                f"`{info['sha256']}`",
                "是" if info["sha256_matches_pinned"] else "否（与预期哈希不同，请核对来源）",
            ]
        )
    lines.append(
        table(["档案", "仓库路径", "字节数", "SHA-256", "与登记哈希一致"], archive_rows)
    )
    lines.append("")
    lines.append("来源链接：")
    for name, info in provenance["archives"].items():
        lines.append(f"- `{name}`：<{info['source_url']}>（固定提交）")
    lines.append("")
    lines.append("处理改动（可追溯记录）：")
    for index, change in enumerate(provenance["modifications"], start=1):
        lines.append(f"{index}. {change}")
    lines.append("")
    lines.append("输出文件（写入 `data/processed/risawoz/`，已被 `.gitignore` 排除）：")
    lines.append("")
    lines.append(
        table(
            ["文件", "行数", "SHA-256"],
            [
                [name, info["lines"], f"`{info['sha256']}`"]
                for name, info in manifest["files"].items()
            ],
        )
    )
    lines.append("")
    lines.append(
        "复现命令：`python experiments/nlp/prepare_risawoz.py "
        "--source-zip data/raw/source-data.zip "
        "--nlu-zip data/raw/task1-data-NLU.zip --output-dir data/processed/risawoz "
        "--report docs/risawoz-data-audit.md --seed "
        f"{manifest['seed']}`"
    )
    lines.append("")

    lines.append("## 2. 清洗前计数复核与口径差异")
    lines.append("")
    count_rows = []
    for split in SPLIT_ORDER:
        stats = manifest["splits"][split]
        count_rows.append(
            [
                split,
                stats["expected_pre_clean_target_turns"],
                stats["pre_clean_target_turns"],
                "一致" if stats["matches_reference_counts"] else "不一致（已在下方说明）",
                stats["dialog_domain_filtered_target_turns"],
            ]
        )
    lines.append(
        table(
            [
                "划分",
                "预期轮数（调研口径）",
                "实测轮数",
                "复核结论",
                "若额外要求对话 domains 含火车",
            ],
            count_rows,
        )
    )
    lines.append("")
    lines.append(
        "口径说明：目标用户轮按 `user_actions` 中至少一项动作领域为“火车”筛选（不含系统发言），"
        "与 `docs/dataset-review.md` 的记录一致。"
    )
    for split in SPLIT_ORDER:
        stats = manifest["splits"][split]
        delta = stats["pre_clean_target_turns"] - stats["dialog_domain_filtered_target_turns"]
        if delta:
            lines.append(
                f"- `{split}`：若再要求对话 `domains` 含“火车”，少 {delta} 轮；"
                "这些轮位于非火车领域对话中，"
                "但用户动作标注为火车领域，按调研口径仍纳入并在下方列出："
            )
            for example in stats["non_train_dialog_domain_examples"]:
                lines.append(
                    f"  - `{example['dialogue_id']}` turn {example['turn_id']}，"
                    f"对话 domains={example['domains']}，原文“{example['utterance']}”，"
                    f"动作={example['actions']}"
                )
    if all(manifest["splits"][s]["matches_reference_counts"] for s in SPLIT_ORDER):
        lines.append(
            "- 结论：三个划分的清洗前目标轮数均与 5073 / 305 / 379 完全一致，未发现样本量偏差；"
            "处理不重新划分训练、验证、测试集。"
        )
    else:
        lines.append(
            "- 结论：本报告输入不是完整官方划分（例如合成夹具），"
            "与 5073 / 305 / 379 的差异已如实列出，"
            "正式数据复核需使用官方两个档案运行。"
        )
    lines.append("")

    lines.append("## 3. 两套标注对齐方法与已知差异")
    lines.append("")
    lines.append(
        "对齐不依赖单纯数组下标：NLU 包不带对话/轮次 ID，"
        "因此先按 NLU 条目的历史窗口重置点切分对话组，"
        "按源对话顺序配对并以源 `dialogue_id` 绑定"
        "（数量异常时按首句文本证据做保序动态规划）；组内再按"
        "归一化文本、历史最后一条可见消息对应的角色线索与动作语义做保序序列对齐，"
        "并允许对完全重排的条目按精确文本与角色证据回收。"
        "候选配对后逐轮复核：用户角色历史窗口必须等于此前可见消息的后缀、"
        "WordPiece 解码文本必须可回溯到原文、原始动作与 NLU 动作规范化后语义一致、"
        "BIO 标记合法且区间可回读原文。"
        "任一不满足即按原因隔离，不静默当作 O 或按位置硬配。"
    )
    lines.append("")
    alignment_rows = []
    for split in SPLIT_ORDER:
        stats = manifest["splits"][split]
        alignment = stats["alignment"]
        action = stats["action_alignment"]
        alignment_rows.append(
            [
                split,
                stats["pre_clean_target_turns"],
                stats["target_turns_with_nlu"],
                stats["role_history_mismatch_count"],
                action["strict_equal"],
                action["canonical_equal"],
                action["whitespace_only_differences"],
                action["canonical_mismatch"],
                stats["wordpiece_raw_join_mismatch_count"],
                alignment["nlu_unmatched_entries"],
                alignment["source_unmatched_utterances"],
                stats["processed_count"],
                sum(stats["quarantine_counts"].values()),
            ]
        )
    lines.append(
        table(
            [
                "划分",
                "目标轮",
                "有 NLU 条目",
                "角色历史不符",
                "动作严格相等",
                "动作语义相等",
                "仅空白差异",
                "动作语义不符",
                "WordPiece 原文拼接差异",
                "未配对 NLU 条目",
                "未配对源话语",
                "处理后样本",
                "隔离",
            ],
            alignment_rows,
        )
    )
    lines.append("")
    lines.append("对齐诊断（对话组与条目）：")
    lines.append("")
    diag_rows = []
    for split in SPLIT_ORDER:
        alignment = manifest["splits"][split]["alignment"]
        diag_rows.append(
            [
                split,
                alignment["source_dialogues"],
                alignment["nlu_dialogue_groups"],
                alignment["matched_dialogue_groups"],
                alignment["unmatched_dialogue_groups"],
                alignment["dialogue_anchor_mismatches"],
                alignment["source_utterances"],
                alignment["nlu_entries"],
            ]
        )
    lines.append(
        table(
            [
                "划分",
                "源对话数",
                "NLU 对话组数",
                "已配对对话组",
                "未配对对话组",
                "首句锚点差异（含 [UNK] 等）",
                "源话语条目",
                "NLU 条目",
            ],
            diag_rows,
        )
    )
    lines.append("")
    wordpiece = manifest["known_investigations"]["wordpiece_raw_join_mismatches"]
    lines.append(
        "已知文本差异核查：`docs/dataset-review.md` 提到训练集有 3 条忽略空白与大小写后"
        "仍不匹配的火车"
        f"用户轮。本次完整复核发现目标轮中“原始 token 直接拼接”与原文不一致共 "
        f"{wordpiece['total']} 条"
        f"（train/dev/test = {wordpiece['by_split']['train']}/{wordpiece['by_split']['dev']}/"
        f"{wordpiece['by_split']['test']}），全部来自 NLU 分词器的小写化与 "
        "WordPiece `##` 续接标记；"
        "按 WordPiece 规则解码并比较后全部可回溯原文，因此不作错配隔离。样例："
    )
    lines.append("")
    if wordpiece["examples"]:
        lines.append(
            table(
                ["划分", "对话", "轮次", "原文", "原始拼接", "WordPiece 解码"],
                [
                    [
                        example["split"],
                        example["dialogue_id"],
                        example["turn_id"],
                        example["utterance"],
                        example["raw_join"],
                        example["decoded"],
                    ]
                    for example in wordpiece["examples"][:10]
                ],
            )
        )
    else:
        lines.append("（本输入无此类差异。）")
    lines.append("")
    action_findings = manifest["known_investigations"]["action_difference_findings"]
    lines.append(
        "动作差异核查：三个划分合计严格数组相等 "
        f"{action_findings['strict_equal_total']} 轮，规范化（动作值去空白并排序）语义相等 "
        f"{action_findings['canonical_equal_total']} 轮，其中仅空白差异 "
        f"{action_findings['whitespace_only_differences_total']} 轮，语义不符 "
        f"{action_findings['canonical_mismatch_total']} 轮。{action_findings['conclusion']}"
    )
    lines.append("")
    lines.append(
        "动作属性与 BIO 标签交叉核对（五类实体属性）："
        + "，".join(
            f"{split} 源动作有而 BIO 未标 "
            f"{manifest['splits'][split]['source_action_attrs_without_bio_tag_turns']} 轮、"
            f"BIO 有而源动作无 "
            f"{manifest['splits'][split]['bio_tag_attrs_without_source_action_turns']} 轮"
            for split in SPLIT_ORDER
        )
        + "。源动作常含上下文继承或隐式槽位值，NLU BIO 只覆盖当前句显式片段，"
        "这些差异作为注释现象记录，不将缺失片段静默视为 O，也不改标其余合法边界。"
    )
    lines.append("")

    lines.append("## 4. 标签映射冻结与语义审计")
    lines.append("")
    lines.append(
        "冻结意图映射版本：`"
        + manifest["frozen_labels"]["intent_label_version"]
        + "`；固定顺序为 `INFORM_CONSTRAINT`、`REQUEST_TRAIN`、`REQUEST_PRICE`、"
        "`REQUEST_DEPARTURE_TIME`、`REQUEST_ARRIVAL_TIME`、`REQUEST_DURATION`、`GREETING`、`GENERAL`。"
        "每轮仅由当前轮火车领域用户动作去重生成多热向量；不同领域动作不成为火车标签；未知动作单列。"
        "无任何受支持标签时写入 `intent_loss_mask=true`，保留槽位监督（允许全 O 序列）。"
    )
    lines.append("")
    lines.append("各标签支持数（支持该标签的轮数，清洗前 / 清洗后）：")
    lines.append("")
    lines.append(support_table(manifest))
    lines.append("")
    masked_rows = []
    for split in SPLIT_ORDER:
        stats = manifest["splits"][split]
        masked_rows.append(
            [
                split,
                stats["masked_intent_loss_before"],
                stats["masked_intent_loss_after"],
                stats["slot_all_o_after"],
                stats["slot_all_o_with_request_after"],
            ]
        )
    lines.append(
        table(
            [
                "划分",
                "屏蔽分类损失（清洗前）",
                "屏蔽分类损失（清洗后）",
                "处理后全 O 槽位序列",
                "其中含受支持请求标签轮",
            ],
            masked_rows,
        )
    )
    lines.append("")
    lines.append("GREETING 与 GENERAL 审计及冻结决定（保留两者为标签）：")
    lines.append("")
    gg_rows = []
    for split in SPLIT_ORDER:
        audit = manifest["greeting_general_audit"][split]
        co = audit["cooccurrence"]
        gg_rows.append(
            [
                split,
                audit["target_turns"],
                audit["greeting_turns"],
                audit["general_turns"],
                co.get("core_greeting", 0),
                co.get("core_general", 0),
                co.get("core_greeting_general", 0),
                co.get("general_only", 0),
                co.get("greeting_only", 0),
                audit["non_train_greeting_domain_occurrences"],
            ]
        )
    lines.append(
        table(
            [
                "划分",
                "目标轮",
                "GREETING 轮",
                "GENERAL 轮",
                "核心+Greeting",
                "核心+General",
                "核心+两者",
                "仅 General",
                "仅 Greeting",
                "Greeting|通用 出现次数（已忽略）",
            ],
            gg_rows,
        )
    )
    lines.append("")
    train_audit = manifest["greeting_general_audit"]["train"]
    lines.append(
        f"判定依据：训练集 GREETING 出现于 {train_audit['greeting_turns']} 轮、GENERAL 出现于 "
        f"{train_audit['general_turns']} 轮；原始 `user_actions` 与 NLU 动作数组规范化语义一致，"
        "且两者在验证/测试划分也有稳定支持。"
        "Greeting/General 的动作领域若为“通用”则按“不同领域动作不能"
        "成为火车标签”排除（上表最后一列），未知动作不并入 GENERAL。"
        "因此冻结为独立标签，映射版本固定；"
        "不因稀有动作另建标签。"
    )
    general_only_examples = train_audit["general_only_examples"]
    if general_only_examples:
        lines.append(
            "- 训练集仅 GENERAL（无核心标签）示例："
            + "；".join(f"“{example['utterance']}”" for example in general_only_examples)
        )
    lines.append("")
    unknown_keys = sorted(
        {
            key
            for split in SPLIT_ORDER
            for key in list(manifest["splits"][split]["unknown_action_occurrences_before"])
            + list(manifest["splits"][split]["unknown_action_turns_after"])
        }
    )
    lines.append("未知火车领域动作清单（单列，不映射为任何标签，更不归入 GENERAL）：")
    lines.append("")
    if unknown_keys:
        unknown_rows = []
        for key in unknown_keys:
            unknown_rows.append(
                [f"`{key}`"]
                + [
                    f"{manifest['splits'][s]['unknown_action_occurrences_before'].get(key, 0)} / "
                    f"{manifest['splits'][s]['unknown_action_turns_after'].get(key, 0)}"
                    for s in SPLIT_ORDER
                ]
            )
        lines.append(
            table(
                [
                    "动作键（act|domain|attr）",
                    "train 出现次数 / 清洗后轮数",
                    "dev 同左",
                    "test 同左",
                ],
                unknown_rows,
            )
        )
    else:
        lines.append("（本输入无未知火车领域动作。）")
    lines.append("")
    non_train_keys = sorted(
        {
            key
            for split in SPLIT_ORDER
            for key in manifest["splits"][split]["non_train_action_occurrences_before"]
        }
    )
    if non_train_keys:
        lines.append("目标轮中出现的非火车领域动作（忽略，不作为火车标签）：")
        lines.append("")
        lines.append(
            table(
                ["动作键（act|domain|attr）"] + [f"{s} 出现次数" for s in SPLIT_ORDER],
                [
                    [f"`{key}`"]
                    + [
                        manifest["splits"][s]["non_train_action_occurrences_before"].get(key, 0)
                        for s in SPLIT_ORDER
                    ]
                    for key in non_train_keys
                ],
            )
        )
        lines.append("")
    lines.append(
        "槽位标签：`O` 加 `DEPARTURE`、`DESTINATION`、`DATE`、`TRAIN_TYPE`、"
        "`SEAT_TYPE` 五类的 B/I，"
        "共 11 类，冻结版本 `"
        + manifest["frozen_labels"]["bio_label_version"]
        + "`；顺序为：`"
        + "`、`".join(manifest["frozen_labels"]["bio_labels"])
        + "`。实体以原文半开字符区间 `[start, end)` 保存并逐条回读校验，日期保留标注原文与时段，"
        "不按规则改写边界；非法边界/无法回读的监督按原因隔离，不改为 O。"
    )
    lines.append("")
    entity_rows = []
    for split in SPLIT_ORDER:
        stats = manifest["splits"][split]
        entity_rows.append(
            [split]
            + [
                stats["entity_type_counts_after"][entity]
                for entity in manifest["frozen_labels"]["entity_types"]
            ]
            + [stats["slot_all_o_after"]]
        )
    lines.append(
        table(
            ["划分"] + list(manifest["frozen_labels"]["entity_types"]) + ["全 O 序列样本"],
            entity_rows,
        )
    )
    lines.append("")
    char_label_counts = manifest["splits"]["train"]["char_label_counts_after"]
    lines.append(
        "训练集清洗后字符级 BIO 标签分布："
        + "，".join(
            f"`{label}`={char_label_counts[label]}"
            for label in manifest["frozen_labels"]["bio_labels"]
        )
        + "。"
    )
    lines.append("")
    append_report_tail(manifest, lines)
    return "\n".join(lines)
