from __future__ import annotations

import asyncio
import json
import logging
from functools import lru_cache
from time import perf_counter

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.comparison import ApplicationData, ExtractedLabel, VerificationResult
from app.settings import settings
from app.verification.batch import (
    BatchItemResult,
    BatchResult,
    batch_error_result,
    count_extracted_fields,
    elapsed_ms,
    extraction_status_for_count,
    parse_application_payload,
    summarize_batch_results,
    upload_filename,
    validate_content_type_error,
    validate_image_bytes_error,
    verify_batch_item as _verify_batch_item,
    verification_timings,
    vision_model_name,
)
from app.verification.errors import VerificationFailure, api_error, error_response, error_response_from_failure
from app.verification.latency import log_batch_latency, log_latency
from app.vision.service import (
    VisionConfigurationError,
    VisionExtractionError,
    VisionImageError,
    VisionService,
    VisionTimeoutError,
)
from app.comparison.engine import verify_label

logger = logging.getLogger(__name__)

router = APIRouter()


@lru_cache(maxsize=1)
def get_vision_service() -> VisionService:
    return VisionService()


@router.post("/verify", response_model=VerificationResult)
async def verify(
    image: UploadFile | None = File(default=None),
    application_data: str | None = Form(default=None),
    vision_service: VisionService = Depends(get_vision_service),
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

    assert image is not None and application_data is not None
    content_type_error = validate_content_type_error(image.content_type)
    if content_type_error is not None:
        return error_response_from_failure(VerificationFailure(status_code=415, error=content_type_error))

    image_bytes = await image.read()
    image_error = validate_image_bytes_error(image_bytes)
    if image_error is not None:
        return error_response_from_failure(
            VerificationFailure(status_code=413 if image_error.code == "image_too_large" else 422, error=image_error)
        )

    application, application_error = _parse_application_data(application_data)
    if application_error is not None:
        return application_error

    try:
        extracted = await asyncio.wait_for(
            asyncio.to_thread(vision_service.extract_label, image_bytes, content_type=image.content_type),
            timeout=_resolve_verify_deadline_seconds(),
        )
        outcome = verify_label(application, extracted)
    except VisionConfigurationError:
        return error_response(
            status_code=503,
            code="vision_service_unavailable",
            message="Label reading is not configured yet. Please contact support.",
        )
    except VisionImageError:
        return error_response(
            status_code=422,
            code="invalid_image",
            message="The image file could not be opened. Upload a JPEG, PNG, or WebP image.",
            details=["Label Image File could not be opened as an image."],
        )
    except (asyncio.TimeoutError, TimeoutError, VisionTimeoutError):
        return error_response(
            status_code=504,
            code="vision_timeout",
            message="Label reading took too long. Please try a clearer, closer photo.",
            latency_ms=_elapsed_ms(request_start),
        )
    except VisionExtractionError:
        return error_response(
            status_code=502,
            code="vision_extraction_failed",
            message="We could not read the label image. Please try again.",
            latency_ms=_elapsed_ms(request_start),
        )
    except Exception:
        return error_response(
            status_code=502,
            code="vision_extraction_failed",
            message="We could not read the label image. Please try again.",
            latency_ms=_elapsed_ms(request_start),
        )

    request_total_ms = _elapsed_ms(request_start)
    outcome.latency_ms = request_total_ms
    outcome.timings_ms = {
        **verification_timings(vision_service, outcome.latency_ms, 0.0),
        "request_total_ms": request_total_ms,
    }
    outcome.extracted_field_count = count_extracted_fields(extracted)
    outcome.extraction_status = extraction_status_for_count(outcome.extracted_field_count)
    outcome.vision_model = vision_model_name(vision_service)
    log_latency(elapsed_ms=request_total_ms, verdict=outcome.overall_verdict)
    return outcome


@router.post("/verify/batch", response_model=BatchResult, response_model_exclude_none=True)
async def verify_batch(
    images: list[UploadFile] | None = File(default=None),
    application_data: str | None = Form(default=None),
    vision_service: VisionService = Depends(get_vision_service),
) -> BatchResult | JSONResponse:
    batch_start = perf_counter()

    base_errors = _validate_batch_required_parts(images=images, application_data=application_data)
    if base_errors:
        return error_response(
            status_code=422,
            code="invalid_request",
            message="Upload at least one image and matching application data.",
            details=base_errors,
        )

    assert images is not None and application_data is not None
    batch_payload, payload_error = _parse_batch_application_data(application_data)
    if payload_error is not None:
        return error_response_from_failure(payload_error)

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
            details=[f"{len(images)} image(s) were uploaded, but Application Details contains {len(batch_payload)} item(s)."],
        )

    concurrency = min(_resolve_batch_verify_concurrency(), max(1, len(images)))
    semaphore = asyncio.Semaphore(concurrency)
    tasks = [
        asyncio.create_task(
            _verify_batch_item(
                index=index,
                image=image,
                application_payload=application_payload,
                vision_service=vision_service,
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
                    batch_error_result(
                        index=index,
                        filename=upload_filename(images[index], index),
                        error=api_error(code="vision_extraction_failed", message="This label could not be read. Please try a clearer photo.", latency_ms=elapsed_ms(batch_start)),
                    )
                )
        else:
            task.cancel()
            results.append(
                batch_error_result(
                    index=index,
                    filename=upload_filename(images[index], index),
                    error=api_error(code="vision_timeout", message="This label took too long to read. Please try a clearer, closer photo.", latency_ms=elapsed_ms(batch_start)),
                )
            )

    if pending:
        await asyncio.gather(*pending, return_exceptions=True)

    results.sort(key=lambda item: item.index)
    latency_ms = elapsed_ms(batch_start)
    summary = summarize_batch_results(results)
    log_batch_latency(
        elapsed_ms=latency_ms,
        passed=summary.passed,
        needs_review=summary.needs_review,
        errors=sum(1 for item in results if item.status == "ERROR"),
    )
    return BatchResult(summary=summary, items=results, latency_ms=latency_ms)


def request_validation_error_response(exc: RequestValidationError) -> JSONResponse:
    return error_response(
        status_code=422,
        code="invalid_request",
        message="The request could not be validated.",
        details=_format_validation_errors(exc.errors()),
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

    application, application_error = parse_application_payload(payload)
    if application_error is not None:
        return None, error_response_from_failure(VerificationFailure(status_code=422, error=application_error))
    return application, None


def _parse_batch_application_data(raw_application_data: str) -> tuple[list[dict[str, object]] | None, VerificationFailure | None]:
    try:
        payload = json.loads(raw_application_data)
    except json.JSONDecodeError:
        return None, VerificationFailure(
            status_code=422,
            error=api_error(
                code="invalid_application_data",
                message="Application data must be valid JSON.",
                details=["Application Details must be a JSON array."],
            ),
        )
    if not isinstance(payload, list) or not payload:
        return None, VerificationFailure(
            status_code=422,
            error=api_error(
                code="invalid_application_data",
                message="Application data must be a JSON array.",
                details=["Application Details must contain one object for each image."],
            ),
        )
    return payload, None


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


def _resolve_batch_max_items() -> int:
    return _resolve_positive_int(settings.batch_max_items, 5)


def _resolve_batch_verify_concurrency() -> int:
    return _resolve_positive_int(settings.batch_verify_concurrency, 3)


def _resolve_batch_deadline_seconds() -> float:
    try:
        deadline_seconds = float(settings.batch_verify_deadline_seconds)
    except (TypeError, ValueError):
        return 4.8
    return deadline_seconds if deadline_seconds > 0 else 4.8


def _resolve_positive_int(raw_value: str, default: int) -> int:
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _format_validation_errors(errors: list[dict[str, object]]) -> list[str]:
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
        return 4.8
    return deadline_seconds if deadline_seconds > 0 else 4.8


def _elapsed_ms(start: float) -> float:
    return round((perf_counter() - start) * 1000, 2)
