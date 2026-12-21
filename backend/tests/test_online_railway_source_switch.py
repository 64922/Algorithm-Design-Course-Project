"""W08 #14：在线/模拟来源切换授权、故障待确认、拒绝保留、同意重跑与脱敏集成测试。"""

from __future__ import annotations

import logging
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient
from online_railway_support import (
    FAKE_APPKEY,
    FIXED_NOW,
    RecordingTransport,
    make_client,
    make_online_settings,
    ticket_live_payload,
)
from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    wait_for_run,
)
from tools_api_support import app_with_tools, tool_context_payload

from app.agent.railway_source_stage import (
    detect_source_decision,
    resolve_effective_source,
)
from app.agent.tool_registry import create_tool_registry
from app.conversation import service as conversation_service
from app.core.capabilities import evaluate_capabilities
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.main import create_app
from app.railway.enums import DataSource


def _state(client, conversation_id: str) -> dict:
    response = client.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["state"])


def _registry_factory(online_settings: Settings, client):
    def factory(database):
        return create_tool_registry(
            database,
            clock=lambda: FIXED_NOW,
            settings=online_settings,
            online_client=client,
        )

    return factory


def test_config_accepts_jisu_appkey_alias_and_validates_bounds(monkeypatch) -> None:
    monkeypatch.setenv("RAILWAY_JISU_APPKEY", "jisu-secret-value")
    monkeypatch.setenv("RAILWAY_TIMEOUT_SECONDS", "3.5")
    monkeypatch.setenv("RAILWAY_JISU_BASE_URL", "https://jisu.example.test/")
    settings = Settings(_env_file=None)
    assert settings.railway_api_key is not None
    assert settings.railway_api_key.get_secret_value() == "jisu-secret-value"
    assert settings.railway_timeout_seconds == 3.5
    assert settings.railway_jisu_base_url == "https://jisu.example.test"
    assert "jisu-secret-value" not in repr(settings)
    assert "jisu-secret-value" not in str(settings)
    monkeypatch.delenv("RAILWAY_JISU_APPKEY")
    monkeypatch.setenv("RAILWAY_API_KEY", "legacy-secret")
    monkeypatch.setenv("RAILWAY_TIMEOUT_SECONDS", "8")
    legacy = Settings(_env_file=None)
    assert legacy.railway_api_key is not None
    assert legacy.railway_api_key.get_secret_value() == "legacy-secret"
    # .env 中常见空占位值不应遮蔽其他非空别名。
    monkeypatch.setenv("RAILWAY_API_KEY", "")
    monkeypatch.setenv("RAILWAY_JISU_APPKEY", "jisu-from-env")
    resolved = Settings(_env_file=None)
    assert resolved.railway_api_key is not None
    assert resolved.railway_api_key.get_secret_value() == "jisu-from-env"
    assert "jisu-from-env" not in str(resolved)
    monkeypatch.setenv("RAILWAY_API_KEY", "legacy-secret")
    monkeypatch.setenv("RAILWAY_JISU_APPKEY", "")
    legacy_wins = Settings(_env_file=None)
    assert legacy_wins.railway_api_key is not None
    assert legacy_wins.railway_api_key.get_secret_value() == "legacy-secret"
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Settings(_env_file=None, railway_timeout_seconds=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, railway_jisu_base_url="ftp://bad")


def test_health_reports_online_railway_from_jisu_appkey_without_leaking_key(
    tmp_path, database_url: str, monkeypatch
) -> None:
    settings = make_online_settings(tmp_path, database_url)
    upgrade_database(settings.database_url)
    app = create_app(settings)
    try:
        with TestClient(app) as test:
            response = test.get("/api/health")
    finally:
        app.state.database.dispose()
    assert response.status_code == 200
    body = response.json()
    assert body["capabilities"]["railway_query"] == {
        "available": True,
        "reason": None,
    }
    assert FAKE_APPKEY not in response.text

    no_key = make_online_settings(
        tmp_path / "nokey", database_url, railway_api_key=None
    )
    capabilities = evaluate_capabilities(no_key)
    assert capabilities["railway_query"].available is False
    assert capabilities["railway_query"].reason == "未配置 RAILWAY_API_KEY"
    assert resolve_effective_source({}, online_configured=False) is DataSource.LOCAL_SIMULATED
    assert resolve_effective_source({}, online_configured=True) is DataSource.ONLINE_JISU
    assert (
        resolve_effective_source(
            {"railway_source": {"mode": "SIMULATED"}}, online_configured=True
        )
        is DataSource.LOCAL_SIMULATED
    )


def test_detect_source_decision_respects_negation_and_explicit_consent() -> None:
    for text in (
        "同意切换",
        "同意，切换到本地模拟数据",
        "可以，用模拟数据",
        "改用本地模拟吧",
        "用模拟数据",
    ):
        assert detect_source_decision(text) == "AGREE", text
    for text in (
        "切换到在线",
        "改用在线",
        "换成在线查询",
    ):
        assert detect_source_decision(text) != "AGREE", text
    for text in (
        "不同意",
        "拒绝切换",
        "不用切换，继续在线",
        "不切换",
        "不要模拟数据",
        "继续在线",
        "保留在线",
        "不用模拟",
        "不要模拟",
        "暂时不切换",
    ):
        assert detect_source_decision(text) == "REFUSE", text
    for text in ("重试", "重试一次", "再试一次", "重新查询"):
        assert detect_source_decision(text) == "RETRY", text
    # 仅说“同意”未明确切换本地模拟，不能误判为同意模拟。
    assert detect_source_decision("同意") is None
    assert detect_source_decision("武汉到上海") is None


def test_online_success_via_messages_marks_online_source_and_no_secret_leak(
    settings, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    online_settings = make_online_settings(
        settings.sqlite_path.parent, settings.database_url
    )
    transport = RecordingTransport(
        lambda request: httpx.Response(200, json=ticket_live_payload())
    )
    client = make_client(transport)
    model = ControlledModel(chunks=["已查询在线车次"])
    with caplog.at_level(logging.DEBUG):
        with app_with_tools(
            online_settings,
            model,
            registry_factory=_registry_factory(online_settings, client),
        ) as (database, _registry, _app, api):
            conversation_id = create_conversation(api)
            posted = post_message(api, conversation_id, "查询武汉到上海车次")
            run = wait_for_run(api, posted["run_id"])
            assert run["status"] == "COMPLETED"
            state = _state(api, conversation_id)
            messages = api.get(
                f"/api/conversations/{conversation_id}/messages"
            ).json()["items"]
            events_text = api.get(f"/api/runs/{posted['run_id']}/events").text
            assert "railway_source" not in state["focus"]

    assert state["focus"].get("railway_source") is None
    system = model.calls[0][0].content
    payload = tool_context_payload(system)
    data = payload["tasks"][0]["data"]["data"]
    assert payload["tasks"][0]["status"] == "COMPLETED"
    assert data["source"] == "ONLINE_JISU"
    assert data["items"][0]["train_number"] == "G2368"
    assert data["items"][0]["source"] == "ONLINE_JISU"
    assert data["items"][0]["origin_station"]["station_code"] == "HKN"
    assert data["queried_at"] == "2026-12-20T02:00:00Z"
    assert len(transport.requests) == 1
    request = transport.requests[0]
    assert request.method == "GET"
    assert request.url.path == "/train/ticket"
    for text in (
        system,
        events_text,
        str(messages),
        str(state),
        caplog.text,
    ):
        assert FAKE_APPKEY not in text
        assert "Traceback" not in text


def test_failure_sets_pending_switch_keeps_old_results_and_refusal_stays_online(
    settings, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    online_settings = make_online_settings(
        settings.sqlite_path.parent, settings.database_url
    )
    mode = {"fail": False}
    calls = {"ticket": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["ticket"] += 1
        if mode["fail"]:
            raise httpx.ReadTimeout(f"secret {FAKE_APPKEY} detail")
        return httpx.Response(200, json=ticket_live_payload())

    transport = RecordingTransport(handler)
    client = make_client(transport)
    model = ControlledModel(
        answers=[["已查询在线车次"], ["在线失败，请选择重试或切换"], ["保持在线"]]
    )
    with caplog.at_level(logging.DEBUG):
        with app_with_tools(
            online_settings,
            model,
            registry_factory=_registry_factory(online_settings, client),
        ) as (database, _registry, app, api):
            conversation_id = create_conversation(api)
            first = post_message(
                api, conversation_id, "查询武汉到上海车次", client_message_id="m1"
            )
            assert wait_for_run(api, first["run_id"])["status"] == "COMPLETED"
            before = _state(api, conversation_id)
            collections_before = before["focus"]["session_memory"]["display_collections"]
            assert len(collections_before) == 1
            assert collections_before[0]["source"] == "ONLINE_JISU"

            mode["fail"] = True
            second = post_message(
                api, conversation_id, "查询武汉到上海车次", client_message_id="m2"
            )
            run = wait_for_run(api, second["run_id"])
            assert run["status"] == "COMPLETED"
            state = _state(api, conversation_id)
            after_failure = state["focus"]["railway_source"]
            assert after_failure["mode"] == "ONLINE"
            assert after_failure["pending_switch"] is True
            assert after_failure["last_error_code"] == "RAILWAY_TIMEOUT"
            assert after_failure["last_error_category"] == "TIMEOUT"
            assert after_failure["failed_query"]["tool"] == "search_trains"
            assert after_failure["failed_query"]["origin"] == "武汉"
            assert after_failure["failed_query"]["destination"] == "上海"
            assert after_failure["failed_query"]["departure_date"] == "2026-12-20"
            assert after_failure["failed_query"]["passenger_count"] == 1
            assert isinstance(after_failure["updated_at"], str)
            # 旧结果保留不覆盖；在线失败不返回模拟数据。
            collections_after = state["focus"]["session_memory"]["display_collections"]
            assert collections_after == collections_before
            system = model.calls[1][0].content
            assert "在线铁路查询失败" in system
            assert "本地模拟" in system and "同意" in system
            assert '"source":"LOCAL_SIMULATED"' not in system
            assert FAKE_APPKEY not in system and "secret " not in system

            third = post_message(
                api, conversation_id, "不用切换，继续在线", client_message_id="m3"
            )
            run3 = wait_for_run(api, third["run_id"])
            assert run3["status"] == "COMPLETED"
            state3 = _state(api, conversation_id)
            assert state3["focus"]["railway_source"]["mode"] == "ONLINE"
            assert state3["focus"]["railway_source"]["pending_switch"] is False
            assert "failed_query" not in state3["focus"]["railway_source"]
            assert (
                state3["focus"]["session_memory"]["display_collections"]
                == collections_before
            )
            assert len(app.state.run_manager.tool_executions(uuid.UUID(third["run_id"]))) == 0
            # 拒绝轮不执行模拟查询，也不重新请求在线。
            assert calls["ticket"] == 2
            assert len(transport.requests) == 2
            assert "保持在线" in model.calls[2][0].content
            assert FAKE_APPKEY not in caplog.text


@pytest.mark.parametrize(
    "consent", ["同意，切换到本地模拟数据", "用模拟数据"]
)
def test_agreement_switches_reruns_failed_query_locally_and_new_conversation_isolated(
    settings, monkeypatch, consent
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    online_settings = make_online_settings(
        settings.sqlite_path.parent, settings.database_url
    )
    transport = RecordingTransport(
        lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("timeout"))
    )
    client = make_client(transport)
    model = ControlledModel(answers=[["收到"]])
    with app_with_tools(
        online_settings,
        model,
        registry_factory=_registry_factory(online_settings, client),
    ) as (database, _registry, app, api):
        conversation_id = create_conversation(api)
        first = post_message(
            api, conversation_id, "查询武汉到上海车次", client_message_id="m1"
        )
        assert wait_for_run(api, first["run_id"])["status"] == "COMPLETED"
        assert _state(api, conversation_id)["focus"]["railway_source"]["pending_switch"] is True
        assert len(transport.requests) == 1

        second = post_message(
            api, conversation_id, consent, client_message_id="m2"
        )
        run2 = wait_for_run(api, second["run_id"])
        assert run2["status"] == "COMPLETED"
        state2 = _state(api, conversation_id)
        record = state2["focus"]["railway_source"]
        assert record["mode"] == "SIMULATED"
        assert record["pending_switch"] is False
        traces = app.state.run_manager.tool_executions(uuid.UUID(second["run_id"]))
        assert len(traces) == 1
        assert traces[0].tool_name == "search_trains"
        assert traces[0].status == "COMPLETED"
        payload2 = tool_context_payload(model.calls[1][0].content)
        data2 = payload2["tasks"][0]["data"]["data"]
        assert data2["source"] == "LOCAL_SIMULATED"
        assert data2["departure_date"] == "2026-12-20"
        assert data2["items"]
        assert any(item["train_number"] == "G2368" for item in data2["items"])
        assert "用户已明确同意切换" in model.calls[1][0].content
        # 同意轮未再调用在线服务。
        assert len(transport.requests) == 1

        third = post_message(
            api, conversation_id, "查询武汉到上海车次", client_message_id="m3"
        )
        assert wait_for_run(api, third["run_id"])["status"] == "COMPLETED"
        payload3 = tool_context_payload(model.calls[2][0].content)
        assert payload3["tasks"][0]["data"]["data"]["source"] == "LOCAL_SIMULATED"
        assert len(transport.requests) == 1
        assert _state(api, conversation_id)["focus"]["railway_source"]["mode"] == "SIMULATED"

        # 新会话不继承旧会话切换：配置凭据时默认仍为在线。
        new_conversation = create_conversation(api)
        fourth = post_message(
            api, new_conversation, "查询武汉到上海车次", client_message_id="n1"
        )
        assert wait_for_run(api, fourth["run_id"])["status"] == "COMPLETED"
        assert len(transport.requests) == 2
        new_state = _state(api, new_conversation)
        assert new_state["focus"]["railway_source"]["mode"] == "ONLINE"
        assert new_state["focus"]["railway_source"]["pending_switch"] is True
        old_state = _state(api, conversation_id)
        assert old_state["focus"]["railway_source"]["mode"] == "SIMULATED"





def test_retry_reruns_failed_query_online_and_failure_does_not_switch_simulated(
    settings, monkeypatch
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    online_settings = make_online_settings(
        settings.sqlite_path.parent, settings.database_url
    )
    transport = RecordingTransport(
        lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("timeout"))
    )
    client = make_client(transport)
    model = ControlledModel(answers=[["在线失败"], ["重试在线仍失败"]])
    with app_with_tools(
        online_settings,
        model,
        registry_factory=_registry_factory(online_settings, client),
    ) as (_database, _registry, app, api):
        conversation_id = create_conversation(api)
        first = post_message(
            api, conversation_id, "查询武汉到上海车次", client_message_id="m1"
        )
        assert wait_for_run(api, first["run_id"])["status"] == "COMPLETED"
        assert _state(api, conversation_id)["focus"]["railway_source"]["pending_switch"] is True
        assert len(transport.requests) == 1

        second = post_message(api, conversation_id, "重试一次", client_message_id="m2")
        assert wait_for_run(api, second["run_id"])["status"] == "COMPLETED"
        state = _state(api, conversation_id)
        record = state["focus"]["railway_source"]
        assert record["mode"] == "ONLINE"
        assert record["pending_switch"] is True
        assert record["last_error_code"] == "RAILWAY_TIMEOUT"
        assert record["failed_query"]["tool"] == "search_trains"
        assert len(transport.requests) == 2
        traces = app.state.run_manager.tool_executions(uuid.UUID(second["run_id"]))
        assert [item.tool_name for item in traces] == ["search_trains"]
        system = model.calls[1][0].content
        assert '"source":"LOCAL_SIMULATED"' not in system
        assert "在线铁路查询失败" in system


def test_retry_online_success_clears_pending_without_switching_simulated(
    settings, monkeypatch
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    online_settings = make_online_settings(
        settings.sqlite_path.parent, settings.database_url
    )
    state = {"fail": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["fail"]:
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(200, json=ticket_live_payload())

    transport = RecordingTransport(handler)
    client = make_client(transport)
    model = ControlledModel(answers=[["在线失败"], ["重试成功"]])
    with app_with_tools(
        online_settings,
        model,
        registry_factory=_registry_factory(online_settings, client),
    ) as (_database, _registry, _app, api):
        conversation_id = create_conversation(api)
        first = post_message(
            api, conversation_id, "查询武汉到上海车次", client_message_id="m1"
        )
        assert wait_for_run(api, first["run_id"])["status"] == "COMPLETED"
        state["fail"] = False
        second = post_message(api, conversation_id, "重试", client_message_id="m2")
        assert wait_for_run(api, second["run_id"])["status"] == "COMPLETED"
        record = _state(api, conversation_id)["focus"]["railway_source"]
        assert record["mode"] == "ONLINE"
        assert record["pending_switch"] is False
        assert "failed_query" not in record
        assert len(transport.requests) == 2
        payload = tool_context_payload(model.calls[1][0].content)
        data = payload["tasks"][0]["data"]["data"]
        assert data["source"] == "ONLINE_JISU"
        assert data["items"][0]["train_number"] == "G2368"


def test_switch_to_online_phrase_is_not_consent_and_keeps_online(
    settings, monkeypatch
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    online_settings = make_online_settings(
        settings.sqlite_path.parent, settings.database_url
    )
    transport = RecordingTransport(
        lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("timeout"))
    )
    model = ControlledModel(answers=[["在线失败"], ["继续在线"]])
    with app_with_tools(
        online_settings,
        model,
        registry_factory=_registry_factory(online_settings, make_client(transport)),
    ) as (_database, _registry, app, api):
        conversation_id = create_conversation(api)
        first = post_message(
            api, conversation_id, "查询武汉到上海车次", client_message_id="m1"
        )
        assert wait_for_run(api, first["run_id"])["status"] == "COMPLETED"
        second = post_message(api, conversation_id, "切换到在线", client_message_id="m2")
        assert wait_for_run(api, second["run_id"])["status"] == "COMPLETED"
        record = _state(api, conversation_id)["focus"]["railway_source"]
        assert record["mode"] == "ONLINE"
        assert record["pending_switch"] is False
        assert len(transport.requests) == 1
        assert len(app.state.run_manager.tool_executions(uuid.UUID(second["run_id"]))) == 0