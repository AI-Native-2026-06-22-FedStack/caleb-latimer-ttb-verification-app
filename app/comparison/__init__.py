"""Pure comparison engine for TTB label verification."""

from app.comparison.engine import verify_label
from app.comparison.models import ApplicationData, ExtractedLabel, ExtractionStatus, FieldResult, VerificationResult

__all__ = [
    "ApplicationData",
    "ExtractedLabel",
    "ExtractionStatus",
    "FieldResult",
    "VerificationResult",
    "verify_label",
]
