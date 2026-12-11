from typing import Any, Dict, Optional

from sqlalchemy import BigInteger
from sqlmodel import JSON, Column, Field, SQLModel


class CRMAccount(SQLModel, table=True):
    """客户表。物理表由外部服务维护，这里只映射本服务仍读取的缩表后列。"""

    model_config = {"from_attributes": True}

    id: Optional[int] = Field(default=None, sa_column=Column(BigInteger, primary_key=True))
    unique_id: Optional[str] = Field(nullable=True, max_length=255, description="唯一性ID")
    customer_name: Optional[str] = Field(nullable=True, max_length=255, description="客户名称")
    customer_code: Optional[str] = Field(nullable=True, max_length=255, description="客户编号")
    customer_abbreviation: Optional[str] = Field(nullable=True, max_length=255, description="客户简称")
    owner: Optional[str] = Field(nullable=True, max_length=255, description="负责人")
    owner_id: Optional[str] = Field(
        nullable=True,
        max_length=255,
        description="负责人ID（对应crm_users.unique_id）",
    )
    owner_department_name: Optional[str] = Field(nullable=True, max_length=255, description="负责人主属部门")
    customer_level: Optional[str] = Field(nullable=True, max_length=255, description="客户等级")
    customer_attribute: Optional[str] = Field(nullable=True, max_length=255, description="客户属性")
    industry: Optional[str] = Field(nullable=True, max_length=255, description="客户行业")
    is_deleted: int = Field(default=0, description="删除标识（0-正常，1-已删除）")
    extra: Optional[Dict[str, Any]] = Field(
        default=None,
        sa_column=Column(JSON, nullable=True),
        description="扩展内容",
    )

    __tablename__ = "crm_accounts"
