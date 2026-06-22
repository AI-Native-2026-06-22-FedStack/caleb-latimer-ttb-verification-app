from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from time import perf_counter
from typing import Any, Literal, Protocol

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.comparison import ApplicationData, ExtractedLabel, VerificationResult, verify_label
from app.settings import settings
from app.vision.service import (
    VisionConfigurationError,
    VisionExtractionError,
    VisionImageError,
    VisionTimeoutError,
    VisionService,
)

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
VERIFY_BUDGET_MS = 5000.0
DEFAULT_VERIFY_DEADLINE_SECONDS = 4.8
DEFAULT_BATCH_MAX_ITEMS = 5
DEFAULT_BATCH_VERIFY_CONCURRENCY = 3
DEFAULT_BATCH_VERIFY_DEADLINE_SECONDS = 4.8
SUPPORTED_IMAGE_CONTENT_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
REQUIRED_APPLICATION_FIELDS = tuple(ApplicationData.model_fields)
FIELD_LABELS = {
    "brand_name": "Brand Name",
    "class_type": "Type of Product",
    "producer_name": "Producer or Bottler",
    "country_of_origin": "Country",
    "alcohol_by_volume": "Alcohol Percentage",
    "net_contents": "Bottle Size",
    "government_warning": "Government Warning",
}


class VisionServiceProtocol(Protocol):
    def extract_label(self, image_bytes: bytes, content_type: str | None = None) -> ExtractedLabel:
        """Extract label data from uploaded image bytes."""


VisionServiceFactory = Callable[[], VisionServiceProtocol]
BatchItemStatus = Literal["PASS", "NEEDS_REVIEW", "ERROR"]

router = APIRouter()


class ApiError(BaseModel):
    code: str
    message: str
    details: list[str] = []
    latency_ms: float | None = None


class BatchSummary(BaseModel):
    total: int
    passed: int
    needs_review: int
    errors: int


class BatchItemResult(BaseModel):
    index: int
    filename: str
    status: BatchItemStatus
    result: VerificationResult | None = None
    error: ApiError | None = None


class BatchVerificationResult(BaseModel):
    summary: BatchSummary
    results: list[BatchItemResult]
    latency_ms: float


@dataclass(frozen=True)
class VerificationFailure:
    status_code: int
    error: ApiError


def get_vision_service() -> VisionServiceFactory:
    return VisionService


@router.post("/verify", response_model=VerificationResult)
async def verify(
    image: UploadFile | None = File(default=None),
    application_data: str | None = Form(default=None),
    vision_service_factory: VisionServiceFactory = Depends(get_vision_service),
) -> VerificationResult | JSONResponse:
    request_start = perf_counter()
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
    content_type_error = _validate_content_type_error(image.content_type)
    if content_type_error is not None:
        return error_response_from_failure(VerificationFailure(status_code=415, error=content_type_error))

    image_bytes = await image.read()
    image_error = _validate_image_bytes(image_bytes)
    if image_error is not None:
        return image_error

    application, application_error = _parse_application_data(application_data)
    if application_error is not None:
        return application_error

    outcome = await _verify_application_image(
        application=application,
        image_bytes=image_bytes,
        content_type=content_type,
        vision_service_factory=vision_service_factory,
    )
    if isinstance(outcome, VerificationFailure):
        return error_response_from_failure(outcome)

    request_total_ms = _elapsed_ms(request_start)
    outcome.latency_ms = request_total_ms
    outcome.timings_ms = {
        **(outcome.timings_ms or {}),
        "request_total_ms": request_total_ms,
    }
    return outcome


@router.post("/verify/batch", response_model=BatchVerificationResult, response_model_exclude_none=True)
async def verify_batch(
    images: list[UploadFile] | None = File(default=None),
    application_data: str | None = Form(default=None),
    vision_service_factory: VisionServiceFactory = Depends(get_vision_service),
) -> BatchVerificationResult | JSONResponse:
    batch_start = perf_counter()

    base_errors = _validate_batch_required_parts(images=images, application_data=application_data)
    if base_errors:
        return error_response(
            status_code=422,
            code="invalid_request",
            message="Upload at least one image and matching application data.",
            details=base_errors,
        )

    assert images is not None
    assert application_data is not None

    batch_payload, payload_error = _parse_batch_application_data(application_data)
    if payload_error is not None:
        return error_response_from_failure(VerificationFailure(status_code=422, error=payload_error))

    assert batch_payload is not None
    max_items = _resolve_batch_max_items()
    if len(images) > max_items:
        return error_response(
            status_code=422,
            code="batch_too_large",
            message=f"Check no more than {max_items} labels at one time.",
            details=[f"{len(images)} images were uploaded; maximum is {max_items}."],
        )

    if len(batch_payload) != len(images):
        return error_response(
            status_code=422,
            code="batch_count_mismatch",
            message="Each label image needs one matching set of application details.",
            details=[
                f"{len(images)} image(s) were uploaded, but Application Details contains {len(batch_payload)} item(s)."
            ],
        )

    concurrency = min(_resolve_batch_verify_concurrency(), max(1, len(images)))
    semaphore = asyncio.Semaphore(concurrency)
    tasks = [
        asyncio.create_task(
            _verify_batch_item(
                index=index,
                image=image,
                application_payload=application_payload,
                vision_service_factory=vision_service_factory,
                semaphore=semaphore,
            )
        )
        for index, (image, application_payload) in enumerate(zip(images, batch_payload, strict=True))
    ]

    done, pending = await asyncio.wait(tasks, timeout=_resolve_batch_deadline_seconds())
    results: list[BatchItemResult] = []
    for index, task in enumerate(tasks):
        if task in done:
            try:
                results.append(task.result())
            except Exception:
                logger.exception("Batch item %s failed unexpectedly.", index)
                results.append(
                    _batch_error_result(
                        index=index,
                        filename=_upload_filename(images[index], index),
                        error=api_error(
                            code="vision_extraction_failed",
                            message="This label could not be read. Please try a clearer photo.",
                            latency_ms=_elapsed_ms(batch_start),
                        ),
                    )
                )
        else:
            task.cancel()
            results.append(
                _batch_error_result(
                    index=index,
                    filename=_upload_filename(images[index], index),
                    error=api_error(
                        code="vision_timeout",
                        message="This label took too long to read. Please try a clearer, closer photo.",
                        latency_ms=_elapsed_ms(batch_start),
                    ),
                )
            )

    if pending:
        await asyncio.gather(*pending, return_exceptions=True)

    results.sort(key=lambda item: item.index)
    latency_ms = _elapsed_ms(batch_start)
    summary = summarize_batch_results(results)
    _log_batch_latency(elapsed_ms=latency_ms, summary=summary)
    return BatchVerificationResult(summary=summary, results=results, latency_ms=latency_ms)


async def _verify_application_image(
    *,
    application: ApplicationData,
    image_bytes: bytes,
    content_type: str,
    vision_service_factory: VisionServiceFactory,
) -> VerificationResult | VerificationFailure:
    start = perf_counter()
    try:
        vision_service, extracted = await asyncio.wait_for(
            run_in_threadpool(
                _extract_with_new_vision_service,
                vision_service_factory,
                image_bytes,
                content_type,
            ),
            timeout=_resolve_verify_deadline_seconds(),
        )
        comparison_start = perf_counter()
        result = verify_label(application, extracted)
        comparison_ms = _elapsed_ms(comparison_start)
    except VisionConfigurationError:
        elapsed_ms = _elapsed_ms(start)
        _log_latency(elapsed_ms=elapsed_ms, verdict="ERROR")
        logger.warning("Vision service is not configured for verification.")
        return VerificationFailure(
            status_code=503,
            error=api_error(
                code="vision_service_unavailable",
                message="Label reading is not configured yet. Please contact support.",
                latency_ms=elapsed_ms,
            ),
        )
    except VisionImageError:
        elapsed_ms = _elapsed_ms(start)
        _log_latency(elapsed_ms=elapsed_ms, verdict="ERROR")
        logger.warning("Uploaded image could not be decoded.")
        return VerificationFailure(
            status_code=422,
            error=api_error(
                code="invalid_image",
                message="The image file could not be opened. Upload a JPEG, PNG, or WebP image.",
                details=["Label Image File could not be opened as an image."],
                latency_ms=elapsed_ms,
            ),
        )
    except (asyncio.TimeoutError, TimeoutError, VisionTimeoutError):
        elapsed_ms = _elapsed_ms(start)
        _log_latency(elapsed_ms=elapsed_ms, verdict="TIMEOUT")
        logger.warning("Vision extraction exceeded the verification deadline.")
        return VerificationFailure(
            status_code=504,
            error=api_error(
                code="vision_timeout",
                message="Label reading took too long. Please try a clearer, closer photo.",
                latency_ms=elapsed_ms,
            ),
        )
    except VisionExtractionError:
        elapsed_ms = _elapsed_ms(start)
        _log_latency(elapsed_ms=elapsed_ms, verdict="ERROR")
        logger.warning("Vision extraction failed before comparison.")
        return VerificationFailure(
            status_code=502,
            error=api_error(
                code="vision_extraction_failed",
                message="We could not read the label image. Please try again.",
                latency_ms=elapsed_ms,
            ),
        )
    except Exception:
        elapsed_ms = _elapsed_ms(start)
        _log_latency(elapsed_ms=elapsed_ms, verdict="ERROR")
        logger.exception("Vision extraction failed unexpectedly.")
        return VerificationFailure(
            status_code=502,
            error=api_error(
                code="vision_extraction_failed",
                message="We could not read the label image. Please try again.",
                latency_ms=elapsed_ms,
            ),
        )

    elapsed_ms = _elapsed_ms(start)
    result.latency_ms = elapsed_ms
    result.timings_ms = _verification_timings(vision_service, elapsed_ms, comparison_ms)
    result.extracted_field_count = count_extracted_fields(extracted)
    result.extraction_status = extraction_status_for_count(result.extracted_field_count)
    result.vision_model = vision_model_name(vision_service)
    _log_latency(elapsed_ms=elapsed_ms, verdict=result.verdict)
    return result


def _extract_with_new_vision_service(
    vision_service_factory: VisionServiceFactory,
    image_bytes: bytes,
    content_type: str,
) -> tuple[VisionServiceProtocol, ExtractedLabel]:
    vision_service = vision_service_factory()
    return vision_service, vision_service.extract_label(image_bytes, content_type=content_type)


async def _verify_batch_item(
    *,
    index: int,
    image: UploadFile,
    application_payload: Any,
    vision_service_factory: VisionServiceFactory,
    semaphore: asyncio.Semaphore,
) -> BatchItemResult:
    item_start = perf_counter()
    filename = _upload_filename(image, index)
    content_type = _normalize_content_type(image.content_type)

    try:
        content_type_error = _validate_content_type_error(image.content_type)
        if content_type_error is not None:
            return _batch_error_result(index=index, filename=filename, error=content_type_error)

        image_bytes = await image.read()
        image_error = _validate_image_bytes_error(image_bytes)
        if image_error is not None:
            return _batch_error_result(index=index, filename=filename, error=image_error)

        application, application_error = _parse_application_payload(application_payload)
        if application_error is not None:
            return _batch_error_result(index=index, filename=filename, error=application_error)

        assert application is not None
        async with semaphore:
            outcome = await _verify_application_image(
                application=application,
                image_bytes=image_bytes,
                content_type=content_type,
                vision_service_factory=vision_service_factory,
            )

        if isinstance(outcome, VerificationFailure):
            return _batch_error_result(index=index, filename=filename, error=outcome.error)

        return BatchItemResult(index=index, filename=filename, status=outcome.verdict, result=outcome)
    except Exception:
        logger.exception("Batch item %s failed unexpectedly.", index)
        return _batch_error_result(
            index=index,
            filename=filename,
            error=api_error(
                code="vision_extraction_failed",
                message="This label could not be read. Please try a clearer photo.",
                latency_ms=_elapsed_ms(item_start),
            ),
        )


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


def error_response_from_failure(failure: VerificationFailure) -> JSONResponse:
    content: dict[str, object] = {
        "error": failure.error.model_dump(exclude={"latency_ms"}, exclude_none=True)
    }
    if failure.error.latency_ms is not None:
        content["latency_ms"] = failure.error.latency_ms

    return JSONResponse(
        status_code=failure.status_code,
        content=content,
    )


def api_error(
    *,
    code: str,
    message: str,
    details: list[str] | None = None,
    latency_ms: float | None = None,
) -> ApiError:
    return ApiError(code=code, message=message, details=details or [], latency_ms=latency_ms)


def _batch_error_result(*, index: int, filename: str, error: ApiError) -> BatchItemResult:
    return BatchItemResult(index=index, filename=filename, status="ERROR", error=error)


def summarize_batch_results(results: list[BatchItemResult]) -> BatchSummary:
    return BatchSummary(
        total=len(results),
        passed=sum(1 for item in results if item.status == "PASS"),
        needs_review=sum(1 for item in results if item.status == "NEEDS_REVIEW"),
        errors=sum(1 for item in results if item.status == "ERROR"),
    )


def _upload_filename(upload: UploadFile, index: int) -> str:
    return upload.filename or f"label-{index + 1}"


def _status_code_for_validation_error(error: ApiError) -> int:
    if error.code == "unsupported_image_type":
        return 415
    if error.code == "image_too_large":
        return 413
    return 422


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
        errors.append("Label Image File is required.")
    if application_data is None or not application_data.strip():
        errors.append("Application Details are required.")
    return errors


def _validate_batch_required_parts(*, images: list[UploadFile] | None, application_data: str | None) -> list[str]:
    errors: list[str] = []
    if not images:
        errors.append("At least one Label Image File is required.")
    if application_data is None or not application_data.strip():
        errors.append("Application Details are required.")
    return errors


def _parse_batch_application_data(raw_application_data: str) -> tuple[list[Any] | None, ApiError | None]:
    try:
        payload = json.loads(raw_application_data)
    except json.JSONDecodeError:
        return None, api_error(
            code="invalid_application_data",
            message="Application data must be valid JSON.",
            details=["Application Details must be a JSON array."],
        )

    if not isinstance(payload, list):
        return None, api_error(
            code="invalid_application_data",
            message="Application data must be a JSON array.",
            details=["Application Details must contain one object for each image."],
        )

    if not payload:
        return None, api_error(
            code="invalid_application_data",
            message="Application data must include at least one label.",
            details=["Application Details must not be empty."],
        )

    return payload, None


def _validate_content_type_error(content_type: str | None) -> ApiError | None:
    normalized_content_type = _normalize_content_type(content_type)
    if normalized_content_type in SUPPORTED_IMAGE_CONTENT_TYPES:
        return None
    return api_error(
        code="unsupported_image_type",
        message="Upload a JPEG, PNG, or WebP image.",
        details=[f"Unsupported file type: {content_type or 'unknown'}."],
    )


def _validate_image_bytes_error(image_bytes: bytes) -> ApiError | None:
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


def _validate_image_bytes(image_bytes: bytes) -> JSONResponse | None:
    image_error = _validate_image_bytes_error(image_bytes)
    if image_error is None:
        return None
    return error_response_from_failure(
        VerificationFailure(
            status_code=_status_code_for_validation_error(image_error),
            error=image_error,
        )
    )


def _parse_application_data(raw_application_data: str) -> tuple[ApplicationData | None, JSONResponse | None]:
    try:
        payload = json.loads(raw_application_data)
    except json.JSONDecodeError:
        error = api_error(
            code="invalid_application_data",
            message="Application data must be valid JSON.",
            details=["Application Details must be a JSON object."],
        )
        return None, error_response_from_failure(VerificationFailure(status_code=422, error=error))

    application, application_error = _parse_application_payload(payload)
    if application_error is not None:
        return None, error_response_from_failure(VerificationFailure(status_code=422, error=application_error))

    return application, None


def _parse_application_payload(payload: Any) -> tuple[ApplicationData | None, ApiError | None]:
    if not isinstance(payload, dict):
        return None, api_error(
            code="invalid_application_data",
            message="Application data must be a JSON object.",
            details=["Application Details must contain the seven required fields."],
        )

    details = _validate_application_payload(payload)
    if details:
        return None, api_error(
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
            details.append(f"{field_label(field_name)} is required.")
            continue

        value = payload[field_name]
        if value is None:
            details.append(f"{field_label(field_name)} is required.")
        elif not isinstance(value, str):
            details.append(f"{field_label(field_name)} must be a string.")
        elif not value.strip():
            details.append(f"{field_label(field_name)} must not be blank.")

    return details


def _normalize_content_type(content_type: str | None) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def _elapsed_ms(start: float) -> float:
    return round((perf_counter() - start) * 1000, 2)


def _log_latency(*, elapsed_ms: float, verdict: str) -> None:
    logger.info("Verification completed in %.2f ms with verdict %s.", elapsed_ms, verdict)
    if elapsed_ms > VERIFY_BUDGET_MS:
        logger.warning("Verification exceeded 5-second budget: %.2f ms.", elapsed_ms)


def _log_batch_latency(*, elapsed_ms: float, summary: BatchSummary) -> None:
    logger.info(
        "Batch verification completed in %.2f ms: %s passed, %s need review, %s errors.",
        elapsed_ms,
        summary.passed,
        summary.needs_review,
        summary.errors,
    )
    if elapsed_ms > VERIFY_BUDGET_MS:
        logger.warning("Batch verification exceeded 5-second budget: %.2f ms.", elapsed_ms)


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


def _resolve_batch_max_items() -> int:
    return _resolve_positive_int(settings.batch_max_items, DEFAULT_BATCH_MAX_ITEMS)


def _resolve_batch_verify_concurrency() -> int:
    return _resolve_positive_int(settings.batch_verify_concurrency, DEFAULT_BATCH_VERIFY_CONCURRENCY)


def _resolve_batch_deadline_seconds() -> float:
    try:
        deadline_seconds = float(settings.batch_verify_deadline_seconds)
    except (TypeError, ValueError):
        return DEFAULT_BATCH_VERIFY_DEADLINE_SECONDS

    return deadline_seconds if deadline_seconds > 0 else DEFAULT_BATCH_VERIFY_DEADLINE_SECONDS


def _resolve_positive_int(raw_value: str, default: int) -> int:
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        return default

    return value if value > 0 else default


def _verification_timings(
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


def field_label(field_name: str) -> str:
    return FIELD_LABELS.get(field_name, field_name)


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
