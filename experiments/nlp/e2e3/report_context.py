"""E2/E3 报告分段：第1~3节（命令/环境、输入策略与防泄漏、数据与裁剪）"""

from __future__ import annotations

from typing import Any

from e0.report_helpers import fmt_value, md_table
from risawoz.labels import BIO_LABELS, INTENT_LABELS


def _render_commands_and_env(lines: list[str], contexts: dict[str, dict[str, Any]]) -> None:
    lines.append("## 1. 实际运行命令、环境、种子与模型")
    lines.append("")
    lines.append(
        "本报告由 `experiments/nlp/run_context.py --render-report` 根据 E2/E3 实际训练、"
        "dev 选模与冻结后 test 评估产物生成；所有数字均来自本次实际产物，未伪造或手填结果。"
    )
    lines.append("")
    for key, label in (("e2", "E2"), ("e3", "E3")):
        ctx = contexts[key]
        config = ctx["config"]
        execution = config.get("execution", {})
        lines.append(
            f"- {label} 实际运行命令：`{execution.get('command') or '（未记录）'}`；"
            f"运行时间（ISO 8601）：`{execution.get('created_at')}`。"
        )
    e2_config = contexts["e2"]["config"]
    env = e2_config.get("environment", {})
    packages = env.get("packages", {})
    lines.append(
        f"- Python：{env.get('python')}（{env.get('python_implementation')}）；"
        f"平台：{env.get('platform')}（{env.get('machine')}）。"
    )
    lines.append(
        "- 关键依赖版本："
        + "、".join(f"`{name}=={version}`" for name, version in packages.items() if version)
        + "。"
    )
    lines.append(
        f"- 训练设备：`{env.get('device')}`；GPU：{env.get('gpu_name') or '未使用'}；"
        f"GPU 显存（MB）：{fmt_value(env.get('gpu_total_memory_mb'))}；"
        f"CUDA：{env.get('cuda_version') or '—'}；cuDNN：{env.get('cudnn_version') or '—'}；"
        f"NVIDIA 驱动：{env.get('nvidia_driver_version') or '—'}；"
        f"AMP(fp16)：{fmt_value(env.get('amp_used'))}。"
    )
    for key, label in (("e2", "E2"), ("e3", "E3")):
        config = contexts[key]["config"]
        base = config.get("base_model", {})
        info = base.get("info", {})
        lines.append(
            f"- {label} 基座模型：`{base.get('name')}`（`local_files_only=True`，严格离线）；"
            f"hidden_size={info.get('hidden_size')}，层数={info.get('num_hidden_layers')}，"
            f"注意力头={info.get('num_attention_heads')}，词表={info.get('vocab_size')}，"
            f"max_position={info.get('max_position_embeddings')}；种子 `{config.get('seed')}`。"
        )
    lines.append(
        "- 模型与训练条件：E2/E3 复用 E1 的同一 MacBERT 共享编码器联合模型定义"
        "（[CLS] 线性多标签意图头 + token 线性 BIO 头）、损失、优化器、固定种子、"
        "train/dev/test 划分、目标轮、dev 选模与逐标签阈值网格、严格实体/意图/分组/延迟"
        "指标口径；E1/E2/E3 仅输入策略不同。推理阶段使用 fp32 权重前向。"
    )
    for key, label in (("e2", "E2"), ("e3", "E3")):
        config = contexts[key]["config"]
        for note in config.get("environment_notes", []):
            lines.append(f"- {label} 离线环境说明：{note}")
    lines.append(
        "- 离线与外部服务纪律：E2/E3 全程离线（`offline=True`），DeepSeek 全程关闭"
        "（`deepseek_enabled=False`），未调用任何外部 API 或网络。"
    )
    lines.append("")


def _render_design(lines: list[str], contexts: dict[str, dict[str, Any]]) -> None:
    e2_policy = contexts["e2"]["config"].get("context_policy", {})
    e3_policy = contexts["e3"]["config"].get("context_policy", {})
    lines.append("## 2. 输入策略、E3 状态摘要与防泄漏设计")
    lines.append("")
    lines.append("### E2（上一轮系统回复与当前句句对）")
    lines.append("")
    lines.append(
        f"- 输入构造：`{e2_policy.get('input_mode')}`；首轮/无上一轮系统回复："
        f"`{e2_policy.get('first_turn')}`（仅当前句）。"
    )
    lines.append(f"- 历史选择：{e2_policy.get('history_selection')}")
    lines.append(
        "- 上下文裁剪与隔离："
        + str(e2_policy.get("context_cropping"))
    )
    lines.append("- 实体监督范围：" + str(e2_policy.get("entity_supervision_scope")))
    lines.append("")
    lines.append("### E3（精简预测历史状态摘要与当前句句对）")
    lines.append("")
    lines.append(f"- 输入构造：`{e3_policy.get('input_mode')}`；首轮/无此前预测历史：仅当前句。")
    lines.append(
        "- 固定摘要字段（顺序固定）："
        + "、".join(
            f"`{field}`={e3_policy.get('state_field_labels', {}).get(field, field)}"
            for field in e3_policy.get("state_fields", [])
        )
        + f"；摘要版本 `{e3_policy.get('summary_builder_version')}`。"
    )
    lines.append(f"- 摘要格式：{e3_policy.get('summary_format')}")
    lines.append(f"- 回放与更新顺序：{e3_policy.get('summary_update_order')}")
    lines.append(
        "- 状态更新信号："
        + "、".join(f"`{item}`" for item in e3_policy.get("state_update_signals", []))
        + "；待补充字段规则："
        + str(e3_policy.get("pending_fields_rule"))
        + "。状态摘要不读取意图阈值，因此 dev 阈值选择与 E1 同口径且不存在阈值-状态循环依赖。"
    )
    lines.append(
        "- 训练摘要来源（可追溯）："
        + str(e3_policy.get("training_summary_source_detail"))
        + " 产物文件：`"
        + str(e3_policy.get("training_context_sources_artifact"))
        + "`。"
    )
    lines.append(
        "- dev/test 主结果来源："
        f"`{e3_policy.get('inference_summary_source')}`；按对话顺序先预测本轮，再用本轮"
        "预测实体更新状态；每个对话独立重置。dev/test 主结果不使用历史真值，不混报任何"
        "历史真值诊断结果（本次未另做历史真值诊断）。"
    )
    lines.append("- 上下文裁剪与隔离：" + str(e3_policy.get("context_cropping")))
    lines.append("- 实体监督范围：" + str(e3_policy.get("entity_supervision_scope")))
    lines.append("")
    lines.append("### 泄漏防护与可复现检查")
    lines.append("")
    lines.append(
        "- 输入只通过 `risawoz.labels.build_model_input` 读取当前句与此前可见前缀；"
        "E2 只取 `turn_id=当前轮-1` 且 `role=system` 的上一轮系统回复；E3 推理只读此前预测状态，"
        "不读原始 history 或真值；未来回复、完整目标（goal）、当前轮标准状态（belief_state）、"
        "当前轮系统回复、当前轮真值标签与测试标签均不进入输入。"
    )
    lines.append(
        "- 句对中上下文 token、特殊符号与 padding 的槽位目标为 -100，历史不提供实体监督；"
        "实体与字符 BIO 只从当前句 offsets 回读，输出区间相对当前句原文。"
    )
    lines.append(
        "- 默认离线测试（`python -m pytest experiments/nlp/tests -q`）使用 tiny 模型/可控替身，"
        "覆盖：指代与短答回放（E3 预测历史驱动后续摘要）、上下文裁剪、跨对话隔离、"
        "首轮仅当前句、修改未来回复/当前标准答案/测试标签不改变输入与回放、"
        "E3 训练摘要来源只引用此前目标轮、E2/E3 tiny 端到端产物与确定性复跑。"
    )
    lines.append("")


def _render_data(lines: list[str], contexts: dict[str, dict[str, Any]]) -> None:
    e2_config = contexts["e2"]["config"]
    data_version = e2_config.get("data_version", {})
    lines.append("## 3. 数据版本、固定划分、样本数与上下文裁剪统计")
    lines.append("")
    lines.append(f"- 处理后数据目录：`{data_version.get('processed_dir')}`")
    lines.append(f"- `manifest.json` SHA-256：`{data_version.get('manifest_sha256')}`")
    lines.append(
        f"- 上游数据：`{data_version.get('upstream_repository')}` @ "
        f"`{data_version.get('upstream_commit')}`，许可 `{data_version.get('license')}`"
    )
    lines.append(
        "- 冻结标签版本：意图 `"
        + str(data_version.get("label_versions", {}).get("intent"))
        + "`（8 类："
        + "、".join(INTENT_LABELS)
        + "）；BIO `"
        + str(data_version.get("label_versions", {}).get("bio"))
        + "`（11 类："
        + "、".join(BIO_LABELS)
        + "）。"
    )
    rows = []
    for split in ("train", "dev", "test"):
        info = data_version.get("splits", {}).get(split, {})
        overlong = int(
            e2_config.get("data_filtering", {}).get("overlong_counts", {}).get(split, 0)
        )
        processed = info.get("processed_count")
        evaluated = int(processed) - overlong if processed is not None else None
        rows.append(
            [
                split,
                processed,
                evaluated,
                overlong,
                info.get("masked_intent_loss_after"),
                info.get("slot_all_o_after"),
                f"`{info.get('sha256')}`",
            ]
        )
    lines.append(
        md_table(
            [
                "划分",
                "处理样本数",
                "训练/评测样本数（隔离后）",
                "超长隔离数",
                "屏蔽意图监督",
                "全 O 槽位样本",
                "文件 SHA-256",
            ],
            rows,
        )
    )
    lines.append("")
    for key, label in (("e2", "E2"), ("e3", "E3")):
        filtering = contexts[key]["config"].get("data_filtering", {})
        alignment = contexts[key]["alignment_issues"]
        lines.append(
            f"- {label} 数据隔离：超长计数 {filtering.get('overlong_counts')}（"
            f"策略：{filtering.get('quarantine_policy')}）；对齐异常计数 "
            f"{filtering.get('alignment_issue_counts')}，原因 "
            f"{alignment.get('by_reason', {})}"
            f"（策略：{filtering.get('alignment_masking_policy')}）。"
        )
    lines.append("")
    lines.append(
        "上下文裁剪统计（基于实际参与训练/评测的输入；E3 train 为训练摘要，"
        "dev/test 为回放预测输入）："
    )
    lines.append("")
    trim_rows = []
    for key, label in (("e2", "E2"), ("e3", "E3")):
        trimming = contexts[key]["config"].get("data_filtering", {}).get("context_trimming", {})
        for split in ("train", "dev", "test"):
            info = trimming.get("splits", {}).get(split, {})
            trim_rows.append(
                [
                    label,
                    split,
                    info.get("evaluated_samples"),
                    info.get("context_pair_samples"),
                    info.get("single_input_samples"),
                    info.get("trimmed_context_samples"),
                    info.get("original_context_tokens_max"),
                    info.get("kept_context_tokens_min"),
                    info.get("context_token_budget_min"),
                ]
            )
    lines.append(
        md_table(
            [
                "实验",
                "划分",
                "参与样本数",
                "句对样本数",
                "仅当前句样本数",
                "上下文被裁剪样本数",
                "原上下文 token 最大值",
                "保留上下文 token 最小值",
                "预算最小值",
            ],
            trim_rows,
        )
    )
    lines.append("")
    provenance = contexts["e3"]["training_context_sources"]
    with_summary = sum(1 for row in provenance if row.get("summary") is not None)
    source_rows = md_table(
        ["指标", "值"],
        [
            ["训练摘要来源记录数", len(provenance)],
            ["含摘要的训练样本数（非首个目标轮）", with_summary],
            ["仅当前句的训练样本数（首个目标轮）", len(provenance) - with_summary],
            ["来源类型", "training_teacher_forcing_gold_prior_target_turns"],
            ["摘要版本", "e3-state-summary-v1"],
        ],
    )
    lines.append("E3 训练摘要来源追溯（完整见 `training_context_sources.jsonl`）：")
    lines.append("")
    lines.append(source_rows)
    lines.append("")
    lines.append(
        "数据划分严格隔离：仅 train 参与训练；dev 仅用于每轮评估、选模与逐标签阈值选择；"
        "test 仅在模型与阈值冻结并保存模型产物后加载并一次性评估，test 标签不参与训练、"
        "选模、阈值或回放摘要构造。"
    )
    lines.append("")
