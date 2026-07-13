from __future__ import annotations

import asyncio
from collections.abc import Iterable
from time import perf_counter
from typing import Any, Protocol

from fastapi import UploadFile
from pydantic import BaseModel

from app.comparison import ApplicationData, ExtractedLabel, VerificationResult, verify_label
from app.settings import settings
from app.verification.errors import ApiError, VerificationFailure, api_error
from app.verification.latency import log_batch_latency
from app.vision.service import VisionConfigurationError, VisionExtractionError, VisionImageError, VisionTimeoutError

DEFAULT_BATCH_MAX_ITEMS = 5
DEFAULT_BATCH_VERIFY_CONCURRENCY = 3
DEFAULT_BATCH_VERIFY_DEADLINE_SECONDS = 4.8
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
SUPPORTED_IMAGE_CONTENT_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
REQUIRED_APPLICATION_FIELDS = tuple(ApplicationData.model_fields)


class VisionServiceProtocol(Protocol):
    def extract_label(self, image_bytes: bytes, content_type: str | None = None) -> ExtractedLabel:
        """Extract label data from uploaded image bytes."""


class BatchSummary(BaseModel):
    total: int
    passed: int
    needs_review: int
    errors: int


class BatchItemResult(BaseModel):
    index: int
    filename: str
    status: str
    result: VerificationResult | None = None
    error: ApiError | None = None


class BatchVerificationResult(BaseModel):
    summary: BatchSummary
    results: list[BatchItemResult]
    latency_ms: float


def summarize_batch_results(results: list[BatchItemResult]) -> BatchSummary:
    return BatchSummary(
        total=len(results),
        passed=sum(1 for item in results if item.status == "APPROVED"),
        needs_review=sum(1 for item in results if item.status == "NEEDS_REVIEW"),
        errors=sum(1 for item in results if item.status == "ERROR"),
    )


async def verify_batch_item(
    *,
    index: int,
    image: UploadFile,
    application_payload: Any,
    vision_service: VisionServiceProtocol,
    semaphore: asyncio.Semaphore,
) -> BatchItemResult:
    item_start = perf_counter()
    filename = upload_filename(image, index)

    try:
        content_type_error = validate_content_type_error(image.content_type)
        if content_type_error is not None:
            return batch_error_result(index=index, filename=filename, error=content_type_error)

        image_bytes = await image.read()
        image_error = validate_image_bytes_error(image_bytes)
        if image_error is not None:
            return batch_error_result(index=index, filename=filename, error=image_error)

        application, application_error = parse_application_payload(application_payload)
        if application_error is not None:
            return batch_error_result(index=index, filename=filename, error=application_error)

        assert application is not None
        async with semaphore:
            extracted = await asyncio.to_thread(vision_service.extract_label, image_bytes, content_type=image.content_type)
        outcome = verify_label(application, extracted)
        outcome.latency_ms = elapsed_ms(item_start)
        outcome.extracted_field_count = count_extracted_fields(extracted)
        outcome.extraction_status = extraction_status_for_count(outcome.extracted_field_count)
        outcome.vision_model = vision_model_name(vision_service)
        outcome.timings_ms = verification_timings(vision_service, outcome.latency_ms, 0.0)
        return BatchItemResult(
            index=index,
            filename=filename,
            status=outcome.verdict,
            result=outcome,
        )
    except (VisionConfigurationError, VisionImageError, VisionTimeoutError, VisionExtractionError):
        return batch_error_result(
            index=index,
            filename=filename,
            error=api_error(
                code="vision_extraction_failed",
                message="This label could not be read. Please try a clearer photo.",
                latency_ms=elapsed_ms(item_start),
            ),
        )
    except Exception:
        return batch_error_result(
            index=index,
            filename=filename,
            error=api_error(
                code="vision_extraction_failed",
                message="This label could not be read. Please try a clearer photo.",
                latency_ms=elapsed_ms(item_start),
            ),
        )


def batch_error_result(*, index: int, filename: str, error: ApiError) -> BatchItemResult:
    return BatchItemResult(index=index, filename=filename, status="ERROR", error=error)


def upload_filename(upload: UploadFile, index: int) -> str:
    return upload.filename or f"label-{index + 1}"


def validate_content_type_error(content_type: str | None) -> ApiError | None:
    normalized_content_type = normalize_content_type(content_type)
    if normalized_content_type in SUPPORTED_IMAGE_CONTENT_TYPES:
        return None
    return api_error(
        code="unsupported_image_type",
        message="Upload a JPEG, PNG, or WebP image.",
        details=[f"Unsupported file type: {content_type or 'unknown'}."],
    )


def validate_image_bytes_error(image_bytes: bytes) -> ApiError | None:
    if not image_bytes:
        return api_error(
            code="empty_image",
            message="Upload a non-empty image file.",
            details=["Label Image File must not be empty."],
        )
    if len(image_bytes) > MAX_UPLOAD_BYTES:
        return api_error(
            code="image_too_large",
            message="Upload an image smaller than 10 MiB.",
            details=[f"Label Image File size is {len(image_bytes)} bytes; maximum is {MAX_UPLOAD_BYTES} bytes."],
        )
    return None


def parse_application_payload(payload: Any) -> tuple[ApplicationData | None, ApiError | None]:
    if not isinstance(payload, dict):
        return None, api_error(
            code="invalid_application_data",
            message="Application data must be a JSON object.",
            details=["Application Details must contain the seven required fields."],
        )

    details = validate_application_payload(payload)
    if details:
        return None, api_error(
            code="invalid_application_data",
            message="Application data is missing required label values.",
            details=details,
        )

    values = {field_name: payload[field_name] for field_name in REQUIRED_APPLICATION_FIELDS}
    return ApplicationData(**values), None


def validate_application_payload(payload: dict[str, Any]) -> list[str]:
    details: list[str] = []
    unknown_fields = sorted(set(payload) - set(REQUIRED_APPLICATION_FIELDS))
    for field_name in unknown_fields:
        details.append(f"{field_name} is not an allowed application field.")
    for field_name in REQUIRED_APPLICATION_FIELDS:
        if field_name not in payload:
            details.append(f"{field_name.replace('_', ' ').title()} is required.")
            continue
        value = payload[field_name]
        if value is None:
            details.append(f"{field_name.replace('_', ' ').title()} is required.")
        elif not isinstance(value, str):
            details.append(f"{field_name.replace('_', ' ').title()} must be a string.")
        elif not value.strip():
            details.append(f"{field_name.replace('_', ' ').title()} must not be blank.")
    return details


def normalize_content_type(content_type: str | None) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def elapsed_ms(start: float) -> float:
    return round((perf_counter() - start) * 1000, 2)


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
    last_model_used = getattr(vision_service, "last_model_used", None)
    if isinstance(last_model_used, str) and last_model_used.strip():
        return last_model_used

    model = getattr(vision_service, "model", None)
    if isinstance(model, str) and model.strip():
        return model
    return vision_service.__class__.__name__


def verification_timings(
    vision_service: VisionServiceProtocol,
    extraction_total_ms: float,
    comparison_ms: float,
) -> dict[str, float]:
    timings: dict[str, float] = {
        "extraction_total_ms": extraction_total_ms,
        "comparison_ms": comparison_ms,
    }
    raw_vision_timings = getattr(vision_service, "last_timings_ms", None)
    if isinstance(raw_vision_timings, dict):
        for key, value in raw_vision_timings.items():
            if isinstance(key, str) and isinstance(value, (int, float)):
                timings[f"vision_{key}"] = round(float(value), 2)
    return timings
