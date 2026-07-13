# Alcohol Label Verifier

Alcohol Label Verifier is a proof-of-concept web app for checking alcohol label images against submitted application details. It extracts visible label text with a vision model, compares seven required fields, and returns an overall `PASS` or `NEEDS_REVIEW` result with per-field details.

Live app: https://ttb-label-verification-app-z8v3.onrender.com/

The app is deployed on Render's free tier, so the first request after idle time may include a cold start.

## Features

- Single-label verification with image upload and seven application fields.
- Batch verification for multiple image/data pairs with a pass / needs_review / error summary.
- Per-field `PASS` / `FAIL` results showing expected-vs-found values.
- Exact, case-sensitive government warning comparison.
- Fuzzy or normalized comparison for brand, product type, producer, country, alcohol percentage, and bottle size.
- Country normalization supports the synonym set in `app/comparison/country_synonyms.json` and can be extended without changing code.
- Plain-English errors for empty submissions, wrong file types, invalid images, timeouts, and malformed application data.
- Stateless FastAPI backend with no database.

## Tech Stack

- Python 3.12
- FastAPI
- Static HTML/CSS/JavaScript frontend
- uv for dependency management
- Pydantic for typed request/result models
- RapidFuzz for fuzzy text comparison
- Pillow for image preprocessing
- OpenAI vision model for structured extraction
- Render free-tier hosting

## Architecture at a Glance

```text
Browser / Form
     |
     v
API layer (FastAPI routes)
     |
     +--> image preprocessing (resize, crop, JPEG data URLs)
     |
     +--> vision service (OpenAI structured extraction)
     |
     +--> comparison engine (field-by-field verdict)
```

Or, from left to right:

| Layer | Role |
| --- | --- |
| API layer | Accepts uploads, validates payloads, and returns JSON responses. |
| Image preprocessing | Normalizes the uploaded file into compact JPEG inputs for the vision model. |
| Vision service | Extracts visible label text into structured fields. |
| Comparison engine | Compares extracted values against application data and produces `PASS` or `NEEDS_REVIEW`. |

## Local Setup

Install Python 3.12 and uv, then clone and enter the repo:

```powershell
git clone https://github.com/AI-Native-2026-06-22-FedStack/caleb-latimer-ttb-verification-app.git
cd caleb-latimer-ttb-verification-app
```

Install dependencies:

```powershell
py -3.12 -m uv --cache-dir .uv-cache sync
```

Create a local `.env` file from the checked-in [.env.example](./.env.example) template. This file is intentionally ignored by git.

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `APP_ENV` | No | `development` | Controls development-vs-production behavior. |
| `VISION_API_KEY` | Yes | empty | API key for the OpenAI vision service. |
| `VISION_MODEL` | No | `gpt-5.4-mini` | Vision model used for extraction. Verified against OpenAI's current model list on `2026-07-13`. |
| `VISION_TIMEOUT_SECONDS` | No | `4.25` | Timeout for a single vision call. |
| `VISION_IMAGE_DETAIL` | No | `high` | Image-detail mode sent to the vision API. |
| `VISION_MAX_OUTPUT_TOKENS` | No | `600` | Maximum structured-output token budget. |
| `VERIFY_DEADLINE_SECONDS` | No | `4.8` | Request deadline for single-label verification. |
| `BATCH_MAX_ITEMS` | No | `5` | Maximum labels accepted in one batch. |
| `BATCH_VERIFY_CONCURRENCY` | No | `3` | Number of batch items processed in parallel. |
| `BATCH_VERIFY_DEADLINE_SECONDS` | No | `4.8` | Request deadline for batch verification. |

Run the app locally:

```powershell
py -3.12 -m uv --cache-dir .uv-cache run uvicorn app.main:app --reload
```

Open:

```text
http://127.0.0.1:8000/
```

## API Examples

Single-label request:

```powershell
curl -X POST "http://127.0.0.1:8000/verify" ^
  -H "Accept: application/json" ^
  -F "image=@tests/samples/local-label.png;type=image/png" ^
  -F "application_data={\"brand_name\":\"OLD TOM DISTILLERY\",\"class_type\":\"Kentucky Straight Bourbon Whiskey\",\"producer_name\":\"OLD TOM DISTILLERY\",\"country_of_origin\":\"United States\",\"alcohol_by_volume\":\"45%\",\"net_contents\":\"750 mL\",\"government_warning\":\"GOVERNMENT WARNING: (1) According to the Surgeon General, women should not drink alcoholic beverages during pregnancy because of the risk of birth defects. (2) Consumption of alcoholic beverages impairs your ability to drive a car or operate machinery, and may cause health problems.\"}"
```

Batch request:

```powershell
curl -X POST "http://127.0.0.1:8000/verify/batch" ^
  -H "Accept: application/json" ^
  -F "images=@tests/samples/local-label.png;type=image/png" ^
  -F "images=@tests/samples/local-label.png;type=image/png" ^
  -F "application_data=[{\"brand_name\":\"OLD TOM DISTILLERY\",\"class_type\":\"Kentucky Straight Bourbon Whiskey\",\"producer_name\":\"OLD TOM DISTILLERY\",\"country_of_origin\":\"United States\",\"alcohol_by_volume\":\"45%\",\"net_contents\":\"750 mL\",\"government_warning\":\"GOVERNMENT WARNING: (1) According to the Surgeon General, women should not drink alcoholic beverages during pregnancy because of the risk of birth defects. (2) Consumption of alcoholic beverages impairs your ability to drive a car or operate machinery, and may cause health problems.\"},{\"brand_name\":\"OLD TOM DISTILLERY\",\"class_type\":\"Kentucky Straight Bourbon Whiskey\",\"producer_name\":\"OLD TOM DISTILLERY\",\"country_of_origin\":\"United States\",\"alcohol_by_volume\":\"45%\",\"net_contents\":\"750 mL\",\"government_warning\":\"GOVERNMENT WARNING: (1) According to the Surgeon General, women should not drink alcoholic beverages during pregnancy because of the risk of birth defects. (2) Consumption of alcoholic beverages impairs your ability to drive a car or operate machinery, and may cause health problems.\"}]"
```

Success response:

```json
{
  "verdict": "PASS",
  "results": [
    { "field": "brand_name", "status": "PASS" }
  ]
}
```

Error response:

```json
{
  "error": {
    "code": "unsupported_image_type",
    "message": "Upload a JPEG, PNG, or WebP image.",
    "details": ["Unsupported file type: text/plain."]
  }
}
```

## Comparison Rules

| Field | Strategy | Threshold / Tolerance |
| --- | --- | --- |
| Brand name | RapidFuzz WRatio on normalized text | 90 |
| Type of product | RapidFuzz WRatio on normalized text | 90 |
| Producer or bottler | RapidFuzz WRatio on normalized text | 90 |
| Country | Synonym normalization + exact canonical match | Exact |
| Alcohol percentage | Parsed numeric ABV comparison | ±0.1 |
| Bottle size | Normalized to milliliters | ±1 mL |
| Government warning | Exact, case-sensitive match after trimming outer whitespace | Exact |

## Running Tests

Run the full local test suite:

```powershell
py -3.12 -m uv --cache-dir .uv-cache run pytest
```

The test suite covers the pure comparison engine, strict government warning matching, vision-service mocking and parsing, `/verify`, `/verify/batch`, validation errors, and frontend smoke checks.

## Performance

Measured with the committed live smoke script using the checked-in sample image:

| Metric | Value |
| --- | --- |
| Sample size | 1 live request on Render before timeout |
| p50 | 4882.84 ms |
| p95 | 4882.84 ms |
| Target | Under 5000 ms |

The observed Render request returned `504` near the timeout boundary, which is consistent with free-tier cold-start behavior and the current single-label deadline.

## Live Smoke Check

Run the committed smoke check with:

```powershell
py -3.12 scripts/live_checklist.py --runs 5
```

It posts the checked-in sample label image to the deployed `/verify` endpoint, validates the JSON response shape, and prints p50/p95 latency.

## Deployment

The app deploys to Render using `render.yaml`.

Required Render secret:

```text
VISION_API_KEY
```

Non-secret deployment tuning values are defined in `render.yaml`, including image detail, output token budget, single-label deadline, batch concurrency, and batch max items.

Health check:

```text
/health
```

## Approach

The backend first preprocesses uploaded images into compact JPEG data URLs, then asks the vision model for structured JSON matching the seven label fields. The model is instructed to return `null` for unknown or unreadable fields and to copy the government warning verbatim.

The comparison engine is pure Python over typed Pydantic data. It returns one field result per checked field and an overall verdict. Any failed field produces `NEEDS_REVIEW`.

Comparison strategies:

- Brand name, product type, and producer or bottler use RapidFuzz WRatio with a 90.0 threshold.
- Country uses local synonym normalization and exact canonical comparison.
- Alcohol percentage parses and compares numeric ABV values within a 0.1 tolerance.
- Bottle size normalizes units to milliliters with a 1 mL tolerance.
- Government warning uses exact, case-sensitive comparison after trimming only outer whitespace.

The frontend is designed for a non-technical older user: large controls, high-contrast colors, clear labels, obvious submit/reset actions, readable errors, and a direct results view.

## Assumptions

- One uploaded image represents one label.
- The application data is entered by the user and compared against visible text extracted from the image.
- The app is stateless and stores no uploaded images or verification history.
- API keys are provided only through environment variables.
- Render free-tier hosting is acceptable for the proof of concept.

## Limitations

- Vision extraction depends on image quality, glare, angle, crop, and text size.
- Exact government warning matching can fail when the warning is blurry, partially hidden, or OCR reads a character incorrectly.
- Render free-tier cold starts can add latency to the first request after idle time.
- There is no database, login, audit trail, or manual review queue.
- This proof of concept does not validate government-warning bold/styling requirements.

## Submission Checklist

- Public repo is accessible.
- Live app loads at https://ttb-label-verification-app-z8v3.onrender.com/.
- Local setup and tests run with the commands above.
- `.env` is ignored and not committed.
- No real API keys or secrets are present in source files or git history.
- Single-label and batch verification work end to end.

## Tradeoffs

| Item | Reason |
| --- | --- |
| Application loading experience on batch and single processing | Keeps the first release simple while still covering both user flows. |
| SEO, accessibility, and mobile-friendly testing | The workflow is operationally more important than search visibility for this proof-of-concept. |
| Transition animations and route separation of single and batch | Visual polish was deferred to preserve time for the core verification path. |
| Further testing on image OCR due to token rate limits | Vision calls are the expensive part, so extra OCR iteration was intentionally limited. |

All of the above due to time constraints.
