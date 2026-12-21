from typing import List, Literal, Optional
from datetime import date
from pydantic import BaseModel, Field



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

