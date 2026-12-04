"""add notification policy versions, scene cutovers, delivery payloads

Revision ID: f8c2d5a1e9b3
Revises: e6b1c4a8d2f7
Create Date: 2026-12-02 14:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes


revision = "f8c2d5a1e9b3"
down_revision = "e6b1c4a8d2f7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "notification_policy_versions",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("scene", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("body", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_by", sqlmodel.sql.sqltypes.GUID(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scene", "version", name="ux_notification_policy_version"),
    )
    op.create_index(
        "ix_notification_policy_versions_active",
        "notification_policy_versions",
        ["scene", "is_active"],
    )
    op.create_table(
        "notification_scene_cutovers",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("scene", sa.String(length=64), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("updated_by", sqlmodel.sql.sqltypes.GUID(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("shadow_runs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("shadow_diff_runs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_shadow_at", sa.DateTime(), nullable=True),
        sa.Column("last_diff_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scene", name="ux_notification_scene_cutover"),
    )
    op.create_table(
        "notification_delivery_payloads",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("batch_id", sa.String(length=64), nullable=False),
        sa.Column("scene", sa.String(length=64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("batch_id", name="ux_notification_delivery_payload_batch"),
    )
    op.create_index(
        "ix_notification_delivery_payloads_created",
        "notification_delivery_payloads",
        ["created_at"],
    )
    op.create_index(
        "ix_notification_deliveries_mode",
        "notification_deliveries",
        ["mode", "scene", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_notification_deliveries_mode", table_name="notification_deliveries")
    op.drop_index("ix_notification_delivery_payloads_created", table_name="notification_delivery_payloads")
    op.drop_table("notification_delivery_payloads")
    op.drop_table("notification_scene_cutovers")
    op.drop_index("ix_notification_policy_versions_active", table_name="notification_policy_versions")
    op.drop_table("notification_policy_versions")
