"""add extra to crm_sales_visit_records

Revision ID: a1d5e8c2f047
Revises: 5d8e1f3a6c27
Create Date: 2026-12-25 15:40:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "a1d5e8c2f047"
down_revision = "5d8e1f3a6c27"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "crm_sales_visit_records",
        sa.Column("extra", sa.JSON(), nullable=True),
    )


def downgrade():
    op.drop_column("crm_sales_visit_records", "extra")
