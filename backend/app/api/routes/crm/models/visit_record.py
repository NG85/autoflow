from enum import Enum
from typing import Any, Dict, List, Literal, Optional, Annotated, Union
from datetime import datetime
from pydantic import BaseModel, Field, field_validator, model_serializer
import json


# 定义拜访主题枚举
class VisitSubject(str, Enum):
    INITIAL_ENGAGEMENT = "Initial Engagement"
    TECHNICAL_ENGAGEMENT = "Technical Engagement"
    BUSINESS_ENGAGEMENT = "Business Engagement"
    MIXED_ENGAGEMENT = "Mixed Engagement"
    IQM_SCHEDULED = "IQM Scheduled"
    IQM_COMPLETED = "IQM Completed"
    
    @property
    def english(self) -> str:
        """获取英文值"""
        return self.value
    
    @property
    def chinese(self) -> str:
        """获取中文值"""
        chinese_map = {
            "Initial Engagement": "初次接触",
            "Technical Engagement": "技术交流",
            "Business Engagement": "商务洽谈",
            "Mixed Engagement": "混合交流",
            "IQM Scheduled": "IQM已安排",
            "IQM Completed": "IQM已完成"
        }
        return chinese_map.get(self.value, self.value)
    
    @classmethod
    def from_english(cls, english_value: str) -> Optional['VisitSubject']:
        """根据英文值获取枚举"""
        try:
            return cls(english_value)
        except ValueError:
            return None
    
    @classmethod
    def from_chinese(cls, chinese_value: str) -> Optional['VisitSubject']:
        """根据中文值获取枚举"""
        chinese_to_english = {
            "初次接触": "Initial Engagement",
            "技术交流": "Technical Engagement",
            "商务洽谈": "Business Engagement",
            "混合交流": "Mixed Engagement",
            "IQM已安排": "IQM Scheduled",
            "IQM已完成": "IQM Completed"
        }
        english_value = chinese_to_english.get(chinese_value)
        if english_value:
            try:
                return cls(english_value)
            except ValueError:
                return None
        return None

# 定义记录类型枚举
class RecordType(str, Enum):
    DAILY_SALES_RECORD = "Daily Sales Record"  # 日常销售记录
    CUSTOMER_VISIT = "Customer Visit"  # 客户拜访
    
    @property
    def english(self) -> str:
        """获取英文值"""
        return self.value
    
    @property
    def chinese(self) -> str:
        """获取中文值"""
        chinese_map = {
            "Daily Sales Record": "日常销售记录",
            "Customer Visit": "客户拜访"
        }
        return chinese_map.get(self.value, self.value)
    
    @classmethod
    def from_english(cls, english_value: str) -> Optional['RecordType']:
        """根据英文值获取枚举"""
        try:
            return cls(english_value)
        except ValueError:
            return None
    
    @classmethod
    def from_chinese(cls, chinese_value: str) -> Optional['RecordType']:
        """根据中文值获取枚举"""
        chinese_to_english = {
            "日常销售记录": "Daily Sales Record",
            "客户拜访": "Customer Visit"
        }
        english_value = chinese_to_english.get(chinese_value)
        if english_value:
            try:
                return cls(english_value)
            except ValueError:
                return None
        return None

# 拜访记录附件结构
class VisitAttachment(BaseModel):
    """
    拜访记录附件信息
    
    - 旧版本：attachment 为 base64 字符串或 S3 URL
    - 新版本：使用结构化 JSON，包含图片 URL、经纬度、地址与拍摄时间等信息
    """
    url: Optional[str] = Field(default=None, description="图片地址（如 S3 URL）")
    # 使用 float 类型以兼容数据库中的 DECIMAL 字段和前端传入的字符串（会自动转换）
    latitude: Optional[float] = Field(default=None, description="图片识别出的纬度")
    longitude: Optional[float] = Field(default=None, description="图片识别出的经度")
    location: Optional[str] = Field(default=None, description="图片识别出的地址信息")
    taken_at: Optional[str] = Field(default=None, description="图片拍摄或识别时间")

    @classmethod
    def from_legacy_value(cls, v: Any) -> "VisitAttachment":
        """
        兼容旧格式：
        - 如果是字符串（base64 或 URL），则仅填充 url 字段
        - 如果是 dict，则按字段强制转换
        """
        if v is None or v == "":
            return cls()

        if isinstance(v, cls):
            return v

        # 字符串：可能是 base64 / URL / 已经是 JSON 字符串
        if isinstance(v, str):
            # 优先尝试按 JSON 解析
            try:
                parsed = json.loads(v)
                if isinstance(parsed, dict):
                    return cls(**parsed)
            except (json.JSONDecodeError, TypeError):
                pass
            # 否则当作 url 处理
            return cls(url=v)

        # 字典：直接按字段构造
        if isinstance(v, dict):
            return cls(**v)

        # 其他类型兜底转成字符串放在 url 里
        return cls(url=str(v))


class VisitRelatedFile(BaseModel):
    """拜访记录相关文件资料。与图片附件 attachment 分开存储。"""

    name: Optional[str] = Field(default=None, description="文件名")
    url: str = Field(
        description="文件位置，原样保存。可以是在线链接，或上传到当前对象存储（TOS / MinIO / UFile）后得到的 key",
    )


# 拜访记录公共字段（所有表单类型都包含）
class VisitRecordBase(BaseModel):
    account_name: Optional[str] = None # 客户名称
    account_id: Optional[str] = None # 客户ID
    opportunity_name: Optional[str] = None # 商机名称
    opportunity_id: Optional[str] = None # 商机ID
    partner_name: Optional[str] = None # 合作伙伴名称
    partner_id: Optional[str] = None # 合作伙伴ID
    followup_object_type: Optional[str] = Field(
        default=None,
        description="跟进对象类型(end_customer/partner/lead)；线索等新类型写此字段",
    )
    followup_object_id: Optional[str] = Field(default=None, description="跟进对象ID")
    followup_object_name: Optional[str] = Field(default=None, description="跟进对象名称")
    external_collaboration_partner_name: Optional[str] = Field(
        default=None,
        description="外部协同合作伙伴名称（与拜访对象 partner_* 独立）",
    )
    external_collaboration_partner_id: Optional[str] = Field(
        default=None,
        description="外部协同合作伙伴ID（与拜访对象 partner_* 独立）",
    )
    visit_communication_date: Optional[str] = None # 拜访及沟通日期
    recorder: Optional[str] = None # 记录人
    recorder_id: Optional[str] = None # 记录人ID    
    visit_type: Optional[Literal["form", "link"]] = None # 拜访类型：form(用户填报)、link(非结构化链接/文件)
    visit_url: Optional[str] = None # 会议链接或文件URL
    followup_type: Optional[str] = Field(
        default=None,
        description="跟进类型（前端固定选项，如新客户跟进/拜访、首次BD拜访等）",
    )
    followup_stage: Optional[str] = Field(
        default=None,
        description="跟进阶段（前端固定选项；是否必填由前端按环境控制）",
    )
    field_check_in_id: Optional[str] = Field(
        default=None,
        description="关联外勤打卡ID（前端传入，后端原样存储）",
    )
    field_check_in_name: Optional[str] = Field(
        default=None,
        description="关联外勤打卡名称（前端传入，后端原样存储）",
    )
    followup_record: Optional[str] = None # 跟进记录（原文）
    followup_record_zh: Optional[str] = None # 跟进记录（中文版）
    followup_record_en: Optional[str] = None # 跟进记录（英文版）
    followup_quality_level_zh: Optional[str] = None # 跟进质量等级（中文版）
    followup_quality_level_en: Optional[str] = None # 跟进质量等级（英文版）
    followup_quality_reason_zh: Optional[str] = None # 跟进质量原因（中文版）
    followup_quality_reason_en: Optional[str] = None # 跟进质量原因（英文版）
    next_steps: Optional[str] = None # 下一步计划（原文）
    next_steps_zh: Optional[str] = None # 下一步计划（中文版）
    next_steps_en: Optional[str] = None # 下一步计划（英文版）
    next_steps_quality_level_zh: Optional[str] = None # 下一步计划质量等级（中文版）
    next_steps_quality_level_en: Optional[str] = None # 下一步计划质量等级（英文版）
    next_steps_quality_reason_zh: Optional[str] = None # 下一步计划质量原因（中文版）
    next_steps_quality_reason_en: Optional[str] = None # 下一步计划质量原因（英文版）
    attachment: Optional[VisitAttachment] = Field(
        default=None,
        description="图片附件，兼容旧字符串格式（base64 / URL）与新 JSON 结构"
    )
    related_files: Optional[List[VisitRelatedFile]] = Field(
        default=None,
        description="相关文件资料。每项 url 是在线链接（http/https），或上传到当前对象存储（TOS / MinIO / UFile）后得到的 key",
    )
    parent_record: Optional[str] = None # 父记录
    remarks: Optional[str] = None # 备注
    extra: Optional[Dict[str, Any]] = Field(
        default=None,
        description="自定义扩展字段。只接受 JSON 对象，键值原样保存",
    )

    @field_validator("attachment", mode="before")
    @classmethod
    def normalize_attachment(cls, v: Any) -> Any:
        """
        兼容多种入参格式：
        - None / "" -> None
        - 字符串：base64 / URL / JSON 字符串
        - dict：结构化 JSON
        - VisitAttachment：直接返回
        """
        if v is None or v == "":
            return None
        return VisitAttachment.from_legacy_value(v)

    @field_validator(
        "external_collaboration_partner_name",
        "external_collaboration_partner_id",
        mode="before",
    )
    @classmethod
    def normalize_external_collaboration_partner_fields(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, str):
            stripped = v.strip()
            return stripped if stripped else None
        return v

    @field_validator("extra", mode="before")
    @classmethod
    def normalize_extra(cls, v: Any) -> Any:
        """自定义扩展字段只接受 JSON 对象；空串视为未传。"""
        if v is None or v == "":
            return None
        if isinstance(v, dict):
            return v
        raise ValueError("extra must be a JSON object")

# 协同参与人数据结构
class CollaborativeParticipant(BaseModel):
    """协同参与人信息"""
    name: str = Field(description="协同参与人姓名")
    ask_id: Optional[str] = Field(default=None, description="协同参与人ask_id，为空表示非系统注册人员")

# 联系人数据结构
class Contact(BaseModel):
    """联系人信息"""
    name: Optional[str] = Field(default=None, description="联系人姓名")
    position: Optional[str] = Field(default=None, description="联系人职位")
    contact_id: Optional[str] = Field(default=None, description="联系人ID（关联local_contacts或crm_contacts的unique_id）")

# 拜访记录创建请求模型
# 完整版表单
class CompleteVisitRecordCreate(VisitRecordBase):
    form_type: Literal["complete"] = "complete"  # 表单类型标识
    is_first_visit: Optional[bool] = None # 是否首次拜访
    is_call_high: Optional[bool] = None # 是否call high
    contact_position: Optional[str] = None # 联系人职位（旧字段，保留以兼容旧数据）
    contact_name: Optional[str] = None # 联系人名字（旧字段，保留以兼容旧数据）
    contact_id: Optional[str] = None # 联系人ID（旧字段，保留以兼容旧数据）
    contacts: Optional[List[Contact]] = Field(
        default=None,
        description="联系人列表（支持多个联系人），如果提供此字段，将优先使用；否则从旧字段（contact_name, contact_position, contact_id）构造"
    )
    visit_communication_method: Optional[str] = None # 拜访及沟通方式
    collaborative_participants: Optional[Union[str, List[CollaborativeParticipant]]] = Field(
        default=None, 
        description="协同参与人，支持字符串格式（向后兼容）或结构化数组格式"
    )
    
    # 备用字段
    customer_lead_source: Optional[str] = None # 客户/线索来源
    visit_object_category: Optional[str] = None # 拜访对象类别
    counterpart_location: Optional[str] = None # 拜访地点
    visit_communication_location: Optional[str] = None # 拜访及沟通地点
    communication_duration: Optional[str] = None # 沟通时长
    expectation_achieved: Optional[str] = None # 是否达成预期
    
    # 动态字段
    record_type: Optional[RecordType] = None  # 记录类型
    visit_purpose: Optional[str] = None  # 拜访目的
    visit_start_time: Optional[str] = None  # 拜访开始时间
    visit_end_time: Optional[str] = None  # 拜访结束时间

    @field_validator('collaborative_participants', mode='before')
    @classmethod
    def validate_collaborative_participants(cls, v):
        """验证并标准化协同参与人字段"""
        if v is None:
            return None
        
        # 如果已经是列表，直接返回
        if isinstance(v, list):
            return v
        
        # 如果是字符串，尝试解析
        if isinstance(v, str):
            # 尝试解析为JSON
            try:
                parsed = json.loads(v)
                if isinstance(parsed, list):
                    return parsed
            except (json.JSONDecodeError, TypeError):
                pass
            
            # 如果不是JSON或解析失败，按原字符串处理
            return v
        
        # 其他类型转换为字符串
        return str(v)
    
    def get_collaborative_participants_list(self) -> List[CollaborativeParticipant]:
        """获取协同参与人列表，自动解析各种格式"""
        if not self.collaborative_participants:
            return []
        
        # 如果已经是列表，直接返回
        if isinstance(self.collaborative_participants, list):
            return self.collaborative_participants
        
        # 如果是字符串，尝试解析
        if isinstance(self.collaborative_participants, str):
            try:
                # 尝试解析为JSON
                parsed = json.loads(self.collaborative_participants)
                if isinstance(parsed, list):
                    # 验证每个元素是否符合CollaborativeParticipant结构
                    participants = []
                    for item in parsed:
                        if isinstance(item, dict):
                            try:
                                participant = CollaborativeParticipant(**item)
                                participants.append(participant)
                            except Exception:
                                # 跳过无效的参与者数据
                                continue
                    return participants
            except (json.JSONDecodeError, TypeError):
                pass
            
            # 如果不是JSON格式，返回空列表（旧格式不支持推送）
            return []
        
        return []

# 简易版表单
class SimpleVisitRecordCreate(VisitRecordBase):
    form_type: Literal["simple"] = "simple"  # 表单类型标识
    # 拜访主题
    subject: Optional[VisitSubject] = Field(None, description="拜访主题")
    followup_content: Optional[str] = None # 跟进内容（简易版表单使用，包含跟进记录和下一步计划）

# 拜访记录联合类型（使用discriminator）
VisitRecordCreate = Annotated[
    SimpleVisitRecordCreate | CompleteVisitRecordCreate,
    Field(discriminator='form_type')
]

# 客户 tag（来自 crm_accounts.extra.tags）
class AccountTagOptionOut(BaseModel):
    id: str
    name: str


class VisitRecordFieldMappingOut(BaseModel):
    """拜访/卡片/通知等展示的字段标题映射（DB 覆盖默认值后的生效配置）"""

    mapping: Dict[str, str] = Field(
        description="字段 key -> 展示标题，如 partner_title、followup_title_en",
    )


class VisitRecordSortItem(BaseModel):
    field: str = Field(description="排序字段，对应拜访记录列名或别名（如 department、customer_level）")
    direction: Literal["asc", "desc"] = Field(default="desc", description="该字段排序方向")

    @field_validator("direction", mode="before")
    @classmethod
    def normalize_direction(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip().lower()
        return v


# 拜访记录查询请求模型
class VisitRecordQueryRequest(BaseModel):
    # 分页参数
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=500)
    
    # 过滤条件
    record_id: Optional[str] = None  # 记录ID
    customer_level: Optional[List[str]] = None  # 客户等级（多选）
    customer_attribute: Optional[List[str]] = None  # 跟进对象类型（多选：end_customer、partner、lead；与 followup_object_type 合并为同一维度 OR）
    tag_ids: Optional[List[str]] = None  # 客户 tag（多选，OR，来自 crm_accounts.extra.tags）
    account_id: Optional[List[str]] = None  # 客户ID（多选；与 followup_object_id/partner_id 合并为跟进对象 ID 维度 OR）
    account_name: Optional[List[str]] = None  # 客户名称（多选；与 followup_object_name/partner_name 合并为跟进对象名称维度 OR）
    partner_id: Optional[List[str]] = None  # 合作伙伴ID（多选；与 followup_object_id/account_id 合并）
    partner_name: Optional[List[str]] = None  # 合作伙伴名称（多选；与 followup_object_name/account_name 合并）
    followup_object_type: Optional[List[str]] = None  # 跟进对象类型（多选；与 customer_attribute 合并，已知键走历史兼容推断）
    followup_object_id: Optional[List[str]] = None  # 跟进对象ID（多选；与 account_id/partner_id 合并，任一列命中）
    followup_object_name: Optional[List[str]] = None  # 跟进对象名称（多选；与 account_name/partner_name 合并，任一列命中）
    opportunity_id: Optional[List[str]] = None  # 商机ID（多选）
    opportunity_name: Optional[List[str]] = None  # 商机名称（多选）
    visit_communication_date_start: Optional[str] = None  # 跟进日期开始
    visit_communication_date_end: Optional[str] = None  # 跟进日期结束
    recorder: Optional[List[str]] = None  # 记录人（多选）
    department: Optional[List[str]] = None  # 所在团队（多选）
    visit_communication_method: Optional[List[str]] = None  # 跟进方式（多选）
    visit_purpose: Optional[List[str]] = None  # 拜访目的（多选）
    followup_quality_level: Optional[List[str]] = None  # AI对跟进记录质量评估（多选）
    next_steps_quality_level: Optional[List[str]] = None  # AI对下一步计划质量评估（多选）
    assessment_flag: Optional[List[str]] = None  # 评估标记（多选）
    visit_type: Optional[List[str]] = None  # 信息来源（多选）
    subject: Optional[List[str]] = None  # 拜访主题（多选）
    record_type: Optional[List[str]] = None  # 记录类型（多选）
    is_first_visit: Optional[bool] = None  # 是否首次拜访
    is_call_high: Optional[bool] = None  # 是否call high
    has_comments: Optional[bool] = None  # 是否有评论/任务（comments 数组非空）
    last_modified_time_start: Optional[str] = None  # 创建时间开始
    last_modified_time_end: Optional[str] = None  # 创建时间结束
    
    # 排序 - 默认按跟进日期、创建时间（录入时间 last_modified_time）降序
    sorts: Optional[List[VisitRecordSortItem]] = Field(
        default=None,
        max_length=8,
        description="多字段排序，顺序即优先级；未传或空则默认跟进日期、创建时间降序",
    )
    language: Optional[str] = None  # 语言，只在导出时生效
    export_columns: Optional[List[str]] = Field(
        default=None,
        description=(
            "导出列字段名，只在导出时生效；不传或空列表则导出全部列，顺序即导出顺序。"
            "可选：record_id, customer_level, followup_object_name, followup_object_id, "
            "customer_attribute, is_first_visit, is_call_high, "
            "external_collaboration_partner_name, external_collaboration_partner_id, "
            "opportunity_name, opportunity_number, opportunity_id, visit_communication_date, "
            "recorder, department, contact_position, contact_name, collaborative_participants, "
            "visit_communication_method, visit_purpose, attachment_location, attachment_latitude, "
            "attachment_longitude, attachment_taken_at, followup_record, followup_quality_level, "
            "followup_quality_reason, next_steps, next_steps_quality_level, "
            "next_steps_quality_reason, assessment_flag, record_type, visit_type, remarks, "
            "comments, tasks, last_modified_time, visit_url"
        ),
    )

    def resolved_sorts(self) -> List[tuple[str, str]]:
        """归一化排序：sorts 非空按传入顺序；否则跟进日期、创建时间降序。"""
        if self.sorts:
            out: List[tuple[str, str]] = []
            seen: set[str] = set()
            for item in self.sorts:
                field = (item.field or "").strip()
                if not field or field in seen:
                    continue
                direction = (item.direction or "desc").strip().lower()
                if direction not in ("asc", "desc"):
                    direction = "desc"
                seen.add(field)
                out.append((field, direction))
            if out:
                return out
        return [
            ("visit_communication_date", "desc"),
            ("last_modified_time", "desc"),
        ]


class VisitRecordExportRequest(VisitRecordQueryRequest):
    """跟进记录导出请求。page_size 表示最多导出条数，上限与导出实现一致。"""

    page_size: int = Field(default=20, ge=1, le=10000)


class VisitRecordRowPermissions(BaseModel):
    """当前页行内按钮权限（OAuth batch-check）。"""

    can_edit: bool = Field(default=False, description="是否可编辑")
    can_delete: bool = Field(default=False, description="是否可删除")


# 拜访记录响应模型 - 独立的API模型（不参与SQLModel映射）
class VisitRecordResponse(BaseModel):
    id: Optional[int] = Field(default=None, description="主键ID（自增序列）")
    account_name: Optional[str] = Field(default=None, description="客户名称")
    account_id: Optional[str] = Field(default=None, description="客户ID")
    opportunity_name: Optional[str] = Field(default=None, description="商机名称")
    opportunity_id: Optional[str] = Field(default=None, description="商机ID")
    partner_name: Optional[str] = Field(default=None, description="合作伙伴")
    partner_id: Optional[str] = Field(default=None, description="合作伙伴ID")
    followup_object_type: Optional[str] = Field(
        default=None,
        description="跟进对象类型(end_customer/partner/lead)",
    )
    followup_object_id: Optional[str] = Field(default=None, description="跟进对象ID")
    followup_object_name: Optional[str] = Field(default=None, description="跟进对象名称")
    external_collaboration_partner_name: Optional[str] = Field(
        default=None, description="外部协同合作伙伴名称"
    )
    external_collaboration_partner_id: Optional[str] = Field(
        default=None, description="外部协同合作伙伴ID"
    )
    customer_lead_source: Optional[str] = Field(default=None, description="客户/线索来源")
    visit_object_category: Optional[str] = Field(default=None, description="拜访对象类别")
    contact_position: Optional[str] = Field(default=None, description="联系人职位（旧字段，保留以兼容旧数据）")
    contact_name: Optional[str] = Field(default=None, description="联系人名字（旧字段，保留以兼容旧数据）")
    contact_id: Optional[str] = Field(default=None, description="联系人ID（旧字段，保留以兼容旧数据）")
    contacts: Optional[List[Contact]] = Field(
        default=None,
        description="联系人列表（支持多个联系人），如果数据库中有contacts字段则使用，否则从旧字段构造"
    )
    recorder: Optional[str] = Field(default=None, description="记录人")
    recorder_id: Optional[str] = Field(default=None, description="记录人ID")
    collaborative_participants: Optional[str] = Field(
        default=None,
        description="协同参与人，TEXT格式存储，支持JSON数组或字符串格式，向后兼容"
    )
    visit_communication_date: Optional[str] = Field(default=None, description="拜访及沟通日期")
    counterpart_location: Optional[str] = Field(default=None, description="拜访地点")
    visit_communication_method: Optional[str] = Field(default=None, description="拜访及沟通方式")
    visit_purpose: Optional[str] = Field(default=None, description="拜访目的")
    followup_type: Optional[str] = Field(
        default=None,
        description="跟进类型（前端固定选项，如新客户跟进/拜访、首次BD拜访等）",
    )
    followup_stage: Optional[str] = Field(
        default=None,
        description="跟进阶段（前端固定选项；是否必填由前端按环境控制）",
    )
    field_check_in_id: Optional[str] = Field(
        default=None,
        description="关联外勤打卡ID（前端传入，后端原样存储）",
    )
    field_check_in_name: Optional[str] = Field(
        default=None,
        description="关联外勤打卡名称（前端传入，后端原样存储）",
    )
    communication_duration: Optional[str] = Field(default=None, description="沟通时长")
    expectation_achieved: Optional[str] = Field(default=None, description="是/否达成预期")
    followup_record: Optional[str] = Field(default=None, description="跟进记录")
    followup_record_zh: Optional[str] = Field(default=None, description="跟进记录（中文版）")
    followup_record_en: Optional[str] = Field(default=None, description="跟进记录（英文版）")
    followup_content: Optional[str] = Field(default=None, description="跟进内容（简易版表单使用）")
    followup_quality_level_zh: Optional[str] = Field(default=None, description="跟进记录等级（中文版）")
    followup_quality_level_en: Optional[str] = Field(default=None, description="跟进记录等级（英文版）")
    assessment_flag: Optional[str] = Field(default=None, description="评估标记")
    assessment_description: Optional[str] = Field(default=None, description="评估描述")
    followup_quality_reason_zh: Optional[str] = Field(default=None, description="跟进记录评判依据")
    followup_quality_reason_en: Optional[str] = Field(default=None, description="跟进记录评判依据（英文版）")
    next_steps: Optional[str] = Field(default=None, description="下一步计划")
    next_steps_zh: Optional[str] = Field(default=None, description="下一步计划（中文版）")
    next_steps_en: Optional[str] = Field(default=None, description="下一步计划（英文版）")
    next_steps_quality_level_zh: Optional[str] = Field(default=None, description="下一步计划等级")
    next_steps_quality_level_en: Optional[str] = Field(default=None, description="下一步计划等级（英文版）")
    next_steps_quality_reason_zh: Optional[str] = Field(default=None, description="下一步计划评判依据")
    next_steps_quality_reason_en: Optional[str] = Field(default=None, description="下一步计划评判依据（英文版）")
    attachment: Optional[VisitAttachment] = Field(default=None, description="图片附件（字符串或JSON）")
    related_files: Optional[List[VisitRelatedFile]] = Field(
        default=None,
        description="相关文件资料。每项 url 是在线链接（http/https），或上传到当前对象存储（TOS / MinIO / UFile）后得到的 key",
    )
    parent_record: Optional[str] = Field(default=None, description="父记录")
    remarks: Optional[str] = Field(default=None, description="备注")
    extra: Optional[Dict[str, Any]] = Field(
        default=None,
        description="自定义扩展字段（JSON对象）",
    )
    comments: Optional[List[Dict[str, Any]]] = Field(default=None, description="评论列表（人工可编辑，JSON数组）")
    has_comments: bool = Field(default=False, description="是否有评论/任务（comments 数组非空）")
    has_recap: bool = Field(
        default=False,
        description="当前用户能否打开复盘页。列表里的人已经能看这条拜访。记录人或协同人在销售视角的业务推进或人员表现评价至少有一条时为 true。其他人在上级视角业务推进存在时为 true；只有上级视角人员表现评价时，仅直接汇报上级或公司级管理人员（biz_admin、sys_admin、executive）为 true",
    )
    last_modified_time: Optional[str] = Field(default=None, description="最后修改时间")
    record_id: Optional[str] = Field(default=None, description="记录id")
    is_first_visit: Optional[bool] = Field(default=None, description="是否首次拜访")
    is_call_high: Optional[bool] = Field(default=None, description="是否call high")
    visit_type: Optional[str] = Field(default=None, description="拜访类型：form(用户填报)、link(非结构化链接/文件)")
    visit_url: Optional[str] = Field(default=None, description="会议链接或文件URL")
    subject: Optional[str] = Field(default=None, description="拜访主题")
    record_type: Optional[str] = Field(default=None, description="记录类型：Daily Sales Record、Customer Visit")
    visit_start_time: Optional[str] = Field(default=None, description="拜访开始时间")
    visit_end_time: Optional[str] = Field(default=None, description="拜访结束时间")
    latitude: Optional[float] = Field(default=None, description="纬度，范围 -90 到 90")
    longitude: Optional[float] = Field(default=None, description="经度，范围 -180 到 180")

    @field_validator("attachment", mode="before")
    @classmethod
    def normalize_attachment(cls, v: Any) -> Any:
        """兼容 None / 空串 / 旧字符串 / 结构化 JSON。"""
        if v is None or v == "":
            return None
        if isinstance(v, VisitAttachment):
            return v
        return VisitAttachment.from_legacy_value(v)

    @field_validator("extra", mode="before")
    @classmethod
    def normalize_extra(cls, v: Any) -> Any:
        """查询时只回传 JSON 对象；历史空值或非对象不打断列表。"""
        if v is None or v == "":
            return None
        if isinstance(v, dict):
            return v
        if isinstance(v, str):
            try:
                parsed = json.loads(v)
            except (json.JSONDecodeError, TypeError):
                return None
            return parsed if isinstance(parsed, dict) else None
        return None

    # 关联字段 - 来自crm_accounts表
    customer_level: Optional[str] = Field(
        default=None,
        description="客户分类/等级（crm_accounts.customer_level，按 account_id 或 partner_id 关联）",
    )
    customer_attribute: Optional[str] = Field(
        default=None,
        description="跟进对象类型展示名（来自字段映射；历史数据由 account/partner 推断，新类型读 followup_object_type）",
    )
    tags: List[AccountTagOptionOut] = Field(
        default_factory=list,
        description="跟进对象 tags（crm_accounts.extra.tags，按 account_id 或 partner_id 关联）",
    )
    
    # 关联字段 - 来自user_profiles表
    department: Optional[str] = Field(default=None, description="拜访人所在部门")
    revision_count: int = Field(default=0, description="拜访记录修订次数")
    permissions: Optional[VisitRecordRowPermissions] = Field(
        default=None,
        description="行内按钮权限（仅列表查询且 OAuth 权限开启时返回）",
    )


    model_config = {
        # 允许从ORM / dict 创建，并忽略多余字段
        "from_attributes": True,
        "extra": "ignore",
    }

class CRMComment(BaseModel):
    """通用评论结构（拜访记录/周总结复用）"""

    id: Optional[str] = Field(
        default=None,
        description="条目唯一标识：type=comment 时由服务端生成；type=task 时可选由前端传入，未传则保持为空",
    )
    reply_to_id: Optional[str] = Field(default=None, description="被回复评论的 id；为空表示顶层评论")
    author_id: str = ""
    author: str = ""
    content: str
    type: Optional[Literal["comment", "task"]] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = Field(
        default=None,
        description="最近一次编辑时间；未编辑时不返回",
    )

    @model_serializer(mode="wrap")
    def _omit_empty_updated_at(self, handler):
        data = handler(self)
        if not data.get("updated_at"):
            data.pop("updated_at", None)
        return data

class VisitRecordCommentsUpdate(BaseModel):
    """追加或编辑拜访记录的评论（JSON数组）。无 id 时追加；id 命中已有条目时编辑本人评论。"""

    comments: Optional[List[CRMComment]] = Field(
        default=None,
        description="本次新增或编辑的评论条目。编辑时传入已有 id，且该条须为当前登录用户所发，只更新 content；无 id 时在既有 comments 后追加。author_id 可不传，传了必须是当前登录用户",
    )
    recipient_user_ids: Optional[List[str]] = Field(
        default=None,
        description="可选。非空时评论提醒发给这些人（本地 user id）；不传或空列表仍按记录人 / 被回复作者",
    )


class VisitRecordSupervisedUpdate(BaseModel):
    """修改拜访记录（需 sales:follow_up:edit）：跟进日期、跟进方式、跟进记录、下一步计划。"""

    visit_communication_date: Optional[str] = Field(
        default=None,
        description="拜访及沟通日期 YYYY-MM-DD",
    )
    visit_communication_method: Optional[str] = Field(
        default=None,
        description="拜访及沟通方式（选填；传空字符串可清空）",
    )
    followup_record: Optional[str] = Field(
        default=None,
        description="跟进记录（选填；传空字符串可清空）",
    )
    next_steps: Optional[str] = Field(
        default=None,
        description="下一步计划（选填；传空字符串可清空）",
    )


class VisitRecordRevisionChange(BaseModel):
    field: str
    old: Optional[str] = None
    new: Optional[str] = None


class VisitRecordRevisionResponse(BaseModel):
    id: str
    record_id: str
    revision_seq: int
    revised_by_id: str
    revised_by_name: Optional[str] = None
    changes: List[VisitRecordRevisionChange]
    aldebaran_message_type: str
    card_push_status: Optional[str] = None
    created_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class VisitRecordSupervisedUpdateResponse(BaseModel):
    record: VisitRecordResponse
    revision: VisitRecordRevisionResponse
    aldebaran_triggered: bool

# 拜访记录查询响应
class VisitRecordQueryResponse(BaseModel):
    items: List[VisitRecordResponse]
    total: int
    page: int
    page_size: int
    pages: int

