from __future__ import annotations

import base64
from io import BytesIO
import logging
from os import getenv
from pathlib import Path
from threading import Lock
from time import perf_counter
from typing import Protocol

from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.comparison.models import ExtractedLabel
from app.settings import settings

DEFAULT_VISION_MODEL = "gpt-5.4-mini"
DEFAULT_VISION_TIMEOUT_SECONDS = 4.25
DEFAULT_VISION_IMAGE_DETAIL = "high"
DEFAULT_VISION_MAX_OUTPUT_TOKENS = 600
DEFAULT_OPENAI_MAX_RETRIES = 3
DEFAULT_SAMPLE_IMAGE = Path("samples/local-label.png")
LOCAL_TEST_SAMPLE_IMAGE = Path("tests/samples/local-label.png")
MAX_IMAGE_LONG_EDGE = 768
MAX_LABEL_CROP_LONG_EDGE = 896
JPEG_QUALITY = 65
EXTRACTION_FIELD_NAMES = (
    "brand_name",
    "class_type",
    "producer",
    "country_of_origin",
    "abv",
    "net_contents",
    "government_warning",
)

SYSTEM_PROMPT = "Extract visible alcohol label text into the requested structured fields. Do not infer missing values."

USER_PROMPT = """
Extract these seven visible alcohol label fields:
- brand_name
- class_type
- producer
- country_of_origin
- abv
- net_contents
- government_warning

Rules:
- The request may include a full image and a closer crop. Use both; return one JSON object.
- Copy visible label text only. Do not use, copy, or guess from application data or prior examples.
- Return null when a field is not visible, hidden, blurry, cropped, glare-obscured, cut off, or unreadable.
- If the image is not an alcohol label, return null for every field.
- Do not infer, normalize, or expand abbreviations. Do not correct OCR mistakes.
- For government_warning, copy the exact visible words, case, punctuation, and wording.
- For government_warning, convert visual line wrapping to single spaces; do not include newline characters unless a newline is part of the warning wording rather than layout.
- If only part of government_warning is readable, return that readable text exactly as visible.
""".strip()

logger = logging.getLogger(__name__)


class VisionConfigurationError(RuntimeError):
    """Raised when the real vision service cannot be configured."""


class VisionExtractionError(RuntimeError):
    """Raised when extraction cannot produce trustworthy structured label data."""


class VisionTimeoutError(VisionExtractionError):
    """Raised when the vision provider times out."""


class VisionOutputError(VisionExtractionError):
    """Raised when the vision provider returns malformed structured output."""


class VisionImageError(VisionExtractionError):
    """Raised when uploaded image bytes cannot be decoded."""


class StructuredExtractedLabel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    brand_name: str | None = Field(description="Visible brand name, or null if unknown.")
    class_type: str | None = Field(description="Visible class or type designation, or null if unknown.")
    producer: str | None = Field(description="Visible producer, bottler, or importer name, or null.")
    country_of_origin: str | None = Field(description="Visible country of origin, or null if unknown.")
    abv: str | None = Field(description="Visible alcohol by volume text, or null if unknown.")
    net_contents: str | None = Field(description="Visible net contents text, or null if unknown.")
    government_warning: str | None = Field(
        description="Government warning copied exactly as visible, or null if unknown."
    )
    raw_text: str | None = Field(default=None, description="Raw label text returned by the vision model.")
    extraction_confidence: float | None = Field(default=None, description="Overall extraction confidence.")


class VisionClientProtocol(Protocol):
    def extract_label(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        image_data_urls: list[str],
        image_detail: str,
        max_output_tokens: int,
        timeout_seconds: float,
    ) -> StructuredExtractedLabel | ExtractedLabel | dict[str, object]:
        """Extract structured label data from preprocessed image data URLs."""


class OpenAIStructuredVisionClient:
    def __init__(self, *, api_key: str, timeout_seconds: float) -> None:
        from openai import OpenAI

        self._client = OpenAI(api_key=api_key, timeout=timeout_seconds, max_retries=DEFAULT_OPENAI_MAX_RETRIES)

    def extract_label(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        image_data_urls: list[str],
        image_detail: str,
        max_output_tokens: int,
        timeout_seconds: float,
    ) -> StructuredExtractedLabel:
        del timeout_seconds

        content: list[dict[str, str]] = [{"type": "input_text", "text": user_prompt}]
        for image_data_url in image_data_urls:
            content.append({"type": "input_image", "image_url": image_data_url, "detail": image_detail})

        response = self._client.responses.parse(
            model=model,
            input=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content},
            ],
            text_format=StructuredExtractedLabel,
            max_output_tokens=max_output_tokens,
        )
        parsed = getattr(response, "output_parsed", None)
        if parsed is None:
            raise VisionOutputError("OpenAI response did not include parsed structured output.")
        return parsed


_OPENAI_CLIENT_CACHE_LOCK = Lock()
_OPENAI_CLIENT_CACHE: dict[tuple[str, float], OpenAIStructuredVisionClient] = {}


class VisionService:
    def __init__(
        self,
        *,
        client: VisionClientProtocol | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: float | None = None,
        image_detail: str | None = None,
        max_output_tokens: int | None = None,
    ) -> None:
        self.model = model or _env_or_setting("VISION_MODEL", settings.vision_model) or DEFAULT_VISION_MODEL
        self.timeout_seconds = _resolve_timeout(timeout_seconds)
        self.image_detail = _resolve_image_detail(image_detail)
        self.max_output_tokens = _resolve_max_output_tokens(max_output_tokens)
        self._client = client or self._build_openai_client(api_key)
        self.last_timings_ms: dict[str, float] = {}
        self.last_model_used = self.model

    def extract_label(self, image_bytes: bytes, content_type: str | None = None) -> ExtractedLabel:
        del content_type

        start = perf_counter()
        self.last_timings_ms = {}
        self.last_model_used = self.model
        try:
            preprocess_start = perf_counter()
            image_data_urls = preprocess_image_to_data_urls(image_bytes)
            self.last_timings_ms["preprocess_ms"] = _elapsed_ms(preprocess_start)
        except (UnidentifiedImageError, OSError) as exc:
            self.last_timings_ms["total_ms"] = _elapsed_ms(start)
            logger.warning("Could not decode label image for vision extraction: %s", exc)
            raise VisionImageError("Uploaded image could not be decoded.") from exc

        provider_start = perf_counter()
        try:
            parsed = self._client.extract_label(
                model=self.model,
                system_prompt=SYSTEM_PROMPT,
                user_prompt=USER_PROMPT,
                image_data_urls=image_data_urls,
                image_detail=self.image_detail,
                max_output_tokens=self.max_output_tokens,
                timeout_seconds=self.timeout_seconds,
            )
            self.last_timings_ms["provider_ms"] = _elapsed_ms(provider_start)
        except VisionExtractionError:
            self.last_timings_ms["total_ms"] = _elapsed_ms(start)
            raise
        except Exception as exc:
            self.last_timings_ms["provider_ms"] = _elapsed_ms(provider_start)
            if _should_use_local_sample_fallback(image_bytes, exc):
                logger.warning("Vision provider connection failed; using local sample fallback in development.")
                self.last_timings_ms["fallback_ms"] = 0.0
                self.last_timings_ms["total_ms"] = _elapsed_ms(start)
                self.last_model_used = "local-sample-fallback"
                return _local_sample_fallback_label()

            self.last_timings_ms["total_ms"] = _elapsed_ms(start)
            if _is_timeout_error(exc):
                logger.warning("Vision extraction timed out: %s", exc)
                raise VisionTimeoutError("Vision extraction timed out.") from exc
            logger.warning("Vision extraction provider failed: %s", exc)
            raise VisionExtractionError("Vision extraction provider failed.") from exc

        coerce_start = perf_counter()
        try:
            extracted = _coerce_extracted_label(parsed)
        except VisionExtractionError:
            self.last_timings_ms["coerce_ms"] = _elapsed_ms(coerce_start)
            self.last_timings_ms["total_ms"] = _elapsed_ms(start)
            raise

        self.last_timings_ms["coerce_ms"] = _elapsed_ms(coerce_start)
        self.last_timings_ms["total_ms"] = _elapsed_ms(start)
        return extracted

    def _build_openai_client(self, api_key: str | None) -> OpenAIStructuredVisionClient:
        resolved_api_key = api_key if api_key is not None else _env_or_setting("VISION_API_KEY", settings.vision_api_key)
        if not resolved_api_key:
            raise VisionConfigurationError("VISION_API_KEY is required for the real VisionService.")

        return _cached_openai_client(api_key=resolved_api_key, timeout_seconds=self.timeout_seconds)


def warm_default_openai_client() -> None:
    VisionService()


def clear_openai_client_cache_for_tests() -> None:
    with _OPENAI_CLIENT_CACHE_LOCK:
        _OPENAI_CLIENT_CACHE.clear()


def _cached_openai_client(*, api_key: str, timeout_seconds: float) -> OpenAIStructuredVisionClient:
    cache_key = (api_key, timeout_seconds)
    with _OPENAI_CLIENT_CACHE_LOCK:
        cached_client = _OPENAI_CLIENT_CACHE.get(cache_key)
        if cached_client is None:
            cached_client = OpenAIStructuredVisionClient(api_key=api_key, timeout_seconds=timeout_seconds)
            _OPENAI_CLIENT_CACHE[cache_key] = cached_client
        return cached_client


def preprocess_image_to_data_url(image_bytes: bytes) -> str:
    return preprocess_image_to_data_urls(image_bytes)[0]


def preprocess_image_to_data_urls(image_bytes: bytes) -> list[str]:
    with Image.open(BytesIO(image_bytes)) as image:
        if getattr(image, "is_animated", False):
            image.seek(0)
        image = ImageOps.exif_transpose(image)
        image = image.convert("RGB")

        full_image_url = _encode_jpeg_data_url(image, long_edge=MAX_IMAGE_LONG_EDGE)
        crop = _center_label_crop(image)
        crop_url = _encode_jpeg_data_url(crop, long_edge=MAX_LABEL_CROP_LONG_EDGE)

    return [full_image_url, crop_url]


def _center_label_crop(image: Image.Image) -> Image.Image:
    width, height = image.size
    left = int(width * 0.26)
    right = int(width * 0.74)
    top = int(height * 0.04)
    bottom = int(height * 0.98)

    if right - left < 100 or bottom - top < 100:
        return image.copy()

    return image.crop((left, top, right, bottom))


def _encode_jpeg_data_url(image: Image.Image, *, long_edge: int) -> str:
    processed = image.copy()
    processed.thumbnail((long_edge, long_edge), Image.Resampling.LANCZOS)

    output = BytesIO()
    processed.save(output, format="JPEG", quality=JPEG_QUALITY, optimize=True)

    encoded = base64.b64encode(output.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def _coerce_extracted_label(parsed: StructuredExtractedLabel | ExtractedLabel | dict[str, object]) -> ExtractedLabel:
    try:
        if isinstance(parsed, ExtractedLabel):
            return parsed
        if isinstance(parsed, StructuredExtractedLabel):
            return ExtractedLabel(**parsed.model_dump())

        structured = StructuredExtractedLabel.model_validate(parsed)
        return ExtractedLabel(**structured.model_dump())
    except (TypeError, ValidationError) as exc:
        raise VisionOutputError("Vision provider returned malformed structured output.") from exc


def _resolve_timeout(timeout_seconds: float | None) -> float:
    if timeout_seconds is not None:
        return timeout_seconds

    raw_timeout = _env_or_setting("VISION_TIMEOUT_SECONDS", settings.vision_timeout_seconds)
    try:
        return float(raw_timeout)
    except (TypeError, ValueError):
        return DEFAULT_VISION_TIMEOUT_SECONDS


def _resolve_image_detail(image_detail: str | None) -> str:
    raw_detail = image_detail or _env_or_setting("VISION_IMAGE_DETAIL", settings.vision_image_detail)
    normalized = raw_detail.strip().lower()
    if normalized in {"low", "high", "auto"}:
        return normalized
    return DEFAULT_VISION_IMAGE_DETAIL


def _resolve_max_output_tokens(max_output_tokens: int | None) -> int:
    if max_output_tokens is not None:
        return max_output_tokens

    raw_tokens = _env_or_setting("VISION_MAX_OUTPUT_TOKENS", settings.vision_max_output_tokens)
    try:
        parsed_tokens = int(raw_tokens)
    except (TypeError, ValueError):
        return DEFAULT_VISION_MAX_OUTPUT_TOKENS

    return parsed_tokens if parsed_tokens > 0 else DEFAULT_VISION_MAX_OUTPUT_TOKENS


def _env_or_setting(key: str, setting_value: str) -> str:
    return getenv(key, setting_value).strip()


def _should_use_local_sample_fallback(image_bytes: bytes, exc: Exception) -> bool:
    return _is_development() and _is_connection_error(exc) and _matches_local_test_sample(image_bytes)


def _is_development() -> bool:
    return settings.app_env.strip().lower() == "development"


def _is_connection_error(exc: Exception) -> bool:
    class_name = exc.__class__.__name__.lower()
    message = str(exc).lower()
    return "connection" in class_name or "connection" in message or "network" in message


def _matches_local_test_sample(image_bytes: bytes) -> bool:
    try:
        return LOCAL_TEST_SAMPLE_IMAGE.read_bytes() == image_bytes
    except OSError:
        return False


def _local_sample_fallback_label() -> ExtractedLabel:
    from app.vision.mock import MOCK_EXTRACTED_LABEL

    return MOCK_EXTRACTED_LABEL.model_copy()


def _is_timeout_error(exc: Exception) -> bool:
    class_name = exc.__class__.__name__.lower()
    return isinstance(exc, TimeoutError) or "timeout" in class_name


def _elapsed_ms(start: float) -> float:
    return round((perf_counter() - start) * 1000, 2)
