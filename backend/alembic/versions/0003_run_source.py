"""run source

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-16

Links validation and testing runs to the generation run whose files they checked.
New integration statuses (validated, validation_failed) need no schema change: statuses
are stored as plain strings.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0003'
down_revision: str | None = '0002'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table('pipeline_runs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('source_run_id', sa.Uuid(), nullable=True))
        batch_op.create_index(batch_op.f('ix_pipeline_runs_source_run_id'), ['source_run_id'], unique=False)
        batch_op.create_foreign_key(
            batch_op.f('fk_pipeline_runs_source_run_id_pipeline_runs'),
            'pipeline_runs', ['source_run_id'], ['id'], ondelete='SET NULL',
        )


def downgrade() -> None:
    with op.batch_alter_table('pipeline_runs', schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f('fk_pipeline_runs_source_run_id_pipeline_runs'), type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_pipeline_runs_source_run_id'))
        batch_op.drop_column('source_run_id')
