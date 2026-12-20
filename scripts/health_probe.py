from __future__ import annotations

import argparse
import sys
import time

import httpx


def wait_for_health(url: str, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    last_reason = "服务尚未响应"
    with httpx.Client(timeout=2.0, trust_env=False) as client:
        while time.monotonic() < deadline:
            try:
                response = client.get(url)
                if response.status_code == 200:
                    body = response.json()
                    status = body.get("status")
                    if status in ("OK", "DEGRADED"):
                        missing = body.get("missing_capabilities") or []
                        suffix = f"；未就绪能力：{', '.join(missing)}" if missing else ""
                        print(f"健康检查通过：{status}{suffix}")
                        return True
                    last_reason = f"健康检查返回不可用状态：{status}"
                else:
                    last_reason = f"健康检查失败：HTTP {response.status_code}"
            except (httpx.HTTPError, ValueError):
                last_reason = "服务尚未响应"
            time.sleep(0.25)
    print(f"健康检查失败：{last_reason}", file=sys.stderr)
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="等待 RailMind 健康检查就绪")
    parser.add_argument("url")
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args()
    return 0 if wait_for_health(args.url, args.timeout) else 1


if __name__ == "__main__":
    raise SystemExit(main())
