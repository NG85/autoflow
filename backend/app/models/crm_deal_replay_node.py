"""Aldebaran 商机时序重放节点。表已存在，Autoflow 不建表、不迁移。"""

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import JSON, Column, Text
from sqlmodel import Field, SQLModel


class CRMDealReplayNode(SQLModel, table=True):
    __tablename__ = "crm_deal_replay_nodes"

    id: Optional[int] = Field(default=None, primary_key=True, description="主键")
    tenant_id: str = Field(max_length=64, description="租户标识")
    opportunity_id: Optional[str] = Field(default=None, max_length=255, description="商机 unique_id")
    step_no: int = Field(description="时间轴节点序号")
    node_hash: str = Field(max_length=64, description="节点输入指纹")
    timestamp: datetime = Field(description="节点发生时间")
    node_type: str = Field(max_length=32, description="节点类型: VISIT / WEEKLY_REVIEW")
    inferred_stage: str = Field(max_length=64, description="AI 推断阶段")
    health_score: float = Field(description="健康度评分")
    risk_level: str = Field(max_length=16, description="风险等级: Low / Medium / High")
    days_since_last_objective: int = Field(default=0, description="距上次有效客情天数")
    node_diagnosis: Optional[str] = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
        description="节点一句话核心诊断",
    )
    node_detail: Optional[Any] = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
        description="详细诊断、依据、风险与建议动作",
    )
    carried_risks: Optional[Any] = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
        description="从上一节点延续的存量风险",
    )
    entity_type: str = Field(max_length=32, description="重放实体维度: DEAL / ACCOUNT")
    entity_id: str = Field(max_length=255, description="重放实体业务ID")
