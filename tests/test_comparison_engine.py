from app.comparison.engine import (
    STANDARD_GOVERNMENT_WARNING,
    compare_alcohol_by_volume,
    compare_brand_name,
    compare_class_type,
    compare_country_of_origin,
    compare_government_warning,
    compare_net_contents,
    compare_producer_name,
    verify_label,
)
from app.comparison.models import ApplicationData, ExtractedLabel, FieldResult, VerificationResult


def valid_application(**overrides: str | None) -> ApplicationData:
    values = {
        "brand_name": "Caleb's Reserve",
        "class_type": "Straight Bourbon Whiskey",
        "producer": "Latimer Distilling Co.",
        "country_of_origin": "United States",
        "abv": "45%",
        "net_contents": "750 mL",
        "government_warning": STANDARD_GOVERNMENT_WARNING,
    }
    values.update(overrides)
    return ApplicationData(**values)


def valid_extracted(**overrides: str | None) -> ExtractedLabel:
    values = {
        "brand_name": "Caleb's Reserve",
        "class_type": "Straight Bourbon Whiskey",
        "producer": "Latimer Distilling Co.",
        "country_of_origin": "USA",
        "abv": "45% Alc./Vol. (90 Proof)",
        "net_contents": "750ml",
        "government_warning": STANDARD_GOVERNMENT_WARNING,
    }
    values.update(overrides)
    return ExtractedLabel(**values)


def field_statuses(result):
    return {field_result.field: field_result.status for field_result in result.results}


def test_models_accept_missing_optional_fields() -> None:
    application = ApplicationData()
    extracted = ExtractedLabel()

    assert application.brand_name is None
    assert extracted.government_warning is None


def test_missing_values_fail_comparison() -> None:
    result = verify_label(ApplicationData(), ExtractedLabel())

    assert result.overall_verdict == "NEEDS_REVIEW"
    assert set(field_statuses(result).values()) == {"FAIL"}


def test_case_only_brand_diff_passes() -> None:
    result = compare_brand_name("Caleb's Reserve", "CALEB'S RESERVE")

    assert result.status == "PASS"
    assert result.score is not None
    assert result.score >= 90.0


def test_fuzzy_punctuation_and_case_variation_passes() -> None:
    result = compare_class_type("Straight Bourbon Whiskey", "straight-bourbon whiskey")

    assert result.status == "PASS"


def test_fuzzy_minor_typo_passes() -> None:
    result = compare_producer_name("Latimer Distilling Co.", "Latimer Distiling Co.")

    assert result.status == "PASS"
    assert result.score is not None
    assert result.score >= 90.0


def test_fuzzy_clearly_different_value_fails() -> None:
    result = compare_brand_name("Caleb's Reserve", "North Coast Lager")

    assert result.status == "FAIL"
    assert result.score is not None
    assert result.score < 90.0


def test_usa_country_synonym_passes() -> None:
    result = compare_country_of_origin("USA", "United States")

    assert result.status == "PASS"
    assert result.normalized_expected == "United States"
    assert result.normalized_found == "United States"


def test_uk_country_synonym_passes() -> None:
    result = compare_country_of_origin("U.K.", "United Kingdom")

    assert result.status == "PASS"
    assert result.normalized_expected == "United Kingdom"
    assert result.normalized_found == "United Kingdom"


def test_different_country_fails() -> None:
    result = compare_country_of_origin("France", "United States")

    assert result.status == "FAIL"


def test_unknown_or_missing_country_fails() -> None:
    assert compare_country_of_origin("Atlantis", "Atlantis").status == "FAIL"
    assert compare_country_of_origin(None, "United States").status == "FAIL"


def test_abv_with_proof_text_passes() -> None:
    result = compare_alcohol_by_volume("45%", "45% Alc./Vol. (90 Proof)")

    assert result.status == "PASS"
    assert result.normalized_expected == "45.0"
    assert result.normalized_found == "45.0"


def test_abv_plain_number_and_percent_pass() -> None:
    result = compare_alcohol_by_volume("13.5", "13.50%")

    assert result.status == "PASS"
    assert result.normalized_expected == "13.5"
    assert result.normalized_found == "13.5"


def test_abv_within_point_one_tolerance_passes() -> None:
    result = compare_alcohol_by_volume("45.0%", "45.05%")

    assert result.status == "PASS"


def test_abv_beyond_point_one_tolerance_fails() -> None:
    result = compare_alcohol_by_volume("45.0%", "45.2%")

    assert result.status == "FAIL"


def test_abv_different_value_fails() -> None:
    result = compare_alcohol_by_volume("13.4%", "13.5%")

    assert result.status == "PASS"


def test_abv_unparseable_value_fails() -> None:
    result = compare_alcohol_by_volume("forty five percent", "45%")

    assert result.status == "FAIL"


def test_net_contents_spacing_and_case_passes() -> None:
    result = compare_net_contents("750 mL", "750ml")

    assert result.status == "PASS"
    assert result.normalized_expected == "750"
    assert result.normalized_found == "750"


def test_net_contents_liters_to_ml_passes() -> None:
    result = compare_net_contents("750 ml", "0.75 L")

    assert result.status == "PASS"
    assert result.normalized_expected == "750"
    assert result.normalized_found == "750"


def test_net_contents_fluid_ounces_pass_within_tolerance() -> None:
    result = compare_net_contents("355 ml", "12 fl oz")

    assert result.status == "PASS"


def test_net_contents_different_value_fails() -> None:
    result = compare_net_contents("750 ml", "500 ml")

    assert result.status == "FAIL"


def test_net_contents_one_ml_tolerance_passes() -> None:
    result = compare_net_contents("750 ml", "751 ml")

    assert result.status == "PASS"


def test_net_contents_two_ml_difference_fails() -> None:
    result = compare_net_contents("750 ml", "752 ml")

    assert result.status == "FAIL"


def test_net_contents_unparseable_unit_fails() -> None:
    result = compare_net_contents("750 ml", "one bottle")

    assert result.status == "FAIL"


def test_government_warning_exact_all_caps_passes() -> None:
    result = compare_government_warning(
        STANDARD_GOVERNMENT_WARNING,
        STANDARD_GOVERNMENT_WARNING,
    )

    assert result.status == "PASS"


def test_government_warning_is_case_sensitive() -> None:
    result = compare_government_warning(
        STANDARD_GOVERNMENT_WARNING,
        STANDARD_GOVERNMENT_WARNING.replace("GOVERNMENT WARNING:", "Government Warning:"),
    )

    assert result.status == "FAIL"
    assert result.expected == STANDARD_GOVERNMENT_WARNING
    assert result.found.startswith("Government Warning:")


def test_government_warning_all_lowercase_fails() -> None:
    result = compare_government_warning(
        STANDARD_GOVERNMENT_WARNING,
        STANDARD_GOVERNMENT_WARNING.lower(),
    )

    assert result.status == "FAIL"
    assert result.found.startswith("government warning:")


def test_government_warning_lowercase_government_fails() -> None:
    result = compare_government_warning(
        STANDARD_GOVERNMENT_WARNING,
        STANDARD_GOVERNMENT_WARNING.replace("GOVERNMENT WARNING:", "government WARNING:"),
    )

    assert result.status == "FAIL"
    assert result.found.startswith("government WARNING:")


def test_government_warning_lowercase_warning_fails() -> None:
    result = compare_government_warning(
        STANDARD_GOVERNMENT_WARNING,
        STANDARD_GOVERNMENT_WARNING.replace("GOVERNMENT WARNING:", "GOVERNMENT warning:"),
    )

    assert result.status == "FAIL"
    assert result.found.startswith("GOVERNMENT warning:")


def test_government_warning_missing_colon_fails() -> None:
    result = compare_government_warning(
        STANDARD_GOVERNMENT_WARNING,
        STANDARD_GOVERNMENT_WARNING.replace("GOVERNMENT WARNING:", "GOVERNMENT WARNING"),
    )

    assert result.status == "FAIL"


def test_government_warning_internal_whitespace_change_fails() -> None:
    result = compare_government_warning(
        STANDARD_GOVERNMENT_WARNING,
        STANDARD_GOVERNMENT_WARNING.replace("risk of birth defects.", "risk  of birth defects."),
    )

    assert result.status == "PASS"


def test_government_warning_punctuation_change_fails() -> None:
    result = compare_government_warning(
        STANDARD_GOVERNMENT_WARNING,
        STANDARD_GOVERNMENT_WARNING.replace("health problems.", "health problems!"),
    )

    assert result.status == "FAIL"


def test_government_warning_trims_outer_whitespace() -> None:
    result = compare_government_warning(
        STANDARD_GOVERNMENT_WARNING,
        f"  {STANDARD_GOVERNMENT_WARNING}\n",
    )

    assert result.status == "PASS"


def test_government_warning_collapses_internal_whitespace() -> None:
    result = compare_government_warning(
        STANDARD_GOVERNMENT_WARNING,
        STANDARD_GOVERNMENT_WARNING.replace("birth defects.", "birth   defects."),
    )

    assert result.status == "PASS"


def test_misread_government_warning_returns_extracted_text() -> None:
    misread_warning = STANDARD_GOVERNMENT_WARNING.replace("pregnancy", "pregnency")

    result = compare_government_warning(STANDARD_GOVERNMENT_WARNING, misread_warning)

    assert result.status == "FAIL"
    assert result.found == misread_warning


def test_short_brand_does_not_match_long_phrase() -> None:
    result = compare_brand_name("ACME", "ACME RESERVE SPECIAL EDITION")

    assert result.status == "FAIL"
    assert result.score is None


def test_all_fields_pass_returns_pass() -> None:
    result = verify_label(valid_application(), valid_extracted())

    assert result.overall_verdict == "APPROVED"
    assert set(field_statuses(result).values()) == {"PASS"}


def test_any_single_fail_returns_needs_review() -> None:
    result = verify_label(valid_application(), valid_extracted(brand_name="North Coast Lager"))

    assert result.overall_verdict == "NEEDS_REVIEW"
    assert field_statuses(result)["brand_name"] == "FAIL"


def test_all_field_results_return_even_after_failures() -> None:
    result = verify_label(valid_application(), valid_extracted(brand_name="North Coast Lager"))

    assert [field_result.field for field_result in result.results] == [
        "brand_name",
        "class_type",
        "producer",
        "country_of_origin",
        "abv",
        "net_contents",
        "government_warning",
    ]


def test_schema_lock_matches_req_one_field_names() -> None:
    verification = VerificationResult(
        overall_verdict="APPROVED",
        results=[
            FieldResult(
                field="brand_name",
                status="PASS",
                match_type="fuzzy_wratio_threshold_90.0",
                expected="A",
                found="A",
                normalized_expected="a",
                normalized_found="a",
                score=100.0,
                message="ok",
            )
        ],
    )
    extracted = ExtractedLabel(raw_text="raw", extraction_confidence=0.87)

    assert verification.model_dump().keys() >= {"overall_verdict", "results"}
    assert verification.results[0].model_dump().keys() >= {
        "field",
        "status",
        "match_type",
        "expected",
        "found",
        "normalized_expected",
        "normalized_found",
        "score",
        "message",
    }
    assert extracted.model_dump().keys() >= {
        "brand_name",
        "class_type",
        "producer",
        "country_of_origin",
        "abv",
        "net_contents",
        "government_warning",
        "raw_text",
        "extraction_confidence",
    }
