"""离线自动化测试：默认不发起任何网络请求、不消耗外部额度。

兼容 pytest 与标准库 unittest；在 railmind 环境可运行：
  python -m unittest discover -s experiments/railway/tests -v
"""
from __future__ import annotations

import io
import json
import re
import sys
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validation as rv  # noqa: E402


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


class FixtureTests(unittest.TestCase):
    def test_candidates_and_fixtures_have_no_credentials(self):
        candidates = rv.load_candidates()
        ids = {c["id"] for c in candidates}
        self.assertEqual(
            ids,
            {
                "jisuapi_official",
                "aliyun_cmapi00071761",
                "aliyun_cmapi011240",
                "aliyun_cmapi00071389",
                "aliyun_cmapi00071386",
                "aliyun_cmapi00073741",
                "aliyun_cmapi00076579",
            },
        )
        self.assertTrue(all(c["retrieved_at"] == "2026-12-20" for c in candidates))
        self.assertTrue(all(c["docs_urls"] for c in candidates))
        for target in rv.load_probe_targets():
            rv._assert_no_secret_in_probe(target)
        raw = (rv.FIXTURES_DIR / "candidates.json").read_text(encoding="utf-8")
        # 文档里的 <appcode> 是占位符；不应出现后跟真实 token 的认证头
        self.assertIsNone(re.search(r"Authorization:\s*APPCODE\s+(?!<appcode>)[A-Za-z0-9]{4,}", raw))
        self.assertNotIn("sk-", raw)

    def test_evidence_matrix_does_not_overclaim_live_verification(self):
        matrix = rv.load_evidence_matrix()
        self.assertGreaterEqual(len(matrix["checks"]), 6)
        capabilities = " ".join(c["capability"] for c in matrix["checks"])
        for keyword in ("站码", "经停", "票价", "时间", "余票", "费用"):
            self.assertIn(keyword, capabilities)
        for check in matrix["checks"]:
            self.assertTrue(check["actual_verification"])
        live_fixture = rv.load_json("live_unauthenticated_probe_2026-12-20.json")
        self.assertTrue(live_fixture["summary"]["all_requests_unauthenticated"])
        self.assertEqual(live_fixture["summary"]["paid_quota_consumed"], 0)
        self.assertEqual(live_fixture["summary"]["classification_counts"], {"AUTH_MISSING": 10})
        for result in live_fixture["results"]:
            self.assertTrue(result["reachable"])
            self.assertEqual(result["classification"]["category"], "AUTH_MISSING")

    def test_credential_scan_never_returns_values(self):
        secret = "fake-secret-value-xyz"
        env = {"RAILWAY_JISU_APPKEY": secret, "DEEPSEEK_API_KEY": "another-secret"}
        scan = rv.scan_credential_env(env)
        self.assertEqual(scan["present_names"], ["RAILWAY_JISU_APPKEY", "DEEPSEEK_API_KEY"])
        self.assertFalse(scan["values_exposed"])
        self.assertNotIn(secret, json.dumps(scan, ensure_ascii=False))


class RedactionTests(unittest.TestCase):
    def test_redact_url_and_text_and_headers(self):
        url = "https://api.jisuapi.com/train/ticket?appkey=secret123&start=%E6%AD%A6%E6%B1%89&date=2026-12-25"
        redacted = rv.redact_url(url)
        self.assertNotIn("secret123", redacted)
        self.assertIn("appkey=REDACTED", redacted)
        self.assertIn("start=", redacted)
        text = "Authorization: APPCODE abcdef; appkey=zzz; token=qqq"
        safe = rv.redact_text(text)
        for secret in ("abcdef", "zzz", "qqq"):
            self.assertNotIn(secret, safe)
        self.assertIn("REDACTED", safe)
        # 文档占位符不应误伤成奇怪文本
        msg = "Need authorization, `X-Ca-Key` or `Authorization: APPCODE ...` is required"
        self.assertIn("APPCODE ...", rv.redact_text(msg))
        headers = {
            "Content-Type": "application/json",
            "Authorization": "APPCODE secret",
            "X-Ca-Key": "secret2",
            "Set-Cookie": "session=secret3",
            "X-Ca-Error-Code": "A400MA",
        }
        safe_headers = rv.redact_headers(headers)
        self.assertEqual(
            safe_headers,
            {"content-type": "application/json", "x-ca-error-code": "A400MA"},
        )


class ParsingTests(unittest.TestCase):
    def test_price_and_duration_formats(self):
        self.assertEqual(rv.parse_price_fen("538.5"), 53850)
        self.assertEqual(rv.parse_price_fen("328.0"), 32800)
        self.assertEqual(rv.parse_price_fen("0.01"), 1)
        for raw in ("", "0", "0.0", "--", "-", "无", None, "abc"):
            self.assertIsNone(rv.parse_price_fen(raw), raw)
        self.assertEqual(rv.parse_duration_minutes("5时49分"), 349)
        self.assertEqual(rv.parse_duration_minutes("4小时58分"), 298)
        self.assertEqual(rv.parse_duration_minutes("06:40"), 400)
        self.assertEqual(rv.parse_duration_minutes("21"), 21)
        self.assertEqual(rv.parse_duration_minutes("0"), 0)
        for raw in ("", "-", "--", None, "未知"):
            self.assertIsNone(rv.parse_duration_minutes(raw), raw)

    def test_availability_and_multi_passenger(self):
        six = rv.parse_availability_text("6")
        self.assertEqual(six["status"], "COUNT")
        self.assertEqual(six["remaining"], 6)
        self.assertTrue(six["available"])
        no = rv.parse_availability_text("无")
        self.assertEqual(no["status"], "NO")
        self.assertFalse(no["available"])
        not_offered = rv.parse_availability_text("--")
        self.assertEqual(not_offered["status"], "NOT_OFFERED")
        self.assertFalse(not_offered["available"])
        for raw in ("有", "充足"):
            yes = rv.parse_availability_text(raw)
            self.assertEqual(yes["status"], "YES_UNKNOWN_COUNT")
            self.assertIsNone(yes["remaining"])
            self.assertTrue(yes["available"])
        self.assertEqual(rv.parse_availability_text("")["status"], "UNKNOWN")
        self.assertEqual(rv.parse_availability_text(None)["status"], "UNKNOWN")
        self.assertEqual(rv.parse_availability_text("?")["status"], "UNKNOWN")

        self.assertEqual(rv.check_passenger_fit(six, 2), "YES")
        self.assertEqual(rv.check_passenger_fit(six, 5), "YES")
        self.assertEqual(rv.check_passenger_fit(rv.parse_availability_text("1"), 2), "NO")
        self.assertEqual(rv.check_passenger_fit(no, 1), "NO")
        self.assertEqual(rv.check_passenger_fit(not_offered, 1), "NO")
        yes = rv.parse_availability_text("有")
        self.assertEqual(rv.check_passenger_fit(yes, 1), "YES")
        self.assertEqual(rv.check_passenger_fit(yes, 2), "UNKNOWN")
        self.assertEqual(rv.check_passenger_fit(rv.parse_availability_text(""), 1), "UNKNOWN")
        with self.assertRaises(ValueError):
            rv.check_passenger_fit(six, 0)
        with self.assertRaises(ValueError):
            rv.check_passenger_fit(six, 6)


class MappingTests(unittest.TestCase):
    def test_jisu_ticket_documented_sample(self):
        payload = rv.load_json("jisu_ticket_documented_sample.json", base=rv.SAMPLES_DIR)
        self.assertEqual(payload["_meta"]["kind"], "DOCUMENTED_OFFICIAL_SAMPLE")
        raw_first = payload["result"][0]
        # 记录文档差异：参数表列出的站码/价格字段在官方示例中缺失
        self.assertNotIn("stationcode", raw_first)
        self.assertNotIn("priceed", raw_first)
        mapped = rv.map_jisu_ticket_response(payload)
        self.assertEqual(len(mapped), 2)
        first = mapped[0]
        self.assertEqual(first["train_no"], "G42")
        self.assertEqual(first["departure_station"], "杭州东")
        self.assertEqual(first["arrival_station"], "北京南")
        self.assertEqual(first["departure_time"], "09:26")
        self.assertEqual(first["arrival_time"], "16:06")
        self.assertEqual(first["duration_minutes"], 400)
        self.assertIsNone(first["departure_station_code"])
        self.assertFalse(first["availability_verified_live"])
        seats = first["seat_classes"]
        self.assertEqual(seats["商务座"]["availability"]["status"], "COUNT")
        self.assertEqual(seats["商务座"]["availability"]["remaining"], 6)
        self.assertIsNone(seats["商务座"]["price_fen"])
        self.assertEqual(seats["一等座"]["availability"]["status"], "NO")
        self.assertEqual(seats["二等座"]["availability"]["status"], "NO")
        self.assertEqual(seats["软座"]["availability"]["status"], "NOT_OFFERED")
        self.assertEqual(rv.check_passenger_fit(seats["商务座"]["availability"], 2), "YES")
        self.assertEqual(rv.check_passenger_fit(seats["商务座"]["availability"], 5), "YES")
        self.assertEqual(rv.check_passenger_fit(rv.parse_availability_text("2"), 3), "NO")
        second = mapped[1]
        self.assertEqual(second["train_no"], "G46")
        self.assertEqual(second["seat_classes"]["一等座"]["availability"]["remaining"], 43)
        self.assertEqual(rv.check_passenger_fit(second["seat_classes"]["一等座"]["availability"], 5), "YES")

    def test_jisu_station2s_and_line_samples(self):
        station_payload = rv.load_json("jisu_station2s_documented_sample.json", base=rv.SAMPLES_DIR)
        station_rows = [rv.map_jisu_station2s_record(x) for x in station_payload["result"]]
        self.assertEqual(station_rows[0]["duration_minutes"], 349)
        self.assertEqual(station_rows[0]["seat_classes"]["二等座"]["price_fen"], 53850)
        self.assertEqual(station_rows[0]["seat_classes"]["一等座"]["price_fen"], 90700)
        self.assertIsNone(station_rows[0]["seat_classes"]["商务座"]["price_fen"])
        self.assertEqual(station_rows[0]["is_terminal"], 1)
        self.assertEqual(station_rows[0]["seat_classes"]["二等座"]["availability"]["status"], "UNKNOWN")

        line_payload = rv.load_json("jisu_line_documented_sample.json", base=rv.SAMPLES_DIR)
        line = rv.map_jisu_line_response(line_payload)
        self.assertEqual(line["train_no"], "G34")
        self.assertEqual(len(line["stops"]), 2)
        origin, next_stop = line["stops"]
        self.assertIsNone(origin["arrival_time"])
        self.assertEqual(origin["departure_time"], "07:18")
        self.assertIsNone(origin["seat_classes"]["二等座"]["price_fen"])
        self.assertEqual(next_stop["station"], "湖州")
        self.assertEqual(next_stop["stop_minutes"], 2)
        self.assertEqual(next_stop["travel_minutes"], 21)
        self.assertEqual(next_stop["seat_classes"]["二等座"]["price_fen"], 3250)
        self.assertEqual(next_stop["seat_classes"]["一等座"]["price_fen"], 5500)

    def test_chengshu_synthetic_mapping_fixture(self):
        payload = rv.load_json("chengshu_mapping_fixture.json", base=rv.SAMPLES_DIR)
        self.assertEqual(payload["_meta"]["kind"], "SYNTHETIC_FROM_DOCUMENTED_FIELDS")
        mapped = rv.map_chengshu_response(payload)
        self.assertEqual(len(mapped), 1)
        item = mapped[0]
        self.assertEqual(item["train_no"], "G1722")
        self.assertEqual(item["departure_station_code"], "WHN")
        self.assertEqual(item["terminal_station_code"], "AOH")
        self.assertEqual(item["duration_minutes"], 238)
        seats = item["seat_classes"]
        self.assertEqual(set(seats), {"硬座", "无座", "软卧", "二等座", "商务座", "硬卧", "一等座"})
        self.assertEqual(seats["二等座"]["price_fen"], 32800)
        self.assertEqual(seats["二等座"]["availability"]["status"], "YES_UNKNOWN_COUNT")
        self.assertEqual(seats["一等座"]["price_fen"], 54800)
        self.assertEqual(seats["商务座"]["availability"]["status"], "NO")
        self.assertEqual(seats["商务座"]["price_fen"], 102800)
        self.assertIsNone(seats["硬座"]["price_fen"])
        self.assertEqual(seats["硬座"]["availability"]["status"], "NOT_OFFERED")
        self.assertEqual(
            seats["硬卧"]["sleeping_price_variants_fen"],
            {"sp_price": None, "zp_price": None, "xp_price": None},
        )
        self.assertEqual(rv.check_passenger_fit(seats["二等座"]["availability"], 1), "YES")
        self.assertEqual(rv.check_passenger_fit(seats["二等座"]["availability"], 2), "UNKNOWN")
        self.assertEqual(rv.check_passenger_fit(seats["商务座"]["availability"], 1), "NO")


class ErrorClassificationTests(unittest.TestCase):
    def test_jisu_errors(self):
        cases = {
            "101": ("AUTH_MISSING", False),
            "102": ("AUTH_EXPIRED", False),
            "103": ("PERMISSION_DENIED", False),
            "104": ("QUOTA_EXHAUSTED", False),
            "105": ("IP_BLOCKED", False),
            "106": ("RATE_LIMITED", True),
            "107": ("MAINTENANCE", False),
            "108": ("DISABLED", False),
            "201": ("INVALID_PARAMS", False),
            "202": ("INVALID_PARAMS", False),
            "203": ("NO_DATA", False),
        }
        for code, (category, retryable) in cases.items():
            body = json.dumps({"status": code, "msg": "doc", "result": ""})
            info = rv.classify_jisu_response(200, body)
            self.assertEqual(info["category"], category, code)
            self.assertEqual(info["retryable"], retryable, code)
            self.assertEqual(info["code"], code)
        ok = rv.classify_jisu_response(200, '{"status":0,"msg":"ok","result":[]}')
        self.assertEqual(ok["category"], "OK")
        missing = rv.classify_jisu_response(200, '{"status":"101","msg":"APPKEY为空","result":""}')
        self.assertEqual(missing["category"], "AUTH_MISSING")
        self.assertEqual(missing["message"], "APPKEY为空")
        self.assertEqual(rv.classify_jisu_response(200, "not-json")["category"], "MALFORMED_RESPONSE")
        self.assertEqual(rv.classify_jisu_response(503, "x")["category"], "SERVER_ERROR")

    def test_aliyun_gateway_and_business_errors(self):
        missing = rv.classify_aliyun_gateway(
            400,
            {
                "Content-Type": "application/oct-stream",
                "X-Ca-Error-Code": "A400MA",
                "X-Ca-Error-Message": "Need authorization, `X-Ca-Key` or `Authorization: APPCODE ...` is required",
            },
            "",
        )
        self.assertEqual(missing["category"], "AUTH_MISSING")
        self.assertEqual(missing["code"], "A400MA")
        self.assertEqual(rv.classify_aliyun_gateway(403, {}, "Quota Exhausted")["category"], "QUOTA_EXHAUSTED")
        self.assertEqual(rv.classify_aliyun_gateway(403, {}, "Quota Expired")["category"], "QUOTA_EXPIRED")
        self.assertEqual(rv.classify_aliyun_gateway(403, {}, "Unauthorized")["category"], "PERMISSION_DENIED")
        self.assertEqual(rv.classify_aliyun_gateway(400, {}, "Invalid AppCode")["category"], "AUTH_INVALID")
        self.assertEqual(rv.classify_aliyun_gateway(400, {}, "Invalid AppKey")["category"], "AUTH_INVALID")
        self.assertEqual(rv.classify_aliyun_gateway(401, {}, "Empty Signature")["category"], "AUTH_INVALID")
        self.assertEqual(rv.classify_aliyun_gateway(429, {}, "")["category"], "RATE_LIMITED")
        self.assertEqual(rv.classify_aliyun_gateway(200, {}, "ok")["category"], "OK")
        self.assertEqual(rv.classify_aliyun_gateway(500, {}, "")["category"], "SERVER_ERROR")
        self.assertEqual(rv.classify_business_result("查询成功，有数据")["category"], "OK")
        self.assertEqual(rv.classify_business_result("查询成功，无数据")["category"], "NO_DATA")
        self.assertEqual(rv.classify_business_result("609-请求过于频繁，请稍后重试")["category"], "RATE_LIMITED")
        self.assertEqual(rv.classify_business_result("606-调用超限")["category"], "RATE_LIMITED")
        self.assertEqual(rv.classify_business_result("500-系统维护，请稍后重试")["category"], "MAINTENANCE")
        self.assertEqual(rv.classify_business_result("610-请求超时")["category"], "TIMEOUT")
        self.assertEqual(rv.classify_business_result("400-参数错误")["category"], "INVALID_PARAMS")


class BudgetTests(unittest.TestCase):
    def test_budget_within_30_cny(self):
        summary = {row["id"]: row for row in rv.budget_summary(3000)}
        self.assertTrue(all(row["within_budget"] for row in summary.values()))
        # 极速数据官方：仅免费 50 次在 30 元内，付费最低档 750 元超限
        jisu = summary["jisuapi_official"]
        self.assertEqual([p["name"] for p in jisu["affordable_packages"]], ["免费套餐"])
        self.assertEqual(len(jisu["out_of_budget_packages"]), 2)
        self.assertEqual(jisu["free_trial"]["calls"], 50)
        self.assertEqual(jisu["free_trial"]["price_fen"], 0)
        # 阿里云市场同源 2 元/100 次在预算内
        market = summary["aliyun_cmapi011240"]
        self.assertEqual([p["name"] for p in market["affordable_packages"]], ["2元/100次"])
        self.assertEqual(market["affordable_packages"][0]["price_fen"], 200)
        self.assertEqual(market["free_trial"]["calls"], 50)
        # 聚合 10 次免费试用 + 2 元/100 次
        self.assertEqual(summary["aliyun_cmapi00071761"]["free_trial"]["calls"], 10)
        # 诚数 3 元/100 次与 27 元/1000 次在预算内，52 元/2000 次超限
        cs = summary["aliyun_cmapi00073741"]
        affordable_names = [p["name"] for p in cs["affordable_packages"]]
        self.assertIn("3元/100次", affordable_names)
        self.assertIn("27元/1000次", affordable_names)
        self.assertNotIn("52元/2000次", affordable_names)
        # 网极 9 元/1000 次在预算内，80 元/1 万次超限
        self.assertIn("一千次", [p["name"] for p in summary["aliyun_cmapi00076579"]["affordable_packages"]])
        self.assertFalse(any(p["price_fen"] < 0 for row in summary.values() for p in row["affordable_packages"]))
        self.assertAlmostEqual(rv.package_per_call_fen({"calls": 50000, "price_fen": 75000}), 1.5)


class ProbeAndLiveVerificationTests(unittest.TestCase):
    def test_unauthenticated_probe_offline_with_fake_opener(self):
        seen_requests = []

        def fake_open(req, timeout=15):
            seen_requests.append(req)
            self.assertFalse(req.has_header("Authorization"))
            self.assertNotIn("appkey=secret", req.full_url)
            if "jisuapi" in req.full_url:
                return FakeResponse(200, '{"status":"101","msg":"APPKEY为空","result":""}', {"Content-Type": "application/json"})
            return FakeResponse(
                400,
                "",
                {
                    "Content-Type": "application/oct-stream",
                    "X-Ca-Error-Code": "A400MA",
                    "X-Ca-Error-Message": "Need authorization, `X-Ca-Key` or `Authorization: APPCODE ...` is required",
                    "Authorization": "should-not-leak",
                },
            )

        targets = rv.load_probe_targets()[:1] + rv.load_probe_targets()[4:5]
        results = rv.probe_unauthenticated(targets, opener=fake_open)
        self.assertEqual(len(seen_requests), 2)
        self.assertEqual(results[0]["classification"]["category"], "AUTH_MISSING")
        self.assertEqual(results[1]["classification"]["category"], "AUTH_MISSING")
        self.assertEqual(results[1]["response_headers"].get("x-ca-error-code"), "A400MA")
        self.assertNotIn("authorization", results[1]["response_headers"])
        self.assertNotIn("should-not-leak", json.dumps(results, ensure_ascii=False))
        summary = rv.summarize_probe_results(results)
        self.assertEqual(summary["classification_counts"], {"AUTH_MISSING": 2})
        self.assertEqual(summary["paid_quota_consumed"], 0)

    def test_probe_rejects_credentials(self):
        bad = {"id": "bad", "platform": "jisuapi", "method": "GET", "url": "https://example.invalid", "params": {"appkey": "real"}}
        with self.assertRaises(ValueError):
            rv.probe_unauthenticated([bad], opener=mock.Mock(side_effect=AssertionError("must not call network")))
        bad_header = {"id": "bad2", "platform": "aliyun_market", "method": "GET", "url": "https://example.invalid", "Authorization": "APPCODE x"}
        with self.assertRaises(ValueError):
            rv.probe_unauthenticated([bad_header], opener=mock.Mock(side_effect=AssertionError("must not call network")))

    def test_live_verification_blocked_without_credentials(self):
        def forbid_network(*args, **kwargs):
            raise AssertionError("network must not be called when credentials are missing")

        routes = rv.load_routes()
        for provider in ("jisuapi_official", "aliyun_cmapi00073741", "aliyun_cmapi00071389", "aliyun_cmapi00076579"):
            result = rv.verify_live(provider, routes=routes, env={}, opener=forbid_network)
            self.assertEqual(result["status"], "BLOCKED", provider)
            self.assertEqual(result["requests_made"], 0, provider)
            self.assertFalse(result["verified"], provider)
            self.assertTrue(result["obstacles"], provider)
        with self.assertRaises(ValueError):
            rv.verify_live("does-not-exist", routes=routes, env={}, opener=forbid_network)

    def test_live_jisu_harness_with_fake_credentials_redacts_and_maps(self):
        secret = "fake-jisu-secret-12345"
        ticket_payload = rv.load_json("jisu_ticket_documented_sample.json", base=rv.SAMPLES_DIR)
        line_payload = rv.load_json("jisu_line_documented_sample.json", base=rv.SAMPLES_DIR)
        calls = []

        def fake_open(req, timeout=15):
            calls.append(req.full_url)
            self.assertIn(f"appkey={secret}", req.full_url)
            if "/train/ticket" in req.full_url:
                return FakeResponse(200, json.dumps(ticket_payload, ensure_ascii=False))
            if "/train/line" in req.full_url:
                return FakeResponse(200, json.dumps(line_payload, ensure_ascii=False))
            raise AssertionError(req.full_url)

        routes = rv.load_routes()[:1]
        result = rv.verify_live("jisuapi_official", routes=routes, env={"RAILWAY_JISU_APPKEY": secret}, opener=fake_open)
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["requests_made"], 2)
        self.assertTrue(result["verified"])
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn(secret, serialized)
        self.assertIn("appkey=REDACTED", serialized)
        entry = result["results"][0]
        self.assertEqual(entry["train_count"], 2)
        self.assertEqual(entry["sample"]["passenger_count"], 2)
        self.assertEqual(entry["sample"]["passenger_fit_by_seat"]["商务座"], "YES")
        self.assertEqual(entry["sample"]["passenger_fit_by_seat"]["一等座"], "NO")
        self.assertFalse(entry["sample"]["station_codes_present_in_raw"])
        self.assertEqual(entry["stops_check"]["stop_count"], 2)

    def test_live_aliyun_harness_with_fake_credentials_redacts(self):
        secret = "fake-appcode-98765"
        payload = rv.load_json("chengshu_mapping_fixture.json", base=rv.SAMPLES_DIR)
        calls = []

        def fake_open(req, timeout=15):
            calls.append(req)
            self.assertEqual(req.get_header("Authorization"), f"APPCODE {secret}")
            return FakeResponse(200, json.dumps(payload, ensure_ascii=False))

        routes = rv.load_routes()[:1]
        result = rv.verify_live(
            "aliyun_cmapi00073741",
            routes=routes,
            env={"RAILWAY_ALIYUN_APPCODE": secret},
            opener=fake_open,
        )
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["requests_made"], 1)
        self.assertEqual(result["results"][0]["mapped_train_count"], 1)
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn(secret, serialized)
        self.assertEqual(result["results"][0]["classification"]["category"], "OK")

        # 网极 /stops 因 train_no 文档矛盾默认跳过，不误报已验证
        def forbid_network(*args, **kwargs):
            raise AssertionError("should skip /stops")

        wangji = rv.verify_live(
            "aliyun_cmapi00076579",
            routes=routes,
            env={"RAILWAY_ALIYUN_APPCODE": secret},
            opener=forbid_network,
        )
        self.assertEqual(wangji["status"], "BLOCKED")
        self.assertEqual(wangji["requests_made"], 0)
        self.assertEqual(wangji["results"][0]["status"], "SKIPPED")


if __name__ == "__main__":
    unittest.main()
