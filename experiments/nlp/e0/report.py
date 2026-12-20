"""Chinese Markdown report renderer for the E0 baseline experiment."""

from __future__ import annotations

from typing import Any

from risawoz.labels import BIO_LABELS, INTENT_LABELS

from .config import GROUP_ORDER
from .report_errors import render_error_section
from .report_helpers import fmt_value as _fmt
from .report_helpers import md_table as _md_table


def render_e0_report(result: dict[str, Any]) -> str:
    config = result["config"]
    metrics = result["metrics"]
    dev_selection = result["dev_selection"]
    dev_metrics = result["dev_metrics"]
    data_version = config["data_version"]
    environment = config.get("environment", {})
    execution = config.get("execution", {})
    lexicon = result.get("lexicon", {})
    lines: list[str] = []
    lines.append("# E0 传统 NLP 基线实验结果报告")
    lines.append("")
    lines.append(
        "本报告由 `experiments/nlp/run_e0.py` 根据本次实际运行结果自动生成；"
        "所有数字均来自本次对 `data/processed/risawoz` 的实际读取与评估，未伪造或手填结果。"
    )
    lines.append("")
    lines.append("## 1. 实际运行命令、环境与固定配置")
    lines.append("")
    lines.append(f"- 实际运行命令：`{execution.get('command') or '（未通过 CLI 记录）'}`")
    lines.append(f"- 运行时间（ISO 8601）：`{execution.get('created_at')}`")
    lines.append(
        f"- Python：{environment.get('python')}（{environment.get('python_implementation')}）；"
        f"平台：{environment.get('platform')}（{environment.get('machine')}）"
    )
    packages = environment.get("packages", {})
    lines.append(
        "- 关键依赖版本："
        + "、".join(f"`{name}=={version}`" for name, version in packages.items())
    )
    lines.append(
        f"- 固定随机种子：`{config['seed']}`（`LogisticRegression(random_state=seed)`，"
        "训练/选参/评估流程不在运行中抽样或打乱）。"
    )
    lines.append(
        f"- 模型版本：`{config['model_version']}`；槽位词典版本：`{config['lexicon_version']}`；"
        f"配置 schema：`{config['schema_version']}`。"
    )
    lines.append(
        "- 输入与离线纪律：仅通过 `risawoz.labels.build_model_input(record)` 读取当前句 "
        "`utterance` 作为模型输入；不读取历史、当前轮系统回复、未来消息、`belief_state`、"
        "目标描述、原始动作或标签。全程离线，未启用 DeepSeek，未调用外部铁路 API。"
    )
    lines.append("")

    lines.append("## 2. 数据版本、哈希与样本数")
    lines.append("")
    lines.append(f"- 处理后数据目录：`{data_version.get('processed_dir')}`")
    lines.append(
        f"- `manifest.json` SHA-256：`{data_version.get('manifest_sha256')}`"
    )
    lines.append(
        f"- 上游数据：`{data_version.get('upstream_repository')}` @ "
        f"`{data_version.get('upstream_commit')}`，许可 `{data_version.get('license')}`"
    )
    lines.append(
        "- 冻结标签版本：意图 `"
        + str(data_version.get("label_versions", {}).get("intent"))
        + "`（"
        + str(len(INTENT_LABELS))
        + " 类多热："
        + "、".join(INTENT_LABELS)
        + "）；BIO `"
        + str(data_version.get("label_versions", {}).get("bio"))
        + "`（"
        + str(len(BIO_LABELS))
        + " 类："
        + "、".join(BIO_LABELS)
        + "）。"
    )
    split_rows = []
    for split in ("train", "dev", "test"):
        info = data_version.get("splits", {}).get(split, {})
        split_rows.append(
            [
                split,
                info.get("processed_count"),
                info.get("lines"),
                info.get("masked_intent_loss_after"),
                info.get("slot_all_o_after"),
                f"`{info.get('sha256')}`",
            ]
        )
    lines.append(
        _md_table(
            [
                "划分",
                "处理样本数",
                "实际行数",
                "屏蔽意图监督（#7 审计）",
                "全 O 槽位样本（#7 审计）",
                "文件 SHA-256",
            ],
            split_rows,
        )
    )
    lines.append("")
    lines.append(
        "数据划分严格隔离：仅 train 参与拟合（含槽位词典观测词构建）；dev 仅用于候选模型与"
        "逐标签阈值选择；test 仅在模型、词典与阈值冻结后加载并一次性评估。"
    )
    lines.append("")

    lines.append("## 3. 方法与 dev 选参过程")
    lines.append("")
    lines.append(
        "- 意图：当前句字符级 TF-IDF（`analyzer=char`）共享特征，对 8 个冻结意图标签分别拟合"
        "独立的二分类逻辑回归（one-vs-rest），逐标签概率与阈值判定；"
        "`intent_loss_mask=true` 的样本不参与意图拟合、阈值选择和意图指标。"
    )
    lines.append(
        "- 槽位：受控基础领域词表（城市/车站、车型、座席）+ 训练集实体观测词 + 日期正则/"
        "训练观测日期词，按最长匹配、不重叠贪心选择，再用局部前后线索判定城市为出发地或"
        "目的地；输出原文半开区间 `[start, end)` 并编码为冻结 11 类字符 BIO，缺失或未知"
        "实体不臆造，全 O 合法。"
    )
    lines.append(
        f"- 词典版本 `{config['lexicon_version']}`，哈希 `{lexicon.get('hash')}`；"
        f"基础词表规模：城市/车站 {len(lexicon.get('base', {}).get('city', []))}、"
        f"车型 {len(lexicon.get('base', {}).get('train_type', []))}、"
        f"座席 {len(lexicon.get('base', {}).get('seat_type', []))}；"
        f"训练集观测新增：城市 {len(lexicon.get('train_observed', {}).get('city', []))}、"
        f"日期 {len(lexicon.get('train_observed', {}).get('date', []))}、"
        f"车型 {len(lexicon.get('train_observed', {}).get('train_type', []))}、"
        f"座席 {len(lexicon.get('train_observed', {}).get('seat_type', []))}。"
    )
    lines.append(
        "- 候选网格（在 dev 上按主指标 `intent_macro_f1` 选择；综合并列时依次比较 dev "
        "集合完全匹配率、0.5 阈值 dev 宏 F1、候选序号）："
    )
    lines.append("")
    candidate_rows = []
    for candidate in dev_selection["candidates"]:
        vectorizer = candidate["vectorizer"]
        classifier = candidate["classifier"]
        untuned = candidate["dev_untuned_at_0_5"]
        tuned = candidate["dev_metrics_tuned"]
        candidate_rows.append(
            [
                candidate["candidate_id"],
                f"{tuple(vectorizer.get('ngram_range', []))}",
                vectorizer.get("min_df"),
                classifier.get("C"),
                _fmt(vectorizer.get("sublinear_tf")),
                _fmt(classifier.get("class_weight")),
                _fmt(untuned.get("macro_f1")),
                _fmt(tuned.get("macro_f1")),
                _fmt(tuned.get("exact_match_rate")),
                "是" if candidate.get("selected") else "",
            ]
        )
    lines.append(
        _md_table(
            [
                "候选",
                "ngram",
                "min_df",
                "C",
                "sublinear",
                "class_weight",
                "dev 宏 F1@0.5",
                "dev 宏 F1（调阈值）",
                "dev 集合完全匹配",
                "选中",
            ],
            candidate_rows,
        )
    )
    lines.append("")
    lines.append(
        f"- 选中候选：`{dev_selection['selected_candidate_id']}`（索引 "
        f"{dev_selection['selected_candidate_index']}）；"
        f"dev 未屏蔽样本数 {dev_selection['dev_unmasked_sample_count']}，"
        f"因 `intent_loss_mask` 排除 {dev_selection['dev_masked_excluded_count']}。"
    )
    lines.append(
        "- 阈值选择：对每个标签在 dev 上遍历固定阈值网格 "
        f"{dev_selection['threshold_grid'][0]}～{dev_selection['threshold_grid'][-1]}，"
        "最大化该标签 F1；并列时按更接近 0.5、再取较低阈值。"
    )
    lines.append("")
    selected_candidate = next(
        candidate
        for candidate in dev_selection["candidates"]
        if candidate["candidate_index"] == dev_selection["selected_candidate_index"]
    )
    threshold_rows = []
    threshold_info = selected_candidate["threshold_selection"]
    for label in INTENT_LABELS:
        info = threshold_info[label]
        threshold_rows.append(
            [
                label,
                _fmt(info["threshold"], 2),
                _fmt(info["precision"]),
                _fmt(info["recall"]),
                _fmt(info["f1"]),
            ]
        )
    lines.append(
        _md_table(
            ["意图标签", "选中阈值", "dev 精确率", "dev 召回率", "dev F1"],
            threshold_rows,
        )
    )
    lines.append("")
    lines.append(
        f"- dev 选中配置的意图指标（同一指标口径）：宏平均 F1 "
        f"{_fmt(dev_metrics.get('intent_macro_f1'))}，集合完全匹配率 "
        f"{_fmt(dev_metrics.get('intent_exact_match_rate'))}，严格实体微平均 F1 "
        f"{_fmt(dev_metrics.get('entity_strict_micro_f1'))}（仅作 dev 选参记录，"
        "不作为测试成绩）。"
    )
    lines.append("")

    lines.append("## 4. 测试集主指标（冻结后一次性评估）")
    lines.append("")
    intent = metrics["intent"]
    slot = metrics["slot"]
    latency = metrics["latency"]
    lines.append(
        f"- 测试样本数：{metrics['sample_count']}；意图评估样本数："
        f"{metrics['intent_eval_sample_count']}；因 `intent_loss_mask` 排除："
        f"{metrics['intent_excluded_masked_count']}。"
    )
    lines.append(
        f"- 意图宏平均 F1（8 类）：**{_fmt(metrics['intent_macro_f1'])}**；"
        f"意图微平均 F1：{_fmt(metrics['intent_micro_f1'])}；"
        f"意图集合完全匹配率：**{_fmt(metrics['intent_exact_match_rate'])}**"
        f"（{metrics['intent_exact_match_count']}/{metrics['intent_eval_sample_count']}）。"
    )
    lines.append(
        f"- 严格实体 F1（类别与半开区间同时完全一致）：主口径 micro F1 "
        f"**{_fmt(metrics['entity_strict_micro_f1'])}**（精确率 "
        f"{_fmt(metrics['entity_strict_micro_precision'])}，召回率 "
        f"{_fmt(metrics['entity_strict_micro_recall'])}）；5 类宏平均 F1 "
        f"{_fmt(metrics['entity_strict_macro_f1'])}；gold 实体数 {slot['gold_entity_count']}，"
        f"预测实体数 {slot['pred_entity_count']}，TP={slot['tp']}、FP={slot['fp']}、"
        f"FN={slot['fn']}；全 O 样本（gold/pred/两者均全 O）："
        f"{slot['all_o_gold_count']}/{slot['all_o_pred_count']}/{slot['all_o_both_count']}。"
    )
    lines.append("")
    label_rows = []
    for label in INTENT_LABELS:
        info = intent["labels"][label]
        label_rows.append(
            [
                label,
                info["support"],
                info["predicted"],
                _fmt(info["precision"]),
                _fmt(info["recall"]),
                _fmt(info["f1"]),
            ]
        )
    lines.append(
        _md_table(
            ["意图标签", "支持数", "预测数", "精确率", "召回率", "F1"],
            label_rows,
        )
    )
    lines.append("")
    entity_rows = []
    for entity_type, info in slot["by_type"].items():
        entity_rows.append(
            [
                entity_type,
                info["support"],
                info["predicted"],
                info["tp"],
                info["fp"],
                info["fn"],
                _fmt(info["precision"]),
                _fmt(info["recall"]),
                _fmt(info["f1"]),
            ]
        )
    lines.append(
        _md_table(
            [
                "实体类型",
                "支持数",
                "预测数",
                "TP",
                "FP",
                "FN",
                "精确率",
                "召回率",
                "F1",
            ],
            entity_rows,
        )
    )
    lines.append("")
    latency_rows = [
        ["样本数", latency["sample_count"]],
        ["预热调用数", latency["warmup_calls"]],
        ["总耗时（ms）", _fmt(latency["total_ms"], 3)],
        ["每样本均值（ms）", _fmt(latency["mean_ms"], 3)],
        ["P50（ms）", _fmt(latency["p50_ms"], 3)],
        ["P95（ms）", _fmt(latency["p95_ms"], 3)],
        ["最小/最大（ms）", f"{_fmt(latency['min_ms'], 3)} / {_fmt(latency['max_ms'], 3)}"],
        ["计时器", latency.get("timer")],
        ["测量边界", latency.get("boundary")],
    ]
    lines.append(_md_table(["延迟指标", "值"], latency_rows))
    lines.append("")

    lines.append("## 5. 分组指标")
    lines.append("")
    lines.append(
        "分组依据在运行前固定且可复现，仅在冻结预测完成后的评估报告阶段作为评测元数据计算"
        "（读取当前句与评估元数据，其中 multi_attribute 读取当前轮 user_actions），"
        "不参与特征、训练、选模、阈值或样本筛选，也不根据测试结果反选样本；"
        "同一样本可同时属于多个分组。"
    )
    lines.append("")
    group_rows = []
    for group_name in GROUP_ORDER:
        group = metrics["groups"][group_name]
        rule = group.get("rule", {})
        if group_name == "short_answer":
            rule_text = (
                f"去除空白后字符数 ≤ {rule.get('max_chars')}"
                f"（口径：{rule.get('length_measure')}）"
            )
        elif group_name == "multi_attribute":
            rule_text = (
                f"同轮至少 {rule.get('min_distinct_request_attrs')} 个不同火车 Request 属性"
                f"（来源：{rule.get('source')}）"
            )
        else:
            rule_text = f"当前句含固定线索：{'、'.join(rule.get('cues', []))}"
        group_rows.append(
            [
                group_name,
                rule_text,
                group["sample_count"],
                group["intent_eval_sample_count"],
                _fmt(group["intent_macro_f1"]),
                _fmt(group["intent_exact_match_rate"]),
                _fmt(group["entity_strict_micro_f1"]),
                _fmt(group["entity_strict_macro_f1"]),
            ]
        )
    lines.append(
        _md_table(
            [
                "分组",
                "固定筛选规则",
                "样本数",
                "意图评估样本数",
                "意图宏 F1",
                "集合完全匹配率",
                "实体严格 micro F1",
                "实体严格 macro F1",
            ],
            group_rows,
        )
    )
    lines.append("")

    lines.append(render_error_section(result))
    lines.append("")

    lines.append("## 7. 产物结构与实验室读取口径")
    lines.append("")
    lines.append(
        f"- 实验产物目录（相对仓库根）：`{result['artifact_path']}`（默认 "
        "`artifacts/experiments/nlp/e0/`，被 `.gitignore` 排除，不提交大文件）。"
    )
    lines.append(
        "- 产物文件：`experiment_run.json`（统一实验记录）、`config.json`、"
        "`dev_selection.json`、`model.joblib`、`lexicon.json`、`metrics.json`、"
        "`dev_metrics.json`、`predictions_dev.jsonl`、`predictions_test.jsonl`、"
        "`error_cases.jsonl`、`error_cases_dev.jsonl`。"
    )
    lines.append(
        "- 统一 schema `railmind-experiment-run-v1` 顶层字段：`schema_version`、"
        "`experiment_id`、`experiment_group`（本次 `nlp`）、`name`、`config`（含 seed、模型/词典"
        "版本、数据版本/哈希、选中超参与阈值、环境信息）、`metrics`（含意图/槽位/分组/延迟/错误摘要）、"
        "`artifact_path`（相对路径）、`artifact_files`、`created_at`（带时区 ISO 8601）、"
        "`status`；与 `docs/database.md` 的 `experiment_runs` 字段对齐。"
    )
    lines.append(
        "- 共享读取与校验接口：`experiments/experiment_artifacts.py` 提供 "
        "`build_experiment_run`、`validate_experiment_run`、`write_experiment_run`、"
        "`read_experiment_run(path_or_dir)`、`read_experiment_runs(root)`，后续实验室可按统一"
        "口径读取与校验；本次未实现实验室 REST/前端。"
    )
    lines.append(
        "- 逐样本预测包含 gold/predicted 意图、8 类概率与阈值、gold/predicted 实体半开区间、"
        "冻结 11 类 char BIO、分组与 `intent_loss_mask` 标记；错误案例含错误类别与逐条错配详情。"
    )
    lines.append("")

    lines.append("## 8. 与 #7 审计口径的一致性")
    lines.append("")
    lines.append(
        "- 直接复用 #7 冻结的意图/BIO 标签索引与版本（`risawoz-train-intent-v1` / "
        "`risawoz-train-bio-v1`）、目标轮样本与原文半开区间，不新增、不改写或复制另一套标签映射。"
    )
    lines.append(
        "- 直接读取 `data/processed/risawoz` 官方划分（不修改数据、不重划分）；"
        "本次运行前校验 manifest 中文件 SHA-256、行数与标签版本一致。"
    )
    lines.append(
        "- 对 `intent_loss_mask=true` 样本屏蔽意图拟合与意图评估（允许全 O 槽位仍参与槽位评估）；"
        "多请求 multi-hot、无实体/全 O、未知实体不臆造等口径与 #7 审计保持一致。"
    )
    lines.append(
        "- 沿用 #7 披露的跨集文本重叠现实（未按重叠清洗或重划分）；该重叠可能提高同文测试成绩，"
        "报告如实保留，不据此篡改测试集。"
    )
    lines.append("")

    lines.append("## 9. 失败、限制与未测项")
    lines.append("")
    lines.append(
        "- 本交付仅实现 E0 当前句基线：不使用历史上下文、不实现 E1 MacBERT、E2/E3、DeepSeek "
        "协同解析、对话状态追踪、任务成功或对话状态完全匹配率；这些未测项不以 E0 结果替代。"
    )
    lines.append(
        "- 槽位抽取依赖受控词典/规则，对词表外站名、复杂日期表达、隐式或跨轮继承槽位会漏提或"
        "边界错配；训练观测词来自 train，dev 仅用于阈值/候选选择，test 不参与词典或阈值拟合。"
    )
    lines.append(
        "- 延迟为本机单进程测量（见第 4 节边界说明），不含模型加载与产物写出；不同机器和"
        "负载下数值会变化，因此重复运行的指标/预测可复现，但延迟仅作本机参考。"
    )
    lines.append(
        "- 测试标签/文本不参与拟合或选参：预测路径只接收当前句文本，不读取标签、用户动作或"
        "分组元数据；自动化用例验证修改 test 文本、标签或分组真值后冻结模型、阈值、词典、"
        "预测与分组外主指标不变；但测试集本身仍沿用官方固定划分，未做去重清洗。"
    )
    lines.append(
        "- 本次运行的原始与处理后数据、模型二进制和实验产物均保存在本地被忽略目录，"
        "干净环境需先按 `docs/risawoz-data-audit.md` 获取并准备数据后重跑 CLI。"
    )
    lines.append("")
    return "\n".join(lines)
