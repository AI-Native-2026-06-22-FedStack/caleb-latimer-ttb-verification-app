import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.settings import settings
from app.verification import request_validation_error_response, router as verification_router
from app.vision.service import VisionConfigurationError, warm_default_openai_client

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    try:
        warm_default_openai_client()
    except VisionConfigurationError:
        logger.info("Vision service is not configured; skipping client warmup.")
    except Exception:
        logger.warning("Vision client warmup failed.", exc_info=True)
    yield


app = FastAPI(title="TTB Label Verification", lifespan=lifespan)
app.include_router(verification_router)


@app.exception_handler(RequestValidationError)
async def request_validation_exception_handler(_, exc: RequestValidationError):
    return request_validation_error_response(exc)


@app.get("/health")
def health() -> dict[str, str]:
    return {
        "status": "ok",
        "service": "ttb-label-verification",
        "environment": settings.app_env,
    }


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")
