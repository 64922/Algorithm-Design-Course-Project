from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from test_business_semantics import SESSION_TIME, FakeLocalPredictor

from app.core.config import Settings
from app.nlp.assist import DeepSeekSemanticAssist
from app.nlp.labels import BusinessIntent
from app.nlp.local_model import (
    E1LocalNluPredictor,
    OverlongUtteranceError,
)
from app.nlp.service import SemanticService

SECRET = "sk-assist-test-secret"


class StubAssist:
    def __init__(self, output: str) -> None:
        self.output = output
        self.requests: list[Any] = []

    async def propose(self, request: Any) -> str:
        self.requests.append(request)
        return self.output


def _parse(
    text: str,
    *,
    predictor: Any = None,
    assistant: Any = None,
    revision: int = 1,
) -> Any:
    service = SemanticService(
        local_predictor=predictor or FakeLocalPredictor(),
        assist_parser=assistant,
    )
    return asyncio.run(service.parse(text, session_time=SESSION_TIME, revision=revision))


def _low_confidence_predictor() -> FakeLocalPredictor:
    return FakeLocalPredictor(labels=(), probabilities={})


def test_missing_model_is_marked_degraded_without_crashing(tmp_path: Path) -> None:
    predictor = E1LocalNluPredictor(tmp_path / "missing" / "nlp")
    result = _parse("二等座多少钱", predictor=predictor)
    assert result.local_model.status == "MISSING"
    assert result.local_model.reason == "MODEL_NOT_FOUND"
    assert result.degraded is True
    assert "LOCAL_MODEL_MISSING" in result.degraded_reasons
    assert [item.value for item in result.business_intents] == ["SEARCH_TRAIN"]
    dumped = json.dumps(result.model_dump(mode="json"), ensure_ascii=False)
    assert str(tmp_path) not in dumped


def test_failed_and_overlong_models_are_marked_degraded(tmp_path: Path) -> None:
    artifact = tmp_path / "nlp" / "e1"
    artifact.mkdir(parents=True)
    for name in (
        "labels.json",
        "thresholds.json",
        "metadata.json",
        "heads.safetensors",
        "config.json",
        "tokenizer.json",
    ):
        (artifact / name).write_text("{}", encoding="utf-8")
    failed = _parse("二等座多少钱", predictor=E1LocalNluPredictor(tmp_path / "nlp"))
    assert failed.local_model.status == "FAILED"
    assert failed.local_model.reason is not None
    assert failed.degraded is True
    assert "LOCAL_MODEL_FAILED" in failed.degraded_reasons

    overlong = _parse(
        "二等座多少钱",
        predictor=FakeLocalPredictor(error=OverlongUtteranceError(129, 128)),
    )
    assert overlong.local_model.status == "OVERLONG"
    assert overlong.local_model.reason == "OVERLONG_UTTERANCE"
    assert overlong.degraded is True
    assert "OVERLONG_UTTERANCE" in overlong.degraded_reasons


def test_inference_exception_is_sanitized() -> None:
    predictor = FakeLocalPredictor(error=RuntimeError("secret C:\\private\\path.py"))
    result = _parse("二等座多少钱", predictor=predictor)
    assert result.local_model.status == "FAILED"
    assert result.local_model.reason == "INFERENCE_ERROR"
    assert result.degraded is True
    dumped = json.dumps(result.model_dump(mode="json"), ensure_ascii=False)
    assert "secret" not in dumped
    assert "private" not in dumped
    assert ".py" not in dumped


def test_low_confidence_assist_valid_output_is_applied_after_validation() -> None:
    text = "帮我看看去上海，汉口出发"
    start = text.index("汉口")
    proposal = {
        "intents": ["SEARCH_TRAIN"],
        "fields": [
            {
                "field": "origin",
                "raw_text": "汉口",
                "start": start,
                "end": start + 2,
                "value": "汉口",
            }
        ],
    }
    assistant = StubAssist(json.dumps(proposal, ensure_ascii=False))
    result = _parse(
        text,
        predictor=_low_confidence_predictor(),
        assistant=assistant,
    )
    assert len(assistant.requests) == 1
    request = assistant.requests[0]
    assert request.text == text
    assert "origin" in request.allowed_fields
    assert result.assistant.status == "APPLIED"
    assert result.assistant.applied_fields == ["origin"]
    updates = {item.field: item for item in result.state_updates}
    assert updates["origin"].value.city == "武汉"
    assert updates["origin"].value.station_code == "HKN"
    assert updates["origin"].proposed_by == "ASSIST"
    assert updates["origin"].raw_text == "汉口"
    assert text[updates["origin"].start : updates["origin"].end] == "汉口"
    assert result.missing_fields == ["departure_date"]
    assert result.applied is True
    assert result.authorized is False
    assert result.degraded is False


def test_assist_rejects_invalid_json_unknown_field_bad_span_and_ungrounded_value() -> None:
    text = "从武汉到上海明天出发的二等座"
    predictor = _low_confidence_predictor()
    cases = [
        ("not-json", "INVALID_JSON"),
        (
            json.dumps({
                "intents": ["SEARCH_TRAIN"],
                "fields": [{"field": "bicycle", "raw_text": "二", "start": 0, "end": 1,
                            "value": "x"}],
            }, ensure_ascii=False),
            "UNKNOWN_FIELD",
        ),
        (
            json.dumps({
                "intents": ["SEARCH_TRAIN"],
                "fields": [{"field": "origin", "raw_text": "武汉", "start": 0, "end": 2,
                            "value": "武汉"}],
            }, ensure_ascii=False),
            "SPAN_MISMATCH",
        ),
        (
            json.dumps({
                "intents": ["SEARCH_TRAIN"],
                "fields": [{"field": "origin", "raw_text": "武汉", "start": 1, "end": 3,
                            "value": "上海"}],
            }, ensure_ascii=False),
            "UNGROUNDED_VALUE",
        ),
        (
            json.dumps({
                "intents": ["SEARCH_TRAIN"],
                "fields": [{"field": "origin", "raw_text": "上海", "start": 4, "end": 6,
                            "value": "上海"}],
            }, ensure_ascii=False),
            "CONFLICTING_VALUE",
        ),
        (
            json.dumps({"intents": ["NOT_A_BUSINESS_INTENT"], "fields": []}, ensure_ascii=False),
            "UNKNOWN_INTENT",
        ),
        (
            json.dumps({
                "intents": ["SEARCH_TRAIN"], "fields": [], "extra_key": 1
            }, ensure_ascii=False),
            "UNKNOWN_FIELD",
        ),
    ]
    for raw_output, expected_reason in cases:
        assistant = StubAssist(raw_output)
        result = _parse(text, predictor=predictor, assistant=assistant)
        assert result.assistant.status == "REJECTED", raw_output
        assert result.assistant.reason == expected_reason, raw_output
        assert result.degraded is True
        assert "ASSIST_REJECTED" in result.degraded_reasons
        assert result.authorized is False
        # 规则结果保留，非法辅助字段未写入。
        assert all(update.proposed_by != "ASSIST" for update in result.state_updates)


def test_assist_failure_timeout_and_missing_configuration_degrade_explicitly() -> None:
    text = "从武汉到上海的二等座"
    predictor = _low_confidence_predictor()

    not_configured = _parse(text, predictor=predictor, assistant=None)
    assert not_configured.assistant.status == "NOT_CONFIGURED"
    assert not_configured.degraded is True
    assert "ASSIST_NOT_CONFIGURED" in not_configured.degraded_reasons

    class FailingAssist:
        async def propose(self, request: Any) -> str:
            raise TimeoutError("slow")

    timed_out = _parse(text, predictor=predictor, assistant=FailingAssist())
    assert timed_out.assistant.status == "TIMEOUT"
    assert timed_out.assistant.reason == "ASSIST_TIMEOUT"
    assert timed_out.degraded is True

    class UnavailableAssist:
        async def propose(self, request: Any) -> str:
            raise RuntimeError("secret sk-should-not-leak C:\\private\\x.py")

    unavailable = _parse(text, predictor=predictor, assistant=UnavailableAssist())
    assert unavailable.assistant.status == "UNAVAILABLE"
    assert unavailable.assistant.reason == "ASSIST_UNAVAILABLE"
    assert unavailable.degraded is True
    dumped = json.dumps(unavailable.model_dump(mode="json"), ensure_ascii=False)
    assert "sk-should-not-leak" not in dumped
    assert "private" not in dumped


def test_overlong_and_complex_reference_trigger_controlled_assist_when_available() -> None:
    overlong_assistant = StubAssist(json.dumps({"intents": [], "fields": []}))
    overlong = _parse(
        "二等座多少钱",
        predictor=FakeLocalPredictor(error=OverlongUtteranceError(129, 128)),
        assistant=overlong_assistant,
    )
    assert len(overlong_assistant.requests) == 1
    assert overlong.local_model.status == "OVERLONG"
    assert overlong.assistant.status == "APPLIED"
    assert overlong.degraded is True

    reference_assistant = StubAssist(json.dumps({"intents": [], "fields": []}))
    reference = _parse(
        "它几点到",
        predictor=FakeLocalPredictor(
            ("REQUEST_ARRIVAL_TIME",), probabilities={"REQUEST_ARRIVAL_TIME": 0.99}
        ),
        assistant=reference_assistant,
    )
    assert len(reference_assistant.requests) == 1
    assert reference.assistant.status == "APPLIED"


def test_ordinary_input_does_not_call_assist() -> None:
    assistant = StubAssist("{}")
    result = _parse(
        "二等座多少钱",
        predictor=FakeLocalPredictor(("REQUEST_PRICE",), probabilities={"REQUEST_PRICE": 0.99}),
        assistant=assistant,
    )
    assert assistant.requests == []
    assert result.assistant.status == "NOT_NEEDED"
    assert result.degraded is False


class _AssistMockServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _AssistMockHandler)
        self.requests: list[dict[str, Any]] = []
        self.paths: list[str] = []
        self.response_text = "{}"

    @property
    def base_url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"


class _AssistMockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server: _AssistMockServer

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b"{}"
        body = json.loads(raw.decode("utf-8"))
        self.server.requests.append(body)
        self.server.paths.append(self.path)
        payload = {
            "id": "chatcmpl-assist-mock",
            "object": "chat.completion",
            "created": 1700000000,
            "model": "deepseek-mock",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": self.server.response_text},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def test_deepseek_assist_adapter_uses_local_mock_openai_compatible_endpoint(
    settings: Settings,
) -> None:
    server = _AssistMockServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        text = "帮我看看去上海，汉口出发"
        start = text.index("汉口")
        server.response_text = json.dumps({
            "intents": ["SEARCH_TRAIN"],
            "fields": [
                {
                    "field": "origin",
                    "raw_text": "汉口",
                    "start": start,
                    "end": start + 2,
                    "value": "汉口",
                }
            ],
        }, ensure_ascii=False)
        assist_settings = Settings(
            _env_file=None,
            database_url=settings.database_url,
            frontend_dist=settings.frontend_dist,
            nlp_model_dir=settings.nlp_model_dir,
            knowledge_index_dir=settings.knowledge_index_dir,
            speech_model_dir=settings.speech_model_dir,
            deepseek_api_key=SECRET,
            deepseek_model="deepseek-flash",
            deepseek_base_url=server.base_url,
            deepseek_timeout_seconds=5.0,
        )
        service = SemanticService(
            local_predictor=_low_confidence_predictor(),
            assist_parser=DeepSeekSemanticAssist(assist_settings),
        )
        result = asyncio.run(service.parse(text, session_time=SESSION_TIME, revision=3))
        assert len(server.requests) == 1
        assert server.paths == ["/chat/completions"]
        request = server.requests[0]
        assert request["model"] == "deepseek-flash"
        assert request.get("stream") is not True
        assert [item["role"] for item in request["messages"]] == ["system", "user"]
        assert "allowed_fields" in request["messages"][1]["content"]
        assert SECRET not in request["messages"][1]["content"]
        assert result.assistant.status == "APPLIED"
        assert result.assistant.applied_fields == ["origin"]
        updates = {item.field: item for item in result.state_updates}
        assert updates["origin"].target.kind == "PLAN"
        assert updates["origin"].revision == 3
        assert result.degraded is False
        assert result.authorized is False
        assert BusinessIntent.SEARCH_TRAIN in result.business_intents
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
