from app.comparison.engine import STANDARD_GOVERNMENT_WARNING
from app.comparison.models import ExtractedLabel


MOCK_EXTRACTED_LABEL = ExtractedLabel(
    brand_name="OLD TOM",
    class_type="Kentucky Straight Bourbon Whiskey",
    producer_name="DISTILLERY",
    country_of_origin="USA",
    alcohol_by_volume="45% Alc./Vol. (90 Proof)",
    net_contents="NET CONTENTS 750 mL",
    government_warning=STANDARD_GOVERNMENT_WARNING,
)


class MockVisionService:
    def __init__(self, result: ExtractedLabel = MOCK_EXTRACTED_LABEL) -> None:
        self.model = "mock"
        self.result = result
        self.calls: list[tuple[bytes, str | None]] = []

    def extract_label(self, image_bytes: bytes, content_type: str | None = None) -> ExtractedLabel:
        self.calls.append((image_bytes, content_type))
        return self.result.model_copy()


class FakeVisionService(MockVisionService):
    """Test double with the same interface as the real vision service."""
