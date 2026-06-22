from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from time import perf_counter
from typing import Any, Protocol

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.comparison import ApplicationData, ExtractedLabel, VerificationResult, verify_label
from app.settings import settings
from app.vision.service import VisionConfigurationError, VisionExtractionError, VisionTimeoutError, VisionService

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
VERIFY_BUDGET_MS = 5000.0
DEFAULT_VERIFY_DEADLINE_SECONDS = 4.5
SUPPORTED_IMAGE_CONTENT_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
REQUIRED_APPLICATION_FIELDS = tuple(ApplicationData.model_fields)


class VisionServiceProtocol(Protocol):
    def extract_label(self, image_bytes: bytes, content_type: str | None = None) -> ExtractedLabel:
        """Extract label data from uploaded image bytes."""


VisionServiceFactory = Callable[[], VisionServiceProtocol]

router = APIRouter()


def get_vision_service() -> VisionServiceFactory:
    return VisionService


@router.post("/verify", response_model=VerificationResult)
async def verify(
    image: UploadFile | None = File(default=None),
    application_data: str | None = Form(default=None),
    vision_service_factory: VisionServiceFactory = Depends(get_vision_service),
) -> VerificationResult | JSONResponse:
    base_errors = _validate_required_parts(image=image, application_data=application_data)
    if base_errors:
        return error_response(
            status_code=422,
            code="invalid_request",
            message="Upload an image and the required application data.",
            details=base_errors,
        )

    assert image is not None
    assert application_data is not None

    content_type = _normalize_content_type(image.content_type)
    if content_type not in SUPPORTED_IMAGE_CONTENT_TYPES:
        return error_response(
            status_code=415,
            code="unsupported_image_type",
            message="Upload a JPEG, PNG, or WebP image.",
            details=[f"Unsupported image content type: {image.content_type or 'unknown'}."],
        )

    image_bytes = await image.read()
    image_error = _validate_image_bytes(image_bytes)
    if image_error is not None:
        return image_error

    application, application_error = _parse_application_data(application_data)
    if application_error is not None:
        return application_error

    start = perf_counter()
    try:
        vision_service = vision_service_factory()
        extracted = await asyncio.wait_for(
            run_in_threadpool(
                vision_service.extract_label,
                image_bytes,
                content_type=content_type,
            ),
            timeout=_resolve_verify_deadline_seconds(),
        )
        result = verify_label(application, extracted)
    except VisionConfigurationError:
        elapsed_ms = _elapsed_ms(start)
        _log_latency(elapsed_ms=elapsed_ms, verdict="ERROR")
        logger.warning("Vision service is not configured for verification.")
        return error_response(
            status_code=503,
            code="vision_service_unavailable",
            message="Label reading is not configured yet. Please contact support.",
        )
    except (asyncio.TimeoutError, TimeoutError, VisionTimeoutError):
        elapsed_ms = _elapsed_ms(start)
        _log_latency(elapsed_ms=elapsed_ms, verdict="TIMEOUT")
        logger.warning("Vision extraction exceeded the verification deadline.")
        return error_response(
            status_code=504,
            code="vision_timeout",
            message="Label reading took too long. Please try a clearer, closer photo.",
            latency_ms=elapsed_ms,
        )
    except VisionExtractionError:
        elapsed_ms = _elapsed_ms(start)
        _log_latency(elapsed_ms=elapsed_ms, verdict="ERROR")
        logger.warning("Vision extraction failed before comparison.")
        return error_response(
            status_code=502,
            code="vision_extraction_failed",
            message="We could not read the label image. Please try again.",
            latency_ms=elapsed_ms,
        )
    except Exception:
        elapsed_ms = _elapsed_ms(start)
        _log_latency(elapsed_ms=elapsed_ms, verdict="ERROR")
        logger.exception("Vision extraction failed unexpectedly.")
        return error_response(
            status_code=502,
            code="vision_extraction_failed",
            message="We could not read the label image. Please try again.",
            latency_ms=elapsed_ms,
        )

    elapsed_ms = _elapsed_ms(start)
    result.latency_ms = elapsed_ms
    result.extracted_field_count = count_extracted_fields(extracted)
    result.extraction_status = extraction_status_for_count(result.extracted_field_count)
    result.vision_model = vision_model_name(vision_service)
    _log_latency(elapsed_ms=elapsed_ms, verdict=result.verdict)
    return result


def error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    details: list[str] | None = None,
    latency_ms: float | None = None,
) -> JSONResponse:
    content: dict[str, object] = {
        "error": {
            "code": code,
            "message": message,
            "details": details or [],
        }
    }
    if latency_ms is not None:
        content["latency_ms"] = latency_ms

    return JSONResponse(
        status_code=status_code,
        content=content,
    )


def request_validation_error_response(exc: RequestValidationError) -> JSONResponse:
    return error_response(
        status_code=422,
        code="invalid_request",
        message="The request could not be validated.",
        details=_format_validation_errors(exc.errors()),
    )


def _validate_required_parts(*, image: UploadFile | None, application_data: str | None) -> list[str]:
    errors: list[str] = []
    if image is None:
        errors.append("image is required.")
    if application_data is None or not application_data.strip():
        errors.append("application_data is required.")
    return errors


def _validate_image_bytes(image_bytes: bytes) -> JSONResponse | None:
    if not image_bytes:
        return error_response(
            status_code=422,
            code="empty_image",
            message="Upload a non-empty image file.",
            details=["image must not be empty."],
        )
    if len(image_bytes) > MAX_UPLOAD_BYTES:
        return error_response(
            status_code=413,
            code="image_too_large",
            message="Upload an image smaller than 10 MiB.",
            details=[f"image size is {len(image_bytes)} bytes; maximum is {MAX_UPLOAD_BYTES} bytes."],
        )
    return None


def _parse_application_data(raw_application_data: str) -> tuple[ApplicationData | None, JSONResponse | None]:
    try:
        payload = json.loads(raw_application_data)
    except json.JSONDecodeError:
        return None, error_response(
            status_code=422,
            code="invalid_application_data",
            message="Application data must be valid JSON.",
            details=["application_data must be a JSON object."],
        )

    if not isinstance(payload, dict):
        return None, error_response(
            status_code=422,
            code="invalid_application_data",
            message="Application data must be a JSON object.",
            details=["application_data must contain the seven required fields."],
        )

    details = _validate_application_payload(payload)
    if details:
        return None, error_response(
            status_code=422,
            code="invalid_application_data",
            message="Application data is missing required label values.",
            details=details,
        )

    values = {field_name: payload[field_name] for field_name in REQUIRED_APPLICATION_FIELDS}
    return ApplicationData(**values), None


def _validate_application_payload(payload: dict[str, Any]) -> list[str]:
    details: list[str] = []
    unknown_fields = sorted(set(payload) - set(REQUIRED_APPLICATION_FIELDS))
    for field_name in unknown_fields:
        details.append(f"{field_name} is not an allowed application field.")

    for field_name in REQUIRED_APPLICATION_FIELDS:
        if field_name not in payload:
            details.append(f"{field_name} is required.")
            continue

        value = payload[field_name]
        if value is None:
            details.append(f"{field_name} is required.")
        elif not isinstance(value, str):
            details.append(f"{field_name} must be a string.")
        elif not value.strip():
            details.append(f"{field_name} must not be blank.")

    return details


def _normalize_content_type(content_type: str | None) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def _elapsed_ms(start: float) -> float:
    return round((perf_counter() - start) * 1000, 2)


def _log_latency(*, elapsed_ms: float, verdict: str) -> None:
    logger.info("Verification completed in %.2f ms with verdict %s.", elapsed_ms, verdict)
    if elapsed_ms > VERIFY_BUDGET_MS:
        logger.warning("Verification exceeded 5-second budget: %.2f ms.", elapsed_ms)


def _format_validation_errors(errors: list[dict[str, Any]]) -> list[str]:
    details: list[str] = []
    for error in errors:
        location = ".".join(str(part) for part in error.get("loc", ()) if part not in {"body", "form"})
        message = str(error.get("msg", "Invalid value."))
        details.append(f"{location}: {message}" if location else message)
    return details


def _resolve_verify_deadline_seconds() -> float:
    try:
        deadline_seconds = float(settings.verify_deadline_seconds)
    except (TypeError, ValueError):
        return DEFAULT_VERIFY_DEADLINE_SECONDS

    return deadline_seconds if deadline_seconds > 0 else DEFAULT_VERIFY_DEADLINE_SECONDS


def count_extracted_fields(extracted: ExtractedLabel) -> int:
    return sum(
        1
        for field_name in REQUIRED_APPLICATION_FIELDS
        if (value := getattr(extracted, field_name)) is not None and value.strip()
    )


def extraction_status_for_count(extracted_field_count: int) -> str:
    if extracted_field_count == 0:
        return "EMPTY"
    if extracted_field_count == len(REQUIRED_APPLICATION_FIELDS):
        return "COMPLETE"
    return "PARTIAL"


def vision_model_name(vision_service: VisionServiceProtocol) -> str:
    model = getattr(vision_service, "model", None)
    if isinstance(model, str) and model.strip():
        return model
    return vision_service.__class__.__name__
