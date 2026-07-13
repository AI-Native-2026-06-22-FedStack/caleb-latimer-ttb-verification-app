# Alcohol Label Verifier

Alcohol Label Verifier is a proof-of-concept web app for checking alcohol label images against submitted application details. It extracts visible label text with a vision model, compares seven required fields, and returns an overall `APPROVED` or `NEEDS REVIEW` result with per-field details.

Live app: https://ttb-label-verification-app-z8v3.onrender.com/

The app is deployed on Render's free tier, so the first request after idle time may include a cold start.

## Features

- Single-label verification with image upload and seven application fields.
- Batch verification for multiple image/data pairs with a passed / needs-review / error summary.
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

Create a local `.env` file. This file is intentionally ignored by git.

```env
VISION_API_KEY=your_api_key_here
APP_ENV=development
```

Optional non-secret tuning values:

```env
VISION_MODEL=gpt-5.4-mini
VISION_TIMEOUT_SECONDS=4.25
VERIFY_DEADLINE_SECONDS=4.8
VISION_IMAGE_DETAIL=high
VISION_MAX_OUTPUT_TOKENS=600
BATCH_VERIFY_CONCURRENCY=3
BATCH_VERIFY_DEADLINE_SECONDS=4.8
```

Run the app locally:

```powershell
py -3.12 -m uv --cache-dir .uv-cache run uvicorn app.main:app --reload
```

Open:

```text
http://127.0.0.1:8000/
```

## Running Tests

Run the full local test suite:

```powershell
py -3.12 -m uv --cache-dir .uv-cache run pytest
```

The test suite covers the pure comparison engine, strict government warning matching, vision-service mocking and parsing, `/verify`, `/verify/batch`, validation errors, and frontend smoke checks.

## Live Smoke Check

Run the deployed smoke check with:

```powershell
py -3.12 scripts/live_checklist.py --runs 5
```

It posts the checked-in sample label image to the live `/verify` endpoint, validates the JSON response shape, and prints a p50 latency summary.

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

The comparison engine is pure Python over typed Pydantic data. It returns one field result per checked field and an overall verdict. Any failed field produces `NEEDS REVIEW`.

Comparison strategies:

- Brand name, product type, and producer or bottler use RapidFuzz WRatio with a 90.0 threshold.
- Country uses local synonym normalization and exact canonical comparison.
- Alcohol percentage parses and compares numeric ABV values.
- Bottle size normalizes units to milliliters with a small tolerance.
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
Application loading experience on batch and single processing
SEO, Accessibility and Mobile friendly testing
Transition animations and route separation of single & batch
Further testing on image ocr due to token rate limits

All of the above due to time constraints
