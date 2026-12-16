from __future__ import annotations

import os

# Isolate tests from any developer .env values.
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["ENVIRONMENT"] = "test"
# Ignore backend/.env except in live tests (see _dotenv_only_for_live_tests).
os.environ["STUDIO_IGNORE_DOTENV"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app import db  # noqa: E402
from app.models import Base  # noqa: E402


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(eng)
    db.configure_engine(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def session(engine) -> Session:
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    yield s
    s.close()


@pytest.fixture()
def client(engine) -> TestClient:
    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture(autouse=True)
def _reset_rate_limiters():
    """Rate limiters are process-wide; start every test with empty windows."""
    from app.api import deployment, planning, testing, validation

    limiters = [
        planning.pipeline_limiter,
        validation.validation_limiter,
        testing.testing_limiter,
        deployment.deployment_limiter,
    ]
    for limiter in limiters:
        limiter.reset()
    yield
    for limiter in limiters:
        limiter.reset()


@pytest.fixture()
def scripted(client):
    """Install a scripted AI provider (no network) and return it for inspection.

    Call with a list of outputs (dicts/strings/AIError) or with an AIError to simulate a
    provider that cannot be built (e.g. not configured).
    """
    from app.ai.base import AIError
    from app.ai.service import StructuredGenerator
    from app.api import ai as ai_api
    from tests.test_ai_service import ScriptedProvider

    def install(outputs_or_error):
        provider = (
            None if isinstance(outputs_or_error, AIError) else ScriptedProvider(outputs_or_error)
        )

        def factory(name=None):
            if provider is None:
                raise outputs_or_error
            return StructuredGenerator(provider, max_validation_retries=1)

        client.app.dependency_overrides[ai_api.get_generator_factory] = lambda: factory
        return provider

    yield install
    client.app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _release_registry(tmp_path, monkeypatch):
    """Deployments publish into a per-test folder, never the developer's var/releases."""
    from app.deployment import registry

    root = tmp_path / "releases"
    monkeypatch.setattr(registry, "release_root", lambda: root)
    return root


@pytest.fixture(autouse=True)
def _dotenv_only_for_live_tests(request, monkeypatch):
    """Unit tests never read backend/.env; tests marked `network` use it for credentials."""
    from app.config import get_settings

    if request.node.get_closest_marker("network"):
        monkeypatch.delenv("STUDIO_IGNORE_DOTENV", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
