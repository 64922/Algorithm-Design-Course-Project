from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from knowledge_test_support import insert_historical_document, seed_fixed_knowledge

from app.rag import service as knowledge_service

FIXED_CATEGORIES = [
    "购票服务",
    "退票与改签",
    "优惠与特殊票种",
    "行李与物品",
    "进站与乘车",
    "特殊运输情况",
]


@pytest.fixture
def knowledge_client(api_app) -> Iterator[TestClient]:
    seed_fixed_knowledge(api_app.state.database)
    with TestClient(api_app) as client:
        yield client


def _assert_error(response, status: int, code: str, message_part: str | None = None) -> None:
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert set(error) == {"code", "message", "retryable", "request_id"}
    assert error["code"] == code
    assert error["message"]
    assert any("\u4e00" <= char <= "\u9fff" for char in error["message"])
    assert error["retryable"] is False
    assert error["request_id"]
    if message_part is not None:
        assert message_part in error["message"]


def _find_item(items: list[dict[str, object]], title: str) -> dict[str, object]:
    return next(item for item in items if item["title"] == title)


def test_list_knowledge_returns_fixed_categories_and_current_documents(
    knowledge_client: TestClient,
) -> None:
    response = knowledge_client.get("/api/knowledge")
    assert response.status_code == 200
    body = response.json()
    assert [item["name"] for item in body["categories"]] == FIXED_CATEGORIES
    counts = {
        item["name"]: (item["document_count"], item["available_count"])
        for item in body["categories"]
    }
    assert counts == {
        "购票服务": (1, 1),
        "退票与改签": (2, 2),
        "优惠与特殊票种": (1, 1),
        "行李与物品": (2, 1),
        "进站与乘车": (1, 1),
        "特殊运输情况": (1, 1),
    }
    assert body["total"] == 8
    assert len(body["items"]) == 8
    item_keys = {
        "id",
        "title",
        "publisher",
        "category",
        "scope",
        "version",
        "source_url",
        "effective_at",
        "expires_at",
        "verified_at",
        "keywords",
        "available",
        "unavailable_reason",
    }
    for item in body["items"]:
        assert set(item) == item_keys
        assert "chunks" not in item and "content" not in item

    ticket_type = _find_item(body["items"], "车票的种类")
    assert ticket_type["available"] is True
    assert ticket_type["unavailable_reason"] is None
    assert ticket_type["effective_at"] is None
    assert ticket_type["expires_at"] is None
    assert ticket_type["verified_at"] == "2026-12-20"
    assert "联程车票" in ticket_type["keywords"]
    assert ticket_type["source_url"] == "https://kyfw.12306.cn/otn/gonggao/ticketType.html"

    regulation = _find_item(body["items"], "铁路旅客运输规程")
    assert regulation["version"] == "2026-06-01"
    assert regulation["effective_at"] == "2026-06-01"
    assert regulation["expires_at"] is None
    assert regulation["verified_at"] == "2026-12-20"
    assert regulation["publisher"] == "中国国家铁路集团有限公司"

    disabled = _find_item(body["items"], "铁路旅客禁止、限制携带和托运物品目录")
    assert disabled["available"] is False
    assert disabled["unavailable_reason"]
    assert disabled["verified_at"] is None
    assert disabled["effective_at"] == "2022-07-01"
    assert disabled["expires_at"] is None
    assert disabled["publisher"] == "国家铁路局、公安部"


def test_list_knowledge_category_and_chinese_search(
    knowledge_client: TestClient,
) -> None:
    by_category = knowledge_client.get(
        "/api/knowledge", params={"category": "退票与改签"}
    )
    assert by_category.status_code == 200
    body = by_category.json()
    assert body["total"] == 2
    assert {item["title"] for item in body["items"]} == {"改签", "售票窗口退票"}
    assert [item["name"] for item in body["categories"]] == FIXED_CATEGORIES

    unknown_category = knowledge_client.get("/api/knowledge", params={"category": "不存在"})
    assert unknown_category.status_code == 200
    unknown_body = unknown_category.json()
    assert unknown_body["items"] == [] and unknown_body["total"] == 0
    assert [item["name"] for item in unknown_body["categories"]] == FIXED_CATEGORIES

    by_keyword = knowledge_client.get("/api/knowledge", params={"q": "优惠资质核验"})
    assert by_keyword.status_code == 200
    assert by_keyword.json()["total"] == 1
    assert by_keyword.json()["items"][0]["title"] == "学生"

    by_chunk = knowledge_client.get("/api/knowledge", params={"q": "第五十条"})
    assert by_chunk.status_code == 200
    assert [item["title"] for item in by_chunk.json()["items"]] == ["铁路旅客运输规程"]

    by_section = knowledge_client.get("/api/knowledge", params={"q": "不办理退票"})
    assert by_section.status_code == 200
    assert {item["title"] for item in by_section.json()["items"]} == {
        "售票窗口退票",
        "铁路旅客运输规程",
    }

    unavailable_hit = knowledge_client.get("/api/knowledge", params={"q": "禁限带目录"})
    assert unavailable_hit.status_code == 200
    hit_items = unavailable_hit.json()["items"]
    assert len(hit_items) == 1
    assert hit_items[0]["title"] == "铁路旅客禁止、限制携带和托运物品目录"
    assert hit_items[0]["available"] is False
    assert hit_items[0]["unavailable_reason"]

    empty = knowledge_client.get("/api/knowledge", params={"q": "外星旅行"})
    assert empty.status_code == 200
    assert empty.json()["items"] == [] and empty.json()["total"] == 0

    category_and_q = knowledge_client.get(
        "/api/knowledge", params={"category": "退票与改签", "q": "学生优惠"}
    )
    assert category_and_q.status_code == 200
    assert category_and_q.json()["items"] == []


def test_detail_returns_chunks_parent_links_cross_refs_and_metadata(
    knowledge_client: TestClient,
) -> None:
    items = knowledge_client.get("/api/knowledge").json()["items"]
    regulation_id = _find_item(items, "铁路旅客运输规程")["id"]
    response = knowledge_client.get(f"/api/knowledge/{regulation_id}")
    assert response.status_code == 200
    detail = response.json()
    assert detail["id"] == regulation_id
    assert detail["available"] is True
    assert detail["unavailable_reason"] is None
    assert detail["source_url"] == "https://kyfw.12306.cn/otn/gonggao/saleTicketMeans.html"
    assert detail["version"] == "2026-06-01"
    assert detail["keywords"]
    assert len(detail["versions"]) == 1
    assert detail["versions"][0]["id"] == regulation_id
    assert detail["versions"][0]["available"] is True

    chunks = detail["chunks"]
    assert len(chunks) == 16
    assert [chunk["position"] for chunk in chunks] == list(range(1, 17))
    required_keys = {"id", "parent_id", "section", "position", "location", "content", "related_ids"}
    assert all(set(chunk) == required_keys for chunk in chunks)
    assert all(chunk["location"] for chunk in chunks)
    parent = next(
        chunk for chunk in chunks if "第五十条" in chunk["section"] and "项" not in chunk["section"]
    )
    assert parent["parent_id"] is None
    assert "不收退票费" in parent["content"]
    children = [chunk for chunk in chunks if chunk["parent_id"] == parent["id"]]
    assert len(children) == 4
    assert [child["position"] for child in children] == [6, 7, 8, 9]
    third = next(chunk for chunk in chunks if "第三十三条" in chunk["section"])
    assert third["related_ids"] == [parent["id"]]
    assert "第五十条" in third["content"]
    article_45 = next(chunk for chunk in chunks if "第四十五条" in chunk["section"])
    article_46 = next(chunk for chunk in chunks if "第四十六条" in chunk["section"])
    article_51 = next(chunk for chunk in chunks if "第五十一条" in chunk["section"])
    assert article_51["related_ids"] == [article_45["id"], article_46["id"]]
    article_92 = next(chunk for chunk in chunks if "第九十二条" in chunk["section"])
    assert article_92["related_ids"] == [parent["id"]]

    student_id = _find_item(items, "学生")["id"]
    student = knowledge_client.get(f"/api/knowledge/{student_id}").json()
    assert student["effective_at"] is None and student["expires_at"] is None
    assert student["verified_at"] == "2026-12-20"
    assert len(student["chunks"]) == 17
    assert "新生如何通过线上购买学生票" in student["chunks"][0]["content"]
    assert student["chunks"][0]["location"]


def test_unavailable_document_and_history_version_reading(
    knowledge_client: TestClient, api_app
) -> None:
    client = knowledge_client
    items = client.get("/api/knowledge").json()["items"]
    disabled_id = _find_item(items, "铁路旅客禁止、限制携带和托运物品目录")["id"]
    disabled = client.get(f"/api/knowledge/{disabled_id}")
    assert disabled.status_code == 200
    disabled_body = disabled.json()
    assert disabled_body["available"] is False
    assert disabled_body["unavailable_reason"]
    assert disabled_body["chunks"] == []
    assert len(disabled_body["versions"]) == 1
    assert disabled_body["versions"][0]["available"] is False

    student_item = _find_item(items, "学生")
    historical_id, _ = insert_historical_document(
        api_app.state.database,
        source_url=str(student_item["source_url"]),
        version="2025-06-01",
        title="学生",
        effective_at="2025-06-01",
        expires_at="2025-12-31",
        verified_at="2026-12-20",
        content="历史版本原文：学生票每学年可购买四次单程学生优惠票。",
    )
    listed = client.get("/api/knowledge").json()
    assert listed["total"] == 8
    assert _find_item(listed["items"], "学生")["id"] == student_item["id"]
    assert _find_item(listed["items"], "学生")["version"] == "2026-12-20"

    current = client.get(f"/api/knowledge/{student_item['id']}").json()
    assert [item["version"] for item in current["versions"]] == ["2026-12-20", "2025-06-01"]
    old_version = next(item for item in current["versions"] if item["version"] == "2025-06-01")
    assert old_version["id"] == str(historical_id)
    assert old_version["available"] is False
    assert "已失效" in old_version["unavailable_reason"]

    by_version = client.get(
        f"/api/knowledge/{student_item['id']}", params={"version": "2025-06-01"}
    )
    assert by_version.status_code == 200
    historical = by_version.json()
    assert historical["id"] == str(historical_id)
    assert historical["version"] == "2025-06-01"
    assert historical["available"] is False
    assert "已失效" in historical["unavailable_reason"]
    assert [chunk["content"] for chunk in historical["chunks"]] == [
        "历史版本原文：学生票每学年可购买四次单程学生优惠票。"
    ]

    missing_version = client.get(
        f"/api/knowledge/{student_item['id']}", params={"version": "不存在"}
    )
    _assert_error(missing_version, 404, "NOT_FOUND", "指定版本的知识文档不存在")


def test_detail_errors_and_unverified_document_never_exposes_content(
    knowledge_client: TestClient, api_app
) -> None:
    client = knowledge_client
    invalid = client.get("/api/knowledge/not-a-uuid", headers={"X-Request-ID": "req-knowledge"})
    _assert_error(invalid, 422, "VALIDATION_ERROR", "请求参数不合法")
    assert invalid.json()["error"]["request_id"] == "req-knowledge"

    missing = client.get(f"/api/knowledge/{uuid.uuid4()}", headers={"X-Request-ID": "req-missing"})
    _assert_error(missing, 404, "NOT_FOUND", "知识文档不存在")
    assert missing.json()["error"]["request_id"] == "req-missing"

    unverified_id, _ = insert_historical_document(
        api_app.state.database,
        source_url="https://example.test/unverified",
        version="v1",
        title="未核验文档",
        effective_at=None,
        expires_at=None,
        verified_at=None,
        content="未核验正文不应返回",
    )
    unverified = client.get(f"/api/knowledge/{unverified_id}")
    assert unverified.status_code == 200
    body = unverified.json()
    assert body["available"] is False
    assert "人工核验" in body["unavailable_reason"]
    assert body["chunks"] == []
    assert "未核验正文不应返回" not in unverified.text

    listed = client.get("/api/knowledge", params={"q": "未核验正文"}).json()
    assert listed["items"] == []


def test_representative_version_and_shanghai_business_date_rules(
    knowledge_client: TestClient, api_app
) -> None:
    database = api_app.state.database
    source = "https://example.test/multi-version"
    available_id, _ = insert_historical_document(
        database,
        source_url=source,
        version="2025-01-01",
        title="多版本测试",
        effective_at="2025-01-01",
        expires_at=None,
        verified_at="2026-12-20",
    )
    expired_id, _ = insert_historical_document(
        database,
        source_url=source,
        version="2026-01-01",
        title="多版本测试",
        effective_at="2025-01-01",
        expires_at="2025-12-31",
        verified_at="2026-12-20",
    )
    future_id, _ = insert_historical_document(
        database,
        source_url=source,
        version="2027-01-01",
        title="多版本测试",
        effective_at="2027-01-01",
        expires_at=None,
        verified_at="2026-12-20",
    )
    assert future_id != expired_id

    with database.session() as session:
        now = datetime(2026, 12, 20, 4, 0, tzinfo=UTC)
        listed = knowledge_service.list_knowledge(
            session, category="优惠与特殊票种", now=now
        )
        matched = [item for item in listed.items if item.source_url == source]
        assert len(matched) == 1
        assert matched[0].id == available_id
        assert matched[0].available is True

        detail = knowledge_service.get_knowledge(session, future_id, now=now)
        assert detail.available is False
        assert "尚未生效" in (detail.unavailable_reason or "")

    only_expired = "https://example.test/only-expired"
    older_expired, _ = insert_historical_document(
        database,
        source_url=only_expired,
        version="2025-01-01",
        title="仅过期版本",
        effective_at="2025-01-01",
        expires_at="2025-06-30",
        verified_at="2026-12-20",
    )
    newer_expired, _ = insert_historical_document(
        database,
        source_url=only_expired,
        version="2026-01-01",
        title="仅过期版本",
        effective_at="2025-01-01",
        expires_at="2025-12-31",
        verified_at="2026-12-20",
    )
    assert older_expired != newer_expired
    with database.session() as session:
        listed = knowledge_service.list_knowledge(session)
        matched = [item for item in listed.items if item.source_url == only_expired]
        assert len(matched) == 1
        assert matched[0].version == "2026-01-01"
        assert matched[0].available is False
        assert "已失效" in (matched[0].unavailable_reason or "")

    boundary_source = "https://example.test/date-boundary"
    boundary_id, _ = insert_historical_document(
        database,
        source_url=boundary_source,
        version="2026-12-20",
        title="日期边界",
        effective_at="2026-12-20",
        expires_at="2026-12-20",
        verified_at="2026-12-20",
    )
    with database.session() as session:
        shanghai_start = datetime(2026, 12, 19, 16, 30, tzinfo=UTC)
        before_day = datetime(2026, 12, 19, 15, 59, tzinfo=UTC)
        assert knowledge_service.get_knowledge(
            session, boundary_id, now=shanghai_start
        ).available is True
        early = knowledge_service.get_knowledge(session, boundary_id, now=before_day)
        assert early.available is False
        assert "尚未生效" in (early.unavailable_reason or "")
        assert len(early.chunks) == 1
