"""已认证 live 验证脚手架：捕获 HTTP/网络/JSON 错误并脱敏，不抛原始异常。"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .core import (
    UA,
    check_passenger_fit,
    load_candidates,
    load_routes,
    redact_headers,
    redact_text,
    redact_url,
    resolve_env,
)
from .mappers import (
    classify_aliyun_gateway,
    classify_jisu_response,
    error_info,
    extract_jisu_ticket_items,
    map_chengshu_response,
    map_jisu_line_response,
    map_jisu_ticket_response,
)

MAX_RESPONSE_BYTES = 2_000_000
MAPPED_ALIYUN_CANDIDATES = frozenset({"aliyun_cmapi011240", "aliyun_cmapi00073741"})


class LiveVerificationBlocked(RuntimeError):
    pass


def _build_url(url: str, params: dict[str, Any] | None) -> str:
    if not params:
        return url
    return url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)


def _redacted(info: dict[str, Any]) -> dict[str, Any]:
    return {**info, "message": redact_text(str(info.get("message", "")))}


def _network_classification(message: str) -> dict[str, Any]:
    lower = message.lower()
    category = "TIMEOUT" if "timed out" in lower or "timeout" in lower else "NETWORK_ERROR"
    return error_info(category, True, None, message)


def _read_body(resp: Any) -> str:
    raw = resp.read(MAX_RESPONSE_BYTES)
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw or "")


def _request(
    open_fn: Callable[..., Any],
    req: urllib.request.Request,
    timeout: float,
) -> dict[str, Any]:
    """执行一次请求并返回结构化响应；HTTP/网络/超时错误全部转换为结果字段。"""
    try:
        with open_fn(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            headers = (
                dict(resp.headers.items())
                if getattr(resp, "headers", None) is not None
                else {}
            )
            body = _read_body(resp)
        return {"http_status": status, "headers": headers, "body": body, "network_error": None}
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = _read_body(exc)
        except Exception:
            body = ""
        headers = dict(exc.headers.items()) if exc.headers is not None else {}
        return {"http_status": exc.code, "headers": headers, "body": body, "network_error": None}
    except Exception as exc:
        reason = getattr(exc, "reason", exc)
        message = redact_text(f"{type(reason).__name__}: {reason}")
        return {"http_status": None, "headers": {}, "body": "", "network_error": message}


def _response_fields(response: dict[str, Any]) -> dict[str, Any]:
    return {
        "http_status": response["http_status"],
        "response_headers": redact_headers(response["headers"]),
        "response_body_snippet": redact_text(response["body"])[:500],
    }


def _classify(
    platform: str,
    response: dict[str, Any],
) -> dict[str, Any]:
    if response["network_error"] is not None:
        return _network_classification(response["network_error"])
    if platform == "jisuapi":
        info = classify_jisu_response(response["http_status"], response["body"])
    else:
        info = classify_aliyun_gateway(
            response["http_status"], response["headers"], response["body"]
        )
    return _redacted(info)


def _parse_json_object(body: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    try:
        payload = json.loads(body) if body else None
    except (ValueError, TypeError):
        return None, _redacted(
            error_info("MALFORMED_RESPONSE", False, None, "response is not valid JSON")
        )
    if not isinstance(payload, dict):
        return None, _redacted(
            error_info("MALFORMED_RESPONSE", False, None, "response JSON is not an object")
        )
    return payload, None


def _malformed_detail(exc: Exception) -> dict[str, Any]:
    message = redact_text(f"{type(exc).__name__}: {exc}")
    return error_info("MALFORMED_RESPONSE", False, None, message)


def _blocked_jisu() -> dict[str, Any]:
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
        "note": (
            "未编造连通性或实时数据；如要继续，请由用户自行注册/申请并把凭据放入本地 .env，"
            "再显式运行 live 验证。"
        ),
    }


def _blocked_aliyun(provider: str) -> dict[str, Any]:
    result = _blocked_jisu()
    result["provider"] = provider
    result["obstacles"] = [
        "缺少凭据：未设置环境变量 RAILWAY_ALIYUN_APPCODE / ALIYUN_APPCODE / "
        "ALIBABA_CLOUD_APPCODE",
        "未登录阿里云账号、未开通/购买对应云市场商品，无法取得 AppCode",
    ]
    result["note"] = (
        "未编造连通性或实时数据；如要继续，请由用户自行开通并把 AppCode 放入本地 .env 后显式运行。"
    )
    return result


def verify_live_jisu(
    routes: list[dict[str, Any]],
    env: dict[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
    timeout: float = 15.0,
    env_file: Path | None = None,
) -> dict[str, Any]:
    """极速数据已认证验证。

    缺少凭据返回 BLOCKED 且发出 0 个请求；有凭据时逐路线调用 /train/ticket，
    有车次号时再调用 /train/line。仅当所有已尝试调用分类为 OK 且映射出可用数据时
    verified 为 True；status=COMPLETED 只表示验证流程已完成，需同时检查 verified。
    """
    source = resolve_env(env, env_file)
    appkey = (
        source.get("RAILWAY_JISU_APPKEY")
        or source.get("JISU_API_KEY")
        or source.get("JISU_APPKEY")
    )
    if not appkey:
        return _blocked_jisu()
    if not routes:
        blocked = _blocked_jisu()
        blocked["obstacles"] = ["未选择可验证路线"]
        return blocked

    open_fn = opener or urllib.request.urlopen
    results: list[dict[str, Any]] = []
    calls = 0
    issues: list[str] = []
    for route in routes:
        params = {
            "appkey": appkey,
            "start": route["origin"],
            "end": route["destination"],
            "date": route["date"],
        }
        url = _build_url("https://api.jisuapi.com/train/ticket", params)
        req = urllib.request.Request(url, headers={"User-Agent": UA}, method="GET")
        calls += 1
        response = _request(open_fn, req, timeout)
        classification = _classify("jisuapi", response)
        entry: dict[str, Any] = {
            "route_id": route["id"],
            "endpoint": "/train/ticket",
            "request_url": redact_url(url),
            **_response_fields(response),
            "classification": classification,
            "train_count": 0,
            "sample": None,
            "status": "FAILED",
            "verification_issues": [],
        }
        route_issues: list[str] = []
        if classification["category"] == "OK":
            payload, malformed = _parse_json_object(response["body"])
            if malformed is not None:
                classification = malformed
                entry["classification"] = classification
            else:
                assert payload is not None
                raw_list = extract_jisu_ticket_items(payload)
                try:
                    mapped = map_jisu_ticket_response(payload)
                except Exception as exc:
                    mapped = []
                    classification = _malformed_detail(exc)
                    entry["classification"] = classification
                entry["train_count"] = len(mapped)
                if classification["category"] != "OK":
                    pass
                elif not mapped:
                    route_issues.append("ticket returned no mapped trains")
                else:
                    first_raw = raw_list[0] if raw_list and isinstance(raw_list[0], dict) else {}
                    sample = {**mapped[0], "availability_verified_live": True}
                    passenger_count = route["passenger_count"]
                    passenger_checks = {}
                    for seat_name, seat in sample["seat_classes"].items():
                        if seat["availability"]["status"] != "UNKNOWN":
                            passenger_checks[seat_name] = check_passenger_fit(
                                seat["availability"], passenger_count
                            )
                    entry["sample"] = {
                        "raw_field_names": sorted(first_raw.keys()),
                        "mapped_first_train": sample,
                        "passenger_count": passenger_count,
                        "passenger_fit_by_seat": passenger_checks,
                        "station_codes_present_in_raw": all(
                            k in first_raw for k in ("stationcode", "endstationcode")
                        ),
                    }
                    trainno = first_raw.get("trainno")
                    if trainno:
                        line_url = _build_url(
                            "https://api.jisuapi.com/train/line",
                            {"appkey": appkey, "trainno": trainno, "date": route["date"]},
                        )
                        line_req = urllib.request.Request(
                            line_url, headers={"User-Agent": UA}, method="GET"
                        )
                        calls += 1
                        line_response = _request(open_fn, line_req, timeout)
                        line_classification = _classify("jisuapi", line_response)
                        stops_check: dict[str, Any] = {
                            "train_no": trainno,
                            "request_url": redact_url(line_url),
                            **_response_fields(line_response),
                            "classification": line_classification,
                            "stop_count": 0,
                        }
                        entry["stops_check"] = stops_check
                        if line_classification["category"] == "OK":
                            line_payload, line_malformed = _parse_json_object(
                                line_response["body"]
                            )
                            if line_malformed is not None:
                                stops_check["classification"] = line_malformed
                            else:
                                assert line_payload is not None
                                try:
                                    line_mapped = map_jisu_line_response(line_payload)
                                    line_stops = line_mapped["stops"]
                                    stops_check["stop_count"] = len(line_stops)
                                    stops_check["stops"] = [
                                        {
                                            "sequence": stop["sequence"],
                                            "station": stop["station"],
                                            "day": stop["day"],
                                            "arrival_time": stop["arrival_time"],
                                            "departure_time": stop["departure_time"],
                                        }
                                        for stop in line_stops
                                    ]
                                except Exception as exc:
                                    stops_check["classification"] = _malformed_detail(exc)
                        line_category = stops_check["classification"]["category"]
                        if line_category != "OK":
                            route_issues.append(f"line {line_category}")
                        elif stops_check["stop_count"] <= 0:
                            route_issues.append("line returned no stops")
        if entry["classification"]["category"] != "OK":
            route_issues.insert(0, f"ticket {entry['classification']['category']}")
        entry["verification_issues"] = route_issues
        entry["status"] = "OK" if not route_issues else "FAILED"
        if route_issues:
            issues.extend(f"{route['id']}: {issue}" for issue in route_issues)
        results.append(entry)

    verified = calls > 0 and not issues
    result: dict[str, Any] = {
        "provider": "jisuapi_official",
        "status": "COMPLETED",
        "requests_made": calls,
        "paid_quota_consumed": "unknown (authenticated live calls consume account quota)",
        "verified": verified,
        "note": "live 验证结果仅代表当次查询；应只保存在本地未提交产物中。",
        "results": results,
    }
    if not verified:
        result["verification_issues"] = issues
    if appkey in json.dumps(result, ensure_ascii=False):
        raise LiveVerificationBlocked(
            "redaction failed: credential appeared in verification output"
        )
    return result


def _aliyun_route_params(candidate_id: str, route: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """返回 (参数, 是否 POST Body)；仅使用商品页文档化参数。"""
    origin, dest, date = route["origin"], route["destination"], route["date"]
    if candidate_id == "aliyun_cmapi00071761":
        return {
            "search_type": "1",
            "departure_station": origin,
            "arrival_station": dest,
            "date": date,
        }, False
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
    env_file: Path | None = None,
) -> dict[str, Any]:
    """阿里云市场候选的已认证验证（每个路线仅调用 1 次主接口）。"""
    candidates = {c["id"]: c for c in load_candidates()}
    if candidate_id not in candidates:
        raise ValueError(f"unknown candidate {candidate_id}")
    source = resolve_env(env, env_file)
    appcode = (
        source.get("RAILWAY_ALIYUN_APPCODE")
        or source.get("ALIYUN_APPCODE")
        or source.get("ALIBABA_CLOUD_APPCODE")
    )
    if not appcode:
        return _blocked_aliyun(candidate_id)
    open_fn = opener or urllib.request.urlopen
    candidate = candidates[candidate_id]
    endpoint = candidate["endpoints"][0]
    results: list[dict[str, Any]] = []
    calls = 0
    issues: list[str] = []
    for route in routes:
        params, is_body = _aliyun_route_params(candidate_id, route)
        if candidate_id == "aliyun_cmapi00076579":
            # /stops 需要明确 train_no，未指定时不发请求避免浪费额度
            results.append(
                {
                    "route_id": route["id"],
                    "status": "SKIPPED",
                    "reason": (
                        "/stops 的 train_no 字段文档自相矛盾（参数表标必填、说明称可选），"
                        "live 验证前需人工指定车次"
                    ),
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
        response = _request(open_fn, req, timeout)
        classification = _classify("aliyun", response)
        entry: dict[str, Any] = {
            "route_id": route["id"],
            "endpoint": endpoint["url"],
            "method": method,
            "request_url": redact_url(url),
            **_response_fields(response),
            "classification": classification,
            "mapped_train_count": 0,
            "status": "FAILED",
            "verification_issues": [],
        }
        json_ok = False
        if classification["category"] == "OK":
            payload, malformed = _parse_json_object(response["body"])
            if malformed is not None:
                classification = malformed
                entry["classification"] = classification
            else:
                assert payload is not None
                json_ok = True
                entry["response_keys"] = sorted(payload.keys())
                if candidate_id in MAPPED_ALIYUN_CANDIDATES:
                    try:
                        if candidate_id == "aliyun_cmapi011240":
                            entry["mapped_train_count"] = len(map_jisu_ticket_response(payload))
                        else:
                            entry["mapped_train_count"] = len(map_chengshu_response(payload))
                    except Exception as exc:
                        classification = _malformed_detail(exc)
                        entry["classification"] = classification
        route_issues: list[str] = []
        category = entry["classification"]["category"]
        if category != "OK":
            route_issues.append(f"request {category}")
        elif not json_ok:
            route_issues.append("response is not a JSON object")
        elif candidate_id in MAPPED_ALIYUN_CANDIDATES and entry["mapped_train_count"] <= 0:
            route_issues.append("no mapped trains")
        elif candidate_id not in MAPPED_ALIYUN_CANDIDATES and not entry.get("response_keys"):
            route_issues.append("response has no usable fields")
        entry["verification_issues"] = route_issues
        entry["status"] = "OK" if not route_issues else "FAILED"
        if route_issues:
            issues.extend(f"{route['id']}: {issue}" for issue in route_issues)
        results.append(entry)
    if calls == 0:
        return {
            "provider": candidate_id,
            "status": "BLOCKED",
            "requests_made": 0,
            "paid_quota_consumed": 0,
            "verified": False,
            "obstacles": [
                "所有路线均被跳过：/stops 的 train_no 文档自相矛盾，需人工指定车次后再验证"
            ],
            "results": results,
        }
    verified = not issues
    result = {
        "provider": candidate_id,
        "status": "COMPLETED",
        "requests_made": calls,
        "paid_quota_consumed": "unknown (authenticated live calls consume account quota)",
        "verified": verified,
        "note": "live 验证结果仅代表当次查询；应只保存在本地未提交产物中。",
        "results": results,
    }
    if not verified:
        result["verification_issues"] = issues
    if appcode in json.dumps(result, ensure_ascii=False):
        raise LiveVerificationBlocked("redaction failed: AppCode appeared in verification output")
    return result


def verify_live(
    provider: str,
    routes: list[dict[str, Any]] | None = None,
    env: dict[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
    env_file: Path | None = None,
) -> dict[str, Any]:
    routes = routes if routes is not None else load_routes()
    if provider == "jisuapi_official":
        return verify_live_jisu(routes, env=env, opener=opener, env_file=env_file)
    return verify_live_aliyun(provider, routes, env=env, opener=opener, env_file=env_file)
