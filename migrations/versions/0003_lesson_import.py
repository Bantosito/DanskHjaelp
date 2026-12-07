"""Lesson import: the lines read from a page while they're checked, and my own meaning per word.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("status", sa.String(20)))
    op.add_column("documents", sa.Column("lines", JSONB))
    op.add_column("item_sources", sa.Column("note", sa.Text))
    op.create_index("ix_item_sources_document_id", "item_sources", ["document_id"])


def downgrade() -> None:
    op.drop_index("ix_item_sources_document_id", "item_sources")
    op.drop_column("item_sources", "note")
    op.drop_column("documents", "lines")
    op.drop_column("documents", "status")
