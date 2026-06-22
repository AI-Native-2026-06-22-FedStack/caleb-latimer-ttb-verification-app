from __future__ import annotations

import importlib
import os
import sys
from types import ModuleType

import dotenv


SETTINGS_ENV_KEYS = (
    "APP_ENV",
    "VISION_API_KEY",
    "VISION_MODEL",
    "VISION_TIMEOUT_SECONDS",
    "VISION_IMAGE_DETAIL",
    "VISION_MAX_OUTPUT_TOKENS",
    "VERIFY_DEADLINE_SECONDS",
    "BATCH_VERIFY_CONCURRENCY",
    "BATCH_VERIFY_DEADLINE_SECONDS",
)


def import_fresh_settings_module() -> ModuleType:
    return importlib.import_module("app.settings")


def test_dotenv_loads_before_settings_values_are_read(monkeypatch) -> None:
    original_module = sys.modules.pop("app.settings", None)
    for key in SETTINGS_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)

    def fake_load_dotenv(*, override: bool = False) -> bool:
        assert override is False
        os.environ.setdefault("APP_ENV", "dotenv-development")
        os.environ.setdefault("VISION_API_KEY", "dotenv-api-key")
        os.environ.setdefault("VISION_MODEL", "dotenv-model")
        os.environ.setdefault("VISION_TIMEOUT_SECONDS", "3")
        return True

    monkeypatch.setattr(dotenv, "load_dotenv", fake_load_dotenv)

    try:
        settings_module = import_fresh_settings_module()

        assert settings_module.settings.app_env == "dotenv-development"
        assert settings_module.settings.vision_api_key == "dotenv-api-key"
        assert settings_module.settings.vision_model == "dotenv-model"
        assert settings_module.settings.vision_timeout_seconds == "3"
    finally:
        sys.modules.pop("app.settings", None)
        if original_module is not None:
            sys.modules["app.settings"] = original_module


def test_dotenv_does_not_override_existing_process_environment(monkeypatch) -> None:
    original_module = sys.modules.pop("app.settings", None)
    monkeypatch.setenv("APP_ENV", "process-env")

    def fake_load_dotenv(*, override: bool = False) -> bool:
        assert override is False
        if override:
            os.environ["APP_ENV"] = "dotenv-env"
        else:
            os.environ.setdefault("APP_ENV", "dotenv-env")
        return True

    monkeypatch.setattr(dotenv, "load_dotenv", fake_load_dotenv)

    try:
        settings_module = import_fresh_settings_module()

        assert settings_module.settings.app_env == "process-env"
    finally:
        sys.modules.pop("app.settings", None)
        if original_module is not None:
            sys.modules["app.settings"] = original_module


def test_settings_defaults_use_fast_vision_budget_values(monkeypatch) -> None:
    original_module = sys.modules.pop("app.settings", None)
    for key in SETTINGS_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *, override=False: False)

    try:
        settings_module = import_fresh_settings_module()

        assert settings_module.settings.vision_model == "gpt-5.4-mini"
        assert settings_module.settings.vision_timeout_seconds == "4.25"
        assert settings_module.settings.vision_image_detail == "high"
        assert settings_module.settings.vision_max_output_tokens == "600"
        assert settings_module.settings.verify_deadline_seconds == "4.8"
        assert settings_module.settings.batch_verify_concurrency == "3"
        assert settings_module.settings.batch_verify_deadline_seconds == "4.8"
    finally:
        sys.modules.pop("app.settings", None)
        if original_module is not None:
            sys.modules["app.settings"] = original_module
