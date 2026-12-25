"""add extra to crm_sales_visit_records

Revision ID: f4a8c1e6b209
Revises: a7c4e2d91b30
Create Date: 2026-12-25 15:40:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = "f4a8c1e6b209"
down_revision = "a7c4e2d91b30"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "crm_sales_visit_records",
        sa.Column(
            "extra",
            sa.JSON(),
            nullable=True,
            comment="自定义扩展字段（JSON对象）",
        ),
    )


def downgrade():
    op.drop_column("crm_sales_visit_records", "extra")
