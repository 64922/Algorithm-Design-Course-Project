"""E2/E3 报告分段：第6~8节（误差样例、失败限制与产物结构）"""

from __future__ import annotations

from typing import Any

from e0.report_helpers import entity_brief, fmt_value, md_table

from e2e3.report_common import _short


def _render_errors(lines: list[str], contexts: dict[str, dict[str, Any]]) -> None:
    lines.append("## 6. 误差样例")
    lines.append("")
    for key, label in (("e2", "E2"), ("e3", "E3")):
        ctx = contexts[key]
        summary = ctx["metrics"].get("error_summary", {})
        error_cases = ctx["error_cases"]
        lines.append(f"### {label} 错误摘要与失败样例")
        lines.append("")
        lines.append(
            f"- 测试样本总数 {summary.get('total_samples')}；存在任一错误的样本 "
            f"{summary.get('error_case_count')}（意图错误 "
            f"{summary.get('intent_error_sample_count')}，槽位错误 "
            f"{summary.get('slot_error_sample_count')}）；dev 错误样本 "
            f"{ctx['dev_metrics'].get('error_summary', {}).get('error_case_count')} 条"
            "（完整见 `error_cases_dev.jsonl`）。"
        )
        category_counts = summary.get("category_counts", {})
        if category_counts:
            lines.append(
                "- 错误类别计数："
                + "、".join(f"`{k}`={v}" for k, v in category_counts.items())
                + "。"
            )
        else:
            lines.append("- 本次测试集未记录到错误类别。")
        confusions = summary.get("top_intent_confusions", [])
        if confusions:
            lines.append("")
            lines.append(
                md_table(
                    ["次数", "gold 意图集合", "预测意图集合"],
                    [
                        [
                            item["count"],
                            "、".join(item["gold"]) or "（空）",
                            "、".join(item["predicted"]) or "（空）",
                        ]
                        for item in confusions[:5]
                    ],
                )
            )
        mismatches = summary.get("top_slot_mismatches", [])
        if mismatches:
            lines.append("")
            lines.append(
                md_table(
                    ["次数", "错误类型", "gold", "predicted"],
                    [
                        [
                            item["count"],
                            item["kind"],
                            f"{item['gold_type']}:{item['gold_text']}"
                            if item["gold_type"]
                            else "无",
                            f"{item['pred_type']}:{item['pred_text']}"
                            if item["pred_type"]
                            else "无",
                        ]
                        for item in mismatches[:6]
                    ],
                )
            )
        lines.append("")
        if error_cases:
            lines.append(
                f"{label} 失败样例节选（完整记录见 `error_cases.jsonl`；"
                "优先展示句对/预测历史样例）："
            )
            lines.append("")
            ordered = sorted(
                error_cases,
                key=lambda case: (
                    0
                    if case.get("context_source")
                    in ("previous_system_reply", "predicted_history_summary")
                    else 1,
                    str(case.get("sample_id")),
                ),
            )
            for case in ordered[:5]:
                detail_brief = "；".join(
                    f"{detail['kind']}: {entity_brief(detail.get('gold'))} → "
                    f"{entity_brief(detail.get('pred'))}"
                    for detail in case.get("error_details", [])[:4]
                )
                context_brief = ""
                if case.get("context_source"):
                    context_brief = (
                        f"；上下文来源={case.get('context_source')}，"
                        f"context_text=「{_short(case.get('context_text'))}」，"
                        f"context_used=「{_short(case.get('context_used'))}」，"
                        f"trimmed={fmt_value(case.get('context_trimmed'))}"
                    )
                lines.append(
                    f"- `{case.get('sample_id')}`：{case.get('utterance')}；gold 意图 "
                    f"{case.get('gold_intent_labels')}，预测 "
                    f"{case.get('predicted_intent_labels')}；错误类别 "
                    f"{case.get('error_categories')}{context_brief}"
                    + (f"；{detail_brief}" if detail_brief else "")
                )
        else:
            lines.append(f"- {label} 本次测试集没有失败样例。")
        lines.append("")


def _render_limits(lines: list[str], contexts: dict[str, dict[str, Any]]) -> None:
    lines.append("## 7. 失败、限制与未测项")
    lines.append("")
    lines.append(
        "- 训练失败原因：本次 E2/E3 均正常完成 train 训练、dev 选模/阈值冻结与 test 一次性评估，"
        "无 OOM、无训练失败、无超参数调整；若后续重跑出现失败，以对应产物与日志为准。"
    )
    lines.append(
        "- 上下文增强效果结论：不预设 E2/E3 必然优于 E1；第 5 节给出实际五项指标与相对 E1/"
        "组间差值（含退化），退化如实保留；上下文裁剪会截断过长上下文尾部，可能丢失信息。"
    )
    lines.append(
        "- E3 训练/推理差异：训练句对摘要使用同对话 train 划分此前目标轮真值实体的 "
        "teacher forcing（来源可追溯至 `training_context_sources.jsonl`），dev/test 主结果"
        "只使用此前模型预测状态回放；二者存在训练-推理分布差异，未用历史真值诊断混报主结果。"
    )
    lines.append(
        "- E3 状态覆盖范围：仅回放划分内目标用户轮（RiSAWOZ 火车领域目标轮）的此前预测实体；"
        "非目标用户轮没有监督标签，未纳入 E3 摘要回放；E3 摘要不含意图阈值状态，"
        "以避免与 dev 阈值选择循环依赖。"
    )
    lines.append(
        "- 未测项：未实现或评估 DeepSeek 协同解析（全程关闭）、对话状态追踪完全匹配率、"
        "系统任务成功率、误执行次数、在线铁路接口与人工自建跨业务验收语料；"
        "未对跨集文本重叠去重或重划分；未修改已验收前端/交互/截图基准。"
    )
    lines.append(
        "- 延迟为本机单进程 fp32 单样本推理测得（E2 含上一轮回复/裁剪+分词+前向+解码；"
        "E3 另含摘要渲染+预测后状态更新；不含模型加载/指标计算/写盘；CUDA 计时同步），"
        "仅作本机参考，不同机器与负载下会变化。E1 对照行来自既有产物，未在本次重跑。"
    )
    lines.append(
        "- E2/E3 未单独提供 `--verify-only` CLI；已保存模型产物的离线加载与回放一致性由默认"
        "离线测试覆盖（见 `experiments/nlp/tests/test_e23_experiment.py`），真实运行产物"
        "位于被 `.gitignore` 忽略的 `artifacts/` 目录，不提交权重与大产物。"
    )
    lines.append("")


def _render_artifacts(lines: list[str], contexts: dict[str, dict[str, Any]]) -> None:
    lines.append("## 8. 产物结构与实验室读取口径")
    lines.append("")
    for key, label in (("e2", "E2"), ("e3", "E3")):
        ctx = contexts[key]
        run = ctx["experiment_run"]
        config = ctx["config"]
        lines.append(
            f"- {label} 实验产物目录：`{run.get('artifact_path') or ctx['output_dir']}`"
            f"（默认 `artifacts/experiments/nlp/{key}/`，被 `.gitignore` 排除）；产物文件："
            f"`{', '.join(run.get('artifact_files', []))}`。"
        )
        lines.append(
            f"- {label} 模型产物目录：`{config.get('selected', {}).get('model_dir')}`"
            f"（默认 `artifacts/models/nlp/{key}/`，被忽略）；加载函数 "
            "`e1.model.load_artifact_model`（`local_files_only=True`，"
            "标签版本/顺序校验），E2/E3 共用同一模型定义与加载口径。"
        )
    lines.append(
        "- `experiment_run.json` 使用统一 schema `railmind-experiment-run-v1`（与 E1/E0 同结构），"
        "含 config、metrics、artifact_path、created_at、artifact_files；E2/E3 的逐样本预测在"
        "E1 字段外附加上下文来源、context_text/context_used、裁剪标记、token 计数与上下文统计，"
        "E3 另附 `state_before`/`state_after`；错误案例同样附带上下文信息；E3 的 "
        "`training_context_sources.jsonl` 记录每个训练样本摘要的来源轮次与状态快照。"
    )
    lines.append(
        "- Verbatim 复现命令：训练 E2/E3（串行）与报告渲染见 `experiments/nlp/README.md` 的 "
        "E2/E3 章节与本报告第 1 节实际运行命令。"
    )
    lines.append("")
