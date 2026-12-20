"""离线自动化测试：默认不发起任何网络请求、不消耗外部额度。

兼容 pytest 与标准库 unittest；在 railmind 环境可运行：
  python -m unittest discover -s experiments/railway/tests -v
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from experiments.railway import core, mappers, probes  # noqa: E402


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
        candidates = core.load_candidates()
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
        for target in core.load_probe_targets():
            probes.assert_no_secret_in_probe(target)
        raw = (core.FIXTURES_DIR / "candidates.json").read_text(encoding="utf-8")
        # 文档里的 <appcode> 是占位符；不应出现后跟真实 token 的认证头
        self.assertIsNone(
            re.search(r"Authorization:\s*APPCODE\s+(?!<appcode>)[A-Za-z0-9]{4,}", raw)
        )
        self.assertNotIn("sk-", raw)

    def test_evidence_matrix_does_not_overclaim_live_verification(self):
        matrix = core.load_evidence_matrix()
        self.assertGreaterEqual(len(matrix["checks"]), 6)
        capabilities = " ".join(c["capability"] for c in matrix["checks"])
        for keyword in ("站码", "经停", "票价", "时间", "余票", "费用"):
            self.assertIn(keyword, capabilities)
        for check in matrix["checks"]:
            self.assertTrue(check["actual_verification"])
        live_fixture = core.load_json("live_unauthenticated_probe_2026-12-20.json")
        self.assertTrue(live_fixture["summary"]["all_requests_unauthenticated"])
        self.assertEqual(live_fixture["summary"]["paid_quota_consumed"], 0)
        self.assertEqual(live_fixture["summary"]["classification_counts"], {"AUTH_MISSING": 10})
        for result in live_fixture["results"]:
            self.assertTrue(result["reachable"])
            self.assertEqual(result["classification"]["category"], "AUTH_MISSING")

    def test_live_verified_jisu_fixture_is_redacted_and_complete(self):
        fixture = core.load_json("live_verified_jisu_2026-12-20.json")
        self.assertEqual(fixture["kind"], "VERIFIED_LIVE_REDACTED")
        self.assertEqual(fixture["provider"], "jisuapi_official")
        self.assertEqual(fixture["status"], "COMPLETED")
        self.assertTrue(fixture["verified"])
        self.assertEqual(fixture["requests_made"], 10)
        self.assertEqual(len(fixture["results"]), 5)
        for entry in fixture["results"]:
            self.assertEqual(entry["status"], "OK")
            self.assertEqual(entry["http_status"], 200)
            self.assertEqual(entry["classification"]["category"], "OK")
            self.assertGreater(entry["train_count"], 0)
            sample = entry["sample"]
            self.assertTrue(sample["station_codes_present_in_raw"])
            self.assertTrue(sample["passenger_fit_by_seat"])
            self.assertTrue(sample["mapped_first_train"]["availability_verified_live"])
            stops_check = entry["stops_check"]
            self.assertEqual(stops_check["classification"]["category"], "OK")
            self.assertGreater(stops_check["stop_count"], 0)
            self.assertEqual(len(stops_check["stops"]), stops_check["stop_count"])
        raw = (core.FIXTURES_DIR / "live_verified_jisu_2026-12-20.json").read_text(
            encoding="utf-8"
        )
        self.assertIn("appkey=REDACTED", raw)
        self.assertIsNone(re.search(r"appkey=(?!REDACTED)[^&\"'\s]+", raw))
        self.assertIsNone(
            re.search(r"Authorization:\s*APPCODE\s+(?!<appcode>)[A-Za-z0-9]{4,}", raw)
        )

    def test_credential_scan_never_returns_values(self):
        secret = "fake-secret-value-xyz"
        env = {"RAILWAY_JISU_APPKEY": secret, "DEEPSEEK_API_KEY": "another-secret"}
        scan = core.scan_credential_env(env)
        self.assertEqual(scan["present_names"], ["RAILWAY_JISU_APPKEY", "DEEPSEEK_API_KEY"])
        self.assertFalse(scan["values_exposed"])
        self.assertNotIn(secret, json.dumps(scan, ensure_ascii=False))


class RedactionTests(unittest.TestCase):
    def test_redact_url_and_text_and_headers(self):
        url = "https://api.jisuapi.com/train/ticket?appkey=secret123&start=%E6%AD%A6%E6%B1%89&date=2026-12-25"
        redacted = core.redact_url(url)
        self.assertNotIn("secret123", redacted)
        self.assertIn("appkey=REDACTED", redacted)
        self.assertIn("start=", redacted)
        text = "Authorization: APPCODE abcdef; appkey=zzz; token=qqq"
        safe = core.redact_text(text)
        for secret in ("abcdef", "zzz", "qqq"):
            self.assertNotIn(secret, safe)
        self.assertIn("REDACTED", safe)
        # 文档占位符不应误伤成奇怪文本
        msg = "Need authorization, `X-Ca-Key` or `Authorization: APPCODE ...` is required"
        self.assertIn("APPCODE ...", core.redact_text(msg))
        headers = {
            "Content-Type": "application/json",
            "Authorization": "APPCODE secret",
            "X-Ca-Key": "secret2",
            "Set-Cookie": "session=secret3",
            "X-Ca-Error-Code": "A400MA",
        }
        safe_headers = core.redact_headers(headers)
        self.assertEqual(
            safe_headers,
            {"content-type": "application/json", "x-ca-error-code": "A400MA"},
        )


class ParsingTests(unittest.TestCase):
    def test_price_and_duration_formats(self):
        self.assertEqual(core.parse_price_fen("538.5"), 53850)
        self.assertEqual(core.parse_price_fen("328.0"), 32800)
        self.assertEqual(core.parse_price_fen("0.01"), 1)
        for raw in ("", "0", "0.0", "--", "-", "无", None, "abc"):
            self.assertIsNone(core.parse_price_fen(raw), raw)
        self.assertEqual(core.parse_duration_minutes("5时49分"), 349)
        self.assertEqual(core.parse_duration_minutes("4小时58分"), 298)
        self.assertEqual(core.parse_duration_minutes("06:40"), 400)
        self.assertEqual(core.parse_duration_minutes("21"), 21)
        self.assertEqual(core.parse_duration_minutes("0"), 0)
        for raw in ("", "-", "--", None, "未知"):
            self.assertIsNone(core.parse_duration_minutes(raw), raw)

    def test_availability_and_multi_passenger(self):
        six = core.parse_availability_text("6")
        self.assertEqual(six["status"], "COUNT")
        self.assertEqual(six["remaining"], 6)
        self.assertTrue(six["available"])
        no = core.parse_availability_text("无")
        self.assertEqual(no["status"], "NO")
        self.assertFalse(no["available"])
        not_offered = core.parse_availability_text("--")
        self.assertEqual(not_offered["status"], "NOT_OFFERED")
        self.assertFalse(not_offered["available"])
        for raw in ("有", "充足"):
            yes = core.parse_availability_text(raw)
            self.assertEqual(yes["status"], "YES_UNKNOWN_COUNT")
            self.assertIsNone(yes["remaining"])
            self.assertTrue(yes["available"])
        dash = core.parse_availability_text("-")
        self.assertEqual(dash["status"], "NOT_OFFERED")
        self.assertFalse(dash["available"])
        self.assertEqual(core.parse_availability_text("")["status"], "UNKNOWN")
        self.assertEqual(core.parse_availability_text(None)["status"], "UNKNOWN")
        self.assertEqual(core.parse_availability_text("?")["status"], "UNKNOWN")

        self.assertEqual(core.check_passenger_fit(six, 2), "YES")
        self.assertEqual(core.check_passenger_fit(six, 5), "YES")
        self.assertEqual(core.check_passenger_fit(core.parse_availability_text("1"), 2), "NO")
        self.assertEqual(core.check_passenger_fit(no, 1), "NO")
        self.assertEqual(core.check_passenger_fit(not_offered, 1), "NO")
        yes = core.parse_availability_text("有")
        self.assertEqual(core.check_passenger_fit(yes, 1), "YES")
        self.assertEqual(core.check_passenger_fit(yes, 2), "UNKNOWN")
        self.assertEqual(core.check_passenger_fit(core.parse_availability_text(""), 1), "UNKNOWN")
        with self.assertRaises(ValueError):
            core.check_passenger_fit(six, 0)
        with self.assertRaises(ValueError):
            core.check_passenger_fit(six, 6)


class MappingTests(unittest.TestCase):
    def test_jisu_ticket_documented_sample(self):
        payload = core.load_json("jisu_ticket_documented_sample.json", base=core.SAMPLES_DIR)
        self.assertEqual(payload["_meta"]["kind"], "DOCUMENTED_OFFICIAL_SAMPLE")
        raw_first = payload["result"][0]
        # 记录文档差异：参数表列出的站码/价格字段在官方示例中缺失
        self.assertNotIn("stationcode", raw_first)
        self.assertNotIn("priceed", raw_first)
        mapped = mappers.map_jisu_ticket_response(payload)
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
        self.assertEqual(core.check_passenger_fit(seats["商务座"]["availability"], 2), "YES")
        self.assertEqual(core.check_passenger_fit(seats["商务座"]["availability"], 5), "YES")
        self.assertEqual(core.check_passenger_fit(core.parse_availability_text("2"), 3), "NO")
        second = mapped[1]
        self.assertEqual(second["train_no"], "G46")
        self.assertEqual(second["seat_classes"]["一等座"]["availability"]["remaining"], 43)
        self.assertEqual(
            core.check_passenger_fit(second["seat_classes"]["一等座"]["availability"], 5), "YES"
        )

    def test_jisu_ticket_live_result_list_shape_with_station_codes_and_dash(self):
        payload = {
            "status": 0,
            "msg": "ok",
            "result": {
                "start": "武汉",
                "end": "上海",
                "date": "2026-12-25",
                "list": [
                    {
                        "trainno": "G2368",
                        "trainno12306": "39000G236801",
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
                        "canbuy": "Y",
                        "startdate": "20261225",
                        "numsw": "5",
                        "pricesw": 1145,
                        "numyd": "11",
                        "priceyd": 593,
                        "numed": "无",
                        "priceed": 371,
                        "numtd": "-",
                        "pricetd": "-",
                    }
                ],
            },
        }
        mapped = mappers.map_jisu_ticket_response(payload)
        self.assertEqual(len(mapped), 1)
        first = mapped[0]
        self.assertEqual(first["train_no"], "G2368")
        self.assertEqual(first["departure_station_code"], "HKN")
        self.assertEqual(first["arrival_station_code"], "AOH")
        self.assertEqual(first["duration_minutes"], 324)
        seats = first["seat_classes"]
        self.assertEqual(seats["商务座"]["price_fen"], 114500)
        self.assertEqual(seats["商务座"]["availability"]["remaining"], 5)
        self.assertEqual(seats["二等座"]["availability"]["status"], "NO")
        self.assertEqual(seats["特等座"]["availability"]["status"], "NOT_OFFERED")
        self.assertIsNone(seats["特等座"]["price_fen"])
        self.assertEqual(core.check_passenger_fit(seats["商务座"]["availability"], 2), "YES")
        self.assertEqual(core.check_passenger_fit(seats["商务座"]["availability"], 5), "YES")
        self.assertEqual(core.check_passenger_fit(seats["二等座"]["availability"], 5), "NO")

    def test_jisu_station2s_and_line_samples(self):
        station_payload = core.load_json(
            "jisu_station2s_documented_sample.json", base=core.SAMPLES_DIR
        )
        station_rows = [mappers.map_jisu_station2s_record(x) for x in station_payload["result"]]
        self.assertEqual(station_rows[0]["duration_minutes"], 349)
        self.assertEqual(station_rows[0]["seat_classes"]["二等座"]["price_fen"], 53850)
        self.assertEqual(station_rows[0]["seat_classes"]["一等座"]["price_fen"], 90700)
        self.assertIsNone(station_rows[0]["seat_classes"]["商务座"]["price_fen"])
        self.assertEqual(station_rows[0]["is_terminal"], 1)
        self.assertEqual(
            station_rows[0]["seat_classes"]["二等座"]["availability"]["status"], "UNKNOWN"
        )

        line_payload = core.load_json("jisu_line_documented_sample.json", base=core.SAMPLES_DIR)
        line = mappers.map_jisu_line_response(line_payload)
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
        payload = core.load_json("chengshu_mapping_fixture.json", base=core.SAMPLES_DIR)
        self.assertEqual(payload["_meta"]["kind"], "SYNTHETIC_FROM_DOCUMENTED_FIELDS")
        mapped = mappers.map_chengshu_response(payload)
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
        self.assertEqual(core.check_passenger_fit(seats["二等座"]["availability"], 1), "YES")
        self.assertEqual(core.check_passenger_fit(seats["二等座"]["availability"], 2), "UNKNOWN")
        self.assertEqual(core.check_passenger_fit(seats["商务座"]["availability"], 1), "NO")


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
            info = mappers.classify_jisu_response(200, body)
            self.assertEqual(info["category"], category, code)
            self.assertEqual(info["retryable"], retryable, code)
            self.assertEqual(info["code"], code)
        ok = mappers.classify_jisu_response(200, '{"status":0,"msg":"ok","result":[]}')
        self.assertEqual(ok["category"], "OK")
        missing = mappers.classify_jisu_response(
            200, '{"status":"101","msg":"APPKEY为空","result":""}'
        )
        self.assertEqual(missing["category"], "AUTH_MISSING")
        self.assertEqual(missing["message"], "APPKEY为空")
        self.assertEqual(
            mappers.classify_jisu_response(200, "not-json")["category"], "MALFORMED_RESPONSE"
        )
        self.assertEqual(mappers.classify_jisu_response(503, "x")["category"], "SERVER_ERROR")

    def test_aliyun_gateway_and_business_errors(self):
        missing = mappers.classify_aliyun_gateway(
            400,
            {
                "Content-Type": "application/oct-stream",
                "X-Ca-Error-Code": "A400MA",
                "X-Ca-Error-Message": (
                    "Need authorization, `X-Ca-Key` or "
                    "`Authorization: APPCODE ...` is required"
                ),
            },
            "",
        )
        self.assertEqual(missing["category"], "AUTH_MISSING")
        self.assertEqual(missing["code"], "A400MA")
        self.assertEqual(
            mappers.classify_aliyun_gateway(403, {}, "Quota Exhausted")["category"],
            "QUOTA_EXHAUSTED",
        )
        self.assertEqual(
            mappers.classify_aliyun_gateway(403, {}, "Quota Expired")["category"], "QUOTA_EXPIRED"
        )
        self.assertEqual(
            mappers.classify_aliyun_gateway(403, {}, "Unauthorized")["category"],
            "PERMISSION_DENIED",
        )
        self.assertEqual(
            mappers.classify_aliyun_gateway(400, {}, "Invalid AppCode")["category"], "AUTH_INVALID"
        )
        self.assertEqual(
            mappers.classify_aliyun_gateway(400, {}, "Invalid AppKey")["category"], "AUTH_INVALID"
        )
        self.assertEqual(
            mappers.classify_aliyun_gateway(401, {}, "Empty Signature")["category"], "AUTH_INVALID"
        )
        self.assertEqual(mappers.classify_aliyun_gateway(429, {}, "")["category"], "RATE_LIMITED")
        self.assertEqual(mappers.classify_aliyun_gateway(200, {}, "ok")["category"], "OK")
        self.assertEqual(mappers.classify_aliyun_gateway(500, {}, "")["category"], "SERVER_ERROR")
        self.assertEqual(mappers.classify_business_result("查询成功，有数据")["category"], "OK")
        self.assertEqual(
            mappers.classify_business_result("查询成功，无数据")["category"], "NO_DATA"
        )
        self.assertEqual(
            mappers.classify_business_result("609-请求过于频繁，请稍后重试")["category"],
            "RATE_LIMITED",
        )
        self.assertEqual(
            mappers.classify_business_result("606-调用超限")["category"], "RATE_LIMITED"
        )
        self.assertEqual(
            mappers.classify_business_result("500-系统维护，请稍后重试")["category"], "MAINTENANCE"
        )
        self.assertEqual(mappers.classify_business_result("610-请求超时")["category"], "TIMEOUT")
        self.assertEqual(
            mappers.classify_business_result("400-参数错误")["category"], "INVALID_PARAMS"
        )


class BudgetTests(unittest.TestCase):
    def test_budget_within_30_cny(self):
        summary = {row["id"]: row for row in probes.budget_summary(3000)}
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
        self.assertIn(
            "一千次", [p["name"] for p in summary["aliyun_cmapi00076579"]["affordable_packages"]]
        )
        self.assertFalse(
            any(p["price_fen"] < 0 for row in summary.values() for p in row["affordable_packages"])
        )
        self.assertAlmostEqual(
            probes.package_per_call_fen({"calls": 50000, "price_fen": 75000}), 1.5
        )


class ProbeTests(unittest.TestCase):
    def test_unauthenticated_probe_offline_with_fake_opener(self):
        seen_requests = []

        def fake_open(req, timeout=15):
            seen_requests.append(req)
            self.assertFalse(req.has_header("Authorization"))
            self.assertNotIn("appkey=secret", req.full_url)
            if "jisuapi" in req.full_url:
                return FakeResponse(
                    200,
                    '{"status":"101","msg":"APPKEY为空","result":""}',
                    {"Content-Type": "application/json"},
                )
            return FakeResponse(
                400,
                "",
                {
                    "Content-Type": "application/oct-stream",
                    "X-Ca-Error-Code": "A400MA",
                    "X-Ca-Error-Message": (
                        "Need authorization, `X-Ca-Key` or "
                        "`Authorization: APPCODE ...` is required"
                    ),
                    "Authorization": "should-not-leak",
                },
            )

        targets = core.load_probe_targets()[:1] + core.load_probe_targets()[4:5]
        results = probes.probe_unauthenticated(targets, opener=fake_open)
        self.assertEqual(len(seen_requests), 2)
        self.assertEqual(results[0]["classification"]["category"], "AUTH_MISSING")
        self.assertEqual(results[1]["classification"]["category"], "AUTH_MISSING")
        self.assertEqual(results[1]["response_headers"].get("x-ca-error-code"), "A400MA")
        self.assertNotIn("authorization", results[1]["response_headers"])
        self.assertNotIn("should-not-leak", json.dumps(results, ensure_ascii=False))
        summary = probes.summarize_probe_results(results)
        self.assertEqual(summary["classification_counts"], {"AUTH_MISSING": 2})
        self.assertEqual(summary["paid_quota_consumed"], 0)

    def test_probe_rejects_credentials(self):
        bad = {
            "id": "bad",
            "platform": "jisuapi",
            "method": "GET",
            "url": "https://example.invalid",
            "params": {"appkey": "real"},
        }
        with self.assertRaises(ValueError):
            probes.probe_unauthenticated(
                [bad], opener=mock.Mock(side_effect=AssertionError("must not call network"))
            )
        bad_header = {
            "id": "bad2",
            "platform": "aliyun_market",
            "method": "GET",
            "url": "https://example.invalid",
            "Authorization": "APPCODE x",
        }
        with self.assertRaises(ValueError):
            probes.probe_unauthenticated(
                [bad_header], opener=mock.Mock(side_effect=AssertionError("must not call network"))
            )


class EnvFileTests(unittest.TestCase):
    def test_load_env_file_parses_comments_blank_lines_quotes_and_export(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text(
                "# 注释行\n"
                "\n"
                "RAILWAY_JISU_APPKEY=dotenv-fake-secret\n"
                'RAILWAY_ALIYUN_APPCODE="quoted-fake-secret"\n'
                "export DEEPSEEK_MODEL='deepseek-flash'\n"
                "NOT_AN_ASSIGNMENT\n",
                encoding="utf-8",
            )
            values = core.load_env_file(path)
            self.assertEqual(
                values,
                {
                    "RAILWAY_JISU_APPKEY": "dotenv-fake-secret",
                    "RAILWAY_ALIYUN_APPCODE": "quoted-fake-secret",
                    "DEEPSEEK_MODEL": "deepseek-flash",
                },
            )

    def test_resolve_env_loads_dotenv_but_explicit_env_bypasses_and_process_env_wins(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text(
                "RAILWAY_JISU_APPKEY=dotenv-fake-secret\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=True):
                merged = core.resolve_env(None, env_file=path)
                self.assertEqual(merged["RAILWAY_JISU_APPKEY"], "dotenv-fake-secret")
                scan = core.scan_credential_env(env_file=path)
                self.assertEqual(scan["present_names"], ["RAILWAY_JISU_APPKEY"])
                self.assertFalse(scan["values_exposed"])
                self.assertNotIn("dotenv-fake-secret", json.dumps(scan, ensure_ascii=False))
            with mock.patch.dict(
                os.environ, {"RAILWAY_JISU_APPKEY": "process-override"}, clear=True
            ):
                merged = core.resolve_env(None, env_file=path)
                self.assertEqual(merged["RAILWAY_JISU_APPKEY"], "process-override")
            explicit = core.resolve_env({}, env_file=path)
            self.assertEqual(explicit, {})


if __name__ == "__main__":
    unittest.main()
