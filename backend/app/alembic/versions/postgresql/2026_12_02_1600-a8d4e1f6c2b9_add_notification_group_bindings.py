"""add notification_group_bindings and audit logs, import department_group_chats

Revision ID: a8d4e1f6c2b9
Revises: f8c2d5a1e9b3
Create Date: 2026-12-02 16:00:00.000000

"""

import json
import uuid

from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes


revision = "a8d4e1f6c2b9"
down_revision = "f8c2d5a1e9b3"
branch_labels = None
depends_on = None

_GROUP_TYPES = {
    "visit_record": "brief",
    "department_review": "review",
    "department_review_visits": "review_visits",
    "department_review_reports": "review_reports",
    "all": "all",
}


def _legacy_entries(bind) -> list:
    row = bind.execute(
        sa.text("SELECT value FROM site_settings WHERE name = 'department_group_chats'")
    ).first()
    if row is None or row[0] is None:
        return []
    value = row[0]
    if isinstance(value, (bytes, str)):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


def _text(value, limit):
    text = str(value).strip() if value is not None else ""
    return text[:limit] or None


def _binding_rows(entries: list) -> list:
    rows = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        platform = _text(entry.get("platform"), 32)
        chat_id = _text(entry.get("chat_id"), 128)
        if not platform or not chat_id:
            continue
        notification_type = (str(entry.get("notification_type") or "all")).strip().lower() or "all"
        rows.append(
            {
                "id": uuid.uuid4(),
                "department_id": _text(entry.get("department_id"), 128),
                "department_name": _text(entry.get("department_name"), 255),
                "include_children": entry.get("include_children") is True,
                "group_type": _GROUP_TYPES.get(notification_type, notification_type[:32]),
                "platform": platform.lower(),
                "client_id": _text(entry.get("client_id"), 128),
                "chat_id": chat_id,
                "name": _text(entry.get("name") or entry.get("chat_name"), 255),
                "enabled": True,
                "sort_order": index,
            }
        )
    return rows


def upgrade() -> None:
    op.create_table(
        "notification_group_bindings",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("department_id", sa.String(length=128), nullable=True),
        sa.Column("department_name", sa.String(length=255), nullable=True),
        sa.Column("include_children", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("group_type", sa.String(length=32), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("client_id", sa.String(length=128), nullable=True),
        sa.Column("chat_id", sa.String(length=128), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_by", sqlmodel.sql.sqltypes.GUID(), nullable=True),
        sa.Column("updated_by", sqlmodel.sql.sqltypes.GUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_notification_group_bindings_department", "notification_group_bindings", ["department_id"]
    )
    op.create_index(
        "ix_notification_group_bindings_chat", "notification_group_bindings", ["platform", "chat_id"]
    )
    op.create_table(
        "notification_config_audit_logs",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("operator", sqlmodel.sql.sqltypes.GUID(), nullable=True),
        sa.Column("before", sa.JSON(), nullable=True),
        sa.Column("after", sa.JSON(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_notification_config_audit_logs_target",
        "notification_config_audit_logs",
        ["target_type", "target_id"],
    )
    op.create_index(
        "ix_notification_config_audit_logs_created", "notification_config_audit_logs", ["created_at"]
    )

    rows = _binding_rows(_legacy_entries(op.get_bind()))
    if rows:
        bindings = sa.table(
            "notification_group_bindings",
            sa.column("id", sqlmodel.sql.sqltypes.GUID()),
            sa.column("department_id", sa.String()),
            sa.column("department_name", sa.String()),
            sa.column("include_children", sa.Boolean()),
            sa.column("group_type", sa.String()),
            sa.column("platform", sa.String()),
            sa.column("client_id", sa.String()),
            sa.column("chat_id", sa.String()),
            sa.column("name", sa.String()),
            sa.column("enabled", sa.Boolean()),
            sa.column("sort_order", sa.Integer()),
        )
        op.bulk_insert(bindings, rows)


def downgrade() -> None:
    op.drop_index("ix_notification_config_audit_logs_created", table_name="notification_config_audit_logs")
    op.drop_index("ix_notification_config_audit_logs_target", table_name="notification_config_audit_logs")
    op.drop_table("notification_config_audit_logs")
    op.drop_index("ix_notification_group_bindings_chat", table_name="notification_group_bindings")
    op.drop_index("ix_notification_group_bindings_department", table_name="notification_group_bindings")
    op.drop_table("notification_group_bindings")
