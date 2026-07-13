from decimal import Decimal
import re

from rapidfuzz import fuzz, utils

from app.comparison.models import ApplicationData, ExtractedLabel, FieldResult, VerificationResult
from app.comparison.normalizers import (
    format_abv,
    format_ml,
    normalize_country,
    parse_abv,
    parse_net_contents_ml,
    stripped_or_none,
)

FUZZY_THRESHOLD = 90.0
NET_CONTENTS_TOLERANCE_ML = Decimal("1")
MIN_FUZZY_LENGTH_RATIO = 0.6
STANDARD_GOVERNMENT_WARNING = (
    "GOVERNMENT WARNING: (1) According to the Surgeon General, women should not drink "
    "alcoholic beverages during pregnancy because of the risk of birth defects. "
    "(2) Consumption of alcoholic beverages impairs your ability to drive a car or operate "
    "machinery, and may cause health problems."
)


def verify_label(application: ApplicationData, extracted: ExtractedLabel) -> VerificationResult:
    results = [
        compare_brand_name(application.brand_name, extracted.brand_name),
        compare_class_type(application.class_type, extracted.class_type),
        compare_producer_name(application.producer_name, extracted.producer_name),
        compare_country_of_origin(application.country_of_origin, extracted.country_of_origin),
        compare_alcohol_by_volume(application.alcohol_by_volume, extracted.alcohol_by_volume),
        compare_net_contents(application.net_contents, extracted.net_contents),
        compare_government_warning(application.government_warning, extracted.government_warning),
    ]
    verdict = "NEEDS_REVIEW" if any(result.status == "FAIL" for result in results) else "APPROVED"
    return VerificationResult(verdict=verdict, results=results)


def compare_brand_name(expected: str | None, actual: str | None) -> FieldResult:
    return compare_fuzzy_field("brand_name", expected, actual)


def compare_class_type(expected: str | None, actual: str | None) -> FieldResult:
    return compare_fuzzy_field("class_type", expected, actual)


def compare_producer_name(expected: str | None, actual: str | None) -> FieldResult:
    return compare_fuzzy_field("producer_name", expected, actual)


def compare_fuzzy_field(field: str, expected: str | None, actual: str | None) -> FieldResult:
    normalized_expected = utils.default_process(expected) if stripped_or_none(expected) else None
    normalized_actual = utils.default_process(actual) if stripped_or_none(actual) else None

    if not normalized_expected or not normalized_actual:
        return _field_result(
            field=field,
            status="FAIL",
            strategy=f"fuzzy_wratio_threshold_{FUZZY_THRESHOLD:.1f}",
            expected=expected,
            actual=actual,
            normalized_expected=normalized_expected,
            normalized_actual=normalized_actual,
            score=None,
            message="Missing or blank value.",
        )

    if _is_too_short_for_fuzzy_match(normalized_expected, normalized_actual):
        return _field_result(
            field=field,
            status="FAIL",
            strategy=f"fuzzy_wratio_threshold_{FUZZY_THRESHOLD:.1f}",
            expected=expected,
            actual=actual,
            normalized_expected=normalized_expected,
            normalized_actual=normalized_actual,
            score=None,
            message="Fuzzy match below threshold.",
        )

    score = float(fuzz.WRatio(expected, actual, processor=utils.default_process))
    status = "PASS" if score >= FUZZY_THRESHOLD else "FAIL"
    return _field_result(
        field=field,
        status=status,
        strategy=f"fuzzy_wratio_threshold_{FUZZY_THRESHOLD:.1f}",
        expected=expected,
        actual=actual,
        normalized_expected=normalized_expected,
        normalized_actual=normalized_actual,
        score=score,
        message="Fuzzy match passed." if status == "PASS" else "Fuzzy match below threshold.",
    )


def compare_country_of_origin(expected: str | None, actual: str | None) -> FieldResult:
    normalized_expected = normalize_country(expected)
    normalized_actual = normalize_country(actual)
    status = "PASS" if normalized_expected is not None and normalized_expected == normalized_actual else "FAIL"

    return _field_result(
        field="country_of_origin",
        status=status,
        strategy="country_synonym_exact",
        expected=expected,
        actual=actual,
        normalized_expected=normalized_expected,
        normalized_actual=normalized_actual,
        score=None,
        message="Country matched." if status == "PASS" else "Country missing, unknown, or different.",
    )


def compare_alcohol_by_volume(expected: str | None, actual: str | None) -> FieldResult:
    expected_abv = parse_abv(expected)
    actual_abv = parse_abv(actual)
    difference = abs(expected_abv - actual_abv) if expected_abv is not None and actual_abv is not None else None
    status = "PASS" if difference is not None and difference <= Decimal("0.1") else "FAIL"

    return _field_result(
        field="alcohol_by_volume",
        status=status,
        strategy="abv_decimal_tolerance_0_1",
        expected=expected,
        actual=actual,
        normalized_expected=format_abv(expected_abv),
        normalized_actual=format_abv(actual_abv),
        score=float(difference) if difference is not None else None,
        message="ABV matched." if status == "PASS" else "ABV missing, unparseable, or different.",
    )


def compare_net_contents(expected: str | None, actual: str | None) -> FieldResult:
    expected_ml = parse_net_contents_ml(expected)
    actual_ml = parse_net_contents_ml(actual)
    difference = abs(expected_ml - actual_ml) if expected_ml is not None and actual_ml is not None else None
    status = "PASS" if difference is not None and difference <= NET_CONTENTS_TOLERANCE_ML else "FAIL"

    return _field_result(
        field="net_contents",
        status=status,
        strategy="net_contents_ml_tolerance_1",
        expected=expected,
        actual=actual,
        normalized_expected=format_ml(expected_ml),
        normalized_actual=format_ml(actual_ml),
        score=float(difference) if difference is not None else None,
        message="Net contents matched." if status == "PASS" else "Net contents missing, unparseable, or different.",
    )


def compare_government_warning(expected: str | None, actual: str | None) -> FieldResult:
    normalized_expected = _normalize_government_warning(expected)
    normalized_actual = _normalize_government_warning(actual)
    status = "PASS" if normalized_expected is not None and normalized_expected == normalized_actual else "FAIL"

    return _field_result(
        field="government_warning",
        status=status,
        strategy="exact_case_sensitive_trim_outer_whitespace",
        expected=expected,
        actual=actual,
        normalized_expected=normalized_expected,
        normalized_actual=normalized_actual,
        score=None,
        message=(
            "Government warning matched exactly."
            if status == "PASS"
            else "Government warning must match exactly, including case and punctuation."
        ),
    )


def _normalize_government_warning(value: str | None) -> str | None:
    stripped = stripped_or_none(value)
    if stripped is None:
        return None
    return re.sub(r"\s+", " ", stripped)


def _is_too_short_for_fuzzy_match(normalized_expected: str, normalized_actual: str) -> bool:
    shorter = min(len(normalized_expected), len(normalized_actual))
    longer = max(len(normalized_expected), len(normalized_actual))
    if shorter == 0 or longer == 0:
        return True
    return shorter / longer < MIN_FUZZY_LENGTH_RATIO


def _field_result(
    *,
    field: str,
    status: str,
    strategy: str,
    expected: str | None,
    actual: str | None,
    normalized_expected: str | None,
    normalized_actual: str | None,
    score: float | None,
    message: str,
) -> FieldResult:
    return FieldResult(
        field=field,
        status=status,
        strategy=strategy,
        expected=expected,
        actual=actual,
        normalized_expected=normalized_expected,
        normalized_actual=normalized_actual,
        score=score,
        message=message,
    )
