from dataclasses import dataclass
from os import getenv

from dotenv import load_dotenv


load_dotenv(override=False)


@dataclass(frozen=True)
class Settings:
    app_env: str = getenv("APP_ENV", "development")
    vision_api_key: str = getenv("VISION_API_KEY", "")
    vision_model: str = getenv("VISION_MODEL", "")
    vision_timeout_seconds: str = getenv("VISION_TIMEOUT_SECONDS", "4")


settings = Settings()
