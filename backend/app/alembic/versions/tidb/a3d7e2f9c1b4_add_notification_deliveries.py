"""add notification_deliveries

Revision ID: a3d7e2f9c1b4
Revises: c8e1a4f7b203
Create Date: 2026-12-02 10:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes


revision = "a3d7e2f9c1b4"
down_revision = "c8e1a4f7b203"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "notification_deliveries",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("batch_id", sa.String(length=64), nullable=False),
        sa.Column("scene", sa.String(length=64), nullable=False),
        sa.Column("variant", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("entity_type", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("entity_id", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("trigger_key", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("target_type", sa.String(length=16), nullable=False),
        sa.Column("target_id", sa.String(length=128), nullable=False),
        sa.Column("target_name", sa.String(length=255), nullable=True),
        sa.Column("platform", sa.String(length=32), nullable=True),
        sa.Column("role", sa.String(length=64), nullable=True),
        sa.Column("suppressed_by", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("retryable", sa.Boolean(), nullable=True),
        sa.Column("billed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("policy_version", sa.Integer(), nullable=True),
        sa.Column("audience_id", sa.String(length=64), nullable=True),
        sa.Column("audience_version", sa.Integer(), nullable=True),
        sa.Column("mode", sa.String(length=16), nullable=False, server_default="live"),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_notification_deliveries_batch", "notification_deliveries", ["batch_id"])
    op.create_index(
        "ix_notification_deliveries_entity",
        "notification_deliveries",
        ["scene", "entity_type", "entity_id"],
    )
    op.create_index(
        "ix_notification_deliveries_target",
        "notification_deliveries",
        ["target_id", "created_at"],
    )
    op.create_index("ix_notification_deliveries_created", "notification_deliveries", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_notification_deliveries_created", table_name="notification_deliveries")
    op.drop_index("ix_notification_deliveries_target", table_name="notification_deliveries")
    op.drop_index("ix_notification_deliveries_entity", table_name="notification_deliveries")
    op.drop_index("ix_notification_deliveries_batch", table_name="notification_deliveries")
    op.drop_table("notification_deliveries")
