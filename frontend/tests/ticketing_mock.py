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


def _change_fee_breakdown(change_fee: object, difference_fee: object) -> str:
    if (
        not isinstance(change_fee, (int, float))
        or isinstance(change_fee, bool)
        or not isinstance(difference_fee, (int, float))
        or isinstance(difference_fee, bool)
    ):
        return "改签手续费 待核实 + 差额退票费 待核实"
    return f"改签手续费 {_money(change_fee)} + 差额退票费 {_money(difference_fee)}"


def _change_difference_rule_text(version: object, source: object) -> str:
    if not isinstance(version, str) or not version:
        return "差额退票费规则未使用"
    if isinstance(source, str) and source:
        return f"差额退票费规则版本 {version}（{source}）"
    return f"差额退票费规则版本 {version}"


def _change_settlement_text(fen: object) -> str:
    if not isinstance(fen, (int, float)) or isinstance(fen, bool):
        return "待核实"
    if fen > 0:
        return f"应补 ¥{fen / 100:.2f}"
    if fen < 0:
        return f"应退 ¥{-fen / 100:.2f}"
    return "无需补退 ¥0.00"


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
        if tool == "estimate_fee":
            if (
                status == "COMPLETED"
                and data.get("status") == "SUCCESS"
                and isinstance(data.get("data"), dict)
            ):
                estimate = data["data"]
                if estimate.get("action") == "CHANGE":
                    change_lines = []
                    for item in estimate.get("items", []):
                        if not isinstance(item, dict):
                            continue
                        change_lines.append(
                            f"{item.get('passenger_name')} 原票 {item.get('train_number')} "
                            f"{_money(item.get('price_fen'))} → 新票 "
                            f"{item.get('new_train_number') or '待核实'} "
                            f"{_money(item.get('new_price_fen'))}，手续费 "
                            f"{'待核实' if item.get('fee_fen') is None else _money(item.get('fee_fen'))}，"
                            f"结算 {_change_settlement_text(item.get('settlement_fen'))}"
                            + (
                                f"（{item.get('message') or item.get('reason_code')}）"
                                if item.get('reason_code')
                                else ""
                            )
                        )
                    impact = (
                        estimate.get("change_impact")
                        if isinstance(estimate.get("change_impact"), dict)
                        else {}
                    )
                    return (
                        "改签试算（只读，未办理改签）："
                        + "；".join(change_lines)
                        + f"；合计手续费 "
                        f"{'待核实' if estimate.get('total_fee_fen') is None else _money(estimate.get('total_fee_fen'))}，"
                        f"价差 {'待核实' if estimate.get('total_price_difference_fen') is None else _money(estimate.get('total_price_difference_fen'))}，"
                        f"结算 {_change_settlement_text(estimate.get('total_settlement_fen'))}。"
                        f"规则版本 {estimate.get('fee_rule_version') or '未核验/不可用'}。"
                        f"影响：{impact.get('summary', '待核实')}。"
                        if change_lines
                        else "改签试算未得到确定金额，条件、费率或替代车次不完整，不办理改签。"
                    )
                lines = []
                for item in estimate.get("items", []):
                    if not isinstance(item, dict):
                        continue
                    fee = item.get("fee_fen")
                    refund = item.get("refund_amount_fen")
                    fee_text = _money(fee) if fee is not None else "待核实"
                    refund_text = _money(refund) if refund is not None else "待核实"
                    reason = item.get("message") or item.get("reason_code") or ""
                    lines.append(
                        f"{item.get('passenger_name')} 第{item.get('segment_position')}段/"
                        f"区间{item.get('leg_position')} 手续费 {fee_text} 应退 {refund_text}"
                        + (f"（{reason}）" if reason and fee is None else "")
                    )
                impact = estimate.get("impact") if isinstance(estimate.get("impact"), dict) else {}
                total_fee = estimate.get("total_fee_fen")
                total_refund = estimate.get("total_refund_fen")
                return (
                    "退票试算（只读，未办理退票）："
                    + "；".join(lines)
                    + f"；合计手续费 {'待核实' if total_fee is None else _money(total_fee)}，"
                    f"应退 {'待核实' if total_refund is None else _money(total_refund)}。"
                    f"规则版本 {estimate.get('fee_rule_version') or '未核验/不可用'}。"
                    f"影响：{impact.get('summary', '待核实')}。"
                    if lines
                    else "退票试算未得到确定金额，条件或费率不完整，不办理退票。"
                )
            return f"退票试算未完成：{error.get('message') or '请稍后重试'}。"
        if tool == "prepare_refund":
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
                items = []
                for item in quote.get("refund_items", []):
                    if not isinstance(item, dict):
                        continue
                    items.append(
                        f"{item.get('passenger_name')} 第{item.get('segment_position')}段/"
                        f"区间{item.get('leg_position')} 手续费 {_money(item.get('fee_fen'))} "
                        f"应退 {_money(item.get('refund_amount_fen'))}"
                    )
                impact = quote.get("refund_impact") if isinstance(quote.get("refund_impact"), dict) else {}
                return (
                    f"请核对模拟退票报价：乘车人 {people}；"
                    + "；".join(items)
                    + f"；共 {len(quote.get('tickets', []))} 张模拟车票，手续费合计 "
                    f"{_money(quote.get('fee_fen'))}，应退 {_money(quote.get('total_amount_fen'))}。"
                    f"规则版本 {quote.get('fee_rule_version')}。影响：{impact.get('summary', '')}"
                    f" 报价有效期至 {quote.get('expires_at')}。确认无误请回复“确认退票”。"
                )
            if status in {"FAILED", "CONFLICT", "UNAVAILABLE"}:
                return f"模拟退票报价未生成：{error.get('message') or '请核对票据与规则后重试'}。"
        if tool == "prepare_change":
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
                items = []
                for item in quote.get("change_items", []):
                    if not isinstance(item, dict):
                        continue
                    items.append(
                        f"{item.get('passenger_name')} 原票 {item.get('train_number')} "
                        f"→ 新票 {item.get('new_train_number')} "
                        f"手续费 {_money(item.get('fee_fen'))} 结算 "
                        f"{_change_settlement_text(item.get('settlement_fen'))}"
                    )
                impact = (
                    quote.get("change_impact")
                    if isinstance(quote.get("change_impact"), dict)
                    else {}
                )
                return (
                    f"请核对模拟改签报价：乘车人 {people}；"
                    + "；".join(items)
                    + f"；手续费合计 {_money(quote.get('fee_fen'))}，"
                    f"价差 {'待核实' if quote.get('difference_fen') is None else _money(quote.get('difference_fen'))}，"
                    f"结算 {_change_settlement_text(quote.get('difference_fen'))}。"
                    f"规则版本 {quote.get('fee_rule_version')}。影响：{impact.get('summary', '')}"
                    f" 报价有效期至 {quote.get('expires_at')}。确认无误请回复“确认改签”。"
                )
            if status in {"FAILED", "CONFLICT", "UNAVAILABLE"}:
                return f"模拟改签报价未生成：{error.get('message') or '请核对票据、替代车次与规则后重试'}。"
        if tool == "confirm_pending_operation":
            if (
                status == "COMPLETED"
                and data.get("succeeded")
                and isinstance(data.get("order"), dict)
            ):
                order = data["order"]
                refund_success = order.get("status") in {"PARTIALLY_REFUNDED", "REFUNDED"}
                change_success = any(
                    isinstance(ticket, dict) and ticket.get("status") == "CHANGED"
                    for ticket in order.get("tickets", [])
                )
                prefix = (
                    "该操作此前已办理成功，返回同一结果"
                    if data.get("already_succeeded")
                    else (
                        "模拟退票已成功"
                        if refund_success
                        else "模拟改签已成功"
                        if change_success
                        else "模拟购票已成功"
                    )
                )
                if refund_success:
                    return (
                        f"{prefix}：订单 {order.get('order_number')} 当前状态 {order.get('status')}，"
                        f"共 {order.get('ticket_count')} 张有效票；历史 "
                        f"{len(order.get('history') or [])} 条，包含模拟退票记录。"
                        "可在订单中心查看，未产生真实退款。"
                    )
                if change_success:
                    return (
                        f"{prefix}：订单 {order.get('order_number')} 当前状态 {order.get('status')}，"
                        f"共 {order.get('ticket_count')} 张有效票；历史 "
                        f"{len(order.get('history') or [])} 条，包含模拟改签记录。"
                        "原票已转为已改签并生成关联新票，可在订单中心核对，未产生真实支付。"
                    )
                return (
                    f"{prefix}：订单 {order.get('order_number')}，共 {order.get('ticket_count')} 张"
                    f"模拟车票，合计 {_money(order.get('total_amount_fen'))}。可在订单中心查看，"
                    "未产生真实支付或真实出票。"
                )
            message = (
                error.get("message")
                or data.get("message")
                or "请重新报价并确认"
            )
            prefix = (
                "模拟退票未办理"
                if "退票" in str(message)
                else "模拟改签未办理"
                if "改签" in str(message)
                else "模拟购票未办理"
            )
            return f"{prefix}：{message}。"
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
