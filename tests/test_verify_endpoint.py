import json
import logging
from pathlib import Path
import time

import pytest
from fastapi.testclient import TestClient

from app.comparison.engine import STANDARD_GOVERNMENT_WARNING
from app.comparison.models import ExtractedLabel
from app.main import app
from app.verification import MAX_UPLOAD_BYTES, get_vision_service
from app.vision.mock import MOCK_EXTRACTED_LABEL, MockVisionService
from app.vision.service import VisionConfigurationError, VisionExtractionError


client = TestClient(app)


class RaisingVisionService:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    def extract_label(self, image_bytes: bytes, content_type: str | None = None) -> ExtractedLabel:
        del image_bytes, content_type
        self.calls += 1
        raise self.error


class SlowVisionService:
    model = "slow-test-model"

    def __init__(self, sleep_seconds: float) -> None:
        self.sleep_seconds = sleep_seconds
        self.calls = 0

    def extract_label(self, image_bytes: bytes, content_type: str | None = None) -> ExtractedLabel:
        del image_bytes, content_type
        self.calls += 1
        time.sleep(self.sleep_seconds)
        return MOCK_EXTRACTED_LABEL.model_copy()


@pytest.fixture(autouse=True)
def clear_dependency_overrides():
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def sample_image_bytes() -> bytes:
    return Path("tests/samples/local-label.jpg").read_bytes()


def valid_application_payload(**overrides: str | None) -> dict[str, str | None]:
    payload: dict[str, str | None] = {
        "brand_name": "Caleb's Reserve",
        "class_type": "Straight Bourbon Whiskey",
        "producer_name": "Latimer Distilling Co.",
        "country_of_origin": "United States",
        "alcohol_by_volume": "45%",
        "net_contents": "750ml",
        "government_warning": STANDARD_GOVERNMENT_WARNING,
    }
    payload.update(overrides)
    return payload


def override_vision_service(service: object) -> None:
    app.dependency_overrides[get_vision_service] = lambda: lambda: service


def post_verify(
    *,
    image_bytes: bytes,
    application_payload: dict[str, object] | list[object] | str | None = None,
    image_content_type: str = "image/jpeg",
):
    payload = valid_application_payload() if application_payload is None else application_payload
    application_data = payload if isinstance(payload, str) else json.dumps(payload)
    return client.post(
        "/verify",
        data={"application_data": application_data},
        files={"image": ("local-label.jpg", image_bytes, image_content_type)},
    )


def test_verify_success_returns_full_verification_result(sample_image_bytes: bytes) -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 200
    body = response.json()
    assert body["verdict"] == "PASS"
    assert body["latency_ms"] >= 0
    assert body["extraction_status"] == "COMPLETE"
    assert body["extracted_field_count"] == 7
    assert body["vision_model"] == "mock"
    assert len(body["results"]) == 7
    assert {result["status"] for result in body["results"]} == {"PASS"}
    assert service.calls == [(sample_image_bytes, "image/jpeg")]


def test_verify_mismatch_returns_expected_and_actual(sample_image_bytes: bytes) -> None:
    service = MockVisionService(
        MOCK_EXTRACTED_LABEL.model_copy(update={"brand_name": "North Coast Lager"})
    )
    override_vision_service(service)

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 200
    body = response.json()
    brand_result = next(result for result in body["results"] if result["field"] == "brand_name")
    assert body["verdict"] == "NEEDS_REVIEW"
    assert len(body["results"]) == 7
    assert body["extraction_status"] == "COMPLETE"
    assert brand_result["status"] == "FAIL"
    assert brand_result["expected"] == "Caleb's Reserve"
    assert brand_result["actual"] == "North Coast Lager"


def test_verify_mismatched_sample_application_data_returns_useful_actual_values(sample_image_bytes: bytes) -> None:
    service = MockVisionService()
    override_vision_service(service)
    application_payload = valid_application_payload(
        brand_name="Example Brand",
        class_type="Red Wine",
        producer_name="Example Winery",
        alcohol_by_volume="12.5%",
        net_contents="750 mL",
    )

    response = post_verify(image_bytes=sample_image_bytes, application_payload=application_payload)

    assert response.status_code == 200
    body = response.json()
    by_field = {result["field"]: result for result in body["results"]}
    assert body["verdict"] == "NEEDS_REVIEW"
    assert body["extraction_status"] == "COMPLETE"
    assert by_field["brand_name"]["expected"] == "Example Brand"
    assert by_field["brand_name"]["actual"] == "Caleb's Reserve"
    assert by_field["class_type"]["expected"] == "Red Wine"
    assert by_field["class_type"]["actual"] == "Straight Bourbon Whiskey"
    assert by_field["alcohol_by_volume"]["expected"] == "12.5%"
    assert by_field["alcohol_by_volume"]["actual"] == "45% Alc./Vol. (90 Proof)"


def test_verify_surfaces_misread_government_warning(sample_image_bytes: bytes) -> None:
    misread_warning = STANDARD_GOVERNMENT_WARNING.replace("GOVERNMENT WARNING:", "GOVERNMENT WARN1NG:")
    service = MockVisionService(
        MOCK_EXTRACTED_LABEL.model_copy(update={"government_warning": misread_warning})
    )
    override_vision_service(service)

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 200
    body = response.json()
    warning_result = next(result for result in body["results"] if result["field"] == "government_warning")
    assert body["verdict"] == "NEEDS_REVIEW"
    assert warning_result["status"] == "FAIL"
    assert warning_result["expected"] == STANDARD_GOVERNMENT_WARNING
    assert warning_result["actual"] == misread_warning


def test_verify_empty_extraction_returns_needs_review(sample_image_bytes: bytes) -> None:
    service = MockVisionService(ExtractedLabel())
    override_vision_service(service)

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 200
    body = response.json()
    assert body["verdict"] == "NEEDS_REVIEW"
    assert body["latency_ms"] >= 0
    assert body["extraction_status"] == "EMPTY"
    assert body["extracted_field_count"] == 0
    assert len(body["results"]) == 7
    assert {result["status"] for result in body["results"]} == {"FAIL"}


def test_empty_submission_returns_readable_422_without_calling_vision() -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = client.post("/verify")

    assert response.status_code == 422
    assert response.json() == {
        "error": {
            "code": "invalid_request",
            "message": "Upload an image and the required application data.",
            "details": ["image is required.", "application_data is required."],
        }
    }
    assert service.calls == []


def test_missing_image_returns_readable_422_without_calling_vision() -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = client.post("/verify", data={"application_data": json.dumps(valid_application_payload())})

    assert response.status_code == 422
    assert "image is required." in response.json()["error"]["details"]
    assert service.calls == []


def test_empty_image_returns_readable_422_without_calling_vision() -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = post_verify(image_bytes=b"")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "empty_image"
    assert service.calls == []


@pytest.mark.parametrize(
    "application_payload,expected_detail",
    [
        ("", "application_data is required."),
        ("{bad json", "application_data must be a JSON object."),
        (["not", "object"], "application_data must contain the seven required fields."),
        ({**valid_application_payload(), "extra": "value"}, "extra is not an allowed application field."),
        ({field: value for field, value in valid_application_payload().items() if field != "brand_name"}, "brand_name is required."),
        (valid_application_payload(brand_name=None), "brand_name is required."),
        (valid_application_payload(brand_name="  "), "brand_name must not be blank."),
    ],
)
def test_application_validation_returns_readable_422_without_calling_vision(
    sample_image_bytes: bytes,
    application_payload,
    expected_detail: str,
) -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = post_verify(image_bytes=sample_image_bytes, application_payload=application_payload)

    assert response.status_code == 422
    assert expected_detail in response.json()["error"]["details"]
    assert service.calls == []


def test_unsupported_file_type_returns_415_without_calling_vision(sample_image_bytes: bytes) -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = post_verify(image_bytes=sample_image_bytes, image_content_type="text/plain")

    assert response.status_code == 415
    assert response.json()["error"]["code"] == "unsupported_image_type"
    assert service.calls == []


def test_oversized_file_returns_413_without_calling_vision() -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = post_verify(image_bytes=b"x" * (MAX_UPLOAD_BYTES + 1))

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "image_too_large"
    assert service.calls == []


def test_misconfigured_vision_returns_503(sample_image_bytes: bytes) -> None:
    def raise_configuration_error():
        raise VisionConfigurationError("secret missing")

    app.dependency_overrides[get_vision_service] = lambda: raise_configuration_error

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "vision_service_unavailable"
    assert "Traceback" not in response.text
    assert "secret missing" not in response.text


def test_unexpected_vision_error_returns_502_without_stack_trace(sample_image_bytes: bytes) -> None:
    service = RaisingVisionService(RuntimeError("provider exploded"))
    override_vision_service(service)

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 502
    body = response.json()
    assert body["error"]["code"] == "vision_extraction_failed"
    assert "Traceback" not in response.text
    assert "provider exploded" not in response.text
    assert service.calls == 1


def test_provider_timeout_returns_504_without_all_null_comparison(sample_image_bytes: bytes) -> None:
    service = RaisingVisionService(TimeoutError("provider timed out"))
    override_vision_service(service)

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 504
    body = response.json()
    assert body["error"]["code"] == "vision_timeout"
    assert body["latency_ms"] < 5000
    assert "results" not in body
    assert "Traceback" not in response.text
    assert "provider timed out" not in response.text
    assert service.calls == 1


def test_malformed_extraction_returns_502_without_all_null_comparison(sample_image_bytes: bytes) -> None:
    service = RaisingVisionService(VisionExtractionError("malformed structured output"))
    override_vision_service(service)

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 502
    body = response.json()
    assert body["error"]["code"] == "vision_extraction_failed"
    assert "results" not in body
    assert "malformed structured output" not in response.text
    assert service.calls == 1


def test_endpoint_deadline_returns_504_under_five_seconds(
    sample_image_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = SlowVisionService(sleep_seconds=0.2)
    override_vision_service(service)
    monkeypatch.setattr("app.verification._resolve_verify_deadline_seconds", lambda: 0.01)

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 504
    assert response.json()["error"]["code"] == "vision_timeout"
    assert response.json()["latency_ms"] < 5000
    assert "results" not in response.json()


def test_verify_logs_latency(sample_image_bytes: bytes, caplog: pytest.LogCaptureFixture) -> None:
    override_vision_service(MockVisionService())
    caplog.set_level(logging.INFO, logger="app.verification")

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 200
    assert "Verification completed in" in caplog.text
    assert "verdict PASS" in caplog.text


def test_verify_logs_five_second_budget_warning(
    sample_image_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    times = iter([100.0, 105.25])
    monkeypatch.setattr("app.verification.perf_counter", lambda: next(times))
    override_vision_service(MockVisionService())
    caplog.set_level(logging.WARNING, logger="app.verification")

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 200
    assert response.json()["latency_ms"] == 5250.0
    assert "Verification exceeded 5-second budget: 5250.00 ms." in caplog.text
