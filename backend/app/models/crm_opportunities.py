from typing import Optional

from sqlmodel import Field, Relationship, SQLModel

from app.models.crm_accounts import CRMAccount


class CRMOpportunity(SQLModel, table=True):
    """商机表。物理表由外部服务维护，这里只映射本服务仍读取的列。"""

    model_config = {"from_attributes": True}

    id: Optional[int] = Field(default=None, primary_key=True)
    unique_id: Optional[str] = Field(nullable=True, max_length=255, description="唯一性ID")
    opportunity_name: Optional[str] = Field(nullable=True, max_length=255, description="商机名称")
    filing_opportunity_number: Optional[str] = Field(nullable=True, max_length=255, description="报备商机编号")
    customer_id: Optional[str] = Field(nullable=True, max_length=255, description="客户名称_唯一性ID")
    customer_name: Optional[str] = Field(nullable=True, max_length=255, description="客户名称")
    owner: Optional[str] = Field(nullable=True, max_length=255, description="负责人")
    owner_id: Optional[str] = Field(nullable=True, max_length=255, description="负责人ID")
    owner_department_id: Optional[str] = Field(nullable=True, max_length=255, description="负责人部门ID")
    owner_department_name: Optional[str] = Field(nullable=True, max_length=255, description="负责人部门名称")
    owner_main_department: Optional[str] = Field(nullable=True, max_length=255, description="负责人主属部门")
    estimated_tcv: Optional[int] = Field(nullable=True, description="预估 TCV")
    estimated_acv: Optional[int] = Field(nullable=True, description="预估 ACV")
    forecast_type: Optional[str] = Field(nullable=True, max_length=255, description="预测类型")
    opportunity_stage: Optional[str] = Field(nullable=True, max_length=255, description="商机阶段")
    opportunity_type: Optional[str] = Field(nullable=True, max_length=255, description="商机类型")
    opportunity_source: Optional[str] = Field(nullable=True, max_length=255, description="商机来源")
    expected_closing_date: Optional[str] = Field(nullable=True, max_length=255, description="预计成交日期")
    expected_closing_quarter: Optional[str] = Field(nullable=True, max_length=255, description="预计成交季度")
    sl_pull_in: Optional[str] = Field(nullable=True, max_length=255, description="SL Pull IN")
    ppl_product_type: Optional[str] = Field(nullable=True, max_length=255, description="PPL 产品类型")
    general_agent: Optional[str] = Field(nullable=True, max_length=255, description="总代理")
    presales_owner: Optional[str] = Field(nullable=True, max_length=255, description="售前负责人")
    sales_order_archive_status: Optional[str] = Field(nullable=True, max_length=255, description="销售订单归档状态")

    __tablename__ = "crm_opportunities"

    account: Optional["CRMAccount"] = Relationship(
        sa_relationship_kwargs={
            "primaryjoin": "and_(CRMOpportunity.customer_id==CRMAccount.unique_id)",
            "foreign_keys": "[CRMOpportunity.customer_id]",
            "viewonly": True,
        }
    )
