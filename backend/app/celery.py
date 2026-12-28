import logging

from celery import Celery
from celery.schedules import crontab
from celery.signals import worker_process_init
from app.core.config import settings
from app.services.writeback_window import parse_crontab_fields

logger = logging.getLogger(__name__)


app = Celery(
    settings.PROJECT_NAME,
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
)

app.conf.update(
    timezone='Asia/Shanghai',
    enable_utc=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    # 配合 task_acks_late=True，避免单个 worker 预取多条长耗时任务导致队头阻塞
    worker_prefetch_multiplier=1,
    # Redis visibility_timeout 必须大于所有任务的 time_limit（最长文档索引 6000s），避免长任务未 ack 被重复投递
    broker_transport_options={
        "visibility_timeout": max(
            settings.CELERY_DOCUMENT_INDEX_TASK_TIME_LIMIT,
            settings.CELERY_HEAVY_TASK_TIME_LIMIT,
        )
        + 600,
    },
    # Worker 内存回收与任务超时
    worker_max_memory_per_child=settings.CELERY_MAX_MEMORY_PER_CHILD or None,
    worker_max_tasks_per_child=settings.CELERY_MAX_TASKS_PER_CHILD or None,
    task_soft_time_limit=settings.CELERY_TASK_SOFT_TIME_LIMIT,
    task_time_limit=settings.CELERY_TASK_TIME_LIMIT,
    result_expires=settings.CELERY_RESULT_EXPIRES,
    imports=("app.tasks.cron_jobs", "app.tasks.review_index"),
    # 配置队列路由
    task_routes=[
        # {"app.tasks.evaluate.*": {"queue": "evaluation"}},
        {"app.tasks.cron_jobs.generate_crm_daily_statistics": {"queue": "cron"}},
        {"app.tasks.cron_jobs.push_crm_today_highlights": {"queue": "cron"}},
        {"app.tasks.cron_jobs.generate_crm_weekly_report": {"queue": "cron"}},
        {"app.tasks.cron_jobs.generate_crm_weekly_followup_summary": {"queue": "cron"}},
        {"app.tasks.cron_jobs.send_crm_weekly_followup_leader_engagement_report": {"queue": "cron"}},
        {"app.tasks.cron_jobs.crm_visit_records_writeback": {"queue": "cron"}},
        # Metrics 固化：单独队列，避免与 cron 任务抢资源
        {"app.tasks.cron_jobs.rebuild_crm_visit_metrics": {"queue": "metrics"}},
        {"app.tasks.cron_jobs.purge_notification_deliveries": {"queue": "cron"}},
        {"app.tasks.cron_jobs.crm_weekly_plan_tick": {"queue": "cron"}},
        {"app.tasks.cron_jobs.crm_weekly_plan_open": {"queue": "cron"}},
        {"app.tasks.cron_jobs.crm_weekly_plan_remind": {"queue": "cron"}},
        {"app.tasks.cron_jobs.crm_weekly_plan_lock": {"queue": "cron"}},
        {"app.tasks.cron_jobs.crm_weekly_plan_preview_report": {"queue": "cron"}},
        {"app.tasks.cron_jobs.crm_weekly_plan_report": {"queue": "cron"}},
        {"app.tasks.cron_jobs.crm_weekly_plan_preview_push": {"queue": "cron"}},
        {"app.tasks.cron_jobs.crm_weekly_plan_report_push": {"queue": "cron"}},
        {"app.tasks.cron_jobs.crm_weekly_plan_ai": {"queue": "llm"}},
        {"app.tasks.document_qa.*": {"queue": "llm"}},
        {"app.tasks.dingtalk_transcribe.*": {"queue": "llm"}},
        {"app.tasks.link_visit_enrichment.*": {"queue": "llm"}},
        {"*": {"queue": "default"}},
    ],
    broker_connection_retry_on_startup=True,
)

app.autodiscover_tasks(["app"])


@worker_process_init.connect
def _dispose_db_engines_on_worker_init(**kwargs) -> None:
    """prefork 子进程启动后释放继承自父进程的连接池，避免多进程共享 DB socket。"""
    from app.core.db import engine, engine_transactional

    engine.dispose()
    engine_transactional.dispose()

# CRM 实体知识图谱/向量同步已停用，不再注册 create_crm_daily_datasource。
if settings.CRM_DAILY_TASK_ENABLED:
    logger.info(
        "CRM_DAILY_TASK_ENABLED is set, but CRM entity indexing is disabled; "
        "create_crm_daily_datasource is not scheduled"
    )

if not hasattr(app.conf, 'beat_schedule') or app.conf.beat_schedule is None:
    app.conf.beat_schedule = {}


def _build_crontab(cron_expr: str | None, default: crontab) -> crontab:
    """将 5 段 crontab 字符串解析为 Celery crontab；非法时回退 default。"""
    fields = parse_crontab_fields(cron_expr or "")
    if fields:
        minute, hour, day_of_month, month_of_year, day_of_week = fields
        return crontab(
            minute=minute,
            hour=hour,
            day_of_month=day_of_month,
            month_of_year=month_of_year,
            day_of_week=day_of_week,
        )
    return default


# 飞书多维表格拜访记录回写（sync_bitable_visit_records）已下线，本仓库不再提供。

# CRM日报统计任务
if settings.CRM_DAILY_REPORT_ENABLED:
    app.conf.beat_schedule['generate_crm_daily_report'] = {
        'task': 'app.tasks.cron_jobs.generate_crm_daily_statistics',
        'schedule': _build_crontab(settings.CRM_DAILY_REPORT_CRON, crontab(hour=8, minute=30)),
    }

# 今日重点，与日报任务分开调度
if settings.CRM_TODAY_HIGHLIGHTS_ENABLED:
    app.conf.beat_schedule["push_crm_today_highlights"] = {
        "task": "app.tasks.cron_jobs.push_crm_today_highlights",
        "schedule": _build_crontab(settings.CRM_TODAY_HIGHLIGHTS_CRON, crontab(hour=8, minute=0)),
        "kwargs": {"audiences": ["department", "sales"]},
    }

# 公司卡单独调度，不跟上面的团队卡、一线卡
if settings.CRM_COMPANY_TODAY_HIGHLIGHTS_ENABLED:
    app.conf.beat_schedule["push_crm_company_today_highlights"] = {
        "task": "app.tasks.cron_jobs.push_crm_today_highlights",
        "schedule": _build_crontab(
            settings.CRM_COMPANY_TODAY_HIGHLIGHTS_CRON,
            crontab(hour=8, minute=0, day_of_week="1,3,5"),
        ),
        "kwargs": {"audience": "company"},
    }

# CRM周报推送任务
if settings.CRM_WEEKLY_REPORT_ENABLED:
    app.conf.beat_schedule['generate_crm_weekly_report'] = {
        'task': 'app.tasks.cron_jobs.generate_crm_weekly_report',
        'schedule': _build_crontab(
            settings.CRM_WEEKLY_REPORT_CRON,
            crontab(hour=11, minute=0, day_of_week=0),
        ),
    }

# CRM周跟进总结：周六部门 + 周六公司（上一完整周六~周五周）
if settings.CRM_WEEKLY_FOLLOWUP_ENABLED:
    app.conf.beat_schedule['generate_crm_weekly_followup_summary_department'] = {
        'task': 'app.tasks.cron_jobs.generate_crm_weekly_followup_summary',
        'schedule': _build_crontab(
            settings.CRM_WEEKLY_FOLLOWUP_CRON,
            crontab(hour=7, minute=30, day_of_week=6),
        ),
        'kwargs': {
            'scopes': 'department',
            'week_range_mode': 'completed',
        },
    }
    app.conf.beat_schedule['generate_crm_weekly_followup_summary_company'] = {
        'task': 'app.tasks.cron_jobs.generate_crm_weekly_followup_summary',
        'schedule': _build_crontab(
            settings.CRM_WEEKLY_FOLLOWUP_COMPANY_CRON,
            crontab(hour=9, minute=30, day_of_week=6),
        ),
        'kwargs': {
            'scopes': 'company',
            'week_range_mode': 'completed',
        },
    }

# CRM周跟进总结 leader 已阅/评论统计（周一 9:00）
if settings.CRM_WEEKLY_FOLLOWUP_ENGAGEMENT_ENABLED:
    app.conf.beat_schedule["send_crm_weekly_followup_leader_engagement_report"] = {
        "task": "app.tasks.cron_jobs.send_crm_weekly_followup_leader_engagement_report",
        "schedule": _build_crontab(
            settings.CRM_WEEKLY_FOLLOWUP_ENGAGEMENT_CRON,
            crontab(hour=9, minute=0, day_of_week=1),
        ),
    }

# CRM拜访记录回写任务（仅当配置了默认拜访回写模式时注册 Beat）
# 调度仅认合法 5 段 CRM_WRITEBACK_CRON；窗口策略由 CRM_WRITEBACK_FREQUENCY 决定
if settings.CRM_WRITEBACK_DEFAULT_MODE is not None:
    cron_fields = parse_crontab_fields(settings.CRM_WRITEBACK_CRON)
    if cron_fields is None:
        logger.error(
            "CRM_WRITEBACK_DEFAULT_MODE=%s 已配置，但 CRM_WRITEBACK_CRON=%r 不是合法 5 段 cron，"
            "跳过注册拜访记录回写 Beat（FREQUENCY=%s 仅影响数据窗口，不回退默认调度）",
            settings.CRM_WRITEBACK_DEFAULT_MODE.value,
            settings.CRM_WRITEBACK_CRON,
            settings.CRM_WRITEBACK_FREQUENCY.value,
        )
    else:
        minute, hour, day_of_month, month_of_year, day_of_week = cron_fields
        app.conf.beat_schedule["crm_visit_records_writeback"] = {
            "task": "app.tasks.cron_jobs.crm_visit_records_writeback",
            "schedule": crontab(
                minute=minute,
                hour=hour,
                day_of_month=day_of_month,
                month_of_year=month_of_year,
                day_of_week=day_of_week,
            ),
        }

# CRM拜访指标固化任务（每小时，默认整点）
if settings.CRM_VISIT_METRICS_ENABLED:
    app.conf.beat_schedule["rebuild_crm_visit_metrics"] = {
        "task": "app.tasks.cron_jobs.rebuild_crm_visit_metrics",
        "schedule": _build_crontab(settings.CRM_VISIT_METRICS_CRON, crontab(minute=0)),
    }

# 推送发送记录清理（默认每天 03:30，保留 180 天）
if settings.NOTIFICATION_DELIVERIES_RETENTION_DAYS > 0:
    app.conf.beat_schedule["purge_notification_deliveries"] = {
        "task": "app.tasks.cron_jobs.purge_notification_deliveries",
        "schedule": _build_crontab(
            settings.NOTIFICATION_DELIVERIES_PURGE_CRON,
            crontab(hour=3, minute=30),
        ),
    }

# 销售周计划 tick：仅注册一个 5 分钟扫表任务，时间点由 crm_weekly_plan_config 决定
if settings.SALES_WEEKLY_PLAN_ENABLED:
    app.conf.beat_schedule["crm_weekly_plan_tick"] = {
        "task": "app.tasks.cron_jobs.crm_weekly_plan_tick",
        "schedule": _build_crontab(settings.SALES_WEEKLY_PLAN_TICK_CRON, crontab(minute="*/5")),
    }
