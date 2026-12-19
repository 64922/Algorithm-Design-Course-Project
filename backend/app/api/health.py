from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.errors import request_id_for
from app.core.startup import inspect_runtime

router = APIRouter(tags=["system"])


class CapabilityResponse(BaseModel):
    available: bool
    reason: str | None = None


class IssueResponse(BaseModel):
    code: str
    message: str


class HealthErrorResponse(BaseModel):
    code: str
    message: str
    retryable: bool
    request_id: str


class HealthResponse(BaseModel):
    status: Literal["OK", "DEGRADED", "UNAVAILABLE"]
    checks: dict[str, Literal["OK", "FAILED"]]
    capabilities: dict[str, CapabilityResponse]
    missing_capabilities: list[str]
    issues: list[IssueResponse]
    error: HealthErrorResponse | None = None


@router.get(
    "/health",
    response_model=HealthResponse,
    response_model_exclude={"error"},
    summary="检查运行条件与能力状态",
)
def health(request: Request) -> HealthResponse | JSONResponse:
    report = inspect_runtime(request.app.state.database, request.app.state.settings)
    capabilities = {
        name: CapabilityResponse(available=item.available, reason=item.reason)
        for name, item in report.capabilities.items()
    }
    issues = [IssueResponse(code=issue.code, message=issue.message) for issue in report.issues]
    missing = report.missing_capabilities

    if not report.ready:
        error = HealthErrorResponse(
            code="SERVICE_UNAVAILABLE",
            message="运行条件未满足，请查看检查项并运行 scripts/setup.ps1",
            retryable=True,
            request_id=request_id_for(request),
        )
        payload = HealthResponse(
            status="UNAVAILABLE",
            checks=report.checks,
            capabilities=capabilities,
            missing_capabilities=missing,
            issues=issues,
            error=error,
        )
        return JSONResponse(status_code=503, content=jsonable_encoder(payload))

    status: Literal["OK", "DEGRADED"] = "DEGRADED" if missing else "OK"
    return HealthResponse(
        status=status,
        checks=report.checks,
        capabilities=capabilities,
        missing_capabilities=missing,
        issues=issues,
    )
