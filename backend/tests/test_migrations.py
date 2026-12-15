"""The Alembic migration must produce exactly the schema the ORM models describe."""

from __future__ import annotations

import os

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, text

from app.models import Base

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _alembic_config(url: str) -> Config:
    cfg = Config(os.path.join(BACKEND_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BACKEND_DIR, "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _assert_upgrade_matches_models(url: str) -> None:
    cfg = _alembic_config(url)
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
        assert diff == [], f"Migration and models differ: {diff}"
    finally:
        engine.dispose()
    command.downgrade(cfg, "base")


def test_migration_matches_models_sqlite(tmp_path):
    _assert_upgrade_matches_models(f"sqlite:///{tmp_path / 'm.db'}")


@pytest.mark.postgres
def test_migration_on_postgres_and_audit_trigger():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    cfg = _alembic_config(url)
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
            assert diff == [], f"Migration and models differ: {diff}"

            conn.execute(
                text(
                    "INSERT INTO audit_logs (id, actor, action, entity_type, metadata_json, "
                    "created_at) VALUES (gen_random_uuid(), 't', 'x', 'y', '{}', now())"
                )
            )
            conn.commit()
            with pytest.raises(Exception, match="append-only"):
                conn.execute(text("UPDATE audit_logs SET action = 'changed'"))
            conn.rollback()
            with pytest.raises(Exception, match="append-only"):
                conn.execute(text("DELETE FROM audit_logs"))
            conn.rollback()
    finally:
        engine.dispose()
        command.downgrade(cfg, "base")
