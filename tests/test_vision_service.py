import base64
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from app.comparison.models import ExtractedLabel
from app.vision.mock import MOCK_EXTRACTED_LABEL, MockVisionService
from app.vision.service import (
    EXTRACTION_FIELD_NAMES,
    StructuredExtractedLabel,
    VisionConfigurationError,
    VisionService,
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
        image_data_url: str,
        timeout_seconds: float,
    ):
        self.calls.append(
            {
                "model": model,
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "image_data_url": image_data_url,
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
            producer_name="Latimer Distilling Co.",
            country_of_origin="USA",
            alcohol_by_volume="45% Alc./Vol. (90 Proof)",
            net_contents="750 mL",
            government_warning="GOVERNMENT WARNING: readable warning text",
        )
    )

    result = VisionService(client=fake_client).extract_label(make_image())

    assert isinstance(result, ExtractedLabel)
    assert result.brand_name == "Caleb's Reserve"
    assert result.government_warning == "GOVERNMENT WARNING: readable warning text"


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
    assert "character-for-character" in prompt_text
    assert "Do not correct OCR mistakes" in prompt_text


def test_preprocessing_downscales_and_reencodes_jpeg() -> None:
    fake_client = FakeVisionClient(structured_label())

    VisionService(client=fake_client).extract_label(make_image(width=3200, height=1600))

    data_url = fake_client.calls[0]["image_data_url"]
    assert isinstance(data_url, str)
    assert data_url.startswith("data:image/jpeg;base64,")
    encoded = data_url.split(",", 1)[1]
    processed_bytes = base64.b64decode(encoded)
    processed_image = Image.open(BytesIO(processed_bytes))

    assert processed_image.format == "JPEG"
    assert processed_image.size == (1600, 800)


def test_blurry_angled_glare_partial_response_returns_partial_data() -> None:
    fake_client = FakeVisionClient(
        structured_label(
            brand_name="Partial Brand",
            class_type=None,
            producer_name=None,
            country_of_origin=None,
            alcohol_by_volume="12.5%",
            net_contents=None,
            government_warning=None,
        )
    )

    result = VisionService(client=fake_client).extract_label(make_image())

    assert result.brand_name == "Partial Brand"
    assert result.alcohol_by_volume == "12.5%"
    assert result.government_warning is None


def test_non_label_response_returns_empty_label() -> None:
    fake_client = FakeVisionClient(structured_label())

    result = VisionService(client=fake_client).extract_label(make_image())

    assert result == ExtractedLabel()


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("timed out"),
        RuntimeError("api error"),
        RuntimeError("refusal"),
        ValueError("malformed output"),
    ],
)
def test_client_errors_return_empty_label(error: Exception) -> None:
    fake_client = FakeVisionClient(error=error)

    result = VisionService(client=fake_client).extract_label(make_image())

    assert result == ExtractedLabel()


def test_validation_error_returns_empty_label() -> None:
    fake_client = FakeVisionClient({"brand_name": 123})

    result = VisionService(client=fake_client).extract_label(make_image())

    assert result == ExtractedLabel()


def test_corrupt_image_returns_empty_label_without_calling_client() -> None:
    fake_client = FakeVisionClient(structured_label(brand_name="Should not run"))

    result = VisionService(client=fake_client).extract_label(b"not an image")

    assert result == ExtractedLabel()
    assert fake_client.calls == []


def test_real_service_requires_api_key_without_fake_client() -> None:
    with pytest.raises(VisionConfigurationError):
        VisionService(api_key="")


def test_fake_client_does_not_require_api_key() -> None:
    service = VisionService(client=FakeVisionClient(structured_label()))

    assert service.extract_label(make_image()) == ExtractedLabel()


def test_checked_in_sample_image_exists_and_is_readable() -> None:
    sample_path = Path("tests/samples/local-label.jpg")

    assert sample_path.exists()
    with Image.open(sample_path) as image:
        assert image.format == "JPEG"
        assert image.size[0] > 0
        assert image.size[1] > 0


def test_mock_vision_service_returns_populated_label_for_sample_image() -> None:
    sample_bytes = Path("tests/samples/local-label.jpg").read_bytes()

    result = MockVisionService().extract_label(sample_bytes, content_type="image/jpeg")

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
    assert '"brand_name": "Caleb\'s Reserve"' in output
    assert '"government_warning": "GOVERNMENT WARNING:' in output
