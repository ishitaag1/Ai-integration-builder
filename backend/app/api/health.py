from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health")
def health(session: Session = Depends(get_session)) -> JSONResponse:
    """Reports real dependency status; returns 503 if the database is unreachable."""
    settings = get_settings()
    try:
        session.execute(text("SELECT 1"))
        db_ok, db_error = True, None
    except SQLAlchemyError as exc:
        db_ok, db_error = False, exc.__class__.__name__

    body = {
        "status": "ok" if db_ok else "degraded",
        "database": {"ok": db_ok, "error": db_error},
        "config": {
            "ai_provider": settings.ai_provider,
            "anthropic_key_configured": settings.anthropic_api_key is not None,
            "openai_key_configured": settings.openai_api_key is not None,
            "credential_encryption_configured": settings.credential_encryption_key is not None,
        },
    }
    return JSONResponse(body, status_code=200 if db_ok else 503)
