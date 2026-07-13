from __future__ import annotations

from dataclasses import dataclass

from fastapi.responses import JSONResponse
from pydantic import BaseModel


class ApiError(BaseModel):
    code: str
    message: str
    details: list[str] = []
    latency_ms: float | None = None


@dataclass(frozen=True)
class VerificationFailure:
    status_code: int
    error: ApiError


def api_error(
    *,
    code: str,
    message: str,
    details: list[str] | None = None,
    latency_ms: float | None = None,
) -> ApiError:
    return ApiError(code=code, message=message, details=details or [], latency_ms=latency_ms)


def error_response_from_failure(failure: VerificationFailure) -> JSONResponse:
    content: dict[str, object] = {
        "error": failure.error.model_dump(exclude={"latency_ms"}, exclude_none=True)
    }
    if failure.error.latency_ms is not None:
        content["latency_ms"] = failure.error.latency_ms
    return JSONResponse(status_code=failure.status_code, content=content)


def error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    details: list[str] | None = None,
    latency_ms: float | None = None,
) -> JSONResponse:
    return error_response_from_failure(
        VerificationFailure(
            status_code=status_code,
            error=api_error(code=code, message=message, details=details, latency_ms=latency_ms),
        )
    )

