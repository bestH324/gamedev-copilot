"""add code index tables（第六步：tree-sitter 索引 code_files / code_symbols）

Revision ID: 8f2c1a7d4b60
Revises: 65851e8a32da
Create Date: 2026-12-04 21:26:40.145200

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "8f2c1a7d4b60"
down_revision: str | None = "65851e8a32da"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "code_files",
        sa.Column(
            "id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("lang", sa.Text(), nullable=False),
        sa.Column("sha", sa.Text(), nullable=False),
        sa.Column(
            "is_generated",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_code_files_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_code_files")),
        sa.UniqueConstraint("project_id", "path", name="uq_code_files_project_path"),
    )
    op.create_index("idx_code_files_project", "code_files", ["project_id"], unique=False)
    op.create_table(
        "code_symbols",
        sa.Column(
            "id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("file_id", sa.UUID(), nullable=False),
        sa.Column("fqn", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("signature", sa.Text(), nullable=True),
        sa.Column("docstring", sa.Text(), nullable=True),
        sa.Column("modifiers", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column("start_line", sa.Integer(), nullable=True),
        sa.Column("end_line", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["code_files.id"],
            name=op.f("fk_code_symbols_file_id_code_files"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_code_symbols")),
    )
    op.create_index("idx_symbols_file", "code_symbols", ["file_id"], unique=False)
    op.create_index(
        "idx_symbols_fqn",
        "code_symbols",
        ["fqn"],
        unique=False,
        postgresql_ops={"fqn": "text_pattern_ops"},
    )


def downgrade() -> None:
    op.drop_index("idx_symbols_fqn", table_name="code_symbols")
    op.drop_index("idx_symbols_file", table_name="code_symbols")
    op.drop_table("code_symbols")
    op.drop_index("idx_code_files_project", table_name="code_files")
    op.drop_table("code_files")
