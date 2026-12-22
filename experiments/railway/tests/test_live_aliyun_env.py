"""阿里云市场候选与环境文件读取的离线 live 验证测试。"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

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


class LiveAliyunTests(unittest.TestCase):
    def test_live_aliyun_harness_with_fake_credentials_redacts(self):
        secret = "fake-appcode-98765"
        payload = core.load_json("chengshu_mapping_fixture.json", base=core.SAMPLES_DIR)
        calls = []

        def fake_open(req, timeout=15):
            calls.append(req)
            self.assertEqual(req.get_header("Authorization"), f"APPCODE {secret}")
            return FakeResponse(200, json.dumps(payload, ensure_ascii=False))

        routes = core.load_routes()[:1]
        result = live.verify_live(
            "aliyun_cmapi00073741",
            routes=routes,
            env={"RAILWAY_ALIYUN_APPCODE": secret},
            opener=fake_open,
        )
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["requests_made"], 1)
        self.assertTrue(result["verified"])
        self.assertEqual(result["results"][0]["status"], "OK")
        self.assertEqual(result["results"][0]["mapped_train_count"], 1)
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn(secret, serialized)
        self.assertEqual(result["results"][0]["classification"]["category"], "OK")

        # 网极 /stops 因 train_no 文档矛盾默认跳过，不误报已验证
        def forbid_network(*args, **kwargs):
            raise AssertionError("should skip /stops")

        wangji = live.verify_live(
            "aliyun_cmapi00076579",
            routes=routes,
            env={"RAILWAY_ALIYUN_APPCODE": secret},
            opener=forbid_network,
        )
        self.assertEqual(wangji["status"], "BLOCKED")
        self.assertEqual(wangji["requests_made"], 0)
        self.assertFalse(wangji["verified"])
        self.assertEqual(wangji["results"][0]["status"], "SKIPPED")

    def test_live_aliyun_http_errors_auth_missing_and_malformed_json(self):
        secret = "fake-appcode-errors"
        headers_400 = {
            "Content-Type": "application/oct-stream",
            "X-Ca-Error-Code": "A400MA",
            "X-Ca-Error-Message": "Need authorization",
            "Authorization": f"APPCODE {secret}",
        }
        cases = [
            (fake_http_error(400, "", headers_400), "AUTH_MISSING"),
            (fake_http_error(403, "Unauthorized"), "PERMISSION_DENIED"),
            (fake_http_error(500, "server error"), "SERVER_ERROR"),
        ]
        for error, category in cases:
            def failing(req, timeout=15, error=error):
                raise error

            result = live.verify_live(
                "aliyun_cmapi00073741",
                routes=core.load_routes()[:1],
                env={"RAILWAY_ALIYUN_APPCODE": secret},
                opener=failing,
            )
            self.assertEqual(result["status"], "COMPLETED")
            self.assertFalse(result["verified"])
            entry = result["results"][0]
            self.assertEqual(entry["classification"]["category"], category)
            self.assertEqual(entry["status"], "FAILED")
            self.assertNotIn("authorization", entry["response_headers"])
            serialized = json.dumps(result, ensure_ascii=False)
            self.assertNotIn(secret, serialized)

        result = live.verify_live(
            "aliyun_cmapi00073741",
            routes=core.load_routes()[:1],
            env={"RAILWAY_ALIYUN_APPCODE": secret},
            opener=lambda req, timeout=15: FakeResponse(200, "not-json"),
        )
        self.assertEqual(result["results"][0]["classification"]["category"], "MALFORMED_RESPONSE")
        self.assertFalse(result["verified"])

        def network_failure(req, timeout=15):
            raise urllib.error.URLError("connection refused")

        result = live.verify_live(
            "aliyun_cmapi00073741",
            routes=core.load_routes()[:1],
            env={"RAILWAY_ALIYUN_APPCODE": secret},
            opener=network_failure,
        )
        self.assertEqual(result["results"][0]["classification"]["category"], "NETWORK_ERROR")
        self.assertFalse(result["verified"])
        self.assertNotIn(secret, json.dumps(result, ensure_ascii=False))

    def test_live_aliyun_no_data_and_zero_mapped_trains_do_not_verify(self):
        secret = "fake-appcode-nodata"
        bodies = [
            "查询成功，无数据",
            json.dumps({"data": {"detail": []}}),
            json.dumps({"data": {}}),
        ]
        for body in bodies:
            result = live.verify_live(
                "aliyun_cmapi00073741",
                routes=core.load_routes()[:1],
                env={"RAILWAY_ALIYUN_APPCODE": secret},
                opener=lambda req, timeout=15, body=body: FakeResponse(200, body),
            )
            self.assertEqual(result["status"], "COMPLETED")
            self.assertFalse(result["verified"], body)
            self.assertEqual(result["results"][0]["status"], "FAILED", body)
            self.assertTrue(result["results"][0]["verification_issues"], body)

    def test_live_aliyun_unmapped_candidate_requires_json_object(self):
        secret = "fake-appcode-unmapped"
        result = live.verify_live(
            "aliyun_cmapi00071761",
            routes=core.load_routes()[:1],
            env={"RAILWAY_ALIYUN_APPCODE": secret},
            opener=lambda req, timeout=15: FakeResponse(200, json.dumps({"status": "ok"})),
        )
        self.assertTrue(result["verified"])
        self.assertEqual(result["results"][0]["mapped_train_count"], 0)

        result = live.verify_live(
            "aliyun_cmapi00071761",
            routes=core.load_routes()[:1],
            env={"RAILWAY_ALIYUN_APPCODE": secret},
            opener=lambda req, timeout=15: FakeResponse(200, "not-json"),
        )
        self.assertFalse(result["verified"])


class LiveEnvFileTests(unittest.TestCase):
    def test_verify_live_reads_dotenv_when_env_not_passed_and_explicit_env_bypasses(self):
        secret = "fake-dotenv-jisu-secret-42"
        ticket_body = json.dumps(documented_ticket_payload(), ensure_ascii=False)
        line_body = json.dumps(documented_line_payload(), ensure_ascii=False)
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / ".env"
            env_path.write_text(
                "# 本地凭据示例\n\n"
                f"RAILWAY_JISU_APPKEY={secret}\n"
                f"RAILWAY_ALIYUN_APPCODE={secret}\n",
                encoding="utf-8",
            )

            def fake_open(req, timeout=15):
                if "/train/ticket" in req.full_url:
                    self.assertIn(f"appkey={secret}", req.full_url)
                    return FakeResponse(200, ticket_body)
                return FakeResponse(200, line_body)

            with mock.patch.dict(os.environ, {}, clear=True):
                result = live.verify_live(
                    "jisuapi_official",
                    routes=core.load_routes()[:1],
                    env=None,
                    opener=fake_open,
                    env_file=env_path,
                )
            self.assertEqual(result["status"], "COMPLETED")
            self.assertTrue(result["verified"])
            self.assertNotIn(secret, json.dumps(result, ensure_ascii=False))

            def forbid_network(*args, **kwargs):
                raise AssertionError("explicit env must bypass dotenv")

            blocked = live.verify_live(
                "jisuapi_official",
                routes=core.load_routes()[:1],
                env={},
                opener=forbid_network,
                env_file=env_path,
            )
            self.assertEqual(blocked["status"], "BLOCKED")
            self.assertEqual(blocked["requests_made"], 0)


if __name__ == "__main__":
    unittest.main()
