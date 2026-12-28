import logging
from datetime import datetime
from typing import Optional, List

import pytz

from app.api.deps import CurrentSuperuserDep, SessionDep
from app.api.routes.crm.models import (
    DocumentQATriggerTaskIn,
    DocumentQATriggerTaskOut,
    WeeklyFollowupTriggerTaskIn,
    WeeklyFollowupTriggerTaskOut,
)
from app.core.config import settings, WritebackMode
from app.models.document_contents import DocumentContent
from app.repositories.department_mirror import department_mirror_repo
from fastapi import APIRouter, Body, HTTPException
from sqlmodel import Session
from app.core.db import engine

logger = logging.getLogger(__name__)

router = APIRouter()

# 通用：根据Celery task_id查询任务状态
def _get_celery_task_status_response(task_id: str) -> dict:
    from app.celery import app
    task_result = app.AsyncResult(task_id)
    status = task_result.status
    result = task_result.result
    response_data = {
        "task_id": task_id,
        "status": status,
    }
    if status == "PENDING":
        response_data["message"] = "任务正在等待执行"
    elif status == "SUCCESS":
        response_data["message"] = "任务执行成功"
        response_data["result"] = result
    elif status == "FAILURE":
        response_data["message"] = "任务执行失败"
        response_data["error"] = str(result) if result else "未知错误"
    elif status == "RETRY":
        response_data["message"] = "任务正在重试"
    else:
        response_data["message"] = f"任务状态: {status}"
    return {
        "code": 0,
        "message": "success",
        "data": response_data,
    }

@router.post("/crm/daily-reports/trigger-task")
def trigger_daily_statistics_task(
    user: CurrentSuperuserDep,
    target_date: Optional[str] = Body(None, description="目标日期，格式YYYY-MM-DD，不传则默认为昨天"),
    enable_feishu_push: Optional[bool] = Body(None, description="是否启用飞书推送，不传则使用系统配置"),
    report_type: Optional[str] = Body(
        None,
        description="报告类型，支持 'sales'（销售个人日报） / 'department'（团队日报） / 'company'（公司日报），不传则默认为所有",
    ),
):
    """
    手动触发CRM日报统计定时任务
    
    直接调用Celery任务，与定时任务执行相同的逻辑：
    1. 从crm_daily_account_statistics表查询销售统计数据
    2. 通过correlation_id关联crm_account_assessment表获取评估详情
    3. 组合成完整的日报数据
    4. 根据 report_type 推送日报卡片给销售人员本人 / 部门负责人 / 公司负责人
    
    注意：
    - 这是异步任务，会立即返回任务ID，可通过任务ID查询执行状态
    """
    if not user.is_superuser:
        return {
            "code": 403,
            "message": "权限不足，只有超级管理员可以触发此任务",
            "data": {}
        }
    try:
        from app.tasks.cron_jobs import generate_crm_daily_statistics
        from datetime import datetime, timedelta
        
        # 解析目标日期
        if target_date:
            try:
                parsed_date = datetime.strptime(target_date, '%Y-%m-%d').date()
            except ValueError:
                return {
                    "code": 400,
                    "message": "日期格式错误，请使用YYYY-MM-DD格式",
                    "data": {}
                }
        else:
            # 默认为昨天
            parsed_date = (datetime.now() - timedelta(days=1)).date()
        
        logger.info(f"用户 {user.id} 手动触发CRM日报统计任务，目标日期: {parsed_date}")
        
        # 如果用户指定了飞书推送设置，需要临时修改配置
        if enable_feishu_push is not None:
            logger.info(f"用户指定飞书推送设置: {enable_feishu_push}")
        
        valid_report_types = ["sales", "department", "company"]
        if report_type is not None and report_type not in valid_report_types:
            return {
                "code": 400,
                "message": f"无效的报告类型 report_type={report_type}，支持: {valid_report_types}，不传则默认为所有",
                "data": {},
            }

        # 触发异步任务，传递日期参数
        task = generate_crm_daily_statistics.delay(
            target_date_str=parsed_date.isoformat(),
            report_type=report_type,
        )
        
        return {
            "code": 0,
            "message": "CRM日报统计任务已触发",
            "data": {
                "task_id": task.id,
                "target_date": parsed_date.isoformat(),
                "report_type": report_type,
                "status": "PENDING",
                "description": f"已提交 {parsed_date} 的CRM日报统计任务到队列，任务ID: {task.id}"
            }
        }
        
    except Exception as e:
        logger.exception(f"触发CRM日报统计任务失败: {e}")
        return {
            "code": 500,
            "message": f"触发任务失败: {str(e)}",
            "data": {}
        }
        

@router.post("/crm/today-highlights/trigger-task")
def trigger_today_highlights_task(
    user: CurrentSuperuserDep,
    report_date: Optional[str] = Body(None, description="YYYY-MM-DD，不传则北京时间当天"),
    audience: Optional[str] = Body(
        None,
        description="company（CXO） / department（负责人） / sales（一线销售），不传则三边都推。定时任务里公司卡不走这一边",
    ),
):
    """手动触发今日重点。与日报任务无关，发卡逻辑与 notification/push 相同。"""
    if not user.is_superuser:
        return {"code": 403, "message": "权限不足，只有超级管理员可以触发此任务", "data": {}}
    valid_audiences = ["company", "department", "sales"]
    if audience is not None and audience not in valid_audiences:
        return {
            "code": 400,
            "message": f"无效的 audience={audience}，支持: {valid_audiences}，不传则三边都推",
            "data": {},
        }
    if report_date:
        try:
            datetime.strptime(report_date, "%Y-%m-%d")
        except ValueError:
            return {"code": 400, "message": "日期格式错误，请使用YYYY-MM-DD格式", "data": {}}
    try:
        from app.tasks.cron_jobs import push_crm_today_highlights

        task = push_crm_today_highlights.delay(
            report_date_str=report_date,
            audience=audience,
        )
        return {
            "code": 0,
            "message": "今日重点推送任务已触发",
            "data": {
                "task_id": task.id,
                "report_date": report_date,
                "audience": audience,
                "status": "PENDING",
            },
        }
    except Exception as e:
        logger.exception(f"触发今日重点推送任务失败: {e}")
        return {"code": 500, "message": f"触发任务失败: {str(e)}", "data": {}}


@router.post("/crm/daily-reports/send-department")
def send_department_daily_report(
    user: CurrentSuperuserDep,
    department_name: str = Body(..., embed=True, description="部门名称"),
    target_date: Optional[str] = Body(None, description="目标日期 YYYY-MM-DD，不传则昨天"),
):
    """
    仅对指定部门重新推送一次部门日报（同步执行，立即返回推送结果）。
    用于补发/重推单个部门，例如华东销售。
    """
    if not user.is_superuser:
        return {"code": 403, "message": "权限不足", "data": {}}
    from datetime import datetime, timedelta
    from app.services.crm_statistics_service import crm_statistics_service

    try:
        if target_date:
            try:
                parsed_date = datetime.strptime(target_date, "%Y-%m-%d").date()
            except ValueError:
                return {"code": 400, "message": "日期格式请使用 YYYY-MM-DD", "data": {}}
        else:
            parsed_date = (datetime.now() - timedelta(days=1)).date()

        with Session(engine) as session:
            result = crm_statistics_service.send_department_daily_report_for_department(
                session=session,
                target_date=parsed_date,
                department_name=department_name.strip(),
            )
        success = result.get("success", False)
        return {
            "code": 0 if success else 500,
            "message": "推送成功" if success else (result.get("message") or "推送失败"),
            "data": {
                "department_name": department_name.strip(),
                "target_date": parsed_date.isoformat(),
                "success": success,
                "recipients_count": result.get("recipients_count", 0),
                "success_count": result.get("success_count", 0),
            },
        }
    except Exception as e:
        logger.exception(f"推送部门日报失败: {e}")
        return {
            "code": 500,
            "message": str(e),
            "data": {},
        }


@router.post("/crm/weekly-reports/trigger-task")
def trigger_weekly_report_task(
    user: CurrentSuperuserDep,
    start_date: Optional[str] = Body(None, description="开始日期，格式YYYY-MM-DD，不传则默认为上周六"),
    end_date: Optional[str] = Body(None, description="结束日期，格式YYYY-MM-DD，不传则默认为本周五"),
    enable_feishu_push: Optional[bool] = Body(None, description="是否启用飞书推送，不传则使用系统配置"),
    report_type: Optional[str] = Body(None, description="报告类型，支持 'department'（部门周报）或 'company'（公司周报），不传则默认为所有")
):
    """
    手动触发CRM周报推送任务
    
    用于测试或手动执行周报推送功能，默认处理上一完整周六~周五的数据
    """
    if not user.is_superuser:
        return {
            "code": 403,
            "message": "权限不足，只有超级管理员可以触发此任务",
            "data": {}
        }

    try:
        from app.tasks.cron_jobs import generate_crm_weekly_report
        from datetime import datetime, timedelta
        
        # 解析日期范围
        if start_date and end_date:
            try:
                parsed_start_date = datetime.strptime(start_date, '%Y-%m-%d').date()
                parsed_end_date = datetime.strptime(end_date, '%Y-%m-%d').date()
            except ValueError:
                return {
                    "code": 400,
                    "message": "日期格式错误，请使用YYYY-MM-DD格式",
                    "data": {}
                }
        else:
            from app.services.crm_weekly_followup_service import resolve_weekly_followup_week_range

            today = datetime.now().date()
            parsed_start_date, parsed_end_date = resolve_weekly_followup_week_range(
                today, week_range_mode="completed"
            )
        
        logger.info(f"用户 {user.id} 手动触发CRM周报推送任务，日期范围: {parsed_start_date} 到 {parsed_end_date}")
        
        # 如果用户指定了飞书推送设置，需要临时修改配置
        if enable_feishu_push is not None:
            logger.info(f"用户指定飞书推送设置: {enable_feishu_push}")
        
        # 触发异步任务，传递日期参数
        task = generate_crm_weekly_report.delay(
            start_date_str=parsed_start_date.isoformat(),
            end_date_str=parsed_end_date.isoformat(),
            report_type=report_type
        )
        
        return {
            "code": 0,
            "message": "CRM周报推送任务已触发",
            "data": {
                "task_id": task.id,
                "start_date": parsed_start_date.isoformat(),
                "end_date": parsed_end_date.isoformat(),
                "status": "PENDING",
                "description": f"已提交 {parsed_start_date} 到 {parsed_end_date} 的CRM周报推送任务到队列，任务ID: {task.id}"
            }
        }
        
    except Exception as e:
        logger.exception(f"触发CRM周报推送任务失败: {e}")
        return {
            "code": 500,
            "message": f"触发任务失败: {str(e)}",
            "data": {}
        }


@router.post("/crm/writeback/trigger-task")
def trigger_crm_writeback_task(
    user: CurrentSuperuserDep,
    start_date: Optional[str] = Body(
        None,
        description="开始日期 YYYY-MM-DD；与 end_date 成对。都不传则按 CRM_WRITEBACK_FREQUENCY 自动计算",
    ),
    end_date: Optional[str] = Body(
        None,
        description="结束日期 YYYY-MM-DD；与 start_date 成对",
    ),
    start_datetime: Optional[str] = Body(
        None,
        description=(
            "开始时间（任意窗口口径）。支持 ISO8601（含时区/Z）或无时区的 "
            "`YYYY-MM-DD HH:MM:SS`（按 CRM_WRITEBACK_TIMEZONE）。"
            "须与 end_datetime 成对，且不能与 start_date/end_date 同时传"
        ),
    ),
    end_datetime: Optional[str] = Body(
        None,
        description="结束时间，格式与 start_datetime 相同",
    ),
    writeback_mode: Optional[str] = Body(
        None,
        description="拜访回写模式：CBG / APAC / OLM / CHAITIN / WEBEYE / FENBEITONG / LIEPIN / WYWJ / ZHIPU / ZHIKETONG 等；不传则用 CRM_WRITEBACK_DEFAULT_MODE。二者均为空时无法触发；未实现该模式的拜访回写时任务成功结束且 writeback_count=0。",
    ),
):
    """
    手动触发CRM拜访记录回写任务。

    时间范围：
    - start_date + end_date：日历天口径
    - start_datetime + end_datetime：任意时刻窗口
    - 都不传：按 ``CRM_WRITEBACK_FREQUENCY`` 自动计算
      （weekly / daily / interval；interval 扫最近 LOOKBACK 分钟）
    """
    if not user.is_superuser:
        return {
            "code": 403,
            "message": "权限不足，只有超级管理员可以触发此任务",
            "data": {},
        }

    try:
        from app.tasks.cron_jobs import crm_visit_records_writeback
        from app.services.writeback_window import parse_datetime_in_writeback_tz

        date_pair = bool(start_date and end_date)
        date_partial = bool(start_date or end_date) and not date_pair
        dt_pair = bool(start_datetime and end_datetime)
        dt_partial = bool(start_datetime or end_datetime) and not dt_pair

        if date_partial:
            return {
                "code": 400,
                "message": "开始日期和结束日期必须同时提供，或都不提供以使用配置自动计算",
                "data": {},
            }
        if dt_partial:
            return {
                "code": 400,
                "message": "开始时间与结束时间必须同时提供，或都不提供",
                "data": {},
            }
        if date_pair and (start_datetime or end_datetime):
            return {
                "code": 400,
                "message": "不能同时指定日期范围（start_date/end_date）与时间窗口（start_datetime/end_datetime）",
                "data": {},
            }

        parsed_start_date = None
        parsed_end_date = None
        normalized_start_dt: Optional[str] = None
        normalized_end_dt: Optional[str] = None

        if date_pair:
            try:
                parsed_start_date = datetime.strptime(start_date, "%Y-%m-%d").date()
                parsed_end_date = datetime.strptime(end_date, "%Y-%m-%d").date()
                if parsed_start_date > parsed_end_date:
                    return {
                        "code": 400,
                        "message": "开始日期不能晚于结束日期",
                        "data": {},
                    }
            except ValueError:
                return {
                    "code": 400,
                    "message": "日期格式错误，请使用YYYY-MM-DD格式",
                    "data": {},
                }

        if dt_pair:
            try:
                s_loc = parse_datetime_in_writeback_tz(start_datetime)
                e_loc = parse_datetime_in_writeback_tz(end_datetime)
            except ValueError:
                return {
                    "code": 400,
                    "message": "日期时间格式错误，请使用 ISO8601 或 YYYY-MM-DD HH:MM:SS（无时区则按 CRM_WRITEBACK_TIMEZONE）",
                    "data": {},
                }
            if s_loc > e_loc:
                return {
                    "code": 400,
                    "message": "开始时间不能晚于结束时间",
                    "data": {},
                }
            normalized_start_dt = s_loc.isoformat()
            normalized_end_dt = e_loc.isoformat()

        if writeback_mode is None:
            dm = settings.CRM_WRITEBACK_DEFAULT_MODE
            writeback_mode = dm.value if dm is not None else None
        if writeback_mode is None:
            return {
                "code": 400,
                "message": "未配置 CRM_WRITEBACK_DEFAULT_MODE，请在环境变量中设置或在请求中传入 writeback_mode",
                "data": {},
            }

        valid_modes = [mode.value for mode in WritebackMode]
        if writeback_mode not in valid_modes:
            return {
                "code": 400,
                "message": f"无效的回写模式，支持的模式: {valid_modes}",
                "data": {},
            }

        if date_pair:
            range_desc = f"{parsed_start_date.isoformat()} 到 {parsed_end_date.isoformat()}（日历天）"
            task = crm_visit_records_writeback.delay(
                start_date_str=parsed_start_date.isoformat(),
                end_date_str=parsed_end_date.isoformat(),
                writeback_mode=writeback_mode,
            )
        elif dt_pair:
            range_desc = f"{normalized_start_dt} 到 {normalized_end_dt}（时间窗口）"
            task = crm_visit_records_writeback.delay(
                start_datetime_str=start_datetime.strip(),
                end_datetime_str=end_datetime.strip(),
                writeback_mode=writeback_mode,
            )
        else:
            range_desc = (
                f"按配置自动计算（FREQUENCY={settings.CRM_WRITEBACK_FREQUENCY.value}）"
            )
            task = crm_visit_records_writeback.delay(writeback_mode=writeback_mode)

        logger.info(
            "用户 %s 手动触发CRM拜访记录回写任务，范围: %s，回写模式: %s",
            user.id,
            range_desc,
            writeback_mode,
        )

        return {
            "code": 0,
            "message": "CRM拜访记录回写任务已触发",
            "data": {
                "task_id": task.id,
                "start_date": parsed_start_date.isoformat() if parsed_start_date else None,
                "end_date": parsed_end_date.isoformat() if parsed_end_date else None,
                "start_datetime": normalized_start_dt,
                "end_datetime": normalized_end_dt,
                "writeback_mode": writeback_mode,
                "status": "PENDING",
                "description": (
                    f"已提交 {range_desc} 的CRM拜访记录回写任务到队列，"
                    f"回写模式: {writeback_mode}，任务ID: {task.id}"
                ),
            },
        }

    except Exception as e:
        logger.exception(f"触发CRM拜访记录回写任务失败: {e}")
        return {
            "code": 500,
            "message": f"触发任务失败: {str(e)}",
            "data": {},
        }




@router.post("/crm/writeback/by-ids")
def trigger_crm_writeback_by_ids(
    user: CurrentSuperuserDep,
    visit_record_ids: List[int] = Body(..., description="拜访记录ID列表"),
    writeback_mode: Optional[str] = Body(
        None,
        description="拜访回写模式：CBG / APAC / OLM / CHAITIN / WEBEYE / FENBEITONG / LIEPIN / WYWJ / ZHIPU / ZHIKETONG 等；不传则用 CRM_WRITEBACK_DEFAULT_MODE。二者均为空时无法执行。",
    )
):
    """
    根据指定拜访记录ID进行CRM回写
    
    工作流程：
    1. 根据ID列表查询拜访记录
    2. 验证记录是否存在
    3. 根据回写模式选择处理方式
    4. 调用相应的API进行回写
    """
    if not user.is_superuser:
        return {
            "code": 403,
            "message": "权限不足，只有超级管理员可以触发此任务",
            "data": {}
        }

    try:
        from app.services.crm_writeback_service import crm_writeback_service
        
        logger.info(f"用户 {user.id} 手动触发指定ID的CRM拜访记录回写任务，记录ID: {visit_record_ids}，回写模式: {writeback_mode}")
        
        # 如果没有指定回写模式，使用配置中的默认值
        if writeback_mode is None:
            dm = settings.CRM_WRITEBACK_DEFAULT_MODE
            writeback_mode = dm.value if dm is not None else None
        if writeback_mode is None:
            return {
                "code": 400,
                "message": "未配置 CRM_WRITEBACK_DEFAULT_MODE，请在环境变量中设置或在请求中传入 writeback_mode",
                "data": {},
            }

        # 验证回写模式参数
        valid_modes = [mode.value for mode in WritebackMode]
        if writeback_mode not in valid_modes:
            return {
                "code": 400,
                "message": f"无效的回写模式，支持的模式: {valid_modes}",
                "data": {}
            }
        
        # 执行回写（包含查询逻辑）
        with Session(engine) as session:
            result = crm_writeback_service.writeback_visit_records_by_ids(
                session=session,
                visit_record_ids=visit_record_ids,
                writeback_mode=writeback_mode
            )
            
            # 根据回写结果确定响应状态
            if result.get("success", False):
                if result.get("missing_ids"):
                    # 部分记录未找到
                    return {
                        "code": 0,
                        "message": f"CRM拜访记录回写任务执行完成，但部分记录未找到",
                        "data": {
                            "writeback_mode": writeback_mode,
                            "result": result
                        }
                    }
                else:
                    # 全部成功
                    return {
                        "code": 0,
                        "message": "CRM拜访记录回写任务执行完成",
                        "data": {
                            "writeback_mode": writeback_mode,
                            "result": result
                        }
                    }
            else:
                # 回写失败
                return {
                    "code": 500,
                    "message": result.get("message", "回写失败"),
                    "data": {
                        "writeback_mode": writeback_mode,
                        "result": result
                    }
                }
        
    except Exception as e:
        logger.exception(f"执行指定ID的CRM拜访记录回写任务失败: {e}")
        return {
            "code": 500,
            "message": f"执行回写任务失败: {str(e)}",
            "data": {}
        }


@router.get("/crm/task-status/{task_id}")
def get_any_task_status(
    task_id: str,
    user: CurrentSuperuserDep,
):
    """
    通用：根据task_id查询任意Celery任务状态（统一入口）
    """
    if not user.is_superuser:
        return {
            "code": 403,
            "message": "权限不足，只有超级管理员可以查询此任务",
            "data": {}
        }
    try:
        return _get_celery_task_status_response(task_id)
    except Exception as e:
        logger.exception(f"查询任务状态失败: {e}")
        return {
            "code": 500,
            "message": f"查询任务状态失败: {str(e)}",
            "data": {}
        }


@router.post("/crm/weekly-followup/trigger")
def trigger_weekly_followup_summary_task(
    db_session: SessionDep,
    user: CurrentSuperuserDep,
    payload: WeeklyFollowupTriggerTaskIn = Body(default=WeeklyFollowupTriggerTaskIn()),
) -> WeeklyFollowupTriggerTaskOut:
    """
    人工触发“周跟进总结”生成任务（异步，返回 task_id）。
    - 仅超级管理员可触发
    - start_date/end_date 可不传；不传时任务内部按默认口径计算（上周六-本周五，北京时间）
    - department_id 可选；指定时仅生成该部门（含其子部门负责人跟进）的部门级总结
    """
    if not user.is_superuser:
        raise HTTPException(status_code=403, detail="权限不足：仅超级管理员可触发该任务")

    start_date = payload.start_date
    end_date = payload.end_date
    if (start_date is None) != (end_date is None):
        raise HTTPException(status_code=400, detail="start_date/end_date 需要同时传或同时不传")

    department_id = (payload.department_id or "").strip() or None
    if department_id:
        dept_name = department_mirror_repo.get_department_name_by_id(db_session, department_id)
        if not dept_name:
            raise HTTPException(status_code=400, detail=f"部门不存在: {department_id}")

    scopes = (payload.scopes or "").strip() or None
    if department_id:
        if scopes and scopes.lower() == "company":
            raise HTTPException(
                status_code=400,
                detail="指定 department_id 时不能仅生成公司级总结（scopes=company）",
            )
        scopes = scopes or "department"
    else:
        scopes = scopes or "all"

    # 延迟导入，避免路由模块加载时引入 Celery task 依赖
    from app.tasks.cron_jobs import generate_crm_weekly_followup_summary

    logger.info(
        "用户 %s 手动触发周跟进总结生成任务 start=%s end=%s scopes=%s department_id=%s",
        getattr(user, "id", ""),
        start_date,
        end_date,
        scopes,
        department_id,
    )
    task = generate_crm_weekly_followup_summary.delay(
        start_date_str=start_date.isoformat() if start_date else None,
        end_date_str=end_date.isoformat() if end_date else None,
        scopes=scopes,
        department_id=department_id,
    )
    return WeeklyFollowupTriggerTaskOut(
        task_id=task.id,
        start_date=start_date,
        end_date=end_date,
        department_id=department_id,
        scopes=scopes,
        status="PENDING",
    )


@router.post("/crm/weekly-followup/leader-engagement/trigger")
def trigger_weekly_followup_leader_engagement_report_task(
    user: CurrentSuperuserDep,
    payload: WeeklyFollowupTriggerTaskIn = Body(default=WeeklyFollowupTriggerTaskIn()),
) -> WeeklyFollowupTriggerTaskOut:
    """
    人工触发“周跟进总结 leader 阅读/互动统计推送”任务（异步，返回 task_id）。
    - 仅超级管理员可触发
    - start_date/end_date 可不传；不传时任务内部按默认口径计算（上周六-本周五，北京时间）
    """
    if not user.is_superuser:
        raise HTTPException(status_code=403, detail="权限不足：仅超级管理员可触发该任务")

    start_date = payload.start_date
    end_date = payload.end_date
    if (start_date is None) != (end_date is None):
        raise HTTPException(status_code=400, detail="start_date/end_date 需要同时传或同时不传")

    # 延迟导入，避免路由模块加载时引入 Celery task 依赖
    from app.tasks.cron_jobs import send_crm_weekly_followup_leader_engagement_report

    logger.info(
        "用户 %s 手动触发周跟进 leader 参与度统计推送任务 start=%s end=%s",
        getattr(user, "id", ""),
        start_date,
        end_date,
    )
    task = send_crm_weekly_followup_leader_engagement_report.delay(
        week_start_str=start_date.isoformat() if start_date else None,
        week_end_str=end_date.isoformat() if end_date else None,
    )
    return WeeklyFollowupTriggerTaskOut(
        task_id=task.id,
        start_date=start_date,
        end_date=end_date,
        status="PENDING",
    )


@router.post("/crm/document-qa/trigger")
def trigger_document_qa_extract_task(
    db_session: SessionDep,
    user: CurrentSuperuserDep,
    payload: DocumentQATriggerTaskIn,
) -> DocumentQATriggerTaskOut:
    """
    人工触发“文档问答对抽取”任务（异步，返回 task_id）。
    - 仅超级管理员可触发
    """
    if not user.is_superuser:
        raise HTTPException(status_code=403, detail="权限不足：仅超级管理员可触发该任务")

    document_content = db_session.get(DocumentContent, payload.document_content_id)
    if document_content is None:
        raise HTTPException(status_code=404, detail="文档内容不存在")

    # 延迟导入，避免路由模块加载时引入 Celery task 依赖
    from app.tasks.document_qa import extract_and_save_document_qa

    logger.info(
        "用户 %s 手动触发文档问答对抽取任务 document_content_id=%s",
        getattr(user, "id", ""),
        payload.document_content_id,
    )
    task = extract_and_save_document_qa.delay(
        document_content_id=payload.document_content_id,
    )
    return DocumentQATriggerTaskOut(
        task_id=task.id,
        document_content_id=payload.document_content_id,
        status="PENDING",
    )