from fastapi.testclient import TestClient

from app.main import app


client = TestClient(app)


def test_health_returns_ok() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "ttb-label-verification",
        "environment": "development",
        "batch_max_items": 5,
    }


def test_frontend_loads() -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert "Alcohol Label Verifier" in response.text
    assert "Label checks" not in response.text
    assert "fonts.googleapis.com" in response.text
    assert "family=Lato" in response.text
    assert "Single Label" in response.text
    assert "Batch" in response.text
    assert "Check Label" in response.text
    assert "Check Batch" in response.text
    assert "Add Label" in response.text
    assert "Batch Labels" in response.text
    assert "Reset" in response.text
    assert "Reset Batch" in response.text
    assert "Label Image File" in response.text
    assert "Choose Label Image" in response.text
    assert "Application Details" in response.text
    assert "Brand Name" in response.text
    assert "Type of Product" in response.text
    assert "Producer or Bottler" in response.text
    assert "Country" in response.text
    assert "Alcohol Percentage" in response.text
    assert "Any common image file" in response.text
    assert 'accept="image/*"' in response.text
    assert 'id="alcohol_by_volume"' in response.text
    assert 'type="number"' in response.text
    assert 'inputmode="decimal"' in response.text
    assert 'min="0"' in response.text
    assert 'max="100"' in response.text
    assert 'step="0.1"' in response.text
    assert "Bottle Size" in response.text
    assert "Government Warning" in response.text
    assert 'class="button-icon"' in response.text
    assert '<section id="results" class="results" aria-live="polite" hidden>' in response.text
    assert '<section id="batch-results" class="results" aria-live="polite" hidden>' in response.text
    assert "No label image selected." in response.text
    assert 'alt="No label image selected"' in response.text
    assert "Backend connection status" not in response.text
    assert "health-output" not in response.text


def test_frontend_javascript_calls_verify_endpoint() -> None:
    response = client.get("/static/app.js")

    assert response.status_code == 200
    assert 'fetch("/verify"' in response.text
    assert 'fetch("/verify/batch"' in response.text
    assert "application_data" in response.text
    assert "Alcohol percentage must be a number from 0 to 100." in response.text
    assert 'control.type = "number"' in response.text
    assert "PLACEHOLDER_IMAGE_SRC" in response.text
    assert "Producer or Bottler" in response.text
    assert "Alcohol Percentage" in response.text
    assert "Bottle Size" in response.text
    assert "setButtonContent" in response.text
    assert "APPROVED" in response.text
    assert "NEEDS REVIEW" in response.text
    assert "Batch Results" in response.text


def test_frontend_styles_use_ttb_palette_and_lato() -> None:
    response = client.get("/static/styles.css")

    assert response.status_code == 200
    assert '--background: #F0F4F8;' in response.text
    assert '--surface: #FFFFFF;' in response.text
    assert '--ink: #1A1A1A;' in response.text
    assert '--primary: #005EA2;' in response.text
    assert 'font-family: "Lato", Arial, Helvetica, sans-serif;' in response.text
    assert "min-height: 64px" in response.text
    assert "[hidden]" in response.text
    assert "display: none !important;" in response.text
    assert ".button-icon" in response.text
