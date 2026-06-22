from __future__ import annotations

import argparse
import mimetypes
from os import environ
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.vision.service import EXTRACTION_FIELD_NAMES


DEFAULT_SCRIPT_IMAGE = Path("tests/samples/local-label.jpg")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Extract TTB label fields from a sample image.")
    parser.add_argument(
        "--image",
        type=Path,
        default=DEFAULT_SCRIPT_IMAGE,
        help="Path to a local alcohol label image. Defaults to tests/samples/local-label.jpg.",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Use deterministic mock extraction instead of calling the OpenAI API.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    load_local_env(PROJECT_ROOT / ".env")

    image_path = args.image if args.image.is_absolute() else PROJECT_ROOT / args.image
    if not image_path.exists():
        parser.error(f"sample image does not exist: {image_path}")

    content_type = mimetypes.guess_type(image_path.name)[0]
    result = build_service(use_mock=args.mock).extract_label(image_path.read_bytes(), content_type=content_type)
    print(result.model_dump_json(indent=2))

    if not any(getattr(result, field_name) for field_name in EXTRACTION_FIELD_NAMES):
        print("No label fields were extracted from the sample image.", file=sys.stderr)
        return 2

    return 0


def build_service(*, use_mock: bool):
    if use_mock:
        from app.vision.mock import MockVisionService

        return MockVisionService()

    from app.vision.service import VisionService

    return VisionService()


def load_local_env(env_path: Path) -> None:
    if not env_path.exists():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in environ:
            environ[key] = value


if __name__ == "__main__":
    raise SystemExit(main())
