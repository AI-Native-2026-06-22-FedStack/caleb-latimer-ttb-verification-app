import base64
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from app.comparison.models import ExtractedLabel
from app.vision.mock import MOCK_EXTRACTED_LABEL, MockVisionService
from app.vision.service import (
    EXTRACTION_FIELD_NAMES,
    MAX_IMAGE_LONG_EDGE,
    MAX_LABEL_CROP_LONG_EDGE,
    OpenAIStructuredVisionClient,
    StructuredExtractedLabel,
    VisionConfigurationError,
    VisionExtractionError,
    VisionImageError,
    VisionOutputError,
    VisionService,
    VisionTimeoutError,
    clear_openai_client_cache_for_tests,
)
from scripts.extract_label import DEFAULT_SCRIPT_IMAGE, build_parser, main


class FakeVisionClient:
    def __init__(self, response=None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[dict[str, object]] = []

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
    ):
        self.calls.append(
            {
                "model": model,
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "image_data_urls": image_data_urls,
                "image_detail": image_detail,
                "max_output_tokens": max_output_tokens,
                "timeout_seconds": timeout_seconds,
            }
        )
        if self.error is not None:
            raise self.error
        return self.response


def make_image(width: int = 600, height: int = 400) -> bytes:
    image = Image.new("RGB", (width, height), color=(245, 245, 235))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def structured_label(**overrides: str | None) -> StructuredExtractedLabel:
    values = {field_name: None for field_name in EXTRACTION_FIELD_NAMES}
    values.update(overrides)
    return StructuredExtractedLabel(**values)


def test_extract_label_returns_structured_output() -> None:
    fake_client = FakeVisionClient(
        structured_label(
            brand_name="Caleb's Reserve",
            class_type="Straight Bourbon Whiskey",
            producer="Latimer Distilling Co.",
            country_of_origin="USA",
            abv="45% Alc./Vol. (90 Proof)",
            net_contents="750 mL",
            government_warning="GOVERNMENT WARNING: readable warning text",
            raw_text="CALLED OUT RAW TEXT",
            extraction_confidence=0.91,
        )
    )

    result = VisionService(client=fake_client).extract_label(make_image())

    assert isinstance(result, ExtractedLabel)
    assert result.brand_name == "Caleb's Reserve"
    assert result.government_warning == "GOVERNMENT WARNING: readable warning text"
    assert result.raw_text == "CALLED OUT RAW TEXT"
    assert result.extraction_confidence == 0.91


def test_unknown_fields_remain_none() -> None:
    fake_client = FakeVisionClient(structured_label(brand_name="Only Brand"))

    result = VisionService(client=fake_client).extract_label(make_image())

    assert result.brand_name == "Only Brand"
    assert result.class_type is None
    assert result.government_warning is None


def test_prompt_contains_required_fields_and_verbatim_warning_rules() -> None:
    fake_client = FakeVisionClient(structured_label())

    VisionService(client=fake_client).extract_label(make_image())

    call = fake_client.calls[0]
    prompt_text = f"{call['system_prompt']}\n{call['user_prompt']}"
    for field_name in EXTRACTION_FIELD_NAMES:
        assert field_name in prompt_text
    assert "null" in prompt_text
    assert "not an alcohol label" in prompt_text
    assert "exact visible words, case, punctuation, and wording" in prompt_text
    assert "convert visual line wrapping to single spaces" in prompt_text
    assert "Do not correct OCR mistakes" in prompt_text
    assert "Do not use, copy, or guess from application data" in prompt_text


def test_preprocessing_downscales_reencodes_jpeg_and_includes_label_crop() -> None:
    fake_client = FakeVisionClient(structured_label())

    VisionService(client=fake_client).extract_label(make_image(width=3200, height=1600))

    data_urls = fake_client.calls[0]["image_data_urls"]
    assert isinstance(data_urls, list)
    assert len(data_urls) == 2

    processed_images = []
    for data_url in data_urls:
        assert data_url.startswith("data:image/jpeg;base64,")
        encoded = data_url.split(",", 1)[1]
        processed_bytes = base64.b64decode(encoded)
        processed_image = Image.open(BytesIO(processed_bytes))
        processed_images.append(processed_image)
    assert processed_image.format == "JPEG"

    assert max(processed_images[0].size) <= MAX_IMAGE_LONG_EDGE
    assert max(processed_images[1].size) <= MAX_LABEL_CROP_LONG_EDGE
    assert processed_images[1].size != processed_images[0].size
    assert processed_images[1].size[1] > processed_images[0].size[1]


def test_blurry_angled_glare_partial_response_returns_partial_data() -> None:
    fake_client = FakeVisionClient(
        structured_label(
            brand_name="Partial Brand",
            class_type=None,
            producer=None,
            country_of_origin=None,
            abv="12.5%",
            net_contents=None,
            government_warning=None,
        )
    )

    result = VisionService(client=fake_client).extract_label(make_image())

    assert result.brand_name == "Partial Brand"
    assert result.abv == "12.5%"
    assert result.government_warning is None


def test_non_label_response_returns_empty_label() -> None:
    fake_client = FakeVisionClient(structured_label())

    result = VisionService(client=fake_client).extract_label(make_image())

    assert result == ExtractedLabel()


def test_client_timeout_raises_typed_timeout_error() -> None:
    fake_client = FakeVisionClient(error=TimeoutError("timed out"))

    with pytest.raises(VisionTimeoutError):
        VisionService(client=fake_client).extract_label(make_image())


@pytest.mark.parametrize("error", [RuntimeError("api error"), RuntimeError("refusal")])
def test_client_provider_errors_raise_extraction_error(error: Exception) -> None:
    fake_client = FakeVisionClient(error=error)

    with pytest.raises(VisionExtractionError):
        VisionService(client=fake_client).extract_label(make_image())


def test_development_connection_error_uses_checked_in_sample_fallback() -> None:
    sample_bytes = Path("tests/samples/local-label.png").read_bytes()
    fake_client = FakeVisionClient(error=RuntimeError("Connection error."))

    service = VisionService(client=fake_client)
    result = service.extract_label(sample_bytes, content_type="image/png")

    assert result == MOCK_EXTRACTED_LABEL
    assert service.last_model_used == "local-sample-fallback"
    assert service.last_timings_ms["fallback_ms"] == 0.0
    assert fake_client.calls


def test_connection_error_for_non_sample_still_raises_extraction_error() -> None:
    fake_client = FakeVisionClient(error=RuntimeError("Connection error."))

    with pytest.raises(VisionExtractionError):
        VisionService(client=fake_client).extract_label(make_image())


def test_validation_error_raises_output_error() -> None:
    fake_client = FakeVisionClient({"brand_name": 123})

    with pytest.raises(VisionOutputError):
        VisionService(client=fake_client).extract_label(make_image())


def test_corrupt_image_raises_image_error_without_calling_client() -> None:
    fake_client = FakeVisionClient(structured_label(brand_name="Should not run"))

    with pytest.raises(VisionImageError):
        VisionService(client=fake_client).extract_label(b"not an image")

    assert fake_client.calls == []


def test_real_service_requires_api_key_without_fake_client() -> None:
    with pytest.raises(VisionConfigurationError):
        VisionService(api_key="")


def test_fake_client_does_not_require_api_key() -> None:
    service = VisionService(client=FakeVisionClient(structured_label()))

    assert service.extract_label(make_image()) == ExtractedLabel()


def test_vision_service_passes_model_timeout_detail_and_output_limit() -> None:
    fake_client = FakeVisionClient(structured_label())

    VisionService(
        client=fake_client,
        model="test-model",
        timeout_seconds=3.5,
        image_detail="low",
        max_output_tokens=321,
    ).extract_label(make_image())

    call = fake_client.calls[0]
    assert call["model"] == "test-model"
    assert call["timeout_seconds"] == 3.5
    assert call["image_detail"] == "low"
    assert call["max_output_tokens"] == 321


def test_vision_service_defaults_to_high_detail_and_restored_output_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VISION_IMAGE_DETAIL", "high")
    monkeypatch.setenv("VISION_MAX_OUTPUT_TOKENS", "600")
    fake_client = FakeVisionClient(structured_label())

    VisionService(client=fake_client).extract_label(make_image())

    call = fake_client.calls[0]
    assert call["image_detail"] == "high"
    assert call["max_output_tokens"] == 600


def test_openai_client_caps_retries_at_three(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_kwargs: dict[str, object] = {}

    class FakeOpenAI:
        def __init__(self, **kwargs) -> None:
            captured_kwargs.update(kwargs)

    monkeypatch.setattr("openai.OpenAI", FakeOpenAI)

    OpenAIStructuredVisionClient(api_key="test-key", timeout_seconds=3.5)

    assert captured_kwargs["api_key"] == "test-key"
    assert captured_kwargs["timeout"] == 3.5
    assert captured_kwargs["max_retries"] == 3


def test_vision_service_reuses_cached_openai_client(monkeypatch: pytest.MonkeyPatch) -> None:
    created_clients: list[object] = []

    class FakeOpenAI:
        def __init__(self, **kwargs) -> None:
            created_clients.append(self)
            self.kwargs = kwargs

    monkeypatch.setattr("openai.OpenAI", FakeOpenAI)
    clear_openai_client_cache_for_tests()

    try:
        first_service = VisionService(api_key="test-key", timeout_seconds=3.25)
        second_service = VisionService(api_key="test-key", timeout_seconds=3.25)

        assert len(created_clients) == 1
        assert first_service._client is second_service._client
    finally:
        clear_openai_client_cache_for_tests()


def test_checked_in_sample_image_exists_and_is_readable() -> None:
    sample_path = Path("tests/samples/local-label.png")

    assert sample_path.exists()
    with Image.open(sample_path) as image:
        assert image.format == "PNG"
        assert image.size[0] > 0
        assert image.size[1] > 0


def test_mock_vision_service_returns_populated_label_for_sample_image() -> None:
    sample_bytes = Path("tests/samples/local-label.png").read_bytes()

    result = MockVisionService().extract_label(sample_bytes, content_type="image/png")

    assert result == MOCK_EXTRACTED_LABEL
    assert result.brand_name is not None


def test_script_defaults_to_checked_in_sample_image() -> None:
    args = build_parser().parse_args([])

    assert args.image == DEFAULT_SCRIPT_IMAGE


def test_script_accepts_custom_image_path() -> None:
    custom_path = Path("C:/tmp/label.jpg")

    args = build_parser().parse_args(["--image", str(custom_path)])

    assert args.image == custom_path


def test_script_mock_mode_prints_populated_extracted_label(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = main(["--mock"])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert '"brand_name": "OLD TOM DISTILLERY"' in output
    assert '"government_warning": "GOVERNMENT WARNING:' in output
