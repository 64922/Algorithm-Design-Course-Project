"""离线自动化测试：默认不发起任何网络请求、不消耗外部额度。

兼容 pytest 与标准库 unittest；在 railmind 环境可运行：
  python -m unittest discover -s experiments/railway/tests -v
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
