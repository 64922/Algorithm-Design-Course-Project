"""已认证 live 验证脚手架的离线测试：不触网，使用 FakeResponse/HTTPError 注入。"""

from __future__ import annotations

import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from experiments.railway import core, live  # noqa: E402


class FakeResponse:
    def __init__(self, status=200, body="", headers=None):
        self.status = status
        self._body = body.encode("utf-8")
        self.headers = headers or {}

    def read(self, n=-1):
        return self._body if n < 0 else self._body[:n]

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fake_http_error(code, body="", headers=None):
    return urllib.error.HTTPError(
        "https://example.invalid",
        code,
        "http error",
        headers or {},
        io.BytesIO(body.encode("utf-8")),
    )


def documented_ticket_payload():
    return core.load_json("jisu_ticket_documented_sample.json", base=core.SAMPLES_DIR)


def documented_line_payload():
    return core.load_json("jisu_line_documented_sample.json", base=core.SAMPLES_DIR)


class LiveBlockedTests(unittest.TestCase):
    def test_live_verification_blocked_without_credentials(self):
        def forbid_network(*args, **kwargs):
            raise AssertionError("network must not be called when credentials are missing")

        routes = core.load_routes()
        for provider in (
            "jisuapi_official",
            "aliyun_cmapi00073741",
            "aliyun_cmapi00071389",
            "aliyun_cmapi00076579",
        ):
            result = live.verify_live(provider, routes=routes, env={}, opener=forbid_network)
            self.assertEqual(result["status"], "BLOCKED", provider)
            self.assertEqual(result["requests_made"], 0, provider)
            self.assertFalse(result["verified"], provider)
            self.assertTrue(result["obstacles"], provider)
        with self.assertRaises(ValueError):
            live.verify_live("does-not-exist", routes=routes, env={}, opener=forbid_network)


class LiveJisuTests(unittest.TestCase):
    def test_live_jisu_harness_with_fake_credentials_redacts_and_maps(self):
        secret = "fake-jisu-secret-12345"
        ticket_payload = documented_ticket_payload()
        line_payload = documented_line_payload()
        calls = []

        def fake_open(req, timeout=15):
            calls.append(req.full_url)
            self.assertIn(f"appkey={secret}", req.full_url)
            if "/train/ticket" in req.full_url:
                return FakeResponse(200, json.dumps(ticket_payload, ensure_ascii=False))
            if "/train/line" in req.full_url:
                return FakeResponse(200, json.dumps(line_payload, ensure_ascii=False))
            raise AssertionError(req.full_url)

        routes = core.load_routes()[:1]
        result = live.verify_live(
            "jisuapi_official",
            routes=routes,
            env={"RAILWAY_JISU_APPKEY": secret},
            opener=fake_open,
        )
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["requests_made"], 2)
        self.assertTrue(result["verified"])
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn(secret, serialized)
        self.assertIn("appkey=REDACTED", serialized)
        entry = result["results"][0]
        self.assertEqual(entry["status"], "OK")
        self.assertEqual(entry["train_count"], 2)
        self.assertEqual(entry["sample"]["passenger_count"], 2)
        self.assertEqual(entry["sample"]["passenger_fit_by_seat"]["商务座"], "YES")
        self.assertEqual(entry["sample"]["passenger_fit_by_seat"]["一等座"], "NO")
        self.assertFalse(entry["sample"]["station_codes_present_in_raw"])
        self.assertEqual(entry["stops_check"]["stop_count"], 2)

    def test_live_jisu_actual_result_list_shape_verifies_with_stops(self):
        secret = "fake-jisu-secret-live-shape"
        ticket_payload = {
            "status": 0,
            "msg": "ok",
            "result": {
                "start": "武汉",
                "end": "上海",
                "date": "2026-12-25",
                "list": [
                    {
                        "trainno": "G2368",
                        "type": "G",
                        "typename": "高铁",
                        "isend": 1,
                        "station": "武汉",
                        "endstation": "上海虹桥",
                        "sequenceno": 1,
                        "departuretime": "07:38",
                        "arrivaltime": "13:02",
                        "costtime": "5小时24分",
                        "day": 1,
                        "departstation": "武汉",
                        "terminalstation": "上海虹桥",
                        "departstationcode": "HKN",
                        "terminalstationcode": "AOH",
                        "stationcode": "HKN",
                        "endstationcode": "AOH",
                        "numsw": "5",
                        "pricesw": 1145,
                        "numyd": "11",
                        "priceyd": 593,
                        "numed": "无",
                        "priceed": 371,
                    }
                ],
            },
        }
        line_payload = {
            "status": 0,
            "msg": "ok",
            "result": {
                "trainno": "G2368",
                "type": "G",
                "list": [
                    {
                        "sequenceno": 1,
                        "station": "武汉",
                        "day": 1,
                        "arrivaltime": "-",
                        "departuretime": "07:38",
                        "stoptime": 0,
                    },
                    {
                        "sequenceno": 2,
                        "station": "上海虹桥",
                        "day": 1,
                        "arrivaltime": "13:02",
                        "departuretime": "13:02",
                        "stoptime": 0,
                    },
                ],
            },
        }
        bodies = {
            "/train/ticket": json.dumps(ticket_payload, ensure_ascii=False),
            "/train/line": json.dumps(line_payload, ensure_ascii=False),
        }

        def fake_open(req, timeout=15):
            for marker, body in bodies.items():
                if marker in req.full_url:
                    return FakeResponse(200, body)
            raise AssertionError(req.full_url)

        result = live.verify_live(
            "jisuapi_official",
            routes=core.load_routes()[:1],
            env={"RAILWAY_JISU_APPKEY": secret},
            opener=fake_open,
        )
        self.assertTrue(result["verified"])
        self.assertEqual(result["requests_made"], 2)
        entry = result["results"][0]
        self.assertEqual(entry["status"], "OK")
        self.assertEqual(entry["train_count"], 1)
        self.assertTrue(entry["sample"]["station_codes_present_in_raw"])
        self.assertEqual(entry["sample"]["passenger_fit_by_seat"]["商务座"], "YES")
        self.assertEqual(entry["sample"]["passenger_fit_by_seat"]["二等座"], "NO")
        self.assertTrue(entry["sample"]["mapped_first_train"]["availability_verified_live"])
        self.assertEqual(entry["stops_check"]["stop_count"], 2)
        self.assertEqual(
            [stop["station"] for stop in entry["stops_check"]["stops"]],
            ["武汉", "上海虹桥"],
        )
        self.assertNotIn(secret, json.dumps(result, ensure_ascii=False))

    def test_live_jisu_auth_error_does_not_verify(self):
        secret = "fake-jisu-secret-auth"
        body = json.dumps({"status": "101", "msg": "APPKEY为空", "result": ""})
        result = live.verify_live(
            "jisuapi_official",
            routes=core.load_routes()[:1],
            env={"RAILWAY_JISU_APPKEY": secret},
            opener=lambda req, timeout=15: FakeResponse(200, body),
        )
        self.assertEqual(result["status"], "COMPLETED")
        self.assertFalse(result["verified"])
        entry = result["results"][0]
        self.assertEqual(entry["classification"]["category"], "AUTH_MISSING")
        self.assertEqual(entry["status"], "FAILED")
        self.assertTrue(result["verification_issues"])
        self.assertNotIn(secret, json.dumps(result, ensure_ascii=False))

    def test_live_jisu_quota_no_data_and_empty_result_do_not_verify(self):
        secret = "fake-jisu-secret-quota"
        cases = [
            (
                json.dumps({"status": "104", "msg": "请求超过次数限制", "result": ""}),
                "QUOTA_EXHAUSTED",
            ),
            (json.dumps({"status": "203", "msg": "没有信息", "result": ""}), "NO_DATA"),
            (json.dumps({"status": 0, "msg": "ok", "result": []}), "OK"),
        ]
        for body, category in cases:
            result = live.verify_live(
                "jisuapi_official",
                routes=core.load_routes()[:1],
                env={"RAILWAY_JISU_APPKEY": secret},
                opener=lambda req, timeout=15, body=body: FakeResponse(200, body),
            )
            entry = result["results"][0]
            self.assertEqual(entry["classification"]["category"], category)
            self.assertFalse(result["verified"], category)
            self.assertEqual(entry["status"], "FAILED", category)
            if category == "OK":
                self.assertEqual(entry["train_count"], 0)
                self.assertIn("ticket returned no mapped trains", entry["verification_issues"])

    def test_live_jisu_malformed_json_and_network_errors_never_raise(self):
        secret = "fake-jisu-secret-errors"

        def malformed(req, timeout=15):
            return FakeResponse(200, "not-json")

        result = live.verify_live(
            "jisuapi_official",
            routes=core.load_routes()[:1],
            env={"RAILWAY_JISU_APPKEY": secret},
            opener=malformed,
        )
        self.assertEqual(result["results"][0]["classification"]["category"], "MALFORMED_RESPONSE")
        self.assertFalse(result["verified"])

        def timed_out(req, timeout=15):
            raise urllib.error.URLError("timed out")

        result = live.verify_live(
            "jisuapi_official",
            routes=core.load_routes()[:1],
            env={"RAILWAY_JISU_APPKEY": secret},
            opener=timed_out,
        )
        entry = result["results"][0]
        self.assertEqual(entry["classification"]["category"], "TIMEOUT")
        self.assertIsNone(entry["http_status"])
        self.assertFalse(result["verified"])
        self.assertNotIn(secret, json.dumps(result, ensure_ascii=False))

        def connection_refused(req, timeout=15):
            raise TimeoutError("connect timeout")

        result = live.verify_live(
            "jisuapi_official",
            routes=core.load_routes()[:1],
            env={"RAILWAY_JISU_APPKEY": secret},
            opener=connection_refused,
        )
        self.assertEqual(result["results"][0]["classification"]["category"], "TIMEOUT")
        self.assertFalse(result["verified"])

    def test_live_jisu_http_400_403_500_are_classified_and_redacted(self):
        secret = "fake-jisu-secret-http"
        cases = {
            400: "CLIENT_ERROR",
            403: "PERMISSION_DENIED",
            500: "SERVER_ERROR",
        }
        for status, category in cases.items():
            def failing(req, timeout=15, status=status):
                raise fake_http_error(
                    status,
                    '{"msg":"failure"}',
                    {"Authorization": f"appkey={secret}", "Content-Type": "application/json"},
                )

            result = live.verify_live(
                "jisuapi_official",
                routes=core.load_routes()[:1],
                env={"RAILWAY_JISU_APPKEY": secret},
                opener=failing,
            )
            self.assertEqual(result["status"], "COMPLETED")
            self.assertFalse(result["verified"], status)
            entry = result["results"][0]
            self.assertEqual(entry["http_status"], status)
            self.assertEqual(entry["classification"]["category"], category)
            self.assertNotIn("authorization", entry["response_headers"])
            serialized = json.dumps(result, ensure_ascii=False)
            self.assertNotIn(secret, serialized)
            self.assertIn("appkey=REDACTED", serialized)

    def test_live_jisu_partial_failure_and_line_error_do_not_verify(self):
        secret = "fake-jisu-secret-partial"
        ticket_body = json.dumps(documented_ticket_payload(), ensure_ascii=False)
        line_body = json.dumps(documented_line_payload(), ensure_ascii=False)
        routes = core.load_routes()[:2]
        calls = []

        def second_route_fails(req, timeout=15):
            calls.append(req.full_url)
            if len(calls) == 1:
                return FakeResponse(200, ticket_body)
            if len(calls) == 2:
                return FakeResponse(200, line_body)
            raise fake_http_error(500, "server error")

        result = live.verify_live(
            "jisuapi_official",
            routes=routes,
            env={"RAILWAY_JISU_APPKEY": secret},
            opener=second_route_fails,
        )
        self.assertEqual(result["status"], "COMPLETED")
        self.assertFalse(result["verified"])
        self.assertEqual(result["results"][0]["status"], "OK")
        self.assertEqual(result["results"][1]["status"], "FAILED")
        self.assertEqual(result["results"][1]["classification"]["category"], "SERVER_ERROR")

        line_calls = []

        def line_fails(req, timeout=15):
            line_calls.append(req.full_url)
            if "/train/ticket" in req.full_url:
                return FakeResponse(200, ticket_body)
            raise fake_http_error(503, "unavailable")

        result = live.verify_live(
            "jisuapi_official",
            routes=routes[:1],
            env={"RAILWAY_JISU_APPKEY": secret},
            opener=line_fails,
        )
        self.assertFalse(result["verified"])
        stops_check = result["results"][0]["stops_check"]
        self.assertEqual(stops_check["classification"]["category"], "SERVER_ERROR")
        self.assertEqual(stops_check["http_status"], 503)
        self.assertEqual(result["results"][0]["status"], "FAILED")


if __name__ == "__main__":
    unittest.main()
