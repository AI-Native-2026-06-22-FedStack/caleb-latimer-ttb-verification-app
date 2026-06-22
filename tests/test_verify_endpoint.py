import json
import logging
from pathlib import Path
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.comparison.engine import STANDARD_GOVERNMENT_WARNING
from app.comparison.models import ExtractedLabel
from app.main import app
from app.verification import MAX_UPLOAD_BYTES, get_vision_service
from app.vision.mock import MOCK_EXTRACTED_LABEL, MockVisionService
from app.vision.service import StructuredExtractedLabel, VisionConfigurationError, VisionExtractionError, VisionService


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


class SlowVisionServiceFactory:
    def __init__(self, *, sleep_seconds: float, service: object) -> None:
        self.sleep_seconds = sleep_seconds
        self.service = service
        self.calls = 0

    def __call__(self):
        self.calls += 1
        time.sleep(self.sleep_seconds)
        return self.service


class TrackingVisionService:
    model = "tracking-test-model"

    def __init__(self, sleep_seconds: float = 0.05) -> None:
        self.sleep_seconds = sleep_seconds
        self.calls = 0
        self.current_calls = 0
        self.max_concurrent_calls = 0
        self.lock = threading.Lock()

    def extract_label(self, image_bytes: bytes, content_type: str | None = None) -> ExtractedLabel:
        del image_bytes, content_type
        with self.lock:
            self.calls += 1
            self.current_calls += 1
            self.max_concurrent_calls = max(self.max_concurrent_calls, self.current_calls)
        try:
            time.sleep(self.sleep_seconds)
            return MOCK_EXTRACTED_LABEL.model_copy()
        finally:
            with self.lock:
                self.current_calls -= 1


class BytesMappedVisionService:
    model = "bytes-mapped-test-model"

    def __init__(self, failures: set[bytes] | None = None) -> None:
        self.failures = failures or set()
        self.calls: list[bytes] = []

    def extract_label(self, image_bytes: bytes, content_type: str | None = None) -> ExtractedLabel:
        del content_type
        self.calls.append(image_bytes)
        if image_bytes in self.failures:
            raise VisionExtractionError("cannot read this image")
        return MOCK_EXTRACTED_LABEL.model_copy()


class FakeStructuredVisionClient:
    def extract_label(self, **kwargs) -> StructuredExtractedLabel:
        del kwargs
        return StructuredExtractedLabel(**MOCK_EXTRACTED_LABEL.model_dump())


class ConnectionErrorVisionClient:
    def extract_label(self, **kwargs) -> StructuredExtractedLabel:
        del kwargs
        raise RuntimeError("Connection error.")


@pytest.fixture(autouse=True)
def clear_dependency_overrides():
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def sample_image_bytes() -> bytes:
    return Path("tests/samples/local-label.png").read_bytes()


def valid_application_payload(**overrides: str | None) -> dict[str, str | None]:
    payload: dict[str, str | None] = {
        "brand_name": "OLD TOM DISTILLERY",
        "class_type": "Kentucky Straight Bourbon Whiskey",
        "producer_name": "OLD TOM DISTILLERY",
        "country_of_origin": "United States",
        "alcohol_by_volume": "45%",
        "net_contents": "750 mL",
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
    image_content_type: str = "image/png",
):
    payload = valid_application_payload() if application_payload is None else application_payload
    application_data = payload if isinstance(payload, str) else json.dumps(payload)
    return client.post(
        "/verify",
        data={"application_data": application_data},
        files={"image": ("local-label.png", image_bytes, image_content_type)},
    )


def post_verify_batch(
    *,
    image_bytes_list: list[bytes],
    application_payloads: list[dict[str, object]] | str | None = None,
    image_content_types: list[str] | None = None,
    filenames: list[str] | None = None,
):
    payloads = (
        [valid_application_payload() for _ in image_bytes_list]
        if application_payloads is None
        else application_payloads
    )
    application_data = payloads if isinstance(payloads, str) else json.dumps(payloads)
    content_types = image_content_types or ["image/png"] * len(image_bytes_list)
    uploaded_filenames = filenames or [f"label-{index + 1}.png" for index in range(len(image_bytes_list))]
    files = [
        ("images", (uploaded_filenames[index], image_bytes, content_types[index]))
        for index, image_bytes in enumerate(image_bytes_list)
    ]
    return client.post(
        "/verify/batch",
        data={"application_data": application_data},
        files=files,
    )


def test_verify_success_returns_full_verification_result(sample_image_bytes: bytes) -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 200
    body = response.json()
    assert body["verdict"] == "PASS"
    assert body["latency_ms"] >= 0
    assert body["timings_ms"]["request_total_ms"] >= 0
    assert body["timings_ms"]["extraction_total_ms"] >= 0
    assert body["timings_ms"]["comparison_ms"] >= 0
    assert body["extraction_status"] == "COMPLETE"
    assert body["extracted_field_count"] == 7
    assert body["vision_model"] == "mock"
    assert len(body["results"]) == 7
    assert {result["status"] for result in body["results"]} == {"PASS"}
    assert service.calls == [(sample_image_bytes, "image/png")]


def test_verify_reports_preprocess_provider_and_total_timings(sample_image_bytes: bytes) -> None:
    service = VisionService(client=FakeStructuredVisionClient())
    override_vision_service(service)

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 200
    timings = response.json()["timings_ms"]
    assert timings["request_total_ms"] >= 0
    assert timings["extraction_total_ms"] >= 0
    assert timings["comparison_ms"] >= 0
    assert timings["vision_preprocess_ms"] >= 0
    assert timings["vision_provider_ms"] >= 0
    assert timings["vision_coerce_ms"] >= 0
    assert timings["vision_total_ms"] >= 0


def test_verify_sample_image_uses_development_fallback_when_provider_connection_fails(
    sample_image_bytes: bytes,
) -> None:
    service = VisionService(client=ConnectionErrorVisionClient())
    override_vision_service(service)

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 200
    body = response.json()
    assert body["verdict"] == "PASS"
    assert body["vision_model"] == "local-sample-fallback"
    assert body["extraction_status"] == "COMPLETE"
    assert body["timings_ms"]["vision_fallback_ms"] == 0.0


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
    assert brand_result["expected"] == "OLD TOM DISTILLERY"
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
    assert by_field["brand_name"]["actual"] == "OLD TOM"
    assert by_field["class_type"]["expected"] == "Red Wine"
    assert by_field["class_type"]["actual"] == "Kentucky Straight Bourbon Whiskey"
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
            "details": ["Label Image File is required.", "Application Details are required."],
        }
    }
    assert service.calls == []


def test_missing_image_returns_readable_422_without_calling_vision() -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = client.post("/verify", data={"application_data": json.dumps(valid_application_payload())})

    assert response.status_code == 422
    assert "Label Image File is required." in response.json()["error"]["details"]
    assert service.calls == []


def test_empty_image_returns_readable_422_without_calling_vision() -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = post_verify(image_bytes=b"")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "empty_image"
    assert service.calls == []


def test_corrupt_image_returns_readable_422_without_stack_trace() -> None:
    service = VisionService(client=FakeStructuredVisionClient())
    override_vision_service(service)

    response = post_verify(image_bytes=b"not an image", image_content_type="image/jpeg")

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "invalid_image"
    assert body["error"]["message"] == "The image file could not be opened. Upload a JPEG, PNG, or WebP image."
    assert "Label Image File could not be opened as an image." in body["error"]["details"]
    assert "Traceback" not in response.text


@pytest.mark.parametrize(
    "application_payload,expected_detail",
    [
        ("", "Application Details are required."),
        ("{bad json", "Application Details must be a JSON object."),
        (["not", "object"], "Application Details must contain the seven required fields."),
        ({**valid_application_payload(), "extra": "value"}, "extra is not an allowed application field."),
        ({field: value for field, value in valid_application_payload().items() if field != "brand_name"}, "Brand Name is required."),
        (valid_application_payload(brand_name=None), "Brand Name is required."),
        (valid_application_payload(brand_name="  "), "Brand Name must not be blank."),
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


def test_endpoint_deadline_includes_vision_service_construction(
    sample_image_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = SlowVisionServiceFactory(sleep_seconds=0.2, service=MockVisionService())
    app.dependency_overrides[get_vision_service] = lambda: factory
    monkeypatch.setattr("app.verification._resolve_verify_deadline_seconds", lambda: 0.01)

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 504
    assert response.json()["error"]["code"] == "vision_timeout"
    assert response.json()["latency_ms"] < 100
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
    times = iter([100.0, 100.0, 100.0, 100.0, 105.25, 105.25])
    monkeypatch.setattr("app.verification.perf_counter", lambda: next(times))
    override_vision_service(MockVisionService())
    caplog.set_level(logging.WARNING, logger="app.verification")

    response = post_verify(image_bytes=sample_image_bytes)

    assert response.status_code == 200
    assert response.json()["latency_ms"] == 5250.0
    assert "Verification exceeded 5-second budget: 5250.00 ms." in caplog.text


def test_verify_batch_processes_three_labels_and_preserves_order(sample_image_bytes: bytes) -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = post_verify_batch(image_bytes_list=[sample_image_bytes, b"second-image", b"third-image"])

    assert response.status_code == 200
    body = response.json()
    assert body["summary"] == {"total": 3, "passed": 3, "needs_review": 0, "errors": 0}
    assert [item["index"] for item in body["results"]] == [0, 1, 2]
    assert [item["filename"] for item in body["results"]] == ["label-1.png", "label-2.png", "label-3.png"]
    assert {item["status"] for item in body["results"]} == {"PASS"}
    assert all(item["result"]["verdict"] == "PASS" for item in body["results"])
    assert all(len(item["result"]["results"]) == 7 for item in body["results"])
    assert len(service.calls) == 3


def test_verify_batch_summary_counts_pass_review_and_item_error(sample_image_bytes: bytes) -> None:
    service = MockVisionService()
    override_vision_service(service)
    payloads = [
        valid_application_payload(),
        valid_application_payload(brand_name="Different Brand"),
        valid_application_payload(brand_name=" "),
    ]

    response = post_verify_batch(
        image_bytes_list=[sample_image_bytes, b"second-image", b"third-image"],
        application_payloads=payloads,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["summary"] == {"total": 3, "passed": 1, "needs_review": 1, "errors": 1}
    assert [item["status"] for item in body["results"]] == ["PASS", "NEEDS_REVIEW", "ERROR"]
    assert body["results"][1]["result"]["verdict"] == "NEEDS_REVIEW"
    brand_result = next(
        result for result in body["results"][1]["result"]["results"] if result["field"] == "brand_name"
    )
    assert brand_result["expected"] == "Different Brand"
    assert brand_result["actual"] == "OLD TOM"
    assert body["results"][2]["error"]["code"] == "invalid_application_data"
    assert "Brand Name must not be blank." in body["results"][2]["error"]["details"]
    assert len(service.calls) == 2


def test_verify_batch_isolates_provider_error_to_one_item() -> None:
    service = BytesMappedVisionService(failures={b"bad-image"})
    override_vision_service(service)

    response = post_verify_batch(image_bytes_list=[b"first-image", b"bad-image", b"third-image"])

    assert response.status_code == 200
    body = response.json()
    assert body["summary"] == {"total": 3, "passed": 2, "needs_review": 0, "errors": 1}
    assert [item["status"] for item in body["results"]] == ["PASS", "ERROR", "PASS"]
    assert body["results"][1]["error"]["code"] == "vision_extraction_failed"
    assert "Traceback" not in response.text
    assert len(service.calls) == 3


def test_verify_batch_isolates_bad_file_type_to_one_item(sample_image_bytes: bytes) -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = post_verify_batch(
        image_bytes_list=[sample_image_bytes, b"not-an-image", b"third-image"],
        image_content_types=["image/png", "text/plain", "image/png"],
    )

    assert response.status_code == 200
    body = response.json()
    assert body["summary"] == {"total": 3, "passed": 2, "needs_review": 0, "errors": 1}
    assert [item["status"] for item in body["results"]] == ["PASS", "ERROR", "PASS"]
    assert body["results"][1]["error"]["code"] == "unsupported_image_type"
    assert len(service.calls) == 2


def test_verify_batch_runs_labels_concurrently(sample_image_bytes: bytes) -> None:
    service = SlowVisionService(sleep_seconds=0.2)
    override_vision_service(service)
    start = time.perf_counter()

    response = post_verify_batch(
        image_bytes_list=[sample_image_bytes, b"second-image", b"third-image"],
    )

    elapsed_seconds = time.perf_counter() - start
    assert response.status_code == 200
    assert response.json()["summary"]["passed"] == 3
    assert elapsed_seconds < 0.5
    assert service.calls == 3


def test_verify_batch_bounds_concurrency(
    sample_image_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = TrackingVisionService(sleep_seconds=0.05)
    override_vision_service(service)
    monkeypatch.setattr("app.verification._resolve_batch_verify_concurrency", lambda: 2)

    response = post_verify_batch(
        image_bytes_list=[sample_image_bytes, b"two", b"three", b"four", b"five"],
    )

    assert response.status_code == 200
    assert response.json()["summary"]["passed"] == 5
    assert service.calls == 5
    assert service.max_concurrent_calls <= 2


def test_verify_batch_deadline_returns_item_timeouts(
    sample_image_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = SlowVisionService(sleep_seconds=0.2)
    override_vision_service(service)
    monkeypatch.setattr("app.verification._resolve_batch_deadline_seconds", lambda: 0.01)

    response = post_verify_batch(image_bytes_list=[sample_image_bytes, b"second-image", b"third-image"])

    assert response.status_code == 200
    body = response.json()
    assert body["summary"] == {"total": 3, "passed": 0, "needs_review": 0, "errors": 3}
    assert {item["error"]["code"] for item in body["results"]} == {"vision_timeout"}
    assert body["latency_ms"] < 5000


def test_verify_batch_malformed_request_returns_readable_422(sample_image_bytes: bytes) -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = post_verify_batch(image_bytes_list=[sample_image_bytes], application_payloads="{bad json")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_application_data"
    assert response.json()["error"]["details"] == ["Application Details must be a JSON array."]
    assert service.calls == []


def test_verify_batch_non_array_application_data_returns_readable_422(sample_image_bytes: bytes) -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = post_verify_batch(
        image_bytes_list=[sample_image_bytes],
        application_payloads=json.dumps(valid_application_payload()),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_application_data"
    assert "Application Details must contain one object for each image." in response.json()["error"]["details"]
    assert service.calls == []


def test_verify_batch_count_mismatch_returns_readable_422(sample_image_bytes: bytes) -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = post_verify_batch(
        image_bytes_list=[sample_image_bytes],
        application_payloads=[valid_application_payload(), valid_application_payload()],
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "batch_count_mismatch"
    assert "1 image(s) were uploaded, but Application Details contains 2 item(s)." in response.json()["error"]["details"]
    assert service.calls == []


def test_verify_batch_too_many_labels_returns_readable_422() -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = post_verify_batch(
        image_bytes_list=[b"one", b"two", b"three", b"four", b"five", b"six"],
        application_payloads=[valid_application_payload() for _ in range(6)],
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "batch_too_large"
    assert "6 images were uploaded; maximum is 5." in response.json()["error"]["details"]
    assert service.calls == []


def test_verify_batch_empty_submission_returns_readable_422_without_calling_vision() -> None:
    service = MockVisionService()
    override_vision_service(service)

    response = client.post("/verify/batch")

    assert response.status_code == 422
    assert response.json() == {
        "error": {
            "code": "invalid_request",
            "message": "Upload at least one image and matching application data.",
            "details": ["At least one Label Image File is required.", "Application Details are required."],
        }
    }
    assert service.calls == []
