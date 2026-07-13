from __future__ import annotations

import logging

VERIFY_BUDGET_MS = 5000.0

logger = logging.getLogger(__name__)


def log_latency(*, elapsed_ms: float, verdict: str) -> None:
    logger.info("Verification completed in %.2f ms with verdict %s.", elapsed_ms, verdict)
    if elapsed_ms > VERIFY_BUDGET_MS:
        logger.warning("Verification exceeded 5-second budget: %.2f ms.", elapsed_ms)


def log_batch_latency(*, elapsed_ms: float, passed: int, needs_review: int, errors: int) -> None:
    logger.info(
        "Batch verification completed in %.2f ms: %s passed, %s need review, %s errors.",
        elapsed_ms,
        passed,
        needs_review,
        errors,
    )
    if elapsed_ms > VERIFY_BUDGET_MS:
        logger.warning("Batch verification exceeded 5-second budget: %.2f ms.", elapsed_ms)

