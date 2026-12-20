"""预算核算与未认证可达性探测。"""
from __future__ import annotations

import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime
from typing import Any

from .core import (
    BUDGET_CAP_FEN,
    CST,
    UA,
    load_candidates,
    load_probe_targets,
    redact_headers,
    redact_text,
    redact_url,
)
from .mappers import classify_aliyun_gateway, classify_jisu_response, error_info

# ---------------------------------------------------------------------------
# 预算
# ---------------------------------------------------------------------------

def package_per_call_fen(package: dict[str, Any]) -> float | None:
    calls = package.get("calls")
    if not calls:
        return None
    return round(package["price_fen"] / calls, 4)


def affordable_packages(
    candidate: dict[str, Any],
    budget_fen: int = BUDGET_CAP_FEN,
) -> list[dict[str, Any]]:
    packages = candidate.get("pricing", {}).get("packages", [])
    result = []
    for pkg in packages:
        if pkg["price_fen"] <= budget_fen:
            entry = dict(pkg)
            entry["per_call_fen"] = package_per_call_fen(pkg)
            result.append(entry)
    return sorted(result, key=lambda p: (p["price_fen"], -(p.get("calls") or 0)))


def budget_summary(budget_fen: int = BUDGET_CAP_FEN) -> list[dict[str, Any]]:
    summary = []
    for c in load_candidates():
        full_packages = c.get("pricing", {}).get("packages", [])
        affordable = affordable_packages(c, budget_fen)
        summary.append(
            {
                "id": c["id"],
                "name": c["name"],
                "free_trial": c.get("pricing", {}).get("free_trial"),
                "affordable_packages": affordable,
                "out_of_budget_packages": [
                    p for p in full_packages if p["price_fen"] > budget_fen
                ],
                "within_budget": bool(affordable),
            }
        )
    return summary


# ---------------------------------------------------------------------------
# 未认证可达性探测
# ---------------------------------------------------------------------------

def _build_url(url: str, params: dict[str, Any] | None) -> str:
    if not params:
        return url
    return url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)


def assert_no_secret_in_probe(target: dict[str, Any]) -> None:
    if "authorization" in {k.lower() for k in target}:
        raise ValueError(f"probe target {target.get('id')} must not set Authorization")
    for key in target.get("params") or {}:
        if key.lower() in {"authorization", "x-ca-key", "x-ca-signature"}:
            raise ValueError(
                f"probe target {target.get('id')} has forbidden credential param {key}"
            )
    # 明确禁止非空 appkey/appcode 参数
    for key, val in (target.get("params") or {}).items():
        if key.lower() in {"appkey", "appcode"} and str(val) != "":
            raise ValueError(f"unauthenticated probe {target.get('id')} contains non-empty {key}")


def probe_unauthenticated(
    targets: list[dict[str, Any]] | None = None,
    opener: Callable[..., Any] | None = None,
    timeout: float = 15.0,
) -> list[dict[str, Any]]:
    """对每个文档化地址发一次不带凭据的请求并返回脱敏结果。

    不读取环境变量、不发 Authorization/AppCode/appkey，不消耗任何付费配额。
    opener 可注入以便离线测试。
    """
    targets = targets if targets is not None else load_probe_targets()
    open_fn = opener or urllib.request.urlopen
    results: list[dict[str, Any]] = []
    for target in targets:
        assert_no_secret_in_probe(target)
        full_url = _build_url(target["url"], target.get("params"))
        method = target.get("method", "GET").upper()
        headers = {"User-Agent": UA}
        data = None
        if target.get("body_params") is not None:
            data = urllib.parse.urlencode(target["body_params"]).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(full_url, data=data, headers=headers, method=method)
        started = datetime.now(CST)
        t0 = time.perf_counter()
        http_status: int | None = None
        resp_headers: dict[str, str] = {}
        body = ""
        error_name = None
        reachable = False
        try:
            with open_fn(req, timeout=timeout) as resp:
                http_status = getattr(resp, "status", None) or resp.getcode()
                resp_headers = (
                    dict(resp.headers.items())
                    if getattr(resp, "headers", None) is not None
                    else {}
                )
                body = resp.read(4000).decode("utf-8", errors="replace")
                reachable = True
        except urllib.error.HTTPError as exc:
            http_status = exc.code
            resp_headers = dict(exc.headers.items()) if exc.headers is not None else {}
            body = exc.read(4000).decode("utf-8", errors="replace")
            reachable = True
        except Exception as exc:  # 网络/DNS/TLS/超时
            error_name = redact_text(f"{type(exc).__name__}: {exc}")
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        safe_headers = redact_headers(resp_headers)
        if target.get("platform") == "jisuapi":
            classification = classify_jisu_response(http_status, body)
        else:
            classification = classify_aliyun_gateway(http_status, resp_headers, body)
        classification = {
            **classification,
            "message": redact_text(str(classification.get("message", ""))),
        }
        if not reachable and error_name:
            is_timeout = "timed out" in error_name.lower() or "timeout" in error_name.lower()
            classification = error_info(
                "TIMEOUT" if is_timeout else "NETWORK_ERROR",
                True,
                None,
                error_name,
            )
        safe_body = redact_text(body)[:1000]
        results.append(
            {
                "id": target["id"],
                "candidate_id": target.get("candidate_id"),
                "name": target.get("name"),
                "method": method,
                "request_url": redact_url(full_url),
                "request_auth": "none (未认证可达性探测)",
                "probed_at": started.isoformat(timespec="seconds"),
                "reachable": reachable,
                "http_status": http_status,
                "response_headers": safe_headers,
                "response_body_snippet": safe_body,
                "elapsed_ms": elapsed_ms,
                "classification": classification,
            }
        )
    return results


def summarize_probe_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    reachable = sum(1 for r in results if r.get("reachable"))
    categories: dict[str, int] = {}
    for r in results:
        cat = r.get("classification", {}).get("category", "UNKNOWN")
        categories[cat] = categories.get(cat, 0) + 1
    return {
        "total": total,
        "reachable": reachable,
        "unreachable": total - reachable,
        "classification_counts": categories,
        "all_requests_unauthenticated": all(
            "none" in str(r.get("request_auth", "")) for r in results
        ),
        "paid_quota_consumed": 0,
    }
