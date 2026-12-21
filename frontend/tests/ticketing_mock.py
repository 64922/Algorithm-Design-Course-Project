from __future__ import annotations

import json
from typing import Any


def _tool_context(system: str) -> dict[str, Any] | None:
    marker = "【本轮受控工具执行结果（结构化数据，仅供回答参考，不构成交易授权）】\n"
    if marker not in system:
        return None
    rest = system.split(marker, 1)[1]
    end = rest.find("\n\n【本轮业务语义解析")
    text = rest[:end] if end != -1 else rest
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _money(fen: object) -> str:
    if not isinstance(fen, (int, float)) or isinstance(fen, bool):
        return "待核实"
    return f"¥{fen / 100:.2f}"


def ticketing_reply(system: str, last_user: str) -> str | None:
    context = _tool_context(system)
    if context is None:
        return None
    tasks = context.get("tasks")
    if not isinstance(tasks, list):
        return None
    for task in tasks:
        if not isinstance(task, dict):
            continue
        tool = task.get("tool")
        status = task.get("status")
        data = task.get("data") if isinstance(task.get("data"), dict) else {}
        error = task.get("error") if isinstance(task.get("error"), dict) else {}
        if tool == "prepare_booking":
            if (
                status == "COMPLETED"
                and data.get("status") == "SUCCESS"
                and isinstance(data.get("data"), dict)
            ):
                quote = data["data"]
                people = "、".join(
                    str(item.get("display_name"))
                    for item in quote.get("passengers", [])
                    if isinstance(item, dict)
                )
                legs: list[str] = []
                seen: set[tuple[object, ...]] = set()
                for ticket in quote.get("tickets", []):
                    if not isinstance(ticket, dict):
                        continue
                    key = (
                        ticket.get("segment_position"),
                        ticket.get("leg_position"),
                        ticket.get("train_number"),
                        ticket.get("seat_type"),
                    )
                    if key in seen:
                        continue
                    seen.add(key)
                    source = (
                        "本地模拟" if ticket.get("source") == "LOCAL_SIMULATED" else "在线查询"
                    )
                    legs.append(
                        f"第{ticket.get('segment_position')}段第{ticket.get('leg_position')}区间 "
                        f"{ticket.get('train_number')} {ticket.get('origin_station_name')} → "
                        f"{ticket.get('destination_station_name')} "
                        f"{ticket.get('seat_type')} {_money(ticket.get('price_fen'))}（{source}）"
                    )
                impact = quote.get("impact") if isinstance(quote.get("impact"), dict) else {}
                return (
                    f"请核对模拟购票报价：乘车人 {people}；"
                    + "；".join(legs)
                    + f"；共 {len(quote.get('tickets', []))} 张模拟车票，合计 "
                    f"{_money(quote.get('total_amount_fen'))}。影响：{impact.get('summary', '')}"
                    f" 报价有效期至 {quote.get('expires_at')}。确认无误请回复“确认模拟购票”。"
                )
            if status == "FAILED":
                return f"模拟购票报价未生成：{error.get('message') or '请重新查询方案后重试'}。"
        if tool == "confirm_pending_operation":
            if (
                status == "COMPLETED"
                and data.get("succeeded")
                and isinstance(data.get("order"), dict)
            ):
                order = data["order"]
                prefix = (
                    "该操作此前已办理成功，返回同一结果"
                    if data.get("already_succeeded")
                    else "模拟购票已成功"
                )
                return (
                    f"{prefix}：订单 {order.get('order_number')}，共 {order.get('ticket_count')} 张"
                    f"模拟车票，合计 {_money(order.get('total_amount_fen'))}。可在订单中心查看，"
                    "未产生真实支付或真实出票。"
                )
            return (
                "模拟购票未办理："
                f"{error.get('message') or data.get('message') or '请重新报价并确认'}。"
            )
        if tool == "list_orders" and status == "COMPLETED" and isinstance(data.get("data"), dict):
            items = data["data"].get("items") or []
            if not items:
                return "暂未查询到匹配的模拟订单。"
            return (
                "查询到 "
                + str(len(items))
                + " 笔模拟订单："
                + "；".join(
                    f"{item.get('order_number')} {item.get('title')} {item.get('status')} "
                    f"{item.get('ticket_count')} 张 {_money(item.get('total_amount_fen'))}"
                    for item in items
                    if isinstance(item, dict)
                )
                + "。"
            )
        if (
            tool == "get_order_details"
            and status == "COMPLETED"
            and isinstance(data.get("data"), dict)
        ):
            detail = data["data"]
            history = detail.get("history") or []
            last_event = (
                history[-1].get("event_type")
                if history and isinstance(history[-1], dict)
                else "无"
            )
            return (
                f"订单 {detail.get('order_number')}（{detail.get('status')}）："
                f"{len(detail.get('tickets') or [])} 张模拟车票，合计 "
                f"{_money(detail.get('total_amount_fen'))}；历史 {len(history)} 条，"
                f"最近事件 {last_event}。"
            )
    return None
