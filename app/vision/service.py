from __future__ import annotations

import base64
from io import BytesIO
import logging
from os import getenv
from pathlib import Path
from typing import Protocol

from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field

from app.comparison.models import ExtractedLabel
from app.settings import settings

DEFAULT_VISION_MODEL = "gpt-5.4-mini"
DEFAULT_VISION_TIMEOUT_SECONDS = 4.0
DEFAULT_SAMPLE_IMAGE = Path("samples/local-label.jpg")
MAX_IMAGE_LONG_EDGE = 1600
JPEG_QUALITY = 82
EXTRACTION_FIELD_NAMES = (
    "brand_name",
    "class_type",
    "producer_name",
    "country_of_origin",
    "alcohol_by_volume",
    "net_contents",
    "government_warning",
)

SYSTEM_PROMPT = (
    "You extract visible text from alcohol beverage label images for compliance review. "
    "Return only the structured fields requested. Do not infer missing values."
)

USER_PROMPT = """
Extract exactly these seven fields from the visible alcohol label image:
- brand_name
- class_type
- producer_name
- country_of_origin
- alcohol_by_volume
- net_contents
- government_warning

Rules:
- Return null for any field that is unknown, hidden, blurry, cropped, glare-obscured, cut off, or not present.
- If the image is not an alcohol label, return null for every field.
- Copy visible text only. Do not infer, normalize, or expand abbreviations. Do not correct OCR mistakes.
- For government_warning, copy the warning exactly as visible, character-for-character, preserving case, punctuation, spacing, line breaks if present, and wording.
- If only part of the government warning is readable, return the readable text exactly as visible.
""".strip()

logger = logging.getLogger(__name__)


class VisionConfigurationError(RuntimeError):
    """Raised when the real vision service cannot be configured."""


class StructuredExtractedLabel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    brand_name: str | None = Field(description="Visible brand name, or null if unknown.")
    class_type: str | None = Field(description="Visible class or type designation, or null if unknown.")
    producer_name: str | None = Field(description="Visible producer, bottler, or importer name, or null.")
    country_of_origin: str | None = Field(description="Visible country of origin, or null if unknown.")
    alcohol_by_volume: str | None = Field(description="Visible alcohol by volume text, or null if unknown.")
    net_contents: str | None = Field(description="Visible net contents text, or null if unknown.")
    government_warning: str | None = Field(
        description="Government warning copied exactly as visible, or null if unknown."
    )


class VisionClientProtocol(Protocol):
    def extract_label(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        image_data_url: str,
        timeout_seconds: float,
    ) -> StructuredExtractedLabel | ExtractedLabel | dict[str, object]:
        """Extract structured label data from a preprocessed image data URL."""


class OpenAIStructuredVisionClient:
    def __init__(self, *, api_key: str, timeout_seconds: float) -> None:
        from openai import OpenAI

        self._client = OpenAI(api_key=api_key, timeout=timeout_seconds)

    def extract_label(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        image_data_url: str,
        timeout_seconds: float,
    ) -> StructuredExtractedLabel:
        response = self._client.responses.parse(
            model=model,
            input=[
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": user_prompt},
                        {"type": "input_image", "image_url": image_data_url, "detail": "high"},
                    ],
                },
            ],
            text_format=StructuredExtractedLabel,
            temperature=0,
        )
        parsed = getattr(response, "output_parsed", None)
        if parsed is None:
            raise ValueError("OpenAI response did not include parsed structured output.")
        return parsed


class VisionService:
    def __init__(
        self,
        *,
        client: VisionClientProtocol | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self.model = model or _env_or_setting("VISION_MODEL", settings.vision_model) or DEFAULT_VISION_MODEL
        self.timeout_seconds = _resolve_timeout(timeout_seconds)
        self._client = client or self._build_openai_client(api_key)

    def extract_label(self, image_bytes: bytes, content_type: str | None = None) -> ExtractedLabel:
        del content_type

        try:
            image_data_url = preprocess_image_to_data_url(image_bytes)
            parsed = self._client.extract_label(
                model=self.model,
                system_prompt=SYSTEM_PROMPT,
                user_prompt=USER_PROMPT,
                image_data_url=image_data_url,
                timeout_seconds=self.timeout_seconds,
            )
            return _coerce_extracted_label(parsed)
        except (UnidentifiedImageError, OSError) as exc:
            logger.warning("Could not decode label image for vision extraction: %s", exc)
            return ExtractedLabel()
        except Exception as exc:
            logger.warning("Vision extraction returned no usable label data: %s", exc)
            return ExtractedLabel()

    def _build_openai_client(self, api_key: str | None) -> OpenAIStructuredVisionClient:
        resolved_api_key = api_key if api_key is not None else _env_or_setting("VISION_API_KEY", settings.vision_api_key)
        if not resolved_api_key:
            raise VisionConfigurationError("VISION_API_KEY is required for the real VisionService.")

        return OpenAIStructuredVisionClient(api_key=resolved_api_key, timeout_seconds=self.timeout_seconds)


def preprocess_image_to_data_url(image_bytes: bytes) -> str:
    with Image.open(BytesIO(image_bytes)) as image:
        if getattr(image, "is_animated", False):
            image.seek(0)
        image = ImageOps.exif_transpose(image)
        image = image.convert("RGB")
        image.thumbnail((MAX_IMAGE_LONG_EDGE, MAX_IMAGE_LONG_EDGE), Image.Resampling.LANCZOS)

        output = BytesIO()
        image.save(output, format="JPEG", quality=JPEG_QUALITY, optimize=True)

    encoded = base64.b64encode(output.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def _coerce_extracted_label(parsed: StructuredExtractedLabel | ExtractedLabel | dict[str, object]) -> ExtractedLabel:
    if isinstance(parsed, ExtractedLabel):
        return parsed
    if isinstance(parsed, StructuredExtractedLabel):
        return ExtractedLabel(**parsed.model_dump())

    structured = StructuredExtractedLabel.model_validate(parsed)
    return ExtractedLabel(**structured.model_dump())


def _resolve_timeout(timeout_seconds: float | None) -> float:
    if timeout_seconds is not None:
        return timeout_seconds

    raw_timeout = _env_or_setting("VISION_TIMEOUT_SECONDS", settings.vision_timeout_seconds)
    try:
        return float(raw_timeout)
    except (TypeError, ValueError):
        return DEFAULT_VISION_TIMEOUT_SECONDS


def _env_or_setting(key: str, setting_value: str) -> str:
    return getenv(key, setting_value).strip()
