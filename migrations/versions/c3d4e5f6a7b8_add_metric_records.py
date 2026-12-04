"""add metric_records（第十步：指标窗口记录）

Revision ID: c3d4e5f6a7b8
Revises: 8f2c1a7d4b60
Create Date: 2026-12-04 23:55:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "c3d4e5f6a7b8"
down_revision: str | None = "8f2c1a7d4b60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_METRIC_IDS = (
    "task.success_rate",
    "capability.codegen.first_pass_rate",
    "latency.avg_task_ms",
    "efficiency.avg_rounds",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    allowed = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({allowed})"


def upgrade() -> None:
    op.create_table(
        "metric_records",
        sa.Column(
            "id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("metric_id", sa.Text(), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=False),
        sa.Column("sample_size", sa.Integer(), nullable=False),
        sa.Column(
            "source", sa.Text(), server_default=sa.text("'events'"), nullable=False
        ),
        sa.Column(
            "dimensions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            _in("metric_id", _METRIC_IDS),
            name=op.f("ck_metric_records_metric_id"),
        ),
        sa.CheckConstraint(
            _in("source", ("events", "seed")),
            name=op.f("ck_metric_records_source"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_metric_records_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_metric_records")),
        sa.UniqueConstraint(
            "project_id",
            "metric_id",
            "window_start",
            "window_end",
            name="uq_metric_records_window",
        ),
    )
    op.create_index(
        "idx_metric_records_project_window",
        "metric_records",
        ["project_id", sa.text("window_end DESC")],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_metric_records_project_window", table_name="metric_records")
    op.drop_table("metric_records")
