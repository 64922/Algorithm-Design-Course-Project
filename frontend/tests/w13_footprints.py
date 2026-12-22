from __future__ import annotations

import sys
import tempfile
from datetime import timedelta
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import select
from streaming_mock import _mock_openai, _running_service

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for path in (BACKEND, BACKEND / "tests"):
    sys.path.insert(0, str(path))

from app.core.config import Settings
from app.ticketing.change_schemas import PrepareChangeInput, TicketReplacement
from app.ticketing.models import Ticket
from app.ticketing.refund_schemas import PrepareRefundInput
from app.ticketing.schemas import TicketSnapshot
from app.ticketing.service import (
    confirm_booking,
    confirm_change,
    confirm_refund,
    prepare_change,
    prepare_refund,
)
from app.trips.service import mark_trip_saved
from w10_ticketing_support import NOW, create_conversation, make_quote
from w12_change_support import build_change_env, pick_replacement


def seed(database_url: str) -> None:
    settings = Settings(_env_file=None, database_url=database_url)
    round_trip = build_change_env(settings)
    transfer = build_change_env(settings, mode="transfer", passenger_count=1)
    try:
        # 第二单的返程与首单返程重复。两单的旧去程均不会计为已乘坐。
        duplicate, _ = make_quote(round_trip.ticketing)
        duplicate_order = confirm_booking(round_trip.database, duplicate.operation_id, now=NOW).order
        assert duplicate_order is not None
        for order, targets in (
            (round_trip.order, [round_trip.order.tickets[1].ticket_id]),
            (duplicate_order, [t.ticket_id for t in duplicate_order.tickets if t.segment_position == 1]),
        ):
            conversation = create_conversation(round_trip.database)
            with round_trip.database.session() as session:
                refund = prepare_refund(
                    session,
                    PrepareRefundInput(order_id=order.order_id, ticket_ids=targets),
                    conversation_id=conversation, now=NOW,
                )
            assert confirm_refund(round_trip.database, refund.operation_id, now=NOW).succeeded

        target = round_trip.order.tickets[0].ticket_id
        candidate, seat, _, _ = pick_replacement(round_trip.database, target)
        conversation = create_conversation(round_trip.database)
        with round_trip.database.session() as session:
            change = prepare_change(
                session,
                PrepareChangeInput(
                    order_id=round_trip.order.order_id, ticket_ids=[target],
                    replacements=[
                        TicketReplacement(ticket_id=target, candidate_id=candidate, seat_type=seat)
                    ],
                ),
                conversation_id=conversation, now=NOW,
            )
        assert confirm_change(round_trip.database, change.operation_id, now=NOW).succeeded

        partial, _ = make_quote(transfer.ticketing)
        partial_order = confirm_booking(transfer.database, partial.operation_id, now=NOW).order
        assert partial_order is not None
        shifted_partial = {
            partial_order.tickets[0].ticket_id: timedelta(days=1),
            partial_order.tickets[1].ticket_id: timedelta(days=28),
        }

        # 两张区间票在不同日期到达，以覆盖订单仅部分完成的情况。
        with round_trip.database.session() as session:
            for row in session.scalars(select(Ticket).where(Ticket.id.in_(shifted_partial))):
                snapshot = TicketSnapshot.model_validate(row.snapshot)
                delta = shifted_partial[row.id]
                row.snapshot = snapshot.model_copy(update={
                    "departure_at": snapshot.departure_at + delta,
                    "arrival_at": snapshot.arrival_at + delta,
                }).model_dump(mode="json")
            for plan in (round_trip.ticketing.plan, transfer.ticketing.plan):
                mark_trip_saved(session, plan.id, expected_revision=plan.revision, now=NOW)
    finally:
        round_trip.close()
        transfer.close()


def verify(clock_file: Path) -> None:
    clock_file.write_text(NOW.isoformat(), encoding="utf-8")
    with (
        _mock_openai() as (model_url, _),
        _running_service(clock_file.parent, model_url, seed=seed, clock_file=clock_file) as (base, _, _),
        httpx.Client(base_url=base, trust_env=False) as api,
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch(channel="msedge")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
        page.set_default_timeout(15000)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base)
        page.route("**/api/orders", lambda route: route.fulfill(status=503), times=1)
        page.get_by_title("我的行程", exact=True).click()
        plan = next(
            item for item in api.get("/api/trips").json()["items"]
            if item["title"] == "武汉至上海往返"
        )
        plan_card = page.locator(".trCard").filter(has_text=plan["title"])
        expect(plan_card).to_contain_text("票务状态待确认")
        plan_card.get_by_role("button", name="管理").click()
        expect(page.get_by_role("dialog")).to_contain_text("复制行程")
        page.get_by_role("dialog").get_by_role("button", name="关闭").click()
        order_warning = page.get_by_role("alert").filter(has_text="订单状态加载失败")
        order_warning.get_by_role("button", name="重试").click()
        expect(order_warning).to_have_count(0)
        expect(plan_card).to_contain_text("待出发")
        cards = page.locator(".trCard")

        def check_footprints() -> list[str]:
            stats = page.locator(".trStats b")
            expect(stats.nth(1)).to_have_text("5 次")
            expect(stats.nth(0)).to_have_text("3 座")
            expect(page.locator(".trPath")).to_have_count(5)
            expect(page.get_by_role("img", name="中国旅行足迹示意图")).to_be_visible()
            routes = page.locator(".trJourneys button")
            expect(routes).to_have_count(5)
            expect(routes.filter(has_text="北京 → 武汉")).to_have_count(2)
            expect(routes.filter(has_text="武汉 → 上海")).to_have_count(2)
            expect(routes.filter(has_text="上海 → 武汉")).to_have_count(1)
            assert stats.nth(2).inner_text().split()[0].replace(",", "") == "4170"
            routes.first.click()
            expect(routes.first).to_have_attribute("aria-pressed", "true")
            expect(page.locator(".trPath[stroke='#ed7a20']")).to_have_count(1)
            expect(page.locator(".trPath[opacity='0.18']")).to_have_count(4)
            return stats.all_inner_texts()

        page.get_by_role("button", name="旅行足迹").click()
        expect(page.get_by_role("heading", name="还没有已完成的旅行")).to_be_visible()
        page.get_by_role("button", name="返回行程计划").click()
        expect(plan_card).to_contain_text("待出发")
        # 服务端由交易发生日跨到乘车后，行程页仍持有进入时的日期。
        completed_clock = clock_file.with_suffix(".next")
        completed_clock.write_text((NOW + timedelta(days=20)).isoformat(), encoding="utf-8")
        completed_clock.replace(clock_file)
        page.route(
            "**/api/orders/*", lambda route: route.fulfill(status=503), times=1,
        )
        page.get_by_role("button", name="旅行足迹").click()
        expect(page.get_by_role("alert")).to_contain_text("旅行足迹加载失败")
        page.get_by_role("button", name="重试").click()
        stats_before = check_footprints()
        order_ids = [
            item["order_id"] for item in api.get(
                "/api/orders", params={"trip_id": plan["id"]},
            ).json()["items"]
        ]
        before = {key: api.get(f"/api/orders/{key}").json() for key in order_ids}
        page.get_by_role("button", name="行程计划").click()
        expect(plan_card).to_contain_text("已结束")
        page.locator(".trFilters").get_by_role("button", name="已结束").click()
        expect(cards).to_have_count(1)
        expect(cards.first).to_contain_text(plan["title"])
        cards.first.get_by_role("button", name="管理").click()
        dialog = page.get_by_role("dialog")
        dialog.get_by_role("button", name="重命名").click()
        dialog.get_by_role("textbox").fill("已完成的往返")
        page.route("**/api/orders", lambda route: route.fulfill(status=422), times=1)
        dialog.get_by_role("button", name="保存名称").click()
        expect(dialog).to_have_count(0)
        renamed = cards.filter(has_text="已完成的往返")
        expect(renamed).to_contain_text("票务状态待确认")
        order_warning.get_by_role("button", name="重试").click()
        expect(renamed).to_contain_text("已结束")
        renamed.get_by_role("button", name="管理").click()
        dialog.get_by_role("button", name="复制行程").click()
        dialog.get_by_role("button", name="确认复制").click()
        expect(dialog).to_have_count(0)
        expect(cards.filter(has_text="已完成的往返 · 副本")).to_contain_text("规划中")
        original = cards.filter(has_text="已完成的往返").filter(
            has_not_text="副本",
        )
        original.get_by_role("button", name="管理").click()
        dialog.get_by_role("button", name="删除行程").click()
        dialog.get_by_role("button", name="确认删除").click()
        expect(dialog).to_have_count(0)
        expect(original).to_have_count(0)
        page.get_by_role("button", name="旅行足迹").click()
        assert check_footprints() == stats_before
        for key, original_order in before.items():
            assert api.get(f"/api/orders/{key}").json() == {
                **original_order, "trip_id": None,
            }
        assert not errors, errors
        browser.close()
        print("W13 footprints OK")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="railmind-w13-") as temp:
        verify(Path(temp) / "clock.txt")
