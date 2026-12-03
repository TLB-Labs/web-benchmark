"""Keep a durable count of started Celery deliveries."""

import sqlalchemy as sa
from alembic import op


revision = "0002_job_attempts"
down_revision = "0001_directory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fastapi_job_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("queue", sa.Text(), nullable=False),
        sa.Column("starts", sa.Integer(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("failed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("starts BETWEEN 0 AND 3"),
        sa.CheckConstraint("finished_at IS NULL OR failed_at IS NULL"),
    )
    op.create_index(
        "fastapi_job_attempts_failed_queue", "fastapi_job_attempts", ["queue"],
        postgresql_where=sa.text("failed_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_table("fastapi_job_attempts")
