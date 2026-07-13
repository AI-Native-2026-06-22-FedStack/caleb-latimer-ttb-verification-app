"""Compatibility layer for the verification API.

The public FastAPI router now lives in smaller modules so routes, batch flow,
error handling, and latency logging can evolve independently.
"""

from app.verification.routes import router, request_validation_error_response

