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
    }


def test_frontend_loads() -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert "TTB Label Verification" in response.text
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
    assert "Producer or bottler" in response.text
    assert "Country" in response.text
    assert "Alcohol percentage" in response.text
    assert "Bottle size" in response.text
    assert "Government Warning" in response.text
    assert "Backend connection status" not in response.text
    assert "health-output" not in response.text


def test_frontend_javascript_calls_verify_endpoint() -> None:
    response = client.get("/static/app.js")

    assert response.status_code == 200
    assert 'fetch("/verify"' in response.text
    assert 'fetch("/verify/batch"' in response.text
    assert "application_data" in response.text
    assert "APPROVED" in response.text
    assert "NEEDS REVIEW" in response.text
    assert "Batch Results" in response.text
