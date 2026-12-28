"""weekly plan row values_ext and template option labels

Revision ID: e3bd400ddf95
Revises: e5cfe45daa02
Create Date: 2026-12-23 11:00:00.000000

"""

import sqlalchemy as sa
from alembic import op


revision = "e3bd400ddf95"
down_revision = "e5cfe45daa02"
branch_labels = None
depends_on = None

_OPTION_LABELS = {
    "high": "高",
    "medium": "中",
    "low": "低",
    "product": "产品",
    "technical": "技术",
    "business": "商务",
    "management": "管理层介入",
    "resource": "资源协调",
    "other": "其他",
}

_templates = sa.table(
    "crm_weekly_plan_template",
    sa.column("id"),
    sa.column("schema_json", sa.JSON()),
)


def _convert_options(schema, to_objects: bool):
    changed = False
    for module in (schema or {}).get("modules") or []:
        for field in module.get("fields") or []:
            options = field.get("options")
            if not isinstance(options, list):
                continue
            if to_objects:
                new = [
                    opt if isinstance(opt, dict) else {"value": opt, "label": _OPTION_LABELS.get(opt, opt)}
                    for opt in options
                ]
            else:
                new = [opt.get("value") if isinstance(opt, dict) else opt for opt in options]
            if new != options:
                field["options"] = new
                changed = True
    return changed


def _rewrite_templates(to_objects: bool) -> None:
    bind = op.get_bind()
    for row in bind.execute(sa.select(_templates.c.id, _templates.c.schema_json)).all():
        schema = row.schema_json
        if _convert_options(schema, to_objects):
            bind.execute(
                _templates.update().where(_templates.c.id == row.id).values(schema_json=schema)
            )


def upgrade() -> None:
    op.add_column("crm_weekly_plan_item", sa.Column("values_ext_json", sa.JSON(), nullable=True))
    op.add_column("crm_weekly_support_request", sa.Column("values_ext_json", sa.JSON(), nullable=True))
    _rewrite_templates(to_objects=True)


def downgrade() -> None:
    _rewrite_templates(to_objects=False)
    op.drop_column("crm_weekly_support_request", "values_ext_json")
    op.drop_column("crm_weekly_plan_item", "values_ext_json")
