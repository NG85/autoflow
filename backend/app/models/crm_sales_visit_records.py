from datetime import date, datetime
from typing import Any, Dict, Optional
from uuid import UUID
from sqlmodel import SQLModel, Field, Column, DateTime, Text, Index
from sqlalchemy import DECIMAL, JSON, ForeignKey, desc
from sqlmodel.sql.sqltypes import GUID

class CRMSalesVisitRecord(SQLModel, table=True):
    __tablename__ = "crm_sales_visit_records"

    id: Optional[int] = Field(default=None, primary_key=True, description="主键ID（自增序列）")
    account_name: Optional[str] = Field(nullable=True, max_length=255, description="客户名称")
    account_id: Optional[str] = Field(nullable=True, max_length=255, description="客户ID")
    opportunity_name: Optional[str] = Field(nullable=True, max_length=255, description="商机名称")
    opportunity_id: Optional[str] = Field(nullable=True, max_length=255, description="商机ID")
    partner_name: Optional[str] = Field(nullable=True, max_length=255, description="合作伙伴")
    partner_id: Optional[str] = Field(nullable=True, max_length=255, description="合作伙伴ID")
    followup_object_type: Optional[str] = Field(
        nullable=True, max_length=50, description="跟进对象类型(end_customer/partner/lead)"
    )
    followup_object_id: Optional[str] = Field(nullable=True, max_length=255, description="跟进对象ID")
    followup_object_name: Optional[str] = Field(nullable=True, max_length=255, description="跟进对象名称")
    external_collaboration_partner_name: Optional[str] = Field(
        nullable=True, max_length=255, description="外部协同合作伙伴名称"
    )
    external_collaboration_partner_id: Optional[str] = Field(
        nullable=True, max_length=255, description="外部协同合作伙伴ID"
    )
    customer_lead_source: Optional[str] = Field(nullable=True, max_length=255, description="客户/线索来源")
    visit_object_category: Optional[str] = Field(nullable=True, max_length=255, description="拜访对象类别")
    contact_position: Optional[str] = Field(nullable=True, max_length=255, description="客户职位（旧字段，保留以兼容旧数据）")
    contact_name: Optional[str] = Field(nullable=True, max_length=255, description="客户名字（旧字段，保留以兼容旧数据）")
    contact_id: Optional[str] = Field(nullable=True, max_length=255, description="联系人ID（旧字段，保留以兼容旧数据，关联local_contacts或crm_contacts的unique_id）")
    # 多个联系人：JSON 数组，元素结构为 {"name": str, "position": str, "contact_id": str}
    contacts: Optional[list[dict]] = Field(default=None, sa_column=Column(JSON, nullable=True), description="联系人列表（支持多个联系人，JSON数组）")
    recorder: Optional[str] = Field(nullable=True, max_length=255, description="记录人")
    recorder_id: Optional[UUID] = Field(
        default=None,
        sa_column=Column(
            GUID(),
            ForeignKey("users.id", name="fk_recorder_id"),
            nullable=True,
        ),
        description="记录人ID",
    )

    # recorder 部门快照：写入时固化，避免人员换部门导致历史指标漂移
    recorder_department_id: Optional[str] = Field(nullable=True, max_length=100, description="记录人部门ID（快照）")
    recorder_department_name: Optional[str] = Field(nullable=True, max_length=255, description="记录人部门名称（快照）")
    collaborative_participants: Optional[str] = Field(
        sa_column=Column(Text, nullable=True), 
        description="协同参与人，TEXT格式存储，支持JSON数组或字符串格式，向后兼容"
    )
    visit_communication_date: Optional[date] = Field(nullable=True, description="拜访及沟通日期")
    counterpart_location: Optional[str] = Field(nullable=True, max_length=255, description="拜访地点")
    visit_communication_method: Optional[str] = Field(nullable=True, max_length=255, description="拜访及沟通方式")
    visit_purpose: Optional[str] = Field(nullable=True, max_length=255, description="拜访目的")
    followup_type: Optional[str] = Field(
        nullable=True,
        max_length=100,
        description="跟进类型（前端固定选项，如新客户跟进/拜访、首次BD拜访等）",
    )
    followup_stage: Optional[str] = Field(
        nullable=True,
        max_length=100,
        description="跟进阶段（前端固定选项；是否必填由前端按环境控制）",
    )
    field_check_in_id: Optional[str] = Field(
        nullable=True,
        max_length=255,
        description="关联外勤打卡ID（前端传入，后端原样存储）",
    )
    field_check_in_name: Optional[str] = Field(
        nullable=True,
        max_length=255,
        description="关联外勤打卡名称（前端传入，后端原样存储）",
    )
    communication_duration: Optional[str] = Field(nullable=True, max_length=255, description="沟通时长")
    expectation_achieved: Optional[str] = Field(nullable=True, max_length=255, description="是/否达成预期")
    followup_record: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="跟进记录")
    followup_record_zh: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="跟进记录（中文版）")
    followup_record_en: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="跟进记录（英文版）")
    followup_content: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="跟进内容（简易版表单使用）")
    followup_quality_level_zh: Optional[str] = Field(nullable=True, max_length=100, description="跟进记录等级（中文版）")
    followup_quality_level_en: Optional[str] = Field(nullable=True, max_length=100, description="跟进记录等级（英文版）")
    assessment_flag: Optional[str] = Field(nullable=True, max_length=10, description="评估标记")
    assessment_description: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="评估描述")
    followup_quality_reason_zh: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="跟进记录评判依据")
    followup_quality_reason_en: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="跟进记录评判依据（英文版）")
    next_steps: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="下一步计划")
    next_steps_zh: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="下一步计划（中文版）")
    next_steps_en: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="下一步计划（英文版）")
    next_steps_quality_level_zh: Optional[str] = Field(nullable=True, max_length=100, description="下一步计划等级")
    next_steps_quality_level_en: Optional[str] = Field(nullable=True, max_length=100, description="下一步计划等级（英文版）")
    next_steps_quality_reason_zh: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="下一步计划评判依据")
    next_steps_quality_reason_en: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="下一步计划评判依据（英文版）")
    attachment: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="图片附件")
    related_files: Optional[list[dict]] = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
        description="相关文件资料（JSON数组。url 为在线链接或对象存储 key）",
    )
    parent_record: Optional[str] = Field(nullable=True, max_length=255, description="父记录")
    remarks: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="备注")
    extra: Optional[Dict[str, Any]] = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
        description="自定义扩展字段（JSON对象）",
    )

    # 多人评论：JSON 数组，元素结构由上层 API 约束
    comments: Optional[list[dict]] = Field(default=None, sa_column=Column(JSON, nullable=True), description="评论列表（人工可编辑，JSON数组）")

    last_modified_time: Optional[datetime] = Field(nullable=True, description="最后修改时间")
    record_id: Optional[str] = Field(nullable=True, max_length=100, description="记录id")
    is_first_visit: Optional[bool] = Field(nullable=True, description="是否首次拜访")
    is_call_high: Optional[bool] = Field(nullable=True, description="是否call high")
    visit_type: Optional[str] = Field(nullable=True, max_length=20, description="拜访类型：form(用户填报)、link(非结构化链接/文件)")
    visit_url: Optional[str] = Field(sa_column=Column(Text, nullable=True), description="会议链接或文件URL")
    subject: Optional[str] = Field(nullable=True, max_length=50, description="拜访主题")
    record_type: Optional[str] = Field(nullable=True, max_length=50, description="记录类型：Daily Sales Record、Customer Visit")
    visit_start_time: Optional[str] = Field(nullable=True, max_length=19, description="拜访开始时间")
    visit_end_time: Optional[str] = Field(nullable=True, max_length=19, description="拜访结束时间")
    latitude: Optional[float] = Field(sa_column=Column(DECIMAL(10, 7), nullable=True), description="纬度，范围 -90 到 90")
    longitude: Optional[float] = Field(sa_column=Column(DECIMAL(11, 7), nullable=True), description="经度，范围 -180 到 180")
    card_push_status: Optional[str] = Field(
        default=None,
        nullable=True,
        max_length=32,
        description="拜访卡片推送状态：content_processing/pending/awaiting_callback/pushed/partial_pushed/failed",
    )
    card_push_failed_recipients: Optional[list[dict]] = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
        description="卡片推送失败的个人接收者快照，供 partial_pushed 时定向重推",
    )
    card_push_total_recipients: Optional[int] = Field(
        default=None,
        nullable=True,
        description="首次全量推送时的个人接收者总数，用于部分成功后的状态合并",
    )
    revision_count: int = Field(
        default=0,
        nullable=False,
        description="拜访记录修订次数",
    )

    __table_args__ = (
        Index("idx_account_name", "account_name"),
        Index("idx_recorder", "recorder"),
        Index("idx_visit_date", "visit_communication_date"),
        Index("idx_is_first_visit", "is_first_visit"),
        Index("idx_subject", "subject"),
        Index("idx_contact_id", "contact_id"),
        Index("idx_recorder_department_id", "recorder_department_id"),
        Index("idx_card_push_status", "card_push_status"),
        Index("idx_visit_record_recorder_id", "recorder_id"),
        Index("idx_visit_record_account_id", "account_id"),
        Index("idx_visit_record_partner_name", "partner_name"),
        Index("idx_visit_record_last_modified_time", "last_modified_time"),
        Index(
            "idx_visit_record_recorder_date",
            "recorder_id",
            desc("visit_communication_date"),
        ),
        Index("idx_visit_type", "visit_type"),
        Index("idx_followup_object_type_id", "followup_object_type", "followup_object_id"),
    )