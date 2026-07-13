from __future__ import annotations

import argparse
import json
import os
import statistics
import time
from pathlib import Path
from urllib import error, request


DEFAULT_BASE_URL = "https://ttb-label-verification-app-z8v3.onrender.com"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Live smoke check against deployed verification app.")
    parser.add_argument("--base-url", default=os.getenv("LIVE_BASE_URL", DEFAULT_BASE_URL))
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--image", type=Path, default=Path("tests/samples/local-label.png"))
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    url = args.base_url.rstrip("/") + "/verify"
    image_bytes = args.image.read_bytes()
    boundary = "----codex-live-smoke"
    body, content_type = build_multipart(boundary, image_bytes)
    timings: list[float] = []

    for _ in range(max(1, args.runs)):
        start = time.perf_counter()
        response = post(url, body, content_type, timeout_seconds=args.timeout)
        timings.append((time.perf_counter() - start) * 1000)
        payload = json.loads(response.decode("utf-8"))
        validate_payload(payload)

    print(f"p50_ms={statistics.median(timings):.2f}")
    print(f"p95_ms={percentile(timings, 95):.2f}")
    return 0


def post(url: str, body: bytes, content_type: str, *, timeout_seconds: float) -> bytes:
    req = request.Request(url, data=body, headers={"Content-Type": content_type, "Accept": "application/json"})
    try:
        with request.urlopen(req, timeout=timeout_seconds) as response:
            return response.read()
    except error.HTTPError as exc:
        raise SystemExit(f"HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')}") from exc


def build_multipart(boundary: str, image_bytes: bytes) -> tuple[bytes, str]:
    fields = {
        "application_data": json.dumps(
            {
                "brand_name": "OLD TOM DISTILLERY",
                "class_type": "Kentucky Straight Bourbon Whiskey",
                "producer_name": "OLD TOM DISTILLERY",
                "country_of_origin": "United States",
                "alcohol_by_volume": "45%",
                "net_contents": "750 mL",
                "government_warning": "GOVERNMENT WARNING: (1) According to the Surgeon General, women should not drink alcoholic beverages during pregnancy because of the risk of birth defects. (2) Consumption of alcoholic beverages impairs your ability to drive a car or operate machinery, and may cause health problems.",
            }
        ),
        "image": image_bytes,
    }
    parts: list[bytes] = []
    for name, value in fields.items():
        if name == "image":
            parts.extend(
                [
                    f"--{boundary}\r\n".encode(),
                    b'Content-Disposition: form-data; name="image"; filename="local-label.png"\r\n',
                    b"Content-Type: image/png\r\n\r\n",
                    value,
                    b"\r\n",
                ]
            )
        else:
            parts.extend(
                [
                    f"--{boundary}\r\n".encode(),
                    b'Content-Disposition: form-data; name="application_data"\r\n\r\n',
                    value.encode("utf-8"),
                    b"\r\n",
                ]
            )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def validate_payload(payload: dict) -> None:
    assert payload.get("verdict") in {"APPROVED", "NEEDS_REVIEW"}
    assert isinstance(payload.get("results"), list)
    assert len(payload["results"]) == 7


def percentile(values: list[float], p: int) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return ordered[0]
    index = round((p / 100) * (len(ordered) - 1))
    return ordered[min(len(ordered) - 1, max(0, index))]


if __name__ == "__main__":
    raise SystemExit(main())
