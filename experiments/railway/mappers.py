"""极速数据/诚数字段映射与错误分类。"""
from __future__ import annotations

import json
from typing import Any

from .core import (
    parse_availability_text,
    parse_duration_minutes,
    parse_int_or_none,
    parse_price_fen,
)

# ---------------------------------------------------------------------------
# 极速数据字段映射
# ---------------------------------------------------------------------------

JISU_SEAT_CLASSES: dict[str, dict[str, list[str]]] = {
    "商务座": {"price": ["pricesw"], "availability": ["numsw"]},
    "特等座": {"price": ["pricetd"], "availability": ["numtd"]},
    "一等座": {"price": ["priceyd"], "availability": ["numyd"]},
    "二等座": {"price": ["priceed"], "availability": ["numed"]},
    "软座": {"price": ["pricerz"], "availability": ["numrz"]},
    "硬座": {"price": ["priceyz"], "availability": ["numyz"]},
    "高级软卧": {"price": ["pricegr1", "pricegr2"], "availability": ["numgr", "numgr1", "numgr2"]},
    "软卧": {"price": ["pricerw1", "pricerw2"], "availability": ["numrw", "numrw1", "numrw2"]},
    "硬卧": {
        "price": ["priceyw1", "priceyw2", "priceyw3"],
        "availability": ["numyw", "numyw1", "numyw2", "numyw3"],
    },
    "动卧": {"price": ["pricedw"], "availability": ["numdw"]},
    "高级动卧": {"price": ["pricedw1"], "availability": ["numdw1"]},
    "无座": {"price": ["pricewz"], "availability": ["numwz"]},
    "其他": {"price": ["priceqt"], "availability": ["numqt"]},
}


def _map_jisu_seat_classes(
    record: dict[str, Any],
    with_availability: bool,
) -> dict[str, dict[str, Any]]:
    seats: dict[str, dict[str, Any]] = {}
    for class_name, fields in JISU_SEAT_CLASSES.items():
        price_fields = fields["price"]
        avail_fields = fields["availability"] if with_availability else []
        present = any(f in record for f in price_fields + avail_fields)
        if not present:
            continue
        price_variants: dict[str, int | None] = {}
        for f in price_fields:
            if f in record:
                price_variants[f] = parse_price_fen(record.get(f))
        valid_prices = [p for p in price_variants.values() if p is not None]
        primary_price = min(valid_prices) if valid_prices else None
        avail_variants: dict[str, dict[str, Any]] = {}
        for f in avail_fields:
            if f in record:
                avail_variants[f] = parse_availability_text(record.get(f))
        primary_avail_field = next((f for f in avail_fields if f in record), None)
        if primary_avail_field is not None:
            availability = avail_variants[primary_avail_field]
        else:
            availability = {"status": "UNKNOWN", "available": None, "remaining": None, "raw": None}
        seats[class_name] = {
            "price_fen": primary_price,
            "price_variants_fen": price_variants or None,
            "availability": availability,
            "availability_variants": avail_variants or None,
        }
    return seats


def map_jisu_ticket_record(record: dict[str, Any]) -> dict[str, Any]:
    """极速数据 /train/ticket 单条车次 -> RailMind 标准化候选字段。"""
    return {
        "provider": "jisuapi",
        "train_no": record.get("trainno"),
        "train_type": record.get("type"),
        "departure_station": record.get("station"),
        "arrival_station": record.get("endstation"),
        "origin_station": record.get("departstation"),
        "terminal_station": record.get("terminalstation"),
        "departure_station_code": record.get("stationcode") or None,
        "arrival_station_code": record.get("endstationcode") or None,
        "origin_station_code": record.get("departstationcode") or None,
        "terminal_station_code": record.get("terminalstationcode") or None,
        "departure_time": record.get("departuretime"),
        "arrival_time": record.get("arrivaltime"),
        "duration_minutes": parse_duration_minutes(record.get("costtime")),
        "day": record.get("day"),
        "distance_km": parse_int_or_none(record.get("distance")),
        "sequence_no": parse_int_or_none(record.get("sequenceno")),
        "is_terminal": parse_int_or_none(record.get("isend")),
        "start_date": record.get("startdate"),
        "seat_classes": _map_jisu_seat_classes(record, with_availability=True),
        "availability_verified_live": False,
    }


def extract_jisu_ticket_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """兼容官方文档示例的 result[] 与真实接口的 result.list[] 两种形态。"""
    result = payload.get("result")
    items: Any = result
    if isinstance(result, dict):
        items = result.get("list")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def map_jisu_ticket_response(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [map_jisu_ticket_record(item) for item in extract_jisu_ticket_items(payload)]


def map_jisu_station2s_record(record: dict[str, Any]) -> dict[str, Any]:
    """极速数据 /train/station2s 单条结果（无余票、无站码）。"""
    return {
        "provider": "jisuapi",
        "train_no": record.get("trainno"),
        "train_type": record.get("type"),
        "departure_station": record.get("station"),
        "arrival_station": record.get("endstation"),
        "departure_time": record.get("departuretime"),
        "arrival_time": record.get("arrivaltime"),
        "duration_minutes": parse_duration_minutes(record.get("costtime")),
        "distance_km": parse_int_or_none(record.get("distance")),
        "sequence_no": parse_int_or_none(record.get("sequenceno")),
        "is_terminal": parse_int_or_none(record.get("isend")),
        "day": record.get("day"),
        "seat_classes": _map_jisu_seat_classes(record, with_availability=False),
        "availability_verified_live": False,
    }


def map_jisu_line_response(payload: dict[str, Any]) -> dict[str, Any]:
    """极速数据 /train/line -> 有序经停站列表。"""
    result = payload.get("result") or {}
    raw_stops = result.get("list") if isinstance(result, dict) else None
    stops: list[dict[str, Any]] = []
    for item in sorted(raw_stops or [], key=lambda x: parse_int_or_none(x.get("sequenceno")) or 0):
        if not isinstance(item, dict):
            continue
        arrival = item.get("arrivaltime")
        stops.append(
            {
                "sequence": parse_int_or_none(item.get("sequenceno")),
                "station": item.get("station"),
                "day": parse_int_or_none(item.get("day")),
                "arrival_time": None if arrival in (None, "", "-") else arrival,
                "departure_time": (
                    None
                    if item.get("departuretime") in (None, "", "-")
                    else item.get("departuretime")
                ),
                "stop_minutes": parse_int_or_none(item.get("stoptime")),
                "travel_minutes": parse_duration_minutes(item.get("costtime")),
                "distance_km": parse_int_or_none(item.get("distance")),
                "is_end": parse_int_or_none(item.get("isend")),
                "seat_classes": _map_jisu_seat_classes(item, with_availability=False),
            }
        )
    return {
        "provider": "jisuapi",
        "train_no": result.get("trainno") if isinstance(result, dict) else None,
        "train_type": result.get("type") if isinstance(result, dict) else None,
        "stops": stops,
    }


# ---------------------------------------------------------------------------
# 阿里云市场（诚数）字段映射
# ---------------------------------------------------------------------------

CHENGSHU_SEAT_CLASSES = {
    "yz": "硬座",
    "wz": "无座",
    "rw": "软卧",
    "ze": "二等座",
    "swz": "商务座",
    "yw": "硬卧",
    "zy": "一等座",
}


def map_chengshu_ticket_item(item: dict[str, Any]) -> dict[str, Any]:
    """诚数 /v3/train_ticket/query data.detail[] 单条 -> 标准化字段。

    余票仅有“有/无/--”，没有具体张数；调用方必须用 check_passenger_fit()
    将 >=2 人的“有”视为 UNKNOWN。
    """
    seats: dict[str, dict[str, Any]] = {}
    for code, label in CHENGSHU_SEAT_CLASSES.items():
        obj = item.get(code)
        if not isinstance(obj, dict):
            continue
        availability = parse_availability_text(obj.get("num"))
        size = obj.get("size") if isinstance(obj.get("size"), dict) else None
        seats[label] = {
            "price_fen": parse_price_fen(obj.get("price")),
            "availability": availability,
            "sleeping_price_variants_fen": (
                {k: parse_price_fen(v) for k, v in size.items()} if size else None
            ),
        }
    return {
        "provider": "aliyun_cmapi00073741",
        "train_no": item.get("trainno"),
        "train_type": item.get("type"),
        "departure_station": item.get("departstation"),
        "arrival_station": item.get("endstation"),
        "origin_station": item.get("station"),
        "terminal_station": item.get("terminalstation"),
        "departure_station_code": item.get("departstation_code") or None,
        "terminal_station_code": item.get("terminalstation_code") or None,
        "departure_time": item.get("departuretime"),
        "arrival_time": item.get("arrivaltime"),
        "duration_minutes": parse_duration_minutes(item.get("costtime")),
        "sequence_no": parse_int_or_none(item.get("sequenceno")),
        "train_uuid": item.get("trainno_uuid"),
        "is_start": item.get("is_start"),
        "is_end": item.get("is_end"),
        "seat_classes": seats,
        "availability_verified_live": False,
    }


def map_chengshu_response(payload: dict[str, Any]) -> list[dict[str, Any]]:
    data = payload.get("data") or {}
    detail = data.get("detail") if isinstance(data, dict) else None
    if isinstance(detail, dict):
        detail = [detail]
    if not isinstance(detail, list):
        return []
    return [map_chengshu_ticket_item(item) for item in detail if isinstance(item, dict)]


# ---------------------------------------------------------------------------
# 错误分类
# ---------------------------------------------------------------------------

JISU_ERROR_MAP = {
    "101": ("AUTH_MISSING", False, "APPKEY为空或不存在"),
    "102": ("AUTH_EXPIRED", False, "APPKEY已过期"),
    "103": ("PERMISSION_DENIED", False, "APPKEY无请求此数据权限"),
    "104": ("QUOTA_EXHAUSTED", False, "请求超过次数限制"),
    "105": ("IP_BLOCKED", False, "IP被禁止"),
    "106": ("RATE_LIMITED", True, "IP请求超过限制"),
    "107": ("MAINTENANCE", False, "接口维护中"),
    "108": ("DISABLED", False, "接口已停用"),
    "201": ("INVALID_PARAMS", False, "车次为空"),
    "202": ("INVALID_PARAMS", False, "始发站或到达站为空"),
    "203": ("NO_DATA", False, "没有信息"),
}


def _classify_http_fallback(http_status: int | None) -> dict[str, Any]:
    if http_status == 429:
        return error_info("RATE_LIMITED", True, str(http_status), "HTTP 429")
    if http_status in (401, 403):
        return error_info("PERMISSION_DENIED", False, str(http_status), f"HTTP {http_status}")
    if http_status is not None and 400 <= http_status < 500:
        return error_info("CLIENT_ERROR", False, str(http_status), f"HTTP {http_status}")
    if http_status is not None and http_status >= 500:
        return error_info("SERVER_ERROR", True, str(http_status), f"HTTP {http_status}")
    return error_info("UNKNOWN", False, None, "unclassified response")


def error_info(category: str, retryable: bool, code: str | None, message: str) -> dict[str, Any]:
    return {"category": category, "retryable": retryable, "code": code, "message": message}


def classify_jisu_response(http_status: int | None, body_text: str) -> dict[str, Any]:
    """极速数据：HTTP 200 也可能业务失败（status != 0）。"""
    try:
        payload = json.loads(body_text) if body_text else None
    except (ValueError, TypeError):
        payload = None
    if isinstance(payload, dict):
        status = str(payload.get("status", "")).strip()
        msg = str(payload.get("msg", ""))
        if status in {"0", "200"} or (payload.get("status") == 0):
            return error_info("OK", False, None, msg or "ok")
        if status in JISU_ERROR_MAP:
            category, retryable, default_msg = JISU_ERROR_MAP[status]
            return error_info(category, retryable, status, msg or default_msg)
        if http_status is not None and http_status != 200:
            return _classify_http_fallback(http_status)
        return error_info("UNKNOWN", False, status or None, msg or "unknown business status")
    if http_status is not None and http_status != 200:
        return _classify_http_fallback(http_status)
    return error_info("MALFORMED_RESPONSE", False, None, "response is not valid JSON object")


def classify_aliyun_gateway(
    http_status: int | None,
    headers: dict[str, str] | None,
    body_text: str,
) -> dict[str, Any]:
    """阿里云市场网关 + 商品业务错误分类。

    未认证探测返回 HTTP 400、Content-Type: application/oct-stream、
    X-Ca-Error-Code: A400MA、X-Ca-Error-Message: Need authorization...
    """
    hdrs = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    err_code = hdrs.get("x-ca-error-code")
    msg = hdrs.get("x-ca-error-message") or ""
    text = f"{msg} {body_text or ''}"
    lower = text.lower()

    if (err_code and err_code.upper() == "A400MA") or "need authorization" in lower:
        return error_info("AUTH_MISSING", False, err_code or "A400MA", msg or "Need authorization")
    if "invalid appcode" in lower:
        return error_info(
            "AUTH_INVALID", False, err_code or "INVALID_APPCODE", msg or "Invalid AppCode"
        )
    if "invalid appkey" in lower:
        return error_info(
            "AUTH_INVALID", False, err_code or "INVALID_APPKEY", msg or "Invalid AppKey"
        )
    if "empty signature" in lower:
        return error_info(
            "AUTH_INVALID", False, err_code or "EMPTY_SIGNATURE", msg or "Empty Signature"
        )
    if "quota exhausted" in lower:
        return error_info(
            "QUOTA_EXHAUSTED", False, err_code or "QUOTA_EXHAUSTED", msg or "Quota Exhausted"
        )
    if "quota expired" in lower:
        return error_info(
            "QUOTA_EXPIRED", False, err_code or "QUOTA_EXPIRED", msg or "Quota Expired"
        )
    if "unauthorized" in lower:
        return error_info(
            "PERMISSION_DENIED", False, err_code or "UNAUTHORIZED", msg or "Unauthorized"
        )
    if "请求过于频繁" in text or "609" in text:
        return error_info("RATE_LIMITED", True, err_code or "609", msg or "请求过于频繁")
    if "调用超限" in text or "606" in text:
        return error_info("RATE_LIMITED", True, err_code or "606", msg or "调用超限")
    if "系统维护" in text:
        return error_info("MAINTENANCE", False, err_code or "500", msg or "系统维护")
    if "请求超时" in text or "610" in text:
        return error_info("TIMEOUT", True, err_code or "610", msg or "请求超时")
    if "参数错误" in text or "400-" in text:
        return error_info("INVALID_PARAMS", False, err_code or "400", msg or "参数错误")
    if "无数据" in text and "有数据" not in text:
        return error_info("NO_DATA", False, err_code, msg or "查询成功，无数据")
    if "有数据" in text:
        return error_info("OK", False, err_code, msg or "查询成功，有数据")
    if http_status == 200:
        return error_info("OK", False, err_code, msg or "ok")
    return _classify_http_fallback(http_status)


def classify_business_result(text: str) -> dict[str, Any]:
    """诚数 data.result/description 文本 -> 错误分类。"""
    return classify_aliyun_gateway(200, {}, text)

