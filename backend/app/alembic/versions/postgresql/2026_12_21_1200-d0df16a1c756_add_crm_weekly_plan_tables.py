"""add crm_weekly_plan tables

Revision ID: d0df16a1c756
Revises: b9e5a2d7c3f1
Create Date: 2026-12-21 12:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes
import uuid


revision = "d0df16a1c756"
down_revision = "b9e5a2d7c3f1"
branch_labels = None
depends_on = None


def _ts(table: str, name: str):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True)


def upgrade() -> None:
    op.create_table(
        "crm_weekly_plan_template",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("schema_json", sa.JSON(), nullable=False),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("version", name="ux_crm_weekly_plan_template_version"),
    )
    op.create_index("ix_crm_weekly_plan_template_version", "crm_weekly_plan_template", ["version"])

    op.create_table(
        "crm_weekly_plan_period",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("period_key", sa.String(length=16), nullable=False),
        sa.Column("plan_week_key", sa.String(length=16), nullable=False),
        sa.Column("report_date", sa.Date(), nullable=True),
        sa.Column("template_version", sa.Integer(), nullable=False),
        sa.Column("open_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lock_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("report_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("preview_report_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("preview_push_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("remind_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("report_push_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("data_cutoff_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="scheduled"),
        sa.Column("lock_policy", sa.String(length=32), nullable=False, server_default="closed"),
        sa.Column("expected_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("period_key", name="ux_crm_weekly_plan_period_key"),
    )
    op.create_index("ix_crm_weekly_plan_period_period_key", "crm_weekly_plan_period", ["period_key"])
    op.create_index("idx_weekly_plan_period_status", "crm_weekly_plan_period", ["status"])

    op.create_table(
        "crm_weekly_plan_owner",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("period_id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("period_key", sa.String(length=16), nullable=False),
        sa.Column("owner_id", sa.String(length=255), nullable=False),
        sa.Column("owner_name", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("crm_user_id", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("has_account", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("in_roster", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("dept_id", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("dept_name", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("is_leader", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("state", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("excluded", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("excluded_reason", sa.String(length=500), nullable=True),
        sa.Column("excluded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submission_id", sqlmodel.sql.sqltypes.GUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.ForeignKeyConstraint(["period_id"], ["crm_weekly_plan_period.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("period_id", "owner_id", name="ux_crm_weekly_plan_owner"),
    )
    op.create_index("ix_crm_weekly_plan_owner_period_id", "crm_weekly_plan_owner", ["period_id"])
    op.create_index("ix_crm_weekly_plan_owner_period_key", "crm_weekly_plan_owner", ["period_key"])
    op.create_index("ix_crm_weekly_plan_owner_owner_id", "crm_weekly_plan_owner", ["owner_id"])
    op.create_index("ix_crm_weekly_plan_owner_dept_id", "crm_weekly_plan_owner", ["dept_id"])
    op.create_index("idx_weekly_plan_owner_period_dept", "crm_weekly_plan_owner", ["period_key", "dept_id"])

    op.create_table(
        "crm_weekly_plan_submission",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("period_id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("period_key", sa.String(length=16), nullable=False),
        sa.Column("owner_id", sa.String(length=255), nullable=False),
        sa.Column("owner_name", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("dept_id", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("amend_reason", sa.String(length=500), nullable=True),
        sa.Column("amended_by", sa.String(length=255), nullable=True),
        sa.Column("template_version", sa.Integer(), nullable=False),
        sa.Column("unbilled_amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("overdue_amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("outstanding_amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("received_amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("values_ext_json", sa.JSON(), nullable=True),
        sa.Column("no_support_needed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("first_submit_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submit_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("data_origin", sa.String(length=32), nullable=False, server_default="sales_confirmed"),
        sa.Column("plan_status", sa.String(length=32), nullable=True),
        sa.Column("plan_status_reason", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.ForeignKeyConstraint(["period_id"], ["crm_weekly_plan_period.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("period_id", "owner_id", name="ux_crm_weekly_plan_submission"),
    )
    op.create_index("ix_crm_weekly_plan_submission_period_id", "crm_weekly_plan_submission", ["period_id"])
    op.create_index("ix_crm_weekly_plan_submission_period_key", "crm_weekly_plan_submission", ["period_key"])
    op.create_index("ix_crm_weekly_plan_submission_owner_id", "crm_weekly_plan_submission", ["owner_id"])
    op.create_index("idx_weekly_plan_submission_period_status", "crm_weekly_plan_submission", ["period_key", "status"])

    op.create_table(
        "crm_weekly_plan_submission_version",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("submission_id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("period_id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("period_key", sa.String(length=16), nullable=False),
        sa.Column("owner_id", sa.String(length=255), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="submitted"),
        sa.Column("data_origin", sa.String(length=32), nullable=False, server_default="sales_confirmed"),
        sa.Column("snapshot_json", sa.JSON(), nullable=False),
        sa.Column("amend_reason", sa.String(length=500), nullable=True),
        sa.Column("amended_by", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(["submission_id"], ["crm_weekly_plan_submission.id"]),
        sa.ForeignKeyConstraint(["period_id"], ["crm_weekly_plan_period.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("submission_id", "version", name="ux_crm_weekly_plan_submission_version"),
    )
    op.create_index("ix_crm_weekly_plan_submission_version_submission_id", "crm_weekly_plan_submission_version", ["submission_id"])
    op.create_index("ix_crm_weekly_plan_submission_version_period_id", "crm_weekly_plan_submission_version", ["period_id"])
    op.create_index("ix_crm_weekly_plan_submission_version_period_key", "crm_weekly_plan_submission_version", ["period_key"])
    op.create_index("ix_crm_weekly_plan_submission_version_owner_id", "crm_weekly_plan_submission_version", ["owner_id"])

    op.create_table(
        "crm_weekly_plan_item",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("submission_id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("entity_type", sa.String(length=32), nullable=False, server_default="none"),
        sa.Column("entity_id", sa.String(length=255), nullable=True),
        sa.Column("entity_name", sa.String(length=255), nullable=True),
        sa.Column("account_id", sa.String(length=255), nullable=True),
        sa.Column("account_name", sa.String(length=255), nullable=True),
        sa.Column("opportunity_id", sa.String(length=255), nullable=True),
        sa.Column("opportunity_name", sa.String(length=255), nullable=True),
        sa.Column("action", sa.Text(), nullable=True),
        sa.Column("expected_result", sa.Text(), nullable=True),
        sa.Column("priority", sa.String(length=16), nullable=True),
        sa.Column("milestone_date", sa.Date(), nullable=True),
        sa.Column("milestone_text", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.ForeignKeyConstraint(["submission_id"], ["crm_weekly_plan_submission.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_crm_weekly_plan_item_submission_id", "crm_weekly_plan_item", ["submission_id"])
    op.create_index("idx_weekly_plan_item_submission_seq", "crm_weekly_plan_item", ["submission_id", "seq"])
    op.create_index("idx_weekly_plan_item_entity", "crm_weekly_plan_item", ["entity_type", "entity_id"])

    op.create_table(
        "crm_weekly_support_request",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("submission_id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("period_key", sa.String(length=16), nullable=False),
        sa.Column("owner_id", sa.String(length=255), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("entity_type", sa.String(length=32), nullable=False, server_default="none"),
        sa.Column("entity_id", sa.String(length=255), nullable=True),
        sa.Column("entity_name", sa.String(length=255), nullable=True),
        sa.Column("account_id", sa.String(length=255), nullable=True),
        sa.Column("account_name", sa.String(length=255), nullable=True),
        sa.Column("opportunity_id", sa.String(length=255), nullable=True),
        sa.Column("opportunity_name", sa.String(length=255), nullable=True),
        sa.Column("difficulty_text", sa.Text(), nullable=True),
        sa.Column("needs_support", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("needs_cross_team", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("support_types", sa.JSON(), nullable=True),
        sa.Column("urgency", sa.String(length=16), nullable=True),
        sa.Column("expect_date", sa.Date(), nullable=True),
        sa.Column("extra_note", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.ForeignKeyConstraint(["submission_id"], ["crm_weekly_plan_submission.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_crm_weekly_support_request_submission_id", "crm_weekly_support_request", ["submission_id"])
    op.create_index("ix_crm_weekly_support_request_period_key", "crm_weekly_support_request", ["period_key"])
    op.create_index("ix_crm_weekly_support_request_owner_id", "crm_weekly_support_request", ["owner_id"])
    op.create_index("idx_weekly_support_period_status", "crm_weekly_support_request", ["period_key", "status"])
    op.create_index("idx_weekly_support_owner", "crm_weekly_support_request", ["owner_id"])
    op.create_index("idx_weekly_support_entity", "crm_weekly_support_request", ["entity_type", "entity_id"])

    op.create_table(
        "crm_weekly_plan_ai_analysis",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("submission_id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("submission_version", sa.Integer(), nullable=False),
        sa.Column("period_key", sa.String(length=16), nullable=False),
        sa.Column("owner_id", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("prompt_version", sa.String(length=32), nullable=True),
        sa.Column("fact_snapshot_hash", sa.String(length=64), nullable=True),
        sa.Column("fact_snapshot_json", sa.JSON(), nullable=True),
        sa.Column("result_json", sa.JSON(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["submission_id"], ["crm_weekly_plan_submission.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("submission_id", "submission_version", name="ux_weekly_plan_ai_version"),
    )
    op.create_index("ix_crm_weekly_plan_ai_analysis_submission_id", "crm_weekly_plan_ai_analysis", ["submission_id"])
    op.create_index("ix_crm_weekly_plan_ai_analysis_period_key", "crm_weekly_plan_ai_analysis", ["period_key"])
    op.create_index("ix_crm_weekly_plan_ai_analysis_owner_id", "crm_weekly_plan_ai_analysis", ["owner_id"])

    op.create_table(
        "crm_weekly_plan_report",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("period_key", sa.String(length=16), nullable=False),
        sa.Column("scope_type", sa.String(length=16), nullable=False),
        sa.Column("scope_id", sa.String(length=100), nullable=False),
        sa.Column("scope_name", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("report_type", sa.String(length=16), nullable=False),
        sa.Column("report_key", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("markdown", sa.Text(), nullable=True),
        sa.Column("metric_json", sa.JSON(), nullable=True),
        sa.Column("team_ai_json", sa.JSON(), nullable=True),
        sa.Column("member_ai_json", sa.JSON(), nullable=True),
        sa.Column("missing_owners_json", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="processing"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("data_cutoff_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("first_published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("period_key", "scope_type", "scope_id", "report_type", name="ux_crm_weekly_plan_report"),
    )
    op.create_index("ix_crm_weekly_plan_report_period_key", "crm_weekly_plan_report", ["period_key"])
    op.create_index("idx_weekly_plan_report_period_type", "crm_weekly_plan_report", ["period_key", "report_type"])

    op.create_table(
        "crm_weekly_plan_task_log",
        sa.Column("id", sqlmodel.sql.sqltypes.GUID(), nullable=False),
        sa.Column("period_key", sa.String(length=16), nullable=False),
        sa.Column("task_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("idem_key", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="running"),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idem_key", name="ux_crm_weekly_plan_task_log_idem"),
    )
    op.create_index("ix_crm_weekly_plan_task_log_period_key", "crm_weekly_plan_task_log", ["period_key"])
    op.create_index("idx_weekly_plan_task_log_period_type", "crm_weekly_plan_task_log", ["period_key", "task_type"])

    op.create_table(
        "crm_weekly_plan_config",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False, server_default="Asia/Shanghai"),
        sa.Column("open_weekday", sa.Integer(), nullable=False, server_default="4"),
        sa.Column("open_time", sa.String(length=8), nullable=False, server_default="00:00"),
        sa.Column("lock_weekday", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lock_time", sa.String(length=8), nullable=False, server_default="00:00"),
        sa.Column("preview_report_weekday", sa.Integer(), nullable=False, server_default="6"),
        sa.Column("preview_report_time", sa.String(length=8), nullable=False, server_default="14:00"),
        sa.Column("preview_push_weekday", sa.Integer(), nullable=False, server_default="6"),
        sa.Column("preview_push_time", sa.String(length=8), nullable=False, server_default="15:00"),
        sa.Column("remind_weekday", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("remind_time", sa.String(length=8), nullable=False, server_default="09:00"),
        sa.Column("report_weekday", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("report_time", sa.String(length=8), nullable=False, server_default="00:30"),
        sa.Column("report_push_weekday", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("report_push_time", sa.String(length=8), nullable=False, server_default="09:00"),
        sa.Column("report_blocks_json", sa.JSON(), nullable=True),
        sa.Column("ai_config_json", sa.JSON(), nullable=True),
        sa.Column("updated_by", sa.String(length=255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )

    # 默认模板 v1 与默认节奏配置（幂等初始化，避免空窗）
    tpl_table = sa.table(
        "crm_weekly_plan_template",
        sa.column("id", sqlmodel.sql.sqltypes.GUID()),
        sa.column("version", sa.Integer()),
        sa.column("name", sa.String()),
        sa.column("status", sa.String()),
        sa.column("schema_json", sa.JSON()),
        sa.column("created_by", sa.String()),
    )
    tpl_id = uuid.UUID("00000000-0000-0000-0000-000000000101")
    op.bulk_insert(
        tpl_table,
        [{
            "id": tpl_id,
            "version": 1,
            "name": "销售周计划 v1",
            "status": "active",
            "schema_json": {'version': 1, 'modules': [{'key': 'payment', 'title': '本周回款情况', 'repeatable': False, 'fields': [{'key': 'received_amount', 'label': '已回款金额', 'type': 'currency', 'required': True, 'semantic_role': 'payment_received', 'agg_tag': 'summable'}, {'key': 'outstanding_amount', 'label': '未回款金额', 'type': 'currency', 'required': True, 'semantic_role': 'payment_outstanding', 'agg_tag': 'snapshot'}, {'key': 'overdue_amount', 'label': '逾期款金额', 'type': 'currency', 'required': True, 'semantic_role': 'payment_overdue', 'agg_tag': 'subset_of:payment_outstanding'}, {'key': 'unbilled_amount', 'label': '未开票金额', 'type': 'currency', 'required': True, 'semantic_role': 'payment_unbilled', 'agg_tag': 'snapshot'}]}, {'key': 'next_plan', 'title': '下周工作计划', 'repeatable': True, 'fields': [{'key': 'account', 'label': '客户', 'type': 'crm_reference', 'required': False, 'semantic_role': 'plan_account', 'ref': ['account']}, {'key': 'opportunity', 'label': '商机', 'type': 'crm_reference', 'required': False, 'semantic_role': 'plan_opportunity', 'ref': ['opportunity']}, {'key': 'action', 'label': '计划动作', 'type': 'textarea', 'required': True, 'semantic_role': 'plan_action', 'rule': 'min_len:10', 'rule_level': 'warn'}, {'key': 'expected_result', 'label': '预期结果', 'type': 'textarea', 'required': True, 'semantic_role': 'plan_expected_result', 'rule': 'min_len:10', 'rule_level': 'warn'}, {'key': 'priority', 'label': '工作优先级', 'type': 'select', 'required': False, 'semantic_role': 'plan_priority', 'options': [{'value': 'high', 'label': '高'}, {'value': 'medium', 'label': '中'}, {'value': 'low', 'label': '低'}], 'default': 'medium'}, {'key': 'milestone_date', 'label': '关键节点日期', 'type': 'date', 'required': False, 'semantic_role': 'plan_milestone'}, {'key': 'milestone_text', 'label': '关键节点说明', 'type': 'text', 'required': False, 'semantic_role': 'plan_milestone_note'}]}, {'key': 'support', 'title': '风险、困难与支持需求', 'repeatable': True, 'fields': [{'key': 'account', 'label': '客户', 'type': 'crm_reference', 'required': False, 'semantic_role': 'support_account', 'ref': ['account']}, {'key': 'opportunity', 'label': '商机', 'type': 'crm_reference', 'required': False, 'semantic_role': 'support_opportunity', 'ref': ['opportunity']}, {'key': 'difficulty_text', 'label': '业务困难及缺口', 'type': 'textarea', 'required': True, 'semantic_role': 'difficulty'}, {'key': 'needs_support', 'label': '是否需要外部支持', 'type': 'boolean', 'required': False, 'semantic_role': 'needs_support', 'default': True}, {'key': 'needs_cross_team', 'label': '是否需要跨团队支持', 'type': 'boolean', 'required': False, 'semantic_role': 'needs_cross_team', 'default': False}, {'key': 'support_types', 'label': '所需支持类型', 'type': 'multiselect', 'required': False, 'semantic_role': 'support_type', 'options': [{'value': 'product', 'label': '产品'}, {'value': 'technical', 'label': '技术'}, {'value': 'business', 'label': '商务'}, {'value': 'management', 'label': '管理层介入'}, {'value': 'resource', 'label': '资源协调'}, {'value': 'other', 'label': '其他'}]}, {'key': 'urgency', 'label': '紧急程度', 'type': 'select', 'required': False, 'semantic_role': 'urgency', 'options': [{'value': 'high', 'label': '高'}, {'value': 'medium', 'label': '中'}, {'value': 'low', 'label': '低'}], 'default': 'medium'}, {'key': 'expect_date', 'label': '期望解决时间', 'type': 'date', 'required': False, 'semantic_role': 'expect_date'}, {'key': 'extra_note', 'label': '补充说明', 'type': 'textarea', 'required': False, 'semantic_role': 'note'}]}]},
            "created_by": "system",
        }],
    )

    cfg_table = sa.table(
        "crm_weekly_plan_config",
        sa.column("id", sa.Integer()),
        sa.column("timezone", sa.String()),
        sa.column("open_weekday", sa.Integer()),
        sa.column("open_time", sa.String()),
        sa.column("lock_weekday", sa.Integer()),
        sa.column("lock_time", sa.String()),
        sa.column("preview_report_weekday", sa.Integer()),
        sa.column("preview_report_time", sa.String()),
        sa.column("preview_push_weekday", sa.Integer()),
        sa.column("preview_push_time", sa.String()),
        sa.column("remind_weekday", sa.Integer()),
        sa.column("remind_time", sa.String()),
        sa.column("report_weekday", sa.Integer()),
        sa.column("report_time", sa.String()),
        sa.column("report_push_weekday", sa.Integer()),
        sa.column("report_push_time", sa.String()),
    )
    op.bulk_insert(
        cfg_table,
        [{
            "id": 1,
            "timezone": "Asia/Shanghai",
            "open_weekday": 4,
            "open_time": "00:00",
            "lock_weekday": 0,
            "lock_time": "00:00",
            "preview_report_weekday": 6,
            "preview_report_time": "14:00",
            "preview_push_weekday": 6,
            "preview_push_time": "15:00",
            "remind_weekday": 5,
            "remind_time": "09:00",
            "report_weekday": 0,
            "report_time": "00:30",
            "report_push_weekday": 0,
            "report_push_time": "09:00",
        }],
    )


def downgrade() -> None:
    for table in (
        "crm_weekly_plan_config",
        "crm_weekly_plan_task_log",
        "crm_weekly_plan_report",
        "crm_weekly_plan_ai_analysis",
        "crm_weekly_support_request",
        "crm_weekly_plan_item",
        "crm_weekly_plan_submission_version",
        "crm_weekly_plan_submission",
        "crm_weekly_plan_owner",
        "crm_weekly_plan_period",
        "crm_weekly_plan_template",
    ):
        op.drop_table(table)
