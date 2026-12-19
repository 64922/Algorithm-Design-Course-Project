"""预算核算、未认证探测与已认证验证脚手架（validation 的子模块）。"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any, Callable

try:
    from .core import (
        BUDGET_CAP_FEN,
        CST,
        UA,
        check_passenger_fit,
        load_candidates,
        load_probe_targets,
        load_routes,
        redact_headers,
        redact_text,
        redact_url,
    )
    from .mappers import (
        _error,
        classify_aliyun_gateway,
        classify_jisu_response,
        map_chengshu_response,
        map_jisu_line_response,
        map_jisu_ticket_response,
    )
except ImportError:  # 直接以 experiments/railway 为 sys.path 运行
    from core import (  # type: ignore
        BUDGET_CAP_FEN,
        CST,
        UA,
        check_passenger_fit,
        load_candidates,
        load_probe_targets,
        load_routes,
        redact_headers,
        redact_text,
        redact_url,
    )
    from mappers import (  # type: ignore
        _error,
        classify_aliyun_gateway,
        classify_jisu_response,
        map_chengshu_response,
        map_jisu_line_response,
        map_jisu_ticket_response,
    )


# ---------------------------------------------------------------------------
# 预算
# ---------------------------------------------------------------------------

def package_per_call_fen(package: dict[str, Any]) -> float | None:
    calls = package.get("calls")
    if not calls:
        return None
    return round(package["price_fen"] / calls, 4)


def affordable_packages(candidate: dict[str, Any], budget_fen: int = BUDGET_CAP_FEN) -> list[dict[str, Any]]:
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
                "out_of_budget_packages": [p for p in full_packages if p["price_fen"] > budget_fen],
                "within_budget": bool(affordable),
            }
        )
    return summary


# ---------------------------------------------------------------------------
# 未认证可达性探测与真实凭据验证脚手架
# ---------------------------------------------------------------------------

def _build_url(url: str, params: dict[str, Any] | None) -> str:
    if not params:
        return url
    return url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)


def _assert_no_secret_in_probe(target: dict[str, Any]) -> None:
    if "authorization" in {k.lower() for k in target}:
        raise ValueError(f"probe target {target.get('id')} must not set Authorization")
    for key in (target.get("params") or {}):
        if key.lower() in {"authorization", "x-ca-key", "x-ca-signature"}:
            raise ValueError(f"probe target {target.get('id')} has forbidden credential param {key}")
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
        _assert_no_secret_in_probe(target)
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
                resp_headers = dict(resp.headers.items()) if getattr(resp, "headers", None) is not None else {}
                body = resp.read(4000).decode("utf-8", errors="replace")
                reachable = True
        except urllib.error.HTTPError as exc:
            http_status = exc.code
            resp_headers = dict(exc.headers.items()) if exc.headers is not None else {}
            body = exc.read(4000).decode("utf-8", errors="replace")
            reachable = True
        except Exception as exc:  # 网络/DNS/TLS/超时
            error_name = f"{type(exc).__name__}: {exc}"
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        safe_headers = redact_headers(resp_headers)
        if target.get("platform") == "jisuapi":
            classification = classify_jisu_response(http_status, body)
        else:
            classification = classify_aliyun_gateway(http_status, resp_headers, body)
        if not reachable and error_name:
            classification = _error(
                "TIMEOUT" if "timed out" in error_name.lower() else "NETWORK_ERROR",
                True,
                None,
                redact_text(error_name),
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
        "all_requests_unauthenticated": all("none" in str(r.get("request_auth", "")) for r in results),
        "paid_quota_consumed": 0,
    }


class LiveVerificationBlocked(RuntimeError):
    pass


def verify_live_jisu(
    routes: list[dict[str, Any]],
    env: dict[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """极速数据已认证验证脚手架。

    缺少凭据时立即返回 BLOCKED 且发出 0 个请求；有凭据时按代表性路线调用
    /train/ticket 与 /train/line，输出脱敏样本、字段存在性、多人余票判断。
    默认自动化测试只测 BLOCKED 分支与注入 fake opener 的映射测试，不触网。
    """
    source = os.environ if env is None else env
    appkey = source.get("RAILWAY_JISU_APPKEY") or source.get("JISU_API_KEY") or source.get("JISU_APPKEY")
    if not appkey:
        return {
            "provider": "jisuapi_official",
            "status": "BLOCKED",
            "requests_made": 0,
            "paid_quota_consumed": 0,
            "obstacles": [
                "缺少凭据：未设置环境变量 RAILWAY_JISU_APPKEY / JISU_API_KEY / JISU_APPKEY",
                "未注册极速数据账号或未申请 API 权限，无法取得 appkey",
            ],
            "verified": False,
            "note": "未编造连通性或实时数据；如要继续，请由用户自行注册/申请并把凭据放入本地 .env，再显式运行 live 验证。",
        }
    open_fn = opener or urllib.request.urlopen
    results: list[dict[str, Any]] = []
    calls = 0
    for route in routes:
        params = {"appkey": appkey, "start": route["origin"], "end": route["destination"], "date": route["date"]}
        url = _build_url("https://api.jisuapi.com/train/ticket", params)
        req = urllib.request.Request(url, headers={"User-Agent": UA}, method="GET")
        calls += 1
        with open_fn(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            status = getattr(resp, "status", None) or resp.getcode()
        classification = classify_jisu_response(status, body)
        entry: dict[str, Any] = {
            "route_id": route["id"],
            "endpoint": "/train/ticket",
            "request_url": redact_url(url),
            "http_status": status,
            "classification": classification,
            "train_count": 0,
            "sample": None,
        }
        if classification["category"] == "OK":
            payload = json.loads(body)
            raw_items = payload.get("result") or []
            mapped = map_jisu_ticket_response(payload)
            entry["train_count"] = len(mapped)
            if mapped and raw_items:
                sample = mapped[0]
                passenger_count = route["passenger_count"]
                passenger_checks = {}
                for seat_name, seat in sample["seat_classes"].items():
                    if seat["availability"]["status"] != "UNKNOWN":
                        passenger_checks[seat_name] = check_passenger_fit(seat["availability"], passenger_count)
                entry["sample"] = {
                    "raw_field_names": sorted(raw_items[0].keys()),
                    "mapped_first_train": sample,
                    "passenger_count": passenger_count,
                    "passenger_fit_by_seat": passenger_checks,
                    "station_codes_present_in_raw": all(
                        k in raw_items[0] for k in ("stationcode", "endstationcode")
                    ),
                }
                # 车次经停：取首条车次再查 line（另计 1 次调用）
                trainno = raw_items[0].get("trainno")
                if trainno:
                    line_url = _build_url(
                        "https://api.jisuapi.com/train/line",
                        {"appkey": appkey, "trainno": trainno, "date": route["date"]},
                    )
                    line_req = urllib.request.Request(line_url, headers={"User-Agent": UA}, method="GET")
                    calls += 1
                    with open_fn(line_req, timeout=timeout) as line_resp:
                        line_body = line_resp.read().decode("utf-8", errors="replace")
                        line_status = getattr(line_resp, "status", None) or line_resp.getcode()
                    line_payload = json.loads(line_body)
                    entry["stops_check"] = {
                        "train_no": trainno,
                        "request_url": redact_url(line_url),
                        "http_status": line_status,
                        "classification": classify_jisu_response(line_status, line_body),
                        "stop_count": len(map_jisu_line_response(line_payload)["stops"]),
                    }
        results.append(entry)
    serialized = json.dumps(results, ensure_ascii=False)
    if appkey in serialized:
        raise LiveVerificationBlocked("redaction failed: credential appeared in verification output")
    return {
        "provider": "jisuapi_official",
        "status": "COMPLETED",
        "requests_made": calls,
        "paid_quota_consumed": "unknown (authenticated live calls consume account quota)",
        "verified": True,
        "note": "live 验证结果仅代表当次查询；应只保存在本地未提交产物中。",
        "results": results,
    }


def _aliyun_route_params(candidate_id: str, route: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """返回 (参数, 是否 POST Body)；仅使用商品页文档化参数。"""
    origin, dest, date = route["origin"], route["destination"], route["date"]
    if candidate_id == "aliyun_cmapi00071761":
        return {"search_type": "1", "departure_station": origin, "arrival_station": dest, "date": date}, False
    if candidate_id == "aliyun_cmapi011240":
        return {"start": origin, "end": dest, "date": date}, False
    if candidate_id in {"aliyun_cmapi00071389", "aliyun_cmapi00071386"}:
        return {"start": origin, "end": dest, "ishigh": "0", "date": date}, True
    if candidate_id == "aliyun_cmapi00073741":
        return {"start": origin, "end": dest, "isHigh": "0", "date": date}, False
    if candidate_id == "aliyun_cmapi00076579":
        # /stops 需要 train_no；文档对必填性自相矛盾，先不自动消耗额度，标记需人工指定。
        return {"from": origin, "to": dest, "date": date}, False
    raise ValueError(f"unsupported aliyun candidate {candidate_id}")


def verify_live_aliyun(
    candidate_id: str,
    routes: list[dict[str, Any]],
    env: dict[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """阿里云市场候选的已认证验证脚手架（每个路线仅调用 1 次主接口）。"""
    candidates = {c["id"]: c for c in load_candidates()}
    if candidate_id not in candidates:
        raise ValueError(f"unknown candidate {candidate_id}")
    source = os.environ if env is None else env
    appcode = source.get("RAILWAY_ALIYUN_APPCODE") or source.get("ALIYUN_APPCODE") or source.get("ALIBABA_CLOUD_APPCODE")
    if not appcode:
        return {
            "provider": candidate_id,
            "status": "BLOCKED",
            "requests_made": 0,
            "paid_quota_consumed": 0,
            "obstacles": [
                "缺少凭据：未设置环境变量 RAILWAY_ALIYUN_APPCODE / ALIYUN_APPCODE / ALIBABA_CLOUD_APPCODE",
                "未登录阿里云账号、未开通/购买对应云市场商品，无法取得 AppCode",
            ],
            "verified": False,
            "note": "未编造连通性或实时数据；如要继续，请由用户自行开通并把 AppCode 放入本地 .env 后显式运行。",
        }
    open_fn = opener or urllib.request.urlopen
    candidate = candidates[candidate_id]
    endpoint = candidate["endpoints"][0]
    results: list[dict[str, Any]] = []
    calls = 0
    for route in routes:
        params, is_body = _aliyun_route_params(candidate_id, route)
        if candidate_id == "aliyun_cmapi00076579":
            # /stops 需要明确 train_no，未指定时不发请求避免浪费额度
            results.append(
                {
                    "route_id": route["id"],
                    "status": "SKIPPED",
                    "reason": "/stops 的 train_no 字段文档自相矛盾（参数表标必填、说明称可选），live 验证前需人工指定车次",
                }
            )
            continue
        method = endpoint.get("method", "GET").upper()
        if method == "ANY":
            method = "POST" if is_body else "GET"
        headers = {"User-Agent": UA, "Authorization": f"APPCODE {appcode}"}
        data = None
        if is_body:
            data = urllib.parse.urlencode(params).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            url = endpoint["url"]
        else:
            url = _build_url(endpoint["url"], params)
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        calls += 1
        with open_fn(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            status = getattr(resp, "status", None) or resp.getcode()
        classification = classify_aliyun_gateway(status, {}, body)
        entry: dict[str, Any] = {
            "route_id": route["id"],
            "endpoint": endpoint["url"],
            "method": method,
            "request_url": redact_url(url),
            "http_status": status,
            "classification": classification,
            "mapped_train_count": 0,
        }
        if classification["category"] == "OK":
            try:
                payload = json.loads(body)
            except ValueError:
                payload = None
            if isinstance(payload, dict):
                if candidate_id == "aliyun_cmapi011240":
                    entry["mapped_train_count"] = len(map_jisu_ticket_response(payload))
                elif candidate_id == "aliyun_cmapi00073741":
                    entry["mapped_train_count"] = len(map_chengshu_response(payload))
                entry["response_keys"] = sorted(payload.keys())
        results.append(entry)
    serialized = json.dumps(results, ensure_ascii=False)
    if appcode in serialized:
        raise LiveVerificationBlocked("redaction failed: AppCode appeared in verification output")
    if calls == 0:
        return {
            "provider": candidate_id,
            "status": "BLOCKED",
            "requests_made": 0,
            "paid_quota_consumed": 0,
            "verified": False,
            "obstacles": ["所有路线均被跳过：/stops 的 train_no 文档自相矛盾，需人工指定车次后再验证"],
            "results": results,
        }
    return {
        "provider": candidate_id,
        "status": "COMPLETED",
        "requests_made": calls,
        "paid_quota_consumed": "unknown (authenticated live calls consume account quota)",
        "verified": True,
        "note": "live 验证结果仅代表当次查询；应只保存在本地未提交产物中。",
        "results": results,
    }


def verify_live(
    provider: str,
    routes: list[dict[str, Any]] | None = None,
    env: dict[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    routes = routes if routes is not None else load_routes()
    if provider == "jisuapi_official":
        return verify_live_jisu(routes, env=env, opener=opener)
    return verify_live_aliyun(provider, routes, env=env, opener=opener)
