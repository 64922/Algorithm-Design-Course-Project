"""RailMind 铁路在线数据源验证 CLI（Issue #12）。

用法（在仓库根目录）：
  python experiments/railway/cli.py credential-status
  python experiments/railway/cli.py summary
  python experiments/railway/cli.py map-sample --provider jisu-ticket
  python experiments/railway/cli.py probe-unauthenticated --output <path>
  python experiments/railway/cli.py verify-live --provider jisuapi_official

除 probe-unauthenticated / verify-live 外均离线运行。verify-live 未配置凭据时
返回退出码 2 并明确列出阻碍，不发出任何网络请求。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from experiments.railway import core, live, mappers, probes  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_credential_status(_: argparse.Namespace) -> int:
    status = core.scan_credential_env()
    status["note"] = (
        "仅列出进程环境变量与仓库根目录 .env 中的变量名，不读取或输出任何凭据值；"
        "DEEPSEEK_API_KEY 与铁路 API 预算分开。"
    )
    _print_json(status)
    return 0


def cmd_summary(args: argparse.Namespace) -> int:
    candidates = core.load_candidates()
    budget = probes.budget_summary(args.budget_fen)
    rows = []
    for c, b in zip(candidates, budget, strict=True):
        rows.append(
            {
                "id": c["id"],
                "name": c["name"],
                "platform": c["platform"],
                "personal_availability": c["personal_availability"]["status"],
                "free_trial": b["free_trial"],
                "affordable_packages_within_budget": b["affordable_packages"],
                "out_of_budget_package_count": len(b["out_of_budget_packages"]),
                "within_budget": b["within_budget"],
                "docs_urls": [u["url"] for u in c["docs_urls"]],
                "retrieved_at": c["retrieved_at"],
            }
        )
    evidence = core.load_evidence_matrix()
    _print_json(
        {
            "budget_cap_fen": args.budget_fen,
            "deepseek_budget_separate": True,
            "retrieved_at": core.load_json("candidates.json").get("retrieved_at"),
            "candidates": rows,
            "evidence_check_count": len(evidence["checks"]),
            "overall_verified_live": False,
            "note": (
                "未注册/未购买/未配置凭据；所有实时数据与准确性子项均未验证，"
                "当前使用本地模拟查询与公开铁路知识。"
            ),
        }
    )
    return 0


def cmd_map_sample(args: argparse.Namespace) -> int:
    sample_path = core.SAMPLES_DIR / args.file
    payload = core.load_json(args.file, base=core.SAMPLES_DIR)
    provider = args.provider
    if provider == "jisu-ticket":
        mapped = mappers.map_jisu_ticket_response(payload)
    elif provider == "jisu-station2s":
        mapped = [mappers.map_jisu_station2s_record(item) for item in payload.get("result", [])]
    elif provider == "jisu-line":
        mapped = mappers.map_jisu_line_response(payload)
    elif provider == "chengshu":
        mapped = mappers.map_chengshu_response(payload)
    else:
        raise SystemExit(f"unknown provider {provider}")
    _print_json(
        {
            "_source": str(sample_path.name),
            "kind": payload.get("_meta", {}).get("kind"),
            "mapped": mapped,
        }
    )
    return 0


def cmd_probe_unauthenticated(args: argparse.Namespace) -> int:
    results = probes.probe_unauthenticated()
    summary = probes.summarize_probe_results(results)
    document = {
        "schema_version": 1,
        "probed_at": datetime.now(core.CST).isoformat(timespec="seconds"),
        "note": (
            "真实未认证网络探测结果；不带 appkey/AppCode/Authorization，"
            "不消耗任何付费额度。样本已脱敏。"
        ),
        "summary": summary,
        "results": results,
    }
    text = json.dumps(document, ensure_ascii=False, indent=2)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
        print(f"已写入 {out_path}", file=sys.stderr)
    _print_json(
        {
            "summary": summary,
            "results": [
                {
                    "id": r["id"],
                    "http_status": r["http_status"],
                    "reachable": r["reachable"],
                    "classification": r["classification"]["category"],
                    "error_code": r["classification"]["code"],
                    "elapsed_ms": r["elapsed_ms"],
                }
                for r in results
            ],
        }
    )
    return 0


def cmd_verify_live(args: argparse.Namespace) -> int:
    # 默认只跑 1 条路线以免误耗免费额度；需显式 --all-routes 才跑完整 5 条
    routes = core.load_routes()
    if not args.all_routes:
        routes = routes[:1]
    result = live.verify_live(args.provider, routes=routes)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output and result.get("status") == "COMPLETED":
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
        print(f"已写入本地未提交产物 {out_path}", file=sys.stderr)
    _print_json(result)
    return 2 if result.get("status") == "BLOCKED" else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="RailMind 铁路在线数据源验证工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("credential-status", help="仅查看相关环境变量是否存在（不显示值）")
    p.set_defaults(func=cmd_credential_status)

    p = sub.add_parser("summary", help="离线输出候选数据源、费用与预算摘要")
    p.add_argument("--budget-fen", type=int, default=core.BUDGET_CAP_FEN)
    p.set_defaults(func=cmd_summary)

    p = sub.add_parser("map-sample", help="离线演示文档样本/测试夹具的字段映射")
    p.add_argument(
        "--provider",
        required=True,
        choices=["jisu-ticket", "jisu-station2s", "jisu-line", "chengshu"],
    )
    p.add_argument("--file", default=None, help="fixtures/samples 下的文件名")
    p.set_defaults(func=cmd_map_sample)

    p = sub.add_parser(
        "probe-unauthenticated",
        help="真实网络：不带凭据探测可达性与错误分类（不耗付费额度）",
    )
    p.add_argument("--output", default=None, help="写入脱敏 JSON 样本的路径")
    p.set_defaults(func=cmd_probe_unauthenticated)

    p = sub.add_parser(
        "verify-live",
        help="真实网络：使用本地凭据（环境变量或仓库根目录 .env）执行验证；无凭据时返回 BLOCKED",
    )
    p.add_argument(
        "--provider",
        required=True,
        help="jisuapi_official 或阿里云市场商品 id（如 aliyun_cmapi00073741）",
    )
    p.add_argument(
        "--all-routes",
        action="store_true",
        help="使用全部 5 条代表路线（默认仅第 1 条）",
    )
    p.add_argument(
        "--output",
        default=None,
        help="COMPLETED 时写入本地未提交脱敏结果的路径",
    )
    p.set_defaults(func=cmd_verify_live)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "map-sample" and not args.file:
        defaults = {
            "jisu-ticket": "jisu_ticket_documented_sample.json",
            "jisu-station2s": "jisu_station2s_documented_sample.json",
            "jisu-line": "jisu_line_documented_sample.json",
            "chengshu": "chengshu_mapping_fixture.json",
        }
        args.file = defaults[args.provider]
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
