"""Runs pipeline Stages 1-2 (documentation extraction and API understanding).

Each stage gets a ``StageRun`` row with its JSON input and output, so every result shown
in the UI can be traced to what produced it. Failures are recorded with a redacted error
message and never reported as success.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.db import session_scope
from app.docs.discovery import DiscoveryResult, DocDiscovery, Fetcher
from app.docs.openapi_parser import OpenApiParser, SupplementaryDoc
from app.docs.safe_fetch import FetchError, UnsafeURLError
from app.models import ApiSpecVersion, DocumentSource, Integration, PipelineRun, StageRun
from app.models.base import utcnow
from app.models.enums import DocSourceKind, IntegrationStatus, PipelineStage, RunStatus
from app.schemas.api_spec import ApiSpec
from app.security.audit import record_audit
from app.security.redaction import redact_text

logger = logging.getLogger(__name__)

# An "analyzing" integration whose last update is older than this is considered abandoned
# (e.g. the server restarted mid-run) and may be analysed again.
STALE_AFTER = timedelta(minutes=10)


class AnalysisAlreadyRunning(Exception):
    pass


class IntegrationNotFound(Exception):
    pass


def claim_analysis(
    session: Session, integration_id: uuid.UUID, actor: str, ip: str | None = None
) -> PipelineRun:
    """Atomically move the integration to ANALYZING and create a run."""
    if session.get(Integration, integration_id) is None:
        raise IntegrationNotFound
    now = utcnow()
    result = session.execute(
        update(Integration)
        .where(
            Integration.id == integration_id,
            or_(
                Integration.status != IntegrationStatus.ANALYZING,
                Integration.updated_at < now - STALE_AFTER,
            ),
        )
        .values(
            status=IntegrationStatus.ANALYZING,
            current_stage=PipelineStage.DOC_EXTRACTION,
            last_error=None,
            updated_at=now,
        )
        .execution_options(synchronize_session="fetch")
    )
    if result.rowcount == 0:
        raise AnalysisAlreadyRunning
    run = PipelineRun(integration_id=integration_id, status=RunStatus.RUNNING)
    session.add(run)
    session.flush()
    record_audit(
        session,
        actor=actor,
        action="analysis.started",
        entity_type="integration",
        entity_id=str(integration_id),
        metadata={"run_id": str(run.id)},
        ip_address=ip,
    )
    return run


def _start_stage(run_id: uuid.UUID, stage: PipelineStage, input_json: dict) -> uuid.UUID:
    with session_scope() as s:
        row = StageRun(run_id=run_id, stage=stage, status=RunStatus.RUNNING, input_json=input_json)
        s.add(row)
        s.flush()
        return row.id


def _fail(
    integration_id: uuid.UUID,
    run_id: uuid.UUID,
    stage_id: uuid.UUID,
    message: str,
    actor: str,
    started: float,
) -> None:
    message = redact_text(message)[:2000]
    with session_scope() as s:
        stage = s.get(StageRun, stage_id)
        stage.status = RunStatus.FAILED
        stage.error = message
        stage.finished_at = utcnow()
        stage.latency_ms = (time.perf_counter() - started) * 1000
        run = s.get(PipelineRun, run_id)
        run.status = RunStatus.FAILED
        run.finished_at = utcnow()
        integration = s.get(Integration, integration_id)
        integration.status = IntegrationStatus.FAILED
        integration.last_error = message
        record_audit(
            s,
            actor=actor,
            action="analysis.failed",
            entity_type="integration",
            entity_id=str(integration_id),
            metadata={"run_id": str(run_id), "stage": stage.stage.value, "error": message},
        )


def _persist_documents(s: Session, integration_id: uuid.UUID, result: DiscoveryResult) -> None:
    for doc in result.documents:
        s.add(
            DocumentSource(
                integration_id=integration_id,
                url=doc.ref.url,
                final_url=doc.ref.final_url,
                kind=DocSourceKind(doc.ref.kind),
                content_type=doc.ref.content_type,
                content_sha256=doc.ref.sha256,
                size_bytes=doc.ref.size_bytes,
                content=doc.content,
            )
        )


def _spec_summary(spec: ApiSpec) -> dict:
    severities: dict[str, int] = {}
    for g in spec.gaps:
        severities[g.severity] = severities.get(g.severity, 0) + 1
    return {
        "extraction_method": spec.extraction_method,
        "api_title": spec.api_title,
        "api_version": spec.api_version,
        "stats": spec.stats.model_dump(),
        "base_urls": [b.url for b in spec.base_urls],
        "auth_schemes": [a.name for a in spec.auth_schemes],
        "gaps_by_severity": severities,
    }


async def run_analysis(
    integration_id: uuid.UUID, run_id: uuid.UUID, url: str, fetcher: Fetcher, actor: str
) -> None:
    """Background task: Stage 1 then Stage 2. Never raises; failures are recorded."""
    # ---------------- Stage 1: documentation extraction
    started = time.perf_counter()
    stage1 = _start_stage(run_id, PipelineStage.DOC_EXTRACTION, {"url": url})
    try:
        result = await DocDiscovery(fetcher).discover(url)
    except (FetchError, UnsafeURLError) as exc:
        _fail(
            integration_id,
            run_id,
            stage1,
            f"Could not fetch the documentation URL ({exc.code}): {exc.message}",
            actor,
            started,
        )
        return
    except Exception as exc:  # noqa: BLE001 - recorded, not swallowed silently
        logger.exception("Stage 1 failed")
        _fail(
            integration_id,
            run_id,
            stage1,
            f"Internal error during documentation extraction ({exc.__class__.__name__})",
            actor,
            started,
        )
        return

    with session_scope() as s:
        _persist_documents(s, integration_id, result)
        stage = s.get(StageRun, stage1)
        stage.status = RunStatus.SUCCEEDED
        stage.output_json = result.bundle.model_dump(mode="json")
        stage.finished_at = utcnow()
        stage.latency_ms = (time.perf_counter() - started) * 1000
        integration = s.get(Integration, integration_id)
        integration.current_stage = PipelineStage.API_UNDERSTANDING

    # ---------------- Stage 2: API understanding (deterministic, from the spec)
    started = time.perf_counter()
    stage2 = _start_stage(
        run_id,
        PipelineStage.API_UNDERSTANDING,
        {
            "spec_sources": [d.ref.final_url for d in result.specs],
            "supplementary_sources": [d.ref.final_url for d in result.supplementary],
        },
    )
    try:
        spec = OpenApiParser().build(
            [(d.ref.final_url, d.spec) for d in result.specs],
            [
                SupplementaryDoc(d.ref.final_url, d.content, d.ref.content_type)
                for d in result.supplementary
            ],
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Stage 2 failed")
        _fail(
            integration_id,
            run_id,
            stage2,
            f"Internal error while parsing the API specification ({exc.__class__.__name__})",
            actor,
            started,
        )
        return

    summary = _spec_summary(spec)
    with session_scope() as s:
        version = (
            s.scalar(
                select(func.max(ApiSpecVersion.version)).where(
                    ApiSpecVersion.integration_id == integration_id
                )
            )
            or 0
        ) + 1
        s.add(
            ApiSpecVersion(
                integration_id=integration_id,
                version=version,
                spec_json=spec.model_dump(mode="json", by_alias=True),
                gaps_json=[g.model_dump(mode="json") for g in spec.gaps],
            )
        )
        stage = s.get(StageRun, stage2)
        stage.status = RunStatus.SUCCEEDED
        stage.output_json = {**summary, "spec_version": version}
        stage.finished_at = utcnow()
        stage.latency_ms = (time.perf_counter() - started) * 1000
        run = s.get(PipelineRun, run_id)
        run.status = RunStatus.SUCCEEDED
        run.finished_at = utcnow()
        integration = s.get(Integration, integration_id)
        integration.status = IntegrationStatus.ANALYZED
        integration.current_stage = None
        if not integration.app_name and spec.api_title:
            integration.app_name = spec.api_title[:200]
        record_audit(
            s,
            actor=actor,
            action="analysis.completed",
            entity_type="integration",
            entity_id=str(integration_id),
            metadata={"run_id": str(run_id), "spec_version": version, **summary},
        )
