"""FastAPI application entry point.

Run locally:  uvicorn app.main:app --reload   (from the backend/ directory)
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    ai,
    analysis,
    deployment,
    health,
    integrations,
    planning,
    testing,
    validation,
)
from app.config import get_settings
from app.security import audit as _audit  # noqa: F401  (registers audit immutability hooks)
from app.security.redaction import install_log_redaction


def create_app() -> FastAPI:
    settings = get_settings()
    install_log_redaction()

    app = FastAPI(title=settings.app_name, version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-Actor"],
    )
    app.include_router(health.router)
    app.include_router(integrations.router)
    app.include_router(analysis.router)
    app.include_router(ai.router)
    app.include_router(planning.router)
    app.include_router(validation.router)
    app.include_router(testing.router)
    app.include_router(testing.status_router)
    app.include_router(deployment.router)
    return app


app = create_app()
