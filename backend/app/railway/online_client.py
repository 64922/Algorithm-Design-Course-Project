"""极速数据官方只读在线客户端（有界超时/响应大小、可取消、无自动重试）。

密钥只从后端配置读取并仅作为请求查询参数发送；日志、异常与结果不包含密钥值、
完整请求 URL、上游正文或异常栈。仅调用只读 `/train/ticket` 与 `/train/line`，
不调用任何写库存或订单接口。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable

import httpx
from pydantic import SecretStr

from app.railway.online_errors import (
    OnlineRailwayError,
    cancelled_error,
    error_from_http_status,
    error_from_jisu_status,
    malformed_error,
    network_error,
    not_configured_error,
    response_too_large_error,
    timeout_error,
)

DEFAULT_TIMEOUT_SECONDS = 8.0
DEFAULT_MAX_RESPONSE_BYTES = 2_000_000

CancelCheck = Callable[[], bool]


def _secret_value(value: str | SecretStr) -> str:
    if isinstance(value, SecretStr):
        return value.get_secret_value().strip()
    return str(value).strip()


class JisuOnlineClient:
    """极速数据官方 /train/ticket 与 /train/line 的同步只读客户端。"""

    def __init__(
        self,
        *,
        appkey: str | SecretStr,
        base_url: str = "https://api.jisuapi.com",
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        transport: httpx.BaseTransport | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("在线铁路查询超时必须大于 0")
        if max_response_bytes <= 0:
            raise ValueError("在线铁路查询最大响应字节必须大于 0")
        self._appkey = _secret_value(appkey)
        self._base_url = base_url.strip().rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes
        self._transport = transport
        self._monotonic = monotonic
        # 避免 HTTP 客户端库在 INFO/DEBUG 日志中打印带凭据查询参数的完整 URL。
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)

    def __repr__(self) -> str:
        return (
            f"JisuOnlineClient(base_url={self._base_url!r}, "
            f"timeout_seconds={self._timeout_seconds!r})"
        )

    def fetch_ticket(
        self,
        start: str,
        end: str,
        date_text: str,
        *,
        cancel_check: CancelCheck | None = None,
    ) -> dict[str, object]:
        return self._request(
            "/train/ticket",
            {"start": start, "end": end, "date": date_text},
            cancel_check=cancel_check,
        )

    def fetch_line(
        self,
        trainno: str,
        date_text: str,
        *,
        cancel_check: CancelCheck | None = None,
    ) -> dict[str, object]:
        return self._request(
            "/train/line",
            {"trainno": trainno, "date": date_text},
            cancel_check=cancel_check,
        )

    def _request(
        self,
        path: str,
        params: dict[str, str],
        *,
        cancel_check: CancelCheck | None,
    ) -> dict[str, object]:
        started = self._monotonic()
        deadline = started + self._timeout_seconds

        def check_abort() -> None:
            if cancel_check is not None and cancel_check():
                raise cancelled_error()
            if self._monotonic() >= deadline:
                raise timeout_error()

        check_abort()
        if not self._appkey:
            raise not_configured_error()
        query = {"appkey": self._appkey, **params}
        url = f"{self._base_url}{path}"
        try:
            with httpx.Client(
                timeout=self._timeout_seconds,
                transport=self._transport,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                with client.stream("GET", url, params=query) as response:
                    check_abort()
                    if response.status_code != 200:
                        raise error_from_http_status(response.status_code)
                    chunks: list[bytes] = []
                    total = 0
                    iterator = response.iter_bytes()
                    while True:
                        check_abort()
                        try:
                            chunk = next(iterator)
                        except StopIteration:
                            break
                        check_abort()
                        if total + len(chunk) > self._max_response_bytes:
                            raise response_too_large_error()
                        chunks.append(chunk)
                        total += len(chunk)
                    check_abort()
        except OnlineRailwayError:
            raise
        except httpx.TimeoutException:
            raise timeout_error() from None
        except httpx.RequestError:
            raise network_error() from None
        body = b"".join(chunks).decode("utf-8", errors="replace")
        return self._parse_payload(body)

    @staticmethod
    def _parse_payload(body: str) -> dict[str, object]:
        try:
            payload = json.loads(body)
        except (ValueError, TypeError):
            raise malformed_error() from None
        if not isinstance(payload, dict):
            raise malformed_error()
        status_text = str(payload.get("status", "")).strip()
        if not status_text:
            raise malformed_error()
        error = error_from_jisu_status(status_text)
        if error is not None:
            raise error
        return payload


__all__ = [
    "DEFAULT_MAX_RESPONSE_BYTES",
    "DEFAULT_TIMEOUT_SECONDS",
    "CancelCheck",
    "JisuOnlineClient",
]
