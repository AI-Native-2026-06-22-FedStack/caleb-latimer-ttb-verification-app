from dataclasses import dataclass
from os import getenv

from dotenv import load_dotenv


load_dotenv(override=False)


@dataclass(frozen=True)
class Settings:
    app_env: str = getenv("APP_ENV", "development")
    vision_api_key: str = getenv("VISION_API_KEY", "")
    vision_model: str = getenv("VISION_MODEL", "gpt-5.4-mini")
    vision_timeout_seconds: str = getenv("VISION_TIMEOUT_SECONDS", "4.25")
    vision_image_detail: str = getenv("VISION_IMAGE_DETAIL", "high")
    vision_max_output_tokens: str = getenv("VISION_MAX_OUTPUT_TOKENS", "600")
    verify_deadline_seconds: str = getenv("VERIFY_DEADLINE_SECONDS", "4.8")
    batch_max_items: str = getenv("BATCH_MAX_ITEMS", "5")
    batch_verify_concurrency: str = getenv("BATCH_VERIFY_CONCURRENCY", "3")
    batch_verify_deadline_seconds: str = getenv("BATCH_VERIFY_DEADLINE_SECONDS", "4.8")


settings = Settings()
