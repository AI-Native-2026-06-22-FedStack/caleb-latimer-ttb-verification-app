from pathlib import Path


def test_frontend_smoke_mentions_fetch_submission_payload() -> None:
    source = Path("frontend/app.js").read_text(encoding="utf-8")

    assert 'fetch("/verify"' in source
    assert 'formData.append("image", selectedImage())' in source
    assert "displayRawValue(result.actual)" in source
    for field in [
        "brand_name",
        "class_type",
        "producer_name",
        "country_of_origin",
        "alcohol_by_volume",
        "net_contents",
        "government_warning",
    ]:
        assert field in source
