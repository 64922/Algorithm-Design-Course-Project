"""铁路数据源验证的离线错误分类、预算、探测与环境文件测试。"""

from __future__ import annotations

import json
import os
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
