"""crm_subject_interactions anchor and mentions

Revision ID: 5d8e1f3a6c27
Revises: b44b271ee5a5
Create Date: 2026-12-24 17:00:00.000000

"""

import sqlalchemy as sa
from alembic import op


revision = "5d8e1f3a6c27"
down_revision = "b44b271ee5a5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("crm_subject_interactions", sa.Column("anchor", sa.JSON(), nullable=True))
    op.add_column("crm_subject_interactions", sa.Column("mentions", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("crm_subject_interactions", "mentions")
    op.drop_column("crm_subject_interactions", "anchor")
