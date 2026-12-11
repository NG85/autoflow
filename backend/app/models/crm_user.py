from typing import Optional

from sqlalchemy import BigInteger
from sqlmodel import Column, Field, SQLModel


class CRMUser(SQLModel, table=True):
    """CRM 用户。物理表为缩表后的 crm_users。"""

    model_config = {"from_attributes": True}

    id: Optional[int] = Field(default=None, sa_column=Column(BigInteger, primary_key=True))
    unique_id: Optional[str] = Field(nullable=True, max_length=64, description="用户ID")
    user_name: Optional[str] = Field(nullable=True, max_length=255, description="用户名称")
    department_name: Optional[str] = Field(nullable=True, max_length=255, description="部门")
    department_id: Optional[str] = Field(nullable=True, max_length=255, description="部门ID")

    __tablename__ = "crm_users"
