"""add notification_audience_versions, rename cc rule event_type to scene id

Revision ID: b9e5a2d7c3f1
Revises: a8d4e1f6c2b9
Create Date: 2026-12-02 18:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes


revision = "b9e5a2d7c3f1"
down_revision = "a8d4e1f6c2b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "notification_audience_versions",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("audience_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=True),
        sa.Column("context_type", sa.String(length=32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("body", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_by", sqlmodel.sql.sqltypes.GUID(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("audience_id", "version", name="ux_notification_audience_version"),
    )
    op.create_index(
        "ix_notification_audience_versions_active",
        "notification_audience_versions",
        ["audience_id", "is_active"],
    )
    op.execute(
        "UPDATE notification_cc_rules SET event_type = 'visit_record' WHERE event_type = 'visit_record_card'"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE notification_cc_rules SET event_type = 'visit_record_card' WHERE event_type = 'visit_record'"
    )
    op.drop_index("ix_notification_audience_versions_active", table_name="notification_audience_versions")
    op.drop_table("notification_audience_versions")
