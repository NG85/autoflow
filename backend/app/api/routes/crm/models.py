from enum import Enum
from typing import Any, Dict, List, Literal, Optional, Annotated, Union
from datetime import date, datetime
from uuid import UUID
from pydantic import BaseModel, Field, field_validator, model_serializer, model_validator
import json

# 定义响应模型
class Opportunity(BaseModel):
    unique_id: str
    opportunity_name: str
    opportunity_type: Optional[str] = None
    owner: Optional[str] = None
    estimated_acv: Optional[int] = None
    opportunity_stage: Optional[str] = None
    forecast_type: Optional[str] = None
    expected_closing_date: Optional[str] = None

class Account(BaseModel):
    unique_id: str
    customer_name: str
    industry: Optional[str] = None
    customer_level: Optional[str] = None
    person_in_charge: Optional[str] = None
    opportunities: List[Opportunity]

# 定义视图类型枚举
class ViewType(str, Enum):
    STANDARD = "standard"  # 标准视图，显示基本字段
    CUSTOM = "custom"      # 自定义视图
    FILTER_OPTIONS = "filter_options"  # 筛选条件选项视图

# 定义客户级别枚举
class CustomerLevel(str, Enum):
    COMMERCIAL = "Commercial"
    ASKTUG_ACCOUNT = "AskTUG Account"
    KEY_ACCOUNT = "Key Account"
    NON_KA = "Non-Ka"
    SKA = "SKA"
    KA = "KA"
    STRATEGIC_ACCOUNT = "Strategic Account"

# 定义商机阶段枚举
class OpportunityStage(str, Enum):
    PROSPECTING = "Prospecting" 
    QUALIFICATION = "Qualification"
    EVALUATION = "Evaluation"
    BIDDING_NEGOTIATING = "Bidding / Negotiating"
    CLOSEDWON = "Closed Won"
    CLOSEDLOST = "Closed Lost"
    CANCEL = "Cancel"

# 定义预测类型枚举
class ForecastType(str, Enum):
    COMMIT = "Commit"
    UPSIDE = "Upside"
    PIPELINE = "Pipeline"
    CLOSEDWON = "Closed Won" 

# 定义商机类型枚举
class OpportunityType(str, Enum):
    NEW = "New"
    EXPANSION = "Expansion"
    RENEW = "Renew"
    RENEWANDEXPANSION = "Renew+Expansion"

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

class SL_PULL_IN(str, Enum):
    YES = "是"
    OTHER = "其他"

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

# 定义过滤操作符枚举
class FilterOperator(str, Enum):
    EQ = "eq"           # 等于
    NEQ = "neq"         # 不等于
    GT = "gt"           # 大于
    GTE = "gte"         # 大于等于
    LT = "lt"           # 小于
    LTE = "lte"         # 小于等于
    IN = "in"           # 包含于列表
    NOT_IN = "not_in"   # 不包含于列表
    LIKE = "like"       # 模糊匹配
    ILIKE = "ilike"     # 不区分大小写的模糊匹配
    IS_NULL = "is_null" # 为空
    NOT_NULL = "not_null" # 不为空
    BETWEEN = "between" # 区间
    NOT = "not"         # 取反

# 定义过滤条件模型
class FilterCondition(BaseModel):
    field: str
    operator: FilterOperator
    value: Optional[Any] = None

# 定义分组条件
class GroupCondition(BaseModel):
    field: str

# 定义 CRM 查询请求
class CrmViewRequest(BaseModel):
    # 视图类型
    view_type: ViewType = ViewType.STANDARD
    
    # 自定义视图的字段（仅当 view_type 为 CUSTOM 时使用）
    custom_fields: Optional[List[str]] = None
    
    # 过滤条件
    filters: List[FilterCondition] = Field(default_factory=list)
    
    # 高级过滤（支持 AND/OR 组合）
    advanced_filters: Optional[Dict[str, Any]] = None
    
    # 排序
    sort_by: Optional[str] = None
    sort_direction: str = "asc"
    
    # 分组
    group_by: Optional[List[GroupCondition]] = None
    
    # 分页
    page: int = 1
    page_size: int = 20

# 字段元数据
class FieldMetadata(BaseModel):
    name: str
    display_name: str
    display_name_en: Optional[str] = None  # 英文显示名称
    type: str
    fixed: bool = True
    filterable: bool = True
    sortable: bool = True
    groupable: bool = False
    description: Optional[str] = None
    default_value: Optional[Any] = None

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
    page: int = 1
    page_size: int = 20
    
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


class DailyCustomerFollowupQueryRequest(BaseModel):
    page: int = 1
    page_size: int = 20

    customer_level: Optional[List[str]] = None
    account_name: Optional[List[str]] = None
    partner_name: Optional[List[str]] = None
    opportunity_name: Optional[List[str]] = None
    assessment_date_start: Optional[str] = None
    assessment_date_end: Optional[str] = None
    owner: Optional[List[str]] = None
    department: Optional[List[str]] = None
    assessment_flag: Optional[List[str]] = None
    is_first_visit: Optional[bool] = None
    is_call_high: Optional[bool] = None

    sort_by: str = "assessment_date"
    sort_direction: str = "desc"


class DailyCustomerFollowupItemOut(BaseModel):
    customer_level: Optional[str] = None
    account_name: Optional[str] = None
    partner_name: Optional[str] = None
    opportunity_name: Optional[str] = None
    is_first_visit: Optional[bool] = None
    is_call_high: Optional[bool] = None
    assessment_date: Optional[str] = None
    recorder: Optional[str] = None
    department: Optional[str] = None
    assessment_flag: Optional[str] = None


class DailyCustomerFollowupQueryResponse(BaseModel):
    items: List[DailyCustomerFollowupItemOut]
    total: int
    page: int
    page_size: int
    pages: int

# 销售个人日报统计数据模型
class BaseReportStatistics(BaseModel):
    """基础报告统计数据"""
    end_customer_total_follow_up: int = Field(description="总跟进最终客户数", ge=0)
    end_customer_total_first_visit: int = Field(description="总首次拜访最终客户数", ge=0)
    end_customer_total_multi_visit: int = Field(description="总多次拜访最终客户数", ge=0)
    partner_total_follow_up: int = Field(description="总跟进合作伙伴数", ge=0)
    lead_total_follow_up: int = Field(default=0, description="总跟进线索数", ge=0)
    partner_total_first_visit: int = Field(description="总首次拜访合作伙伴数", ge=0)
    partner_total_multi_visit: int = Field(description="总多次拜访合作伙伴数", ge=0)
    assessment_red_count: int = Field(description="评估为red的次数", ge=0)
    assessment_yellow_count: int = Field(description="评估为yellow的次数", ge=0)
    assessment_green_count: int = Field(description="评估为green的次数", ge=0)

class DailyReportStatistics(BaseReportStatistics):
    """销售个人日报统计数据"""
    # 合作伙伴不区分首次/多次，只统计总数，这两个字段设为默认0
    partner_total_first_visit: int = Field(default=0, description="总首次拜访合作伙伴数（销售日报不区分，固定为0）", ge=0)
    partner_total_multi_visit: int = Field(default=0, description="总多次拜访合作伙伴数（销售日报不区分，固定为0）", ge=0)
    # 首次拜访的红黄绿灯统计（包含客户和合作伙伴）
    first_visit_red_count: int = Field(default=0, description="首次拜访评估为red的次数", ge=0)
    first_visit_yellow_count: int = Field(default=0, description="首次拜访评估为yellow的次数", ge=0)
    first_visit_green_count: int = Field(default=0, description="首次拜访评估为green的次数", ge=0)
    # 多次跟进的红黄绿灯统计（仅客户）
    multi_visit_red_count: int = Field(default=0, description="多次跟进评估为red的次数", ge=0)
    multi_visit_yellow_count: int = Field(default=0, description="多次跟进评估为yellow的次数", ge=0)
    multi_visit_green_count: int = Field(default=0, description="多次跟进评估为green的次数", ge=0)
    # 合作伙伴的红黄绿灯统计（不区分首次/多次）
    partner_red_count: int = Field(default=0, description="合作伙伴评估为red的次数", ge=0)
    partner_yellow_count: int = Field(default=0, description="合作伙伴评估为yellow的次数", ge=0)
    partner_green_count: int = Field(default=0, description="合作伙伴评估为green的次数", ge=0)
    # 线索的红黄绿灯统计（不区分首次/多次）
    lead_red_count: int = Field(default=0, description="线索评估为red的次数", ge=0)
    lead_yellow_count: int = Field(default=0, description="线索评估为yellow的次数", ge=0)
    lead_green_count: int = Field(default=0, description="线索评估为green的次数", ge=0)

# 团队周报统计数据模型
class WeeklyReportStatistics(BaseReportStatistics):
    """团队周报统计数据"""
    # 平均值字段（字符串类型，因为包含格式化后的数值）
    end_customer_avg_follow_up: str = Field(description="平均跟进最终客户数")
    partner_avg_follow_up: str = Field(description="平均跟进合作伙伴数")

# 基础评估详情模型
class BaseAssessmentDetail(BaseModel):
    """基础评估详情模型"""
    account_name: str = Field(description="客户名称")
    opportunity_names: str = Field(description="商机名称列表，用 | 分隔")
    assessment_flag: str = Field(description="评估标志(🔴/🟡/🟢)")
    assessment_description: str = Field(description="评估描述")
    account_level: str = Field(description="客户等级")
    sales_name: str = Field(description="销售人员姓名")
    department_name: str = Field(description="部门名称")
    
    @classmethod
    def safe_placeholder(cls, value: str) -> str:
        """为空值提供 -- 占位符"""
        if not value or (isinstance(value, str) and value.strip() == ''):
            return "--"
        return value
    
    def __init__(self, **data):
        # 统一处理占位符
        data['account_name'] = self.safe_placeholder(data.get('account_name', ''))
        data['opportunity_names'] = self.safe_placeholder(data.get('opportunity_names', ''))
        data['assessment_description'] = self.safe_placeholder(data.get('assessment_description', ''))
        data['account_level'] = self.safe_placeholder(data.get('account_level', ''))
        data['sales_name'] = self.safe_placeholder(data.get('sales_name', ''))
        data['department_name'] = self.safe_placeholder(data.get('department_name', ''))
        super().__init__(**data)

# 客户评估详情模型（包含跟进记录）
class AssessmentDetail(BaseAssessmentDetail):
    """客户评估详情（包含跟进记录）"""
    follow_up_note: str = Field(description="销售跟进记录")
    follow_up_next_step: str = Field(description="销售跟进下一步")
    
    def __init__(self, **data):
        # 处理跟进记录字段的占位符
        data['follow_up_note'] = self.safe_placeholder(data.get('follow_up_note', ''))
        data['follow_up_next_step'] = self.safe_placeholder(data.get('follow_up_next_step', ''))
        super().__init__(**data)

# 客户评估精简详情模型 - 用于公司日报
class CompanyAssessmentDetail(BaseAssessmentDetail):
    """公司级评估详情（不包含跟进记录）"""
    pass

# 团队周报查询请求
class WeeklyReportRequest(BaseModel):
    """团队周报查询请求"""
    department_name: Optional[str] = Field(default=None, description="部门名称，不传则查询所有部门")
    report_date: Optional[date] = Field(default=None, description="报告日期")

# 销售个人日报查询请求
class DailyReportRequest(BaseModel):
    """销售个人日报查询请求"""
    sales_id: Optional[str] = Field(default=None, description="销售人员ID")
    sales_name: Optional[str] = Field(default=None, description="销售人员姓名")
    report_date: Optional[date] = Field(default=None, description="日报日期")
    department_name: Optional[str] = Field(default=None, description="部门名称")
    page: int = Field(default=1, ge=1, description="页码")
    page_size: int = Field(default=20, ge=1, le=100, description="每页大小")

# 客户资料上传请求模型
class CustomerDocumentUploadRequest(BaseModel):
    """客户资料上传请求"""
    file_category: Literal["ABP", "CallHigh", "Other"] = Field(description="文件类别，如ABP、CallHigh、Other等")
    account_name: Optional[str] = Field(default=None, description="客户名称")
    account_id: Optional[str] = Field(default=None, description="客户ID")
    document_url: str = Field(description="文档链接")
    uploader_id: Optional[str] = Field(default=None, description="上传者ID")
    uploader_name: Optional[str] = Field(default=None, description="上传者姓名")
    feishu_auth_code: Optional[str] = Field(default=None, description="飞书授权码")

# 客户资料上传响应模型
class CustomerDocumentUploadResponse(BaseModel):
    """客户资料上传响应"""
    success: bool = Field(description="是否成功")
    message: str = Field(description="响应消息")
    document_id: Optional[int] = Field(default=None, description="文档ID")
    auth_required: Optional[bool] = Field(default=None, description="是否需要授权")
    auth_url: Optional[str] = Field(default=None, description="授权URL")
    auth_expired: Optional[bool] = Field(default=None, description="授权是否过期")
    auth_error: Optional[bool] = Field(default=None, description="授权是否有错误")
    channel: Optional[str] = Field(default=None, description="文档来源渠道")
    document_type: Optional[str] = Field(default=None, description="文档类型")


class DocumentQATriggerTaskIn(BaseModel):
    document_content_id: int = Field(description="文档内容ID（document_contents.id）")


class DocumentQATriggerTaskOut(BaseModel):
    task_id: str
    document_content_id: int
    status: str = "PENDING"


# =========================
# CRM Weekly Followup (周跟进总结)
# =========================

WeeklyFollowupScope = Literal["my", "department", "company"]


class _WeeklyFollowupWeekRangeQueryMixin(BaseModel):
    """period 与 start_date/end_date 二选一；period 优先（ISO 年周，周界见 CRM_WEEKLY_FOLLOWUP_WEEK_* 配置）。"""

    period: Optional[str] = Field(
        None,
        description="统计周期，如 2026-W20（ISO 年周；周界由 CRM_WEEKLY_FOLLOWUP_WEEK_PRESET 等配置决定）",
    )
    start_date: Optional[date] = None
    end_date: Optional[date] = None

    @model_validator(mode="after")
    def _resolve_week_range(self):
        from app.utils.crm_weekly_followup_week_boundary import resolve_weekly_followup_week_range_from_period

        period = (self.period or "").strip() or None
        if period:
            week_start, week_end = resolve_weekly_followup_week_range_from_period(period)
            if self.start_date is not None and (
                self.start_date != week_start or self.end_date != week_end
            ):
                raise ValueError("period 与 start_date/end_date 不一致")
            self.start_date = week_start
            self.end_date = week_end
            return self

        if self.start_date is None or self.end_date is None:
            raise ValueError("请提供 period（如 2026-W20）或同时提供 start_date 与 end_date")
        return self


class _WeeklyFollowupOptionalWeekRangeFilterMixin(BaseModel):
    """列表等可选周过滤：period 优先；不传 period 时 start_date/end_date 可单独或组合使用。"""

    period: Optional[str] = Field(
        None,
        description="统计周期，如 2026-W20（ISO 年周；周界由 CRM_WEEKLY_FOLLOWUP_WEEK_PRESET 等配置决定）",
    )
    start_date: Optional[date] = None
    end_date: Optional[date] = None

    @model_validator(mode="after")
    def _resolve_optional_week_range(self):
        from app.utils.crm_weekly_followup_week_boundary import resolve_weekly_followup_week_range_from_period

        period = (self.period or "").strip() or None
        if not period:
            return self

        week_start, week_end = resolve_weekly_followup_week_range_from_period(period)
        if self.start_date is not None and (
            self.start_date != week_start or self.end_date != week_end
        ):
            raise ValueError("period 与 start_date/end_date 不一致")
        self.start_date = week_start
        self.end_date = week_end
        return self


class WeeklyFollowupEntityRowOut(BaseModel):
    id: UUID
    department_name: str
    account_id: Optional[str] = None
    account_name: Optional[str] = None
    opportunity_id: Optional[str] = None
    opportunity_name: Optional[str] = None
    partner_id: Optional[str] = None
    partner_name: Optional[str] = None
    followup_object_name: Optional[str] = Field(
        default=None,
        description="跟进对象名称（优先 followup_object_name；否则客户/伙伴）",
    )
    followup_object_id: Optional[str] = Field(
        default=None,
        description="跟进对象ID（优先 followup_object_id；否则客户/伙伴）",
    )
    followup_object_type: Optional[str] = Field(
        default=None,
        description="跟进对象类型(end_customer/partner/lead)",
    )
    customer_attribute: Optional[str] = Field(
        default=None,
        description="跟进对象类型展示名（来自字段映射；历史 account/partner 或 followup_object_type）",
    )
    tags: List[AccountTagOptionOut] = Field(
        default_factory=list,
        description="对象标签（crm_accounts.extra.tags，按跟进对象 ID 关联）",
    )
    owner_name: Optional[str] = None
    progress: Optional[str] = None
    risks: Optional[str] = None
    forecast_amount: Optional[float] = None
    expected_closing_date: Optional[date] = None

    comments: list[CRMComment] = []


class WeeklyFollowupDetailQueryIn(_WeeklyFollowupWeekRangeQueryMixin):
    """
    单次周总结详情查询：
    - 给定 period（如 2026-W20）或 start_date/end_date + scope（company/department/my）
    - 返回整体 summary（company/department 有）+ scope 下的实体明细列表（可分页）
    - 支持 forecast_amount_min/max、expected_closing_date_start/end 范围筛选（均为闭区间）
    """
    scope: WeeklyFollowupScope = "my"
    department_id: Optional[str] = None
    department_name: Optional[str] = None
    page: int = 1
    size: int = 50
    # 周总结详情页的明细列表需要直接展示评论，因此默认带 comments
    include_comments: bool = True
    # 实体明细列表筛选条件
    filter_department_name: Optional[List[str]] = None  # 部门名称筛选（支持多选）
    filter_owner_name: Optional[List[str]] = None  # 负责人名称筛选（支持多选）
    filter_account_id: Optional[str] = None  # 客户ID筛选（单选）
    filter_account_name: Optional[str] = None  # 客户名称筛选（单选）
    filter_opportunity_id: Optional[str] = None  # 商机ID筛选（单选）
    filter_opportunity_name: Optional[str] = None  # 商机名称筛选（单选）
    filter_customer_attribute: Optional[List[str]] = None  # 跟进对象类型（多选：end_customer/partner/lead，OR）
    filter_tag_ids: Optional[List[str]] = None  # 客户 tag 筛选（多选，OR）
    filter_forecast_amount_min: Optional[float] = None  # 签约金额下限（含）
    filter_forecast_amount_max: Optional[float] = None  # 签约金额上限（含）
    filter_expected_closing_date_start: Optional[date] = None  # 预计成交日期下限（含，YYYY-MM-DD）
    filter_expected_closing_date_end: Optional[date] = None  # 预计成交日期上限（含，YYYY-MM-DD）


class WeeklyFollowupFilterOptionsQueryIn(_WeeklyFollowupWeekRangeQueryMixin):
    """
    周总结详情筛选选项查询：
    - 给定 period 或 start_date/end_date + scope（company/department/my）
    - 返回该查询条件下可用的部门名称列表和负责人名称列表
    """
    scope: WeeklyFollowupScope = "my"
    department_id: Optional[str] = None
    department_name: Optional[str] = None


class WeeklyFollowupFilterOptionsOut(BaseModel):
    """
    周总结详情筛选选项输出
    """
    department_names: List[str]  # 可用的部门名称列表（去重、排序）
    owner_names: List[str]  # 可用的负责人名称列表（去重、排序）
    tags: List[AccountTagOptionOut] = []  # 可用的客户 tag 列表（去重、按 name 排序）


class WeeklyFollowupEntityPageOut(BaseModel):
    total: int
    page: int
    size: int
    items: List[WeeklyFollowupEntityRowOut]


class WeeklyFollowupDetailOut(BaseModel):
    scope: WeeklyFollowupScope
    period: str = Field(description="统计周期，如 2026-W20")
    week_start: date
    week_end: date
    summary: Optional["WeeklyFollowupSummaryItemOut"] = None
    entities: "WeeklyFollowupEntityPageOut"


class WeeklyFollowupWeeklyListQueryIn(_WeeklyFollowupOptionalWeekRangeFilterMixin):
    """
    每周跟进总结列表（每周一行）：
    - scope="department": 团队周总结（按 CRMWeeklyFollowupSummary.department）
    - scope="company": 公司周总结
    - 可选 period（如 2026-W20）或 start_date/end_date 过滤周区间（period 优先）
    """
    scope: WeeklyFollowupScope = "department"
    # department scope 下：公司管理员可指定；非公司管理员忽略该字段，固定为本人团队
    department_id: Optional[str] = None
    department_name: Optional[str] = None
    page: int = 1
    page_size: int = 20


class WeeklyFollowupWeeklyListItemOut(BaseModel):
    # company/department：为 summary 表主键；my：无实体表主键，因此为空
    summary_id: Optional[UUID] = None
    scope: WeeklyFollowupScope
    week_start: date
    week_end: date
    department_id: str = ""
    department_name: str = ""
    title: str = ""


class WeeklyFollowupWeeklyListOut(BaseModel):
    total: int
    page: int
    size: int
    items: List[WeeklyFollowupWeeklyListItemOut]

class WeeklyFollowupTriggerTaskIn(BaseModel):
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    department_id: Optional[str] = None
    scopes: Optional[str] = None  # all | department | company；指定 department_id 时默认 department


class WeeklyFollowupTriggerTaskOut(BaseModel):
    task_id: str
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    department_id: Optional[str] = None
    scopes: Optional[str] = None
    status: str = "PENDING"


class WeeklyFollowupSummaryItemOut(BaseModel):
    id: UUID
    week_start: date
    week_end: date
    summary_type: str
    report_kind: str = Field(
        default="followup",
        description="followup=周跟进总结，visit_report=周拜访报告",
    )
    department_id: str = ""
    department_name: str = ""
    title: str = ""
    summary_content: str = ""
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class WeeklyFollowupLeaderEngagementOut(BaseModel):
    summary_id: UUID
    leader_user_id: str
    week_start: date
    week_end: date
    department_id: str = ""
    department_name: str = ""
    reviewed_at: Optional[datetime] = None
    commented_at: Optional[datetime] = None


class WeeklyFollowupReviewStatusOut(BaseModel):
    summary_id: UUID
    leader_user_id: str
    can_review: bool = False
    reviewed: bool = False
    reviewed_at: Optional[datetime] = None


class WeeklyFollowupDepartmentOption(BaseModel):
    department_id: Optional[str] = None
    department_name: str


class SaveWeeklyFollowupCommentsIn(BaseModel):
    """追加或编辑周跟进实体评论。无 id 时追加；id 命中已有条目时编辑本人评论。"""

    comments: List[CRMComment] = Field(
        default_factory=list,
        description="本次新增或编辑的评论/任务条目。编辑时传入已有 id，且该条须为当前登录用户所发，只更新 content；无 id 时在既有 comments 后追加。author_id 可不传，传了必须是当前登录用户",
    )
    recipient_user_ids: Optional[List[str]] = Field(
        default=None,
        description="可选。非空时评论提醒发给这些人（本地 user id）；不传或空列表仍按负责人 / 被回复作者",
    )


# ----------------- CRM Review Session (branch snapshot edit) -----------------

class ReviewBranchSnapshotUpdateIn(BaseModel):
    """
    按 branch snapshot 行更新：使用 ``unique_id`` 定位行（同 opportunity_id + period 可能多分支时以行为准）。
    """

    unique_id: str = Field(..., description="crm_review_opp_branch_snapshot.unique_id")
    version: int = Field(
        ...,
        ge=0,
        description="Optimistic lock version from query response (crm_review_opp_branch_snapshot.modification_count)",
    )
    forecast_type: Optional[str] = None
    forecast_amount: Optional[float] = None
    opportunity_stage: Optional[str] = None
    expected_closing_date: Optional[str] = None
    reason: Optional[int] = Field(
        default=None,
        description="丢单/取消原因编码（仅透传 CRM 回写）",
    )
    reasonDesc: Optional[str] = Field(
        default=None,
        description="原因描述（仅透传 CRM 回写）",
    )
    lostOrderCompetitors: Optional[str] = Field(
        default=None,
        description="丢单竞争对手 id（company_competitor.id，仅透传 CRM 回写）",
    )


class ReviewSessionSubmitAttendeeOut(BaseModel):
    user_id: str
    crm_user_id: str
    user_name: Optional[str] = None
    department_id: Optional[str] = None
    department_name: Optional[str] = None
    is_leader: bool = False
    has_submitted: bool = False
    submitted_at: Optional[datetime] = None


class ReviewSessionSubmitStatsOut(BaseModel):
    total: int
    submitted: int
    not_submitted: int
    submitted_attendees: List[ReviewSessionSubmitAttendeeOut] = Field(default_factory=list)
    not_submitted_attendees: List[ReviewSessionSubmitAttendeeOut] = Field(default_factory=list)


class ReviewBranchSnapshotSubmitOut(BaseModel):
    updated_count: int
    submit_stats: ReviewSessionSubmitStatsOut


class ReviewBranchSnapshotMergeFromCacheOut(BaseModel):
    """Leader merge: editable + submit-metadata from cache → main (main row must already exist)."""

    session_id: str
    snapshot_period: str
    cache_rows_scanned: int
    main_rows_updated: int
    skipped_cache_rows_no_main: int = Field(
        default=0,
        description="Cache rows skipped because no matching main row (logged at error).",
    )


class ReviewSubmitButtonClickAuditOut(BaseModel):
    session_id: str
    recorded: bool = True


class ReviewOppAuditFieldChangeOut(BaseModel):
    field: str
    old_value: Any = None
    new_value: Any = None


class ReviewOppAuditChangeOut(BaseModel):
    snapshot_unique_id: Optional[str] = Field(
        default=None,
        description="分支快照 unique_id；负责人合并场景可能为空",
    )
    fields: List[ReviewOppAuditFieldChangeOut] = Field(default_factory=list)


class ReviewOppAuditLogItemOut(BaseModel):
    audit_id: UUID
    changed_at: datetime
    updated_by: str
    updated_by_id: str
    change_scope: str
    edit_phase: Optional[str] = None
    changes: List[ReviewOppAuditChangeOut] = Field(default_factory=list)


class ReviewOppAuditLogListOut(BaseModel):
    session_id: str
    opportunity_id: Optional[str] = Field(
        default=None,
        description="按商机查询时返回；``(opportunity_id, snapshot_period)`` 唯一确定一条快照",
    )
    snapshot_period: Optional[str] = Field(
        default=None,
        description="按商机查询时返回，来自 review session.period",
    )
    snapshot_unique_id: Optional[str] = Field(
        default=None,
        description="快照 unique_id；主表与 cache 一致，按商机查询时会解析后返回",
    )
    page: int
    size: int
    total: int
    items: List[ReviewOppAuditLogItemOut] = Field(default_factory=list)


class ReviewBranchSnapshotSubmitIn(BaseModel):
    updates: List[ReviewBranchSnapshotUpdateIn] = Field(default_factory=list)


class ReviewSessionPhaseUpdateIn(BaseModel):
    review_phase: Literal["edit", "closed"] = Field(
        ...,
        description="Review phase transition controlled by UI: edit/closed",
    )


ReviewSnapshotSortField = Literal[
    "forecast_type",
    "ai_commit",
    "opportunity_stage",
    "ai_stage",
    "forecast_amount",
    "expected_closing_date",
    "ai_expected_closing_date",
    "progress_count",
    "risk_count",
    "opp_summary_count",
]


class ReviewSnapshotSortItem(BaseModel):
    field: ReviewSnapshotSortField
    direction: Literal["asc", "desc"] = Field(default="asc", description="该字段排序方向")


class ReviewOppBranchSnapshotsQueryIn(BaseModel):
    page: int = Field(default=1, ge=1)
    size: int = Field(default=20, ge=1, le=100)
    fields_level: Literal["basic", "full"] = Field(
        default="basic",
        description="返回字段级别：basic=核心字段，full=完整字段",
    )
    sorts: Optional[List[ReviewSnapshotSortItem]] = Field(
        default=None,
        max_length=16,
        description="排序字段列表，顺序即优先级；未传或空则使用默认：负责人 → 预测类型 → 金额（降序）",
    )
    snapshot_filters: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "可选筛选器，支持 opportunity_ids/opportunity_names/"
            "account_ids/account_names（别名 customer_ids/customer_names）/"
            "owner_ids/owner_names/"
            "forecast_types/opportunity_stages/opportunity_types: string[]；"
            "expected_closing_date_start/end: YYYY-MM-DD；"
            "forecast_amount_min/max: number；"
            "ai_commits/ai_stages: string[]；"
            "ai_expected_closing_date_start/end: YYYY-MM-DD；"
            "has_risk/has_progress: boolean；"
            "last_visit_date_start/end: YYYY-MM-DD；"
            "last_visit_within_days: number（以 session.period_end 为截止日，向前 N 个自然日，含截止日当天）；"
            "has_recent_visit: boolean（与 last_visit_date_start/end 或 last_visit_within_days 联用，"
            "true=窗口内有拜访默认，false=窗口内无拜访含从未拜访）。"
            "主表 T2 baseline 列表见 ``POST .../baseline-opp-branch-snapshots``，常用 ``opportunity_ids`` 收窄集合。"
        ),
    )


class ReviewSnapshotGroupsQueryIn(BaseModel):
    group_by: Literal["owner", "forecast_type", "opportunity_stage"] = Field(
        default="owner",
        description="分组维度：人员 / 预测类型 / 商机阶段",
    )
    sorts: Optional[List[ReviewSnapshotSortItem]] = Field(
        default=None,
        max_length=16,
        description="分组行排序：仅第一项生效（与原先单字段排序语义一致）；未传或空则按分组键升序",
    )
    snapshot_filters: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "可选筛选器，支持 opportunity_ids/opportunity_names/"
            "account_ids/account_names（别名 customer_ids/customer_names）/"
            "owner_ids/owner_names/"
            "forecast_types/opportunity_stages/opportunity_types: string[]；"
            "expected_closing_date_start/end: YYYY-MM-DD；"
            "forecast_amount_min/max: number；"
            "ai_commits/ai_stages: string[]；"
            "ai_expected_closing_date_start/end: YYYY-MM-DD；"
            "has_risk/has_progress: boolean；"
            "last_visit_date_start/end: YYYY-MM-DD；"
            "last_visit_within_days: number（以 session.period_end 为截止日，向前 N 个自然日，含截止日当天）；"
            "has_recent_visit: boolean（与 last_visit_date_start/end 或 last_visit_within_days 联用，"
            "true=窗口内有拜访默认，false=窗口内无拜访含从未拜访）"
        ),
    )


class ReviewSnapshotGroupItemOut(BaseModel):
    group_key: str
    group_label: str
    count: int


class ReviewSessionMetaOut(BaseModel):
    session_id: str
    period: str
    period_start: date
    period_end: date
    stage: str
    report_date: date
    snapshot_date: Optional[date] = Field(
        None,
        description="Branch snapshot_date this session reads (report_date for short sessions)",
    )
    create_time: Optional[str] = None
    review_phase: Optional[str] = None
    session_type: Optional[str] = Field(
        None,
        description="sales_update | lead_analysis | cxo | legacy_long",
    )
    department_id: Optional[str] = Field(
        None,
        description="复盘会话所属部门 ID（crm_review_session.department_id）",
    )
    department_name: Optional[str] = Field(
        None,
        description="复盘会话所属部门名称（crm_review_session.department_name）",
    )


class ReviewSnapshotGroupsOut(BaseModel):
    session_id: str
    session: ReviewSessionMetaOut
    can_review: bool
    is_leader: bool
    editable: bool
    submit_stats: ReviewSessionSubmitStatsOut
    group_by: Literal["owner", "forecast_type", "opportunity_stage"]
    total_groups: int
    groups: List[ReviewSnapshotGroupItemOut]


class ReviewSnapshotGroupDataQueryIn(BaseModel):
    group_by: Literal["owner", "forecast_type", "opportunity_stage"] = Field(
        default="owner",
        description="分组维度：人员 / 预测类型 / 商机阶段",
    )
    group_key: str = Field(..., description="分组值。owner=owner_id；其他为字段原值；空值可传 __EMPTY__")
    page: int = Field(default=1, ge=1)
    size: int = Field(default=20, ge=1, le=100)
    fields_level: Literal["basic", "full"] = Field(
        default="basic",
        description="返回字段级别：basic=核心字段，full=完整字段",
    )
    sorts: Optional[List[ReviewSnapshotSortItem]] = Field(
        default=None,
        max_length=16,
        description="排序字段列表，顺序即优先级；未传或空则使用默认：负责人 → 预测类型 → 金额（降序）",
    )
    snapshot_filters: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "可选筛选器，支持 opportunity_ids/opportunity_names/"
            "account_ids/account_names（别名 customer_ids/customer_names）/"
            "owner_ids/owner_names/"
            "forecast_types/opportunity_stages/opportunity_types: string[]；"
            "expected_closing_date_start/end: YYYY-MM-DD；"
            "forecast_amount_min/max: number；"
            "ai_commits/ai_stages: string[]；"
            "ai_expected_closing_date_start/end: YYYY-MM-DD；"
            "has_risk/has_progress: boolean；"
            "last_visit_date_start/end: YYYY-MM-DD；"
            "last_visit_within_days: number（以 session.period_end 为截止日，向前 N 个自然日，含截止日当天）；"
            "has_recent_visit: boolean（与 last_visit_date_start/end 或 last_visit_within_days 联用，"
            "true=窗口内有拜访默认，false=窗口内无拜访含从未拜访）"
        ),
    )


class ReviewSessionKpiMetricOut(BaseModel):
    unique_id: str
    session_id: str
    scope_type: str
    scope_id: Optional[str] = None
    scope_name: Optional[str] = None
    parent_scope_id: Optional[str] = None
    metric_category: str
    metric_name: str
    metric_value: Optional[float] = None
    metric_value_prev: Optional[float] = None
    metric_delta: Optional[float] = None
    metric_rate: Optional[float] = None
    metric_unit: Optional[str] = None
    metric_content: Optional[str] = None
    metric_content_en: Optional[str] = None
    calc_phase: Optional[str] = None
    period_type: Optional[str] = None
    period: Optional[str] = None
    report_date: Optional[date] = None
    report_year: Optional[int] = None
    report_week_of_year: Optional[int] = None


class ReviewSessionKpiMetricsOut(BaseModel):
    session_id: str
    session_type: Optional[str] = Field(
        None,
        description="sales_update | lead_analysis | cxo | legacy_long",
    )
    total: int
    items: List[ReviewSessionKpiMetricOut]


class ReviewSessionInsightItemBaseOut(BaseModel):
    insight_unique_id: str
    type_code: str
    type_name: str
    record_type: str
    summary: Optional[str] = None
    gap_description: Optional[str] = None
    detail_description: Optional[str] = None


class ReviewSessionRiskInsightItemBasicOut(ReviewSessionInsightItemBaseOut):
    judgment_rule: Optional[str] = None
    category: Optional[str] = None


class ReviewSessionInsightItemOut(ReviewSessionRiskInsightItemBasicOut):
    severity: Optional[str] = None
    source: Optional[str] = None
    metric_name: Optional[str] = None
    solution: Optional[str] = None
    status: Optional[str] = None
    detected_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ReviewSessionProgressCategoryGroupBasicOut(BaseModel):
    category: str = ""
    items: List[ReviewSessionInsightItemBaseOut] = Field(default_factory=list)


class ReviewSessionProgressCategoryGroupOut(ReviewSessionProgressCategoryGroupBasicOut):
    items: List[ReviewSessionInsightItemOut] = Field(default_factory=list)


class ReviewSessionInsightsBasicOut(BaseModel):
    session_id: str
    session_type: Optional[str] = Field(
        None,
        description="sales_update | lead_analysis | cxo | legacy_long",
    )
    scope_type: Literal["department"] = "department"
    risk_total: int = 0
    progress_total: int = 0
    risk_items: List[ReviewSessionRiskInsightItemBasicOut] = Field(default_factory=list)
    progress_items: List[ReviewSessionProgressCategoryGroupBasicOut] = Field(default_factory=list)


class ReviewSessionInsightsOut(ReviewSessionInsightsBasicOut):
    risk_items: List[ReviewSessionInsightItemOut] = Field(default_factory=list)
    progress_items: List[ReviewSessionProgressCategoryGroupOut] = Field(default_factory=list)


class ReviewSessionInsightRiskOpportunityOut(BaseModel):
    relation_unique_id: str
    risk_unique_id: str
    opportunity_id: str
    owner_id: Optional[str] = None
    department_id: Optional[str] = None
    snapshot_period: str
    calc_phase: str
    relation_reason: Optional[str] = None
    relation_rank: Optional[int] = None
    relation_weight: Optional[float] = None


class ReviewSessionInsightDetailBasicOut(BaseModel):
    insight_unique_id: str
    session_id: str
    session_type: Optional[str] = Field(
        None,
        description="sales_update | lead_analysis | cxo | legacy_long",
    )
    scope_type: Literal["department"] = "department"
    record_type: Literal[
        "RISK", "RISK_PART", "PROGRESS", "OPP_SUMMARY", "OPP_REQS_INSIGHT"
    ]
    type_code: str
    type_name: str
    category: Optional[str] = None
    judgment_rule: Optional[str] = None
    summary: Optional[str] = None
    gap_description: Optional[str] = None
    detail_description: Optional[str] = None
    opportunities: List[ReviewSessionInsightRiskOpportunityOut] = Field(default_factory=list)


class ReviewSessionInsightRiskPartOut(BaseModel):
    insight_unique_id: str
    parent_id: str
    display_order: Optional[int] = None
    record_type: Literal["RISK_PART"] = "RISK_PART"
    type_code: str
    type_name: str
    category: Optional[str] = None
    judgment_rule: Optional[str] = None
    summary: Optional[str] = None
    gap_description: Optional[str] = None
    detail_description: Optional[str] = None
    opportunities: List[ReviewSessionInsightRiskOpportunityOut] = Field(default_factory=list)
    severity: Optional[str] = None
    source: Optional[str] = None
    metric_name: Optional[str] = None
    solution: Optional[str] = None
    status: Optional[str] = None
    detected_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ReviewSessionInsightDetailOut(ReviewSessionInsightDetailBasicOut):
    risk_parts: List[ReviewSessionInsightRiskPartOut] = Field(default_factory=list)
    severity: Optional[str] = None
    source: Optional[str] = None
    metric_name: Optional[str] = None
    solution: Optional[str] = None
    status: Optional[str] = None
    detected_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ReviewPerformanceMetricsOut(BaseModel):
    target: str = "0"
    closed_amount: str = "0"
    commit_amount: str = "0"
    upside_amount: str = "0"
    gap: str = "0"
    achievement_rate: float = 0.0
    opportunity_count: int = 0


class ReviewPerformanceAttendeeOut(ReviewPerformanceMetricsOut):
    owner_id: str = ""
    owner_name: str = ""
    department_id: Optional[str] = None
    department_name: Optional[str] = None
    opportunities: Optional[Any] = None


class ReviewSessionPerformancePaginationOut(BaseModel):
    page: int = 1
    page_size: int = 50
    total_pages: int = 1
    total_items: int = 0


class ReviewSessionForecastRecalcOut(BaseModel):
    """
    固定返回结构：全量/单人统一为 ``total + attendees + pagination``。
    单人场景会将 Aldebaran 单人响应归一化为 ``attendees`` 仅 1 条。
    """

    session_id: str
    session_type: Optional[str] = Field(
        None,
        description="sales_update | lead_analysis | cxo | legacy_long",
    )
    fy_quarter: Optional[str] = None
    recalc_scope: Literal["full_session", "self_only"]
    total: ReviewPerformanceMetricsOut = Field(default_factory=ReviewPerformanceMetricsOut)
    attendees: List[ReviewPerformanceAttendeeOut] = Field(default_factory=list)
    pagination: ReviewSessionPerformancePaginationOut = Field(default_factory=ReviewSessionPerformancePaginationOut)


class ReviewOpportunityStageGroupOut(BaseModel):
    handbook_id: str
    sales_stages: List[str] = Field(default_factory=list)
    opp_types: List[str] = Field(default_factory=list)


class ReviewSnapshotGroupByOptionOut(BaseModel):
    key: Literal["owner", "forecast_type", "opportunity_stage"]
    label: str


AiForecastTypeFilter = Literal["NonCommit", "Commit"]


class ReviewSnapshotReasonOptionOut(BaseModel):
    value: int
    label: str


class ReviewSnapshotCompanyCompetitorOut(BaseModel):
    id: str
    name: Optional[str] = None


class ReviewSnapshotReasonOptionsOut(BaseModel):
    reason_options_by_stage: dict[str, List[ReviewSnapshotReasonOptionOut]] = Field(
        default_factory=dict,
        description="按商机阶段名称分组的原因选项（例如：丢单/取消）",
    )
    company_competitors: List[ReviewSnapshotCompanyCompetitorOut] = Field(
        default_factory=list,
        description="竞争对手列表（id + name）",
    )


class ReviewSnapshotFilterEnumsOut(BaseModel):
    group_by_options: List[ReviewSnapshotGroupByOptionOut] = Field(default_factory=list)
    forecast_types: List[str] = Field(default_factory=list)
    opportunity_stages: List[ReviewOpportunityStageGroupOut] = Field(default_factory=list)
    ai_forecast_types: List[AiForecastTypeFilter] = Field(
        default_factory=lambda: ["NonCommit", "Commit"],
        description="AI 预测类型筛选项：NonCommit / Commit",
    )
    special_reason_options_by_tenant: dict[str, ReviewSnapshotReasonOptionsOut] = Field(
        default_factory=dict,
        description="按 tenant 分组的原因枚举，前端按环境 key 选择对应列表",
    )


class MyLatestReviewSessionOut(BaseModel):
    review_session_id: Optional[str] = None
    session_type: Optional[str] = None


class ReviewCxoReportOut(BaseModel):
    unique_id: str
    session_id: str
    report_name: Optional[str] = None
    report_level: str
    department_id: str
    department_name: Optional[str] = None
    period: str
    snapshot_date: date
    report_date: date
    report_status: str
    report_format: str = Field(description="报告格式，如 html / markdown")
    report_content: Optional[str] = Field(default=None, description="报告正文")
    summary: Optional[str] = None
    version: int = 1


class ReviewSessionHistoryItemOut(BaseModel):
    session_id: str
    session_name: Optional[str] = None
    department_name: Optional[str] = None
    period: str
    period_start: date
    period_end: date
    stage: str
    review_phase: Optional[str] = None
    report_date: date
    create_time: Optional[str] = None
    session_type: Optional[str] = None


class ReviewSessionHistoryListOut(BaseModel):
    total: int
    page: int
    size: int
    items: List[ReviewSessionHistoryItemOut] = Field(default_factory=list)