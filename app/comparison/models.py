from typing import Literal

from pydantic import BaseModel


FieldStatus = Literal["PASS", "FAIL"]
VerificationVerdict = Literal["APPROVED", "NEEDS_REVIEW"]
ExtractionStatus = Literal["COMPLETE", "PARTIAL", "EMPTY"]


class ApplicationData(BaseModel):
    brand_name: str | None = None
    class_type: str | None = None
    producer: str | None = None
    country_of_origin: str | None = None
    abv: str | None = None
    net_contents: str | None = None
    government_warning: str | None = None


class ExtractedLabel(BaseModel):
    brand_name: str | None = None
    class_type: str | None = None
    producer: str | None = None
    country_of_origin: str | None = None
    abv: str | None = None
    net_contents: str | None = None
    government_warning: str | None = None
    raw_text: str | None = None
    extraction_confidence: float | None = None


class FieldResult(BaseModel):
    field: str
    status: FieldStatus
    match_type: str
    expected: str | None
    found: str | None
    normalized_expected: str | None
    normalized_found: str | None
    score: float | None
    message: str


class VerificationResult(BaseModel):
    overall_verdict: VerificationVerdict
    results: list[FieldResult]
    latency_ms: float | None = None
    timings_ms: dict[str, float] | None = None
    extraction_status: ExtractionStatus | None = None
    extracted_field_count: int | None = None
    vision_model: str | None = None
