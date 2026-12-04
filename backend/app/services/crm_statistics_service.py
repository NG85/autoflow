"""
CRM统计服务
用于从现有的统计表中读取和处理销售人员的日报和周报数据
"""

from typing import Any, Dict, Iterable, List, Optional, Tuple
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, text
from sqlmodel import Session, select
from app.models.crm_account_opportunity_assessment import CRMAccountOpportunityAssessment
from app.models.crm_department_daily_summary import CRMDepartmentDailySummary
import logging
from app.services.platform_notification_service import platform_notification_service

from app.models.crm_sales_visit_records import CRMSalesVisitRecord
from app.services.oauth_service import oauth_client
from app.core.config import CRMDailyReportVisitDateField, settings
from app.services.feishu_billing_facade import (
    BillingScenario,
    report_billing_usage,
)
from app.utils.crm_followup_object import (
    FOLLOWUP_OBJECT_TYPE_END_CUSTOMER,
    FOLLOWUP_OBJECT_TYPE_LEAD,
    FOLLOWUP_OBJECT_TYPE_PARTNER,
    resolve_followup_object_from_record,
)

logger = logging.getLogger(__name__)


class CRMStatisticsService:
    """CRM统计服务类 - 直接从现有统计表查询数据，支持日报和周报统计"""
    
    def __init__(self):
        pass

    def _resolve_recorder_departments(
        self,
        session: Session,
        recorder_ids: Iterable[str],
    ) -> Dict[str, str]:
        """按 user_department_relation 解析 recorder(user_id) → 部门名称。

        - 主匹配：relation.user_id == recorder_id（拜访记录 recorder_id 即系统 user_id）。
        - 补充：relation 中 user_id 为空、仅有 crm_user_id 的行，改用 recorder 的 crm_user_id 匹配；
          crm_user_id 仅经 user_profiles 作 user_id→crm_user_id 的 ID 桥接，部门口径仍取自 relation。
        - relation 只有 department_id，经 department_mirror 映射为部门名称，与部门日报按名称聚合对齐。
        """
        from app.repositories.department_mirror import department_mirror_repo
        from app.repositories.user_department_relation import (
            user_department_relation_repo,
        )
        from app.repositories.user_profile import user_profile_repo

        ids = [str(x).strip() for x in (recorder_ids or []) if x and str(x).strip()]
        if not ids:
            return {}

        # 1) 按 user_id 匹配 relation → department_id
        dept_id_by_recorder: Dict[str, str] = dict(
            user_department_relation_repo.get_primary_department_by_user_ids(session, ids)
        )

        # 2) 未命中者（relation.user_id 为空）：经 profiles 取 crm_user_id，再按 crm_user_id 匹配 relation
        unresolved = [rid for rid in ids if rid not in dept_id_by_recorder]
        if unresolved:
            uuids: List[UUID] = []
            for rid in unresolved:
                try:
                    uuids.append(UUID(rid))
                except (ValueError, TypeError):
                    continue
            crm_by_recorder: Dict[str, str] = {}
            if uuids:
                for profile in user_profile_repo.get_by_user_ids(session, uuids):
                    if profile.user_id and profile.crm_user_id:
                        crm_by_recorder[str(profile.user_id)] = str(profile.crm_user_id)
            if crm_by_recorder:
                dept_id_by_crm = (
                    user_department_relation_repo.get_primary_department_by_crm_user_ids(
                        session, list(set(crm_by_recorder.values()))
                    )
                )
                for rid, crm in crm_by_recorder.items():
                    dept_id = dept_id_by_crm.get(crm)
                    if dept_id:
                        dept_id_by_recorder[rid] = dept_id

        # 3) department_id → 部门名称
        dept_ids = list({did for did in dept_id_by_recorder.values() if did})
        name_by_dept_id = department_mirror_repo.get_department_names_by_ids(session, dept_ids)

        return {
            rid: (name_by_dept_id.get(did) or "")
            for rid, did in dept_id_by_recorder.items()
        }

    def _daily_report_visit_date_predicates(self, target_date: date) -> Optional[List[Any]]:
        """日报拜访日期筛选条件，口径由 CRM_DAILY_REPORT_VISIT_DATE_FIELD 决定（个人/团队/公司共用）。

        last_modified_time 存 UTC：将北京统计日转为当日 00:00:00~23:59:59 的 UTC 闭区间。
        转换失败返回 None。
        """
        date_field = settings.CRM_DAILY_REPORT_VISIT_DATE_FIELD
        if date_field == CRMDailyReportVisitDateField.LAST_MODIFIED_TIME:
            from app.utils.date_utils import convert_beijing_date_to_utc_range

            utc_start = convert_beijing_date_to_utc_range(target_date.isoformat(), is_start=True)
            utc_end = convert_beijing_date_to_utc_range(target_date.isoformat(), is_start=False)
            if utc_start is None or utc_end is None:
                return None
            logger.info(
                "日报按 last_modified_time 统计，北京日 %s 对应 UTC [%s, %s]",
                target_date,
                utc_start,
                utc_end,
            )
            return [
                CRMSalesVisitRecord.last_modified_time >= utc_start,
                CRMSalesVisitRecord.last_modified_time <= utc_end,
            ]

        logger.info("日报按 visit_communication_date 统计，统计日 %s", target_date)
        return [CRMSalesVisitRecord.visit_communication_date == target_date]

    def get_sales_daily_statistics(self, session: Session, target_date: date) -> List[Dict]:
        """
        获取指定日期的销售日报明细和统计数据。

        通过查询统计日拜访记录，按销售分组统计跟进对象：
        - 日期口径由 CRM_DAILY_REPORT_VISIT_DATE_FIELD 决定（跟进日期或最后修改时间）。
        - last_modified_time 为 UTC，按 target_date 对应的北京自然日折算区间；recorder_id 须非空。
        - 优先使用 followup_object_type/id/name；缺失时回退旧 account_id / partner_id。
        - 客户：统计总数，并区分首次/多次（同一客户当天只要有一次首次即计入首次）。
        - 合作伙伴 / 线索：只统计去重总数，不区分首次/多次。
        - 有关联商机的拜访额外计入商机列表；无商机客户单独输出，供评估查询分开计数。

        Args:
            session: 数据库会话
            target_date: 北京时间统计日（日历日）

        Returns:
            List[Dict]: 统计结果列表，每个元素包含：
                - recorder: 销售姓名
                - department: 所在团队
                - end_customer_total_follow_up: 跟进客户总数（按客户ID去重）
                - end_customer_total_first_visit: 首次拜访客户总数
                - end_customer_total_multi_visit: 多次跟进客户总数
                - partner_total_follow_up: 跟进合作伙伴总数（按合作伙伴ID去重，不区分首次/多次）
                - lead_total_follow_up: 跟进线索总数（按线索ID去重，不区分首次/多次）
                - opportunities: 去重商机列表
                - accounts_without_opportunity: 无商机关联的去重客户列表
                - partners: 去重合作伙伴列表（partner_id / partner_name）
                - leads: 去重线索列表（lead_id / lead_name）
        """
        logger.info(f"开始获取 {target_date} 的销售日报统计数据")

        date_predicates = self._daily_report_visit_date_predicates(target_date)
        if date_predicates is None:
            logger.error("无法构建 %s 的销售日报日期筛选条件，跳过统计", target_date)
            return []

        # 查询指定日期的拜访记录 - 仅选择后续统计所需的字段，减少无用列以提高查询效率
        query = select(
            CRMSalesVisitRecord.id,
            CRMSalesVisitRecord.record_id,
            CRMSalesVisitRecord.recorder,
            CRMSalesVisitRecord.recorder_id,
            CRMSalesVisitRecord.account_id,
            CRMSalesVisitRecord.account_name,
            CRMSalesVisitRecord.opportunity_id,
            CRMSalesVisitRecord.opportunity_name,
            CRMSalesVisitRecord.partner_id,
            CRMSalesVisitRecord.partner_name,
            CRMSalesVisitRecord.followup_object_type,
            CRMSalesVisitRecord.followup_object_id,
            CRMSalesVisitRecord.followup_object_name,
            CRMSalesVisitRecord.visit_communication_date,
            CRMSalesVisitRecord.is_first_visit,
        ).where(
            *date_predicates,
            CRMSalesVisitRecord.recorder_id.isnot(None)
        )
            
        visit_records = session.exec(query).all()
        
        if not visit_records:
            logger.info(f"{target_date} 没有找到任何拜访记录")
            return []
        
        logger.info(f"找到 {len(visit_records)} 条 {target_date} 的拜访记录")
        
        # recorder(user_id) → 部门名称：按 user_department_relation 解析（不再取 user_profiles.department）
        department_by_recorder = self._resolve_recorder_departments(
            session,
            {str(record.recorder_id) for record in visit_records if record.recorder_id},
        )

        # 按销售分组，收集每个销售拜访的客户、合作伙伴、线索和商机
        sales_dict: Dict[str, Dict[str, Any]] = {}
        
        for record in visit_records:
            recorder_id = str(record.recorder_id)
            recorder_name = record.recorder or ""
            department = department_by_recorder.get(recorder_id, "")
            
            # 初始化销售信息
            if recorder_id not in sales_dict:
                sales_dict[recorder_id] = {
                    'recorder_id': recorder_id,
                    'recorder': recorder_name,
                    'department': department,
                    'account_visit_status': {},      # {account_id: {'has_first': bool, 'has_non_first': bool}}
                    'partner_ids': set(),            # 合作伙伴ID集合（用于去重统计总数）
                    'lead_ids': set(),               # 线索ID集合（用于去重统计总数）
                    'partner_names': {},             # {partner_id: partner_name}
                    'lead_names': {},                # {lead_id: lead_name}
                    'account_has_opportunity': {},   # {account_id: bool}
                    'account_names': {},             # {account_id: account_name}
                    'opportunity_map': {},           # {opportunity_id: {'opportunity_id', 'opportunity_name'}}
                }
            
            is_first_visit = bool(record.is_first_visit)
            sales_info = sales_dict[recorder_id]
            
            followup_object = resolve_followup_object_from_record(record)
            if not followup_object:
                continue

            object_type = (followup_object.object_type or "").strip().lower()
            object_id = (followup_object.object_id or "").strip()
            object_name = (followup_object.object_name or "").strip()
            if not object_id:
                continue

            # 兼容原口径：无论对象类型，只要有关联商机都先计入商机维度；
            # “仅跟进对象（无商机）”后续再按对象类型走各自统计分支。
            if record.opportunity_id:
                opp_id = record.opportunity_id
                if opp_id not in sales_info['opportunity_map']:
                    sales_info['opportunity_map'][opp_id] = {
                        'opportunity_id': opp_id,
                        'opportunity_name': record.opportunity_name or "",
                    }

            if object_type == FOLLOWUP_OBJECT_TYPE_END_CUSTOMER:
                if object_id not in sales_info['account_names']:
                    sales_info['account_names'][object_id] = object_name

                has_opp_map = sales_info['account_has_opportunity']
                has_opp_map[object_id] = has_opp_map.get(object_id, False) or bool(record.opportunity_id)

                account_status = sales_info['account_visit_status'].setdefault(
                    object_id, {'has_first': False, 'has_non_first': False}
                )
                if is_first_visit:
                    account_status['has_first'] = True
                else:
                    account_status['has_non_first'] = True

                continue

            if object_type == FOLLOWUP_OBJECT_TYPE_PARTNER:
                if object_id not in sales_info['partner_names']:
                    sales_info['partner_names'][object_id] = object_name
                sales_info['partner_ids'].add(object_id)
                continue

            if object_type == FOLLOWUP_OBJECT_TYPE_LEAD:
                if object_id not in sales_info['lead_names']:
                    sales_info['lead_names'][object_id] = object_name
                sales_info['lead_ids'].add(object_id)
        
        # 转换为列表格式，并根据业务规则汇总统计：
        # 客户：同一客户当天多次拜访，只要有一次标记为首次，即计入首次；否则计入多次跟进。
        # 合作伙伴 / 线索：仅按对象 ID 去重统计总数。
        statistics_results: List[Dict[str, Any]] = []
        for recorder_id, sales_info in sales_dict.items():
            account_visit_status = sales_info['account_visit_status']
            partner_ids = sales_info['partner_ids']
            lead_ids = sales_info['lead_ids']
            account_has_opportunity = sales_info['account_has_opportunity']
            account_names = sales_info['account_names']
            
            # 客户维度统计
            first_visit_account_count = 0
            multi_visit_account_count = 0
            for account_id, status in account_visit_status.items():
                if status['has_first']:
                    first_visit_account_count += 1
                elif status['has_non_first']:
                    multi_visit_account_count += 1

            # 去重后的商机列表（在循环过程中已累计到 opportunity_map 中）
            opportunities = list(sales_info['opportunity_map'].values())
            
            # 无任何商机关联的去重客户列表（当日该销售仅以客户维度跟进的客户）
            accounts_without_opportunity: List[Dict[str, Any]] = []
            for account_id, has_opp in account_has_opportunity.items():
                if not has_opp:
                    accounts_without_opportunity.append({
                        'account_id': account_id,
                        'account_name': account_names.get(account_id, ""),
                    })
            
            # 合作伙伴列表（当日该销售跟进过的合作伙伴）
            partners: List[Dict[str, Any]] = []
            partner_names = sales_info['partner_names']
            for partner_id in partner_ids:
                partners.append({
                    'partner_id': partner_id,
                    'partner_name': partner_names.get(partner_id, ""),
                })

            leads: List[Dict[str, Any]] = []
            lead_names = sales_info['lead_names']
            for lead_id in lead_ids:
                leads.append({
                    'lead_id': lead_id,
                    'lead_name': lead_names.get(lead_id, ""),
                })
            
            result = {
                'recorder_id': sales_info['recorder_id'],
                'recorder': sales_info['recorder'],
                'department': sales_info['department'],
                # 客户维度
                'end_customer_total_follow_up': len(account_visit_status),   # 跟进客户总数（按客户ID去重）
                'end_customer_total_first_visit': first_visit_account_count,  # 首次拜访客户总数
                'end_customer_total_multi_visit': multi_visit_account_count,  # 多次跟进客户总数
                # 合作伙伴维度（只统计总数，不区分首次/多次）
                'partner_total_follow_up': len(partner_ids),                 # 跟进合作伙伴总数（按合作伙伴ID去重）
                # 线索维度（只统计总数，不区分首次/多次）
                'lead_total_follow_up': len(lead_ids),
                # 其他统计
                'opportunities': opportunities,
                'accounts_without_opportunity': accounts_without_opportunity,
                'partners': partners,  # 合作伙伴列表
                'leads': leads,        # 线索列表
            }
            statistics_results.append(result)
        
        # 汇总日志输出公司级别的统计概览（可选）
        total_first_accounts = sum(r['end_customer_total_first_visit'] for r in statistics_results)
        total_multi_accounts = sum(r['end_customer_total_multi_visit'] for r in statistics_results)
        total_partners = sum(r['partner_total_follow_up'] for r in statistics_results)
        total_leads = sum(r['lead_total_follow_up'] for r in statistics_results)
        
        logger.info(f"找到 {len(statistics_results)} 个销售")
        logger.info(f"统计：首次拜访客户 {total_first_accounts} 个，多次跟进客户 {total_multi_accounts} 个")
        logger.info(f"统计：跟进合作伙伴 {total_partners} 个")
        logger.info(f"统计：跟进线索 {total_leads} 个")
        
        return statistics_results

    _TODO_STATUS_COMPLETED = "COMPLETED"
    _TODO_STATUS_CANCELLED = "CANCELLED"

    @classmethod
    def _format_crm_todo_for_daily_card(cls, row: Any) -> Dict[str, str]:
        mapping = dict(row._mapping) if hasattr(row, "_mapping") else dict(row)
        return {
            "account_name": str(mapping.get("account_name") or ""),
            "opportunity_name": str(mapping.get("opportunity_name") or ""),
            "task_title": str(mapping.get("title") or ""),
        }

    def _query_crm_todos_due_on_date(
        self,
        session: Session,
        *,
        owner_id: str,
        due_date: date,
        completed_only: Optional[bool],
    ) -> List[Dict[str, str]]:
        """查询指定销售、预计完成日为 due_date 的 crm_todos（按 completed_only 过滤完成状态）。"""
        from app.utils.date_utils import convert_beijing_date_to_utc_range

        if not owner_id:
            return []

        utc_start = convert_beijing_date_to_utc_range(due_date.isoformat(), is_start=True)
        utc_end = convert_beijing_date_to_utc_range(due_date.isoformat(), is_start=False)
        if utc_start is None or utc_end is None:
            return []

        status_clause = ""
        params: Dict[str, Any] = {
            "owner_id": str(owner_id),
            "range_start": utc_start,
            "range_end": utc_end,
        }
        if completed_only is True:
            status_clause = "AND ai_status = :completed_status"
            params["completed_status"] = self._TODO_STATUS_COMPLETED
        elif completed_only is False:
            status_clause = (
                "AND ai_status IS NOT NULL "
                "AND ai_status <> :completed_status "
                "AND ai_status <> :cancelled_status"
            )
            params["completed_status"] = self._TODO_STATUS_COMPLETED
            params["cancelled_status"] = self._TODO_STATUS_CANCELLED

        sql = text(
            f"""
            SELECT
                account_name,
                opportunity_name,
                title
            FROM crm_todos
            WHERE (owner_name IS NOT NULL OR owner_id IS NOT NULL)
                AND data_source IS NOT NULL
                AND due_date IS NOT NULL
                AND is_deleted = 0
                AND owner_id = :owner_id
                AND due_date >= :range_start
                AND due_date <= :range_end
                {status_clause}
            ORDER BY due_date ASC, title ASC
            """
        )
        rows = session.exec(sql, params=params).all()
        return [self._format_crm_todo_for_daily_card(r) for r in rows]

    def get_sales_daily_todo_task_stats(
        self,
        session: Session,
        *,
        assignee_id: str,
        stat_date: date,
        incomplete_due_date: date,
    ) -> Dict[str, Any]:
        """
        销售个人日报：统计日 crm_todos 任务分组。

        - completed_*：预计完成日在 stat_date 且已完成
        - overdued_*：预计完成日在 stat_date 且未完成（不含已取消）
        - incomplete_*：预计完成日在 incomplete_due_date（通常为日报任务执行日）且未完成
        """
        completed_tasks = self._query_crm_todos_due_on_date(
            session,
            owner_id=assignee_id,
            due_date=stat_date,
            completed_only=True,
        )
        overdued_tasks = self._query_crm_todos_due_on_date(
            session,
            owner_id=assignee_id,
            due_date=stat_date,
            completed_only=False,
        )
        incomplete_tasks = self._query_crm_todos_due_on_date(
            session,
            owner_id=assignee_id,
            due_date=incomplete_due_date,
            completed_only=False,
        )
        return {
            "completed_tasks": completed_tasks,
            "completed_task_count": len(completed_tasks),
            "overdued_tasks": overdued_tasks,
            "overdued_task_count": len(overdued_tasks),
            "incomplete_tasks": incomplete_tasks,
            "incomplete_tasks_count": len(incomplete_tasks),
        }

    @classmethod
    def _empty_department_todo_task_stats(cls) -> Dict[str, Any]:
        return {
            "completed_tasks_count": "0",
            "overdued_tasks_count": "0",
            "tasks_by_owner": [],
        }

    def _register_department_owner(
        self,
        people: Dict[str, str],
        alias_to_canonical: Dict[str, str],
        *,
        display_name: str,
        user_id: Optional[str] = None,
        crm_user_id: Optional[str] = None,
    ) -> None:
        """登记部门成员：canonical 优先 user_id（与个人日报 recorder_id / crm_todos 对齐）。"""
        ids = [
            str(user_id or "").strip(),
            str(crm_user_id or "").strip(),
        ]
        ids = [i for i in ids if i]
        if not ids:
            return
        canonical = str(user_id or crm_user_id or "").strip()
        label = (display_name or "").strip() or canonical
        people[canonical] = label
        for oid in ids:
            alias_to_canonical[oid] = canonical

    def _exclude_inactive_department_owners(
        self,
        session: Session,
        people: Dict[str, str],
        alias_to_canonical: Dict[str, str],
    ) -> Tuple[Dict[str, str], Dict[str, str]]:
        """去掉停用账号。仅用于任务按人拆解；拜访/跟进等统计不走这里，保持全量。"""
        if not people:
            return people, alias_to_canonical

        from app.repositories.user_profile import UserProfileRepo

        lookup_ids = list(dict.fromkeys([*people.keys(), *alias_to_canonical.keys()]))
        inactive_ids = UserProfileRepo().get_inactive_owner_ids(session, lookup_ids)
        if not inactive_ids:
            return people, alias_to_canonical

        inactive_canonical = {
            alias_to_canonical.get(owner_id, owner_id) for owner_id in inactive_ids
        }
        people = {
            owner_id: name
            for owner_id, name in people.items()
            if owner_id not in inactive_canonical
        }
        alias_to_canonical = {
            alias: canonical
            for alias, canonical in alias_to_canonical.items()
            if canonical in people
        }
        return people, alias_to_canonical

    def _resolve_department_owners_for_todo_stats(
        self,
        session: Session,
        department_name: str,
        *,
        stat_date: Optional[date] = None,
    ) -> Tuple[Dict[str, str], Dict[str, str]]:
        """
        解析部门成员，仅供团队日报任务按人拆解（tasks_by_owner）。

        停用账号（user_profiles.is_active=false）不进入任务明细。
        拜访/跟进等统计不使用本方法，仍按全量记录聚合，与账号是否停用无关。

        Returns:
            (canonical_id -> display_name, alias_owner_id -> canonical_id)
        """
        from app.models.user_department_relation import UserDepartmentRelation
        from app.repositories.department_mirror import department_mirror_repo
        from app.repositories.user_profile import UserProfileRepo

        name = (department_name or "").strip()
        people: Dict[str, str] = {}
        alias_to_canonical: Dict[str, str] = {}
        if not name:
            return people, alias_to_canonical

        # W6：团队统计口径优先按 OAuth org_scope（部门负责人汇报链）确定基础人群；
        # 关闭开关或解析失败/为空时回退按部门成员表展开。无论走哪条基础人群，最后都并入
        # 统计日 sales_stats 中该部门的拜访记录人，避免有拜访但不在名册者被漏统计。
        oauth_owners = None
        if settings.REPORT_OAUTH_SCOPE_ENABLED:
            try:
                from app.permissions.report_scope_service import report_scope_service

                oauth_owners = report_scope_service.resolve_team_owners(session, name)
            except Exception:
                logger.exception(
                    "report team scope via OAuth failed, fallback to department members, department=%s",
                    name,
                )
                oauth_owners = None

        if oauth_owners is not None:
            people, alias_to_canonical = oauth_owners
        else:
            dept_ids = department_mirror_repo.get_department_ids_by_name(session, name)
            if dept_ids:
                rows = session.exec(
                    select(
                        UserDepartmentRelation.crm_user_id,
                        UserDepartmentRelation.user_name,
                        UserDepartmentRelation.user_id,
                    ).where(
                        UserDepartmentRelation.department_id.in_(dept_ids),
                        UserDepartmentRelation.is_active == True,  # noqa: E712
                        UserDepartmentRelation.crm_user_id.is_not(None),
                    )
                ).all()
                for crm_user_id, user_name, user_id in rows:
                    self._register_department_owner(
                        people,
                        alias_to_canonical,
                        display_name=str(user_name or ""),
                        user_id=str(user_id) if user_id else None,
                        crm_user_id=str(crm_user_id) if crm_user_id else None,
                    )

            for profile in UserProfileRepo().get_department_members(session, name):
                self._register_department_owner(
                    people,
                    alias_to_canonical,
                    display_name=str(profile.name or ""),
                    user_id=str(profile.user_id) if profile.user_id else None,
                    crm_user_id=str(profile.crm_user_id) if profile.crm_user_id else None,
                )

        # 兜底：并入统计日 sales_stats 中归属本部门、但上面基础名册未覆盖的 recorder。
        # 即便 sales_stats 的部门也来自 user_department_relation，此步仍非冗余：
        #   1) OAuth 命中时基础名册来自「负责人 OAuth 汇报链」，与 relation 主部门是两套来源，
        #      汇报链外但 relation 主部门归本部门的人只能在此补入；
        #   2) sales_stats 用主部门且不过滤 is_active/crm_user_id，而回退名册的 relation 查询要求
        #      is_active=True 且 crm_user_id 非空——主部门行停用/缺 crm_id 的 recorder 仅在此补入。
        # 按 canonical 聚合，重复并入不会重复计数。请勿因“看似同源”而删除。
        if stat_date is not None:
            cache_key = f"crm_sales_daily_stats:{stat_date.isoformat()}"
            sales_stats = session.info.get(cache_key)
            if sales_stats is None:
                sales_stats = self.get_sales_daily_statistics(session, stat_date)
                session.info[cache_key] = sales_stats
            for sales in sales_stats:
                if (sales.get("department") or "").strip() != name:
                    continue
                recorder_id = str(sales.get("recorder_id") or "").strip()
                if not recorder_id:
                    continue
                self._register_department_owner(
                    people,
                    alias_to_canonical,
                    display_name=str(sales.get("recorder") or ""),
                    user_id=recorder_id,
                )

        # 只从任务明细里去掉停用账号。sales_stats 在此仅作「有拜访的人补进任务名册」，
        # 不改拜访统计本身；拜访仍由 get_sales_daily_statistics / 部门汇总表全量计算。
        return self._exclude_inactive_department_owners(session, people, alias_to_canonical)

    @staticmethod
    def _aggregate_todo_counts_by_canonical_owner(
        counts_by_owner_id: Dict[str, Dict[str, int]],
        alias_to_canonical: Dict[str, str],
        people: Dict[str, str],
    ) -> Dict[str, Dict[str, int]]:
        aggregated: Dict[str, Dict[str, int]] = {
            canonical: {"completed": 0, "overdued": 0} for canonical in people
        }
        for owner_id, counts in counts_by_owner_id.items():
            canonical = alias_to_canonical.get(owner_id, owner_id)
            if canonical not in aggregated:
                continue
            aggregated[canonical]["completed"] += int(counts.get("completed", 0))
            aggregated[canonical]["overdued"] += int(counts.get("overdued", 0))
        return aggregated

    def _query_todo_counts_by_owners_on_date(
        self,
        session: Session,
        owner_ids: List[str],
        due_date: date,
    ) -> Dict[str, Dict[str, int]]:
        """按 owner_id 汇总指定日预计完成任务的已完成/逾期数量。"""
        from app.utils.date_utils import convert_beijing_date_to_utc_range

        if not owner_ids:
            return {}

        utc_start = convert_beijing_date_to_utc_range(due_date.isoformat(), is_start=True)
        utc_end = convert_beijing_date_to_utc_range(due_date.isoformat(), is_start=False)
        if utc_start is None or utc_end is None:
            return {}

        placeholders = ", ".join(f":owner_{i}" for i in range(len(owner_ids)))
        params: Dict[str, Any] = {
            "range_start": utc_start,
            "range_end": utc_end,
            "completed_status": self._TODO_STATUS_COMPLETED,
            "cancelled_status": self._TODO_STATUS_CANCELLED,
        }
        for i, owner_id in enumerate(owner_ids):
            params[f"owner_{i}"] = owner_id

        sql = text(
            f"""
            SELECT
                owner_id,
                SUM(CASE WHEN ai_status = :completed_status THEN 1 ELSE 0 END) AS completed_cnt,
                SUM(
                    CASE
                        WHEN ai_status IS NOT NULL
                            AND ai_status <> :completed_status
                            AND ai_status <> :cancelled_status
                        THEN 1 ELSE 0
                    END
                ) AS overdued_cnt
            FROM crm_todos
            WHERE (owner_name IS NOT NULL OR owner_id IS NOT NULL)
                AND data_source IS NOT NULL
                AND due_date IS NOT NULL
                AND is_deleted = 0
                AND owner_id IN ({placeholders})
                AND due_date >= :range_start
                AND due_date <= :range_end
            GROUP BY owner_id
            """
        )
        rows = session.exec(sql, params=params).all()
        result: Dict[str, Dict[str, int]] = {}
        for row in rows:
            mapping = dict(row._mapping) if hasattr(row, "_mapping") else dict(row)
            owner_id = str(mapping.get("owner_id") or "").strip()
            if not owner_id:
                continue
            result[owner_id] = {
                "completed": int(mapping.get("completed_cnt") or 0),
                "overdued": int(mapping.get("overdued_cnt") or 0),
            }
        return result

    def get_department_daily_todo_task_stats(
        self,
        session: Session,
        *,
        department_name: str,
        stat_date: date,
    ) -> Dict[str, Any]:
        """
        团队日报：统计日部门内 crm_todos 任务汇总。

        - completed_tasks_count / overdued_tasks_count：团队合计（字符串，供卡片模板）
        - tasks_by_owner：按有效账号成员拆解（owner_name、completed_tasks_count、overdued_tasks_count），按已完成数量降序
        - 停用账号不进入任务明细与任务合计；拜访/跟进等统计不在本方法，保持全量
        """
        people, alias_to_canonical = self._resolve_department_owners_for_todo_stats(
            session,
            department_name,
            stat_date=stat_date,
        )
        if not people:
            return self._empty_department_todo_task_stats()

        counts_by_owner = self._aggregate_todo_counts_by_canonical_owner(
            self._query_todo_counts_by_owners_on_date(
                session,
                list(alias_to_canonical.keys()),
                stat_date,
            ),
            alias_to_canonical,
            people,
        )

        tasks_by_owner: List[Dict[str, str]] = []
        team_completed = 0
        team_overdued = 0
        for owner_id, owner_name in sorted(
            people.items(),
            key=lambda item: (
                -int(counts_by_owner.get(item[0], {}).get("completed", 0)),
                item[1],
            ),
        ):
            counts = counts_by_owner.get(owner_id, {})
            completed = int(counts.get("completed", 0))
            overdued = int(counts.get("overdued", 0))
            team_completed += completed
            team_overdued += overdued
            tasks_by_owner.append(
                {
                    "owner_name": owner_name,
                    "completed_tasks_count": str(completed),
                    "overdued_tasks_count": str(overdued),
                }
            )

        return {
            "completed_tasks_count": str(team_completed),
            "overdued_tasks_count": str(team_overdued),
            "tasks_by_owner": tasks_by_owner,
        }

    def _enrich_department_report_with_todo_stats(
        self,
        session: Session,
        department_report: Dict[str, Any],
        *,
        stat_date: date,
    ) -> Dict[str, Any]:
        """只补充任务字段。拜访红黄绿、跟进方式等已在部门汇总/拜访查询中全量统计，此处不按停用账号过滤。"""
        department_name = (department_report.get("department_name") or "").strip()
        if not department_name:
            department_report.update(self._empty_department_todo_task_stats())
            return department_report
        todo_stats = self.get_department_daily_todo_task_stats(
            session,
            department_name=department_name,
            stat_date=stat_date,
        )
        department_report.update(todo_stats)
        return department_report

    _VISIT_METHOD_UNSPECIFIED = "未填写"

    @classmethod
    def _normalize_visit_method_label(cls, method: Optional[str]) -> str:
        label = (method or "").strip()
        return label or cls._VISIT_METHOD_UNSPECIFIED

    @classmethod
    def _format_visit_methods_text(cls, counts: Dict[str, int]) -> str:
        """
        将跟进方式计数字典格式化为卡片文案。
        排序：按方式名称升序；「未填写」固定在最后。
        无跟进时返回「当日无跟进记录。」。
        示例：线上会议：3        饭局聚会：2        未填写：1
        """
        if not counts:
            return "当日无跟进记录。"
        named_items = sorted(
            ((name, int(cnt or 0)) for name, cnt in counts.items() if name != cls._VISIT_METHOD_UNSPECIFIED),
            key=lambda item: item[0],
        )
        if cls._VISIT_METHOD_UNSPECIFIED in counts:
            named_items.append(
                (cls._VISIT_METHOD_UNSPECIFIED, int(counts[cls._VISIT_METHOD_UNSPECIFIED] or 0))
            )
        text = "        ".join(f"{name}：{cnt}" for name, cnt in named_items if cnt > 0)
        return text or "当日无跟进记录。"

    def _load_visit_method_counts_by_department(
        self,
        session: Session,
        target_date: date,
        department_names: Optional[List[str]] = None,
    ) -> Dict[str, Dict[str, int]]:
        """
        按部门实时统计指定日各跟进方式的拜访记录条数。
        部门归属取 recorder_department_name 快照；空方式归为「未填写」。
        日期口径与个人/公司日报共用 CRM_DAILY_REPORT_VISIT_DATE_FIELD。
        """
        date_predicates = self._daily_report_visit_date_predicates(target_date)
        if date_predicates is None:
            return {}

        query = (
            select(
                CRMSalesVisitRecord.recorder_department_name,
                CRMSalesVisitRecord.visit_communication_method,
                func.count().label("cnt"),
            )
            .where(*date_predicates)
            .group_by(
                CRMSalesVisitRecord.recorder_department_name,
                CRMSalesVisitRecord.visit_communication_method,
            )
        )
        if department_names:
            query = query.where(
                CRMSalesVisitRecord.recorder_department_name.in_(department_names)
            )

        result: Dict[str, Dict[str, int]] = {}
        for dept_name, method, cnt in session.exec(query).all():
            department = (dept_name or "").strip()
            if not department:
                continue
            method_label = self._normalize_visit_method_label(method)
            dept_counts = result.setdefault(department, {})
            dept_counts[method_label] = dept_counts.get(method_label, 0) + int(cnt or 0)
        return result

    def _load_company_visit_method_counts(
        self,
        session: Session,
        target_date: date,
    ) -> Dict[str, int]:
        """公司级：指定日全量拜访记录按跟进方式计条数；空方式归为「未填写」。
        日期口径与个人/团队日报共用 CRM_DAILY_REPORT_VISIT_DATE_FIELD。
        """
        date_predicates = self._daily_report_visit_date_predicates(target_date)
        if date_predicates is None:
            return {}

        query = (
            select(
                CRMSalesVisitRecord.visit_communication_method,
                func.count().label("cnt"),
            )
            .where(*date_predicates)
            .group_by(CRMSalesVisitRecord.visit_communication_method)
        )
        result: Dict[str, int] = {}
        for method, cnt in session.exec(query).all():
            method_label = self._normalize_visit_method_label(method)
            result[method_label] = result.get(method_label, 0) + int(cnt or 0)
        return result

    def _enrich_report_with_visit_methods(
        self,
        session: Session,
        report: Dict[str, Any],
        *,
        target_date: date,
        department_name: Optional[str] = None,
        method_counts_by_department: Optional[Dict[str, Dict[str, int]]] = None,
    ) -> Dict[str, Any]:
        """为团队/公司日报卡片补充 visit_methods 文案。"""
        if department_name is not None:
            dept = (department_name or "").strip()
            if method_counts_by_department is not None:
                counts = method_counts_by_department.get(dept, {})
            else:
                counts = self._load_visit_method_counts_by_department(
                    session, target_date, department_names=[dept] if dept else None
                ).get(dept, {})
        else:
            counts = self._load_company_visit_method_counts(session, target_date)
        report["visit_methods"] = self._format_visit_methods_text(counts)
        return report

    @staticmethod
    def _build_department_daily_page_urls(
        *,
        department_name: str,
        stat_date: date,
        exec_date: Optional[date] = None,
    ) -> Dict[str, str]:
        """团队日报：跟进列表页与任务列表页链接（统计日～执行日）。"""
        from app.utils.date_utils import beijing_today_date
        from app.utils.push_page_urls import build_task_list_page_url, build_visit_list_page_url

        if exec_date is None:
            exec_date = beijing_today_date()

        stat_date_str = stat_date.isoformat()
        exec_date_str = exec_date.isoformat()
        dept = (department_name or "").strip()

        visit_detail_page = build_visit_list_page_url(
            start_date=stat_date_str,
            end_date=stat_date_str,
            department_name=dept or None,
        )
        task_detail_page = build_task_list_page_url(
            department_name=dept or None,
            due_date__gte=stat_date_str,
            due_date__lte=exec_date_str,
        )

        return {
            "visit_detail_page": visit_detail_page,
            "task_detail_page": task_detail_page,
        }

    def get_sales_complete_daily_report(
        self,
        session: Session,
        target_date: date,
        *,
        incomplete_due_date: Optional[date] = None,
    ) -> List[Dict]:
        """
        获取完整的销售个人日报数据，包括：
        1. 每个销售的拜访统计（来自 get_sales_daily_statistics：客户/伙伴/线索 + 商机）
        2. 基于去重商机、无商机客户、合作伙伴、线索列表，从评估表获取红黄绿评估详情
        3. 统计日个人任务统计（crm_todos：已完成 / 逾期 / 待完成）

        Args:
            session: 数据库会话
            target_date: 北京时间统计日（拜访日期口径见 CRM_DAILY_REPORT_VISIT_DATE_FIELD；已完成/逾期任务按预计完成日）
            incomplete_due_date: 待完成任务预计完成日，默认北京时间当日（日报定时任务执行日）

        Returns:
            List[Dict]: 完整的销售个人日报数据列表（含 lead_total_follow_up、lead 红黄绿计数等）
        """
        from app.utils.date_utils import beijing_today_date

        if incomplete_due_date is None:
            incomplete_due_date = beijing_today_date()

        logger.info(
            "开始获取 %s 的完整销售个人日报数据（待完成任务预计完成日=%s）",
            target_date,
            incomplete_due_date,
        )
        
        # 1. 获取指定日期的销售拜访统计数据
        statistics_records = self.get_sales_daily_statistics(session, target_date)
        
        if not statistics_records:
            logger.info(f"{target_date} 没有找到销售个人日报数据")
            return []
        
        # 2. 为每个销售获取评估详情（商机 / 无商机客户 / 伙伴 / 线索）
        complete_reports: List[Dict[str, Any]] = []
        
        from app.core.config import settings
        for stats in statistics_records:
            opportunities = stats.get('opportunities', []) or []
            accounts_without_opportunity = stats.get('accounts_without_opportunity', []) or []
            partners = stats.get('partners', []) or []
            leads = stats.get('leads', []) or []
            
            # 基于去重后的商机、无商机客户、合作伙伴、线索列表查询评估详情
            assessment_details = self._get_opportunity_assessments_for_sales(
                session=session,
                target_date=target_date,
                opportunities=opportunities,
                accounts_without_opportunity=accounts_without_opportunity,
                partners=partners,
                leads=leads,
            )
            
            from app.utils.push_page_urls import build_task_list_page_url, build_visit_list_page_url

            recorder_name = str(stats.get("recorder") or "").strip()
            base_visit_url = build_visit_list_page_url(
                start_date=target_date.isoformat(),
                end_date=target_date.isoformat(),
                recorder=recorder_name or None,
            )
            
            # for assessment in assessment_details['first']:
            #     # assessment['sales_name'] = recorder_name
            #     # assessment['department_name'] = ""
            #     if assessment.get("opportunity_name"):
            #         assessment['account_visit_details'] = (
            #             f"{base_visit_url}"
            #             f"&account_name={assessment['account_name']}"
            #             f"&opportunity_name={assessment['opportunity_name']}"
            #         )
            #     else:
            #         assessment['account_visit_details'] = (
            #             f"{base_visit_url}"
            #             f"&account_name={assessment['account_name']}"
            #         )
            # for assessment in assessment_details['multi']:
            #     # assessment['sales_name'] = recorder_name
            #     # assessment['department_name'] = ""
            #     if assessment.get("opportunity_name"):
            #         assessment['account_visit_details'] = (
            #             f"{base_visit_url}"
            #             f"&account_name={assessment['account_name']}"
            #             f"&opportunity_name={assessment['opportunity_name']}"
            #         )
            #     else:
            #         assessment['account_visit_details'] = (
            #             f"{base_visit_url}"
            #             f"&account_name={assessment['account_name']}"
            #         )

            stat_date_str = target_date.isoformat()
            exec_date_str = incomplete_due_date.isoformat()
            task_detail_page = build_task_list_page_url(
                owner_name=recorder_name or None,
                due_date__gte=stat_date_str,
                due_date__lte=exec_date_str,
            )

            # 对评估明细按红黄绿灯分组后排序（团队名称-销售名称）
            sorted_red_assessments = self._sort_assessments(assessment_details['red'])
            sorted_yellow_assessments = self._sort_assessments(assessment_details['yellow'])
            sorted_green_assessments = self._sort_assessments(assessment_details['green'])
            
            # 移除用于排序的临时字段
            for assessment in (
                sorted_red_assessments
                + sorted_yellow_assessments
                + sorted_green_assessments
            ):
                assessment.pop('assessment_flag_raw', None)
            
            # 获取评估统计：客户按首次/多次，合作伙伴/线索仅红黄绿总数
            statistics = assessment_details.get('statistics', {
                "first": {"red": 0, "yellow": 0, "green": 0},
                "multi": {"red": 0, "yellow": 0, "green": 0},
                "partner": {"red": 0, "yellow": 0, "green": 0},
                "lead": {"red": 0, "yellow": 0, "green": 0},
            })
            
            # 添加新的统计字段（stats已包含部分统计数据）
            stats_with_assessment: Dict[str, Any] = {
                **stats,  # 包含部分统计数据
                'report_date': target_date,
                'first_visit_red_count': statistics.get('first', {}).get('red', 0),
                'first_visit_yellow_count': statistics.get('first', {}).get('yellow', 0),
                'first_visit_green_count': statistics.get('first', {}).get('green', 0),
                'multi_visit_red_count': statistics.get('multi', {}).get('red', 0),
                'multi_visit_yellow_count': statistics.get('multi', {}).get('yellow', 0),
                'multi_visit_green_count': statistics.get('multi', {}).get('green', 0),
                'partner_red_count': statistics.get('partner', {}).get('red', 0),
                'partner_yellow_count': statistics.get('partner', {}).get('yellow', 0),
                'partner_green_count': statistics.get('partner', {}).get('green', 0),
                'lead_red_count': statistics.get('lead', {}).get('red', 0),
                'lead_yellow_count': statistics.get('lead', {}).get('yellow', 0),
                'lead_green_count': statistics.get('lead', {}).get('green', 0),
            }
            todo_task_stats = self.get_sales_daily_todo_task_stats(
                session,
                assignee_id=str(stats.get("recorder_id") or ""),
                stat_date=target_date,
                incomplete_due_date=incomplete_due_date,
            )

            complete_report = {
                **stats_with_assessment,  # 包含所有统计数据（包括首次和多次拜访的红黄绿灯统计）
                **todo_task_stats,
                'red_assessment': sorted_red_assessments,
                'yellow_assessment': sorted_yellow_assessments,
                'green_assessment': sorted_green_assessments,
                'visit_detail_page': base_visit_url,
                'task_detail_page': task_detail_page,
            }
            
            complete_reports.append(complete_report)
            
            logger.info(
                f"销售 {stats['recorder']} 的完整日报数据已组装，"
                f"所在团队 {stats['department']}，"
                f"红灯评估明细 {len(assessment_details['red'])} 个，"
                f"黄灯评估明细 {len(assessment_details['yellow'])} 个，"
                f"绿灯评估明细 {len(assessment_details['green'])} 个，"
                f"任务：已完成 {todo_task_stats['completed_task_count']}，"
                f"逾期 {todo_task_stats['overdued_task_count']}，"
                f"待完成 {todo_task_stats['incomplete_tasks_count']}"
            )
        
        return complete_reports
    
    def _get_opportunity_assessments_for_sales(
        self,
        session: Session,
        target_date: date,
        opportunities: List[Dict[str, Any]],
        accounts_without_opportunity: List[Dict[str, Any]],
        partners: List[Dict[str, Any]] = None,
        leads: List[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        基于去重的商机、无商机客户、合作伙伴、线索列表，从客户商机评估表获取评估详情。

        评估数据划分为：
        - red/yellow/green: 按评估 flag 分组的评估详情列表（客户 / 合作伙伴 / 线索）
        - statistics: 统计数据字典，包含：
            - first: 首次拜访的红黄绿灯数量（仅客户）
            - multi: 多次跟进的红黄绿灯数量（仅客户）
            - partner: 合作伙伴的红黄绿灯数量（不区分首次/多次）
            - lead: 线索的红黄绿灯数量（不区分首次/多次）
        """
        # 收集目标商机ID、无商机客户ID、合作伙伴ID、线索ID
        opportunity_ids = {
            item.get("opportunity_id")
            for item in opportunities
            if item.get("opportunity_id")
        }
        account_ids_without_opp = {
            item.get("account_id")
            for item in accounts_without_opportunity
            if item.get("account_id")
        }
        partner_ids = {
            item.get("partner_id")
            for item in (partners or [])
            if item.get("partner_id")
        }
        lead_ids = {
            item.get("lead_id")
            for item in (leads or [])
            if item.get("lead_id")
        }

        if not opportunity_ids and not account_ids_without_opp and not partner_ids and not lead_ids:
            # 没有任何目标，直接返回空结果
            return {
                "red": [],
                "yellow": [],
                "green": [],
                "statistics": {
                    "first": {"red": 0, "yellow": 0, "green": 0},
                    "multi": {"red": 0, "yellow": 0, "green": 0},
                    "partner": {"red": 0, "yellow": 0, "green": 0},
                    "lead": {"red": 0, "yellow": 0, "green": 0},
                },
            }
        
        # 查询匹配的评估记录（表由上游按与 CRM_DAILY_REPORT_VISIT_DATE_FIELD 相同口径写入）：
        # 1. assessment_date == target_date
        # 2. 商机类型：
        #    - opportunity_id 在去重商机列表中
        # 3. 客户类型：
        #    - opportunity_id 为空 且 account_id 在无商机客户列表中
        #    - customer_type == 'end_customer'
        # 4. 合作伙伴类型：
        #    - opportunity_id 为空 且 account_id 在合作伙伴列表中
        #    - customer_type == 'partner'
        # 5. 线索类型：
        #    - opportunity_id 为空 且 account_id 在线索列表中
        #    - customer_type == 'lead'
        all_records: List[CRMAccountOpportunityAssessment] = []
        
        # 查询商机类型的评估记录
        if opportunity_ids:
            query_opps = select(CRMAccountOpportunityAssessment).where(
                CRMAccountOpportunityAssessment.assessment_date == target_date,
                CRMAccountOpportunityAssessment.opportunity_id.in_(opportunity_ids),
            )
            all_records.extend(session.exec(query_opps).all())
        
        # 查询客户的评估记录
        if account_ids_without_opp:
            query_accounts = select(CRMAccountOpportunityAssessment).where(
                CRMAccountOpportunityAssessment.assessment_date == target_date,
                CRMAccountOpportunityAssessment.opportunity_id.is_(None),
                CRMAccountOpportunityAssessment.account_id.in_(account_ids_without_opp),
                CRMAccountOpportunityAssessment.customer_type == 'end_customer',
            )
            all_records.extend(session.exec(query_accounts).all())
        
        # 查询合作伙伴类型的评估记录
        if partner_ids:
            query_partners = select(CRMAccountOpportunityAssessment).where(
                CRMAccountOpportunityAssessment.assessment_date == target_date,
                CRMAccountOpportunityAssessment.opportunity_id.is_(None),
                CRMAccountOpportunityAssessment.account_id.in_(partner_ids),
                CRMAccountOpportunityAssessment.customer_type == 'partner',
            )
            all_records.extend(session.exec(query_partners).all())

        if lead_ids:
            query_leads = select(CRMAccountOpportunityAssessment).where(
                CRMAccountOpportunityAssessment.assessment_date == target_date,
                CRMAccountOpportunityAssessment.opportunity_id.is_(None),
                CRMAccountOpportunityAssessment.account_id.in_(lead_ids),
                CRMAccountOpportunityAssessment.customer_type == 'lead',
            )
            all_records.extend(session.exec(query_leads).all())
        
        if not all_records:
            return {
                "red": [],
                "yellow": [],
                "green": [],
                "statistics": {
                    "first": {"red": 0, "yellow": 0, "green": 0},
                    "multi": {"red": 0, "yellow": 0, "green": 0},
                    "partner": {"red": 0, "yellow": 0, "green": 0},
                    "lead": {"red": 0, "yellow": 0, "green": 0},
                },
            }
        
        # 统计与分组逻辑：
        # 1. 客户：按首次/多次分别统计（都包含绿灯）
        # 2. 合作伙伴 / 线索：不区分首次/多次，统一统计（都包含绿灯）
        # 3. 明细列表：按评估 flag（红/黄/绿）分组
        first_stats = {"red": 0, "yellow": 0, "green": 0}
        multi_stats = {"red": 0, "yellow": 0, "green": 0}
        partner_stats = {"red": 0, "yellow": 0, "green": 0}
        lead_stats = {"red": 0, "yellow": 0, "green": 0}
        red_assessments: List[Dict[str, Any]] = []
        yellow_assessments: List[Dict[str, Any]] = []
        green_assessments: List[Dict[str, Any]] = []
        
        for assessment in all_records:
            flag = (assessment.assessment_flag or "").lower()
            is_first_visit = bool(assessment.is_first_visit)
            customer_type = (assessment.customer_type or "").lower()
            is_partner = customer_type == "partner"
            is_lead = customer_type == "lead"
            
            # 构建评估详情数据
            assessment_data: Dict[str, Any] = {
                "account_name": self._format_empty_value(assessment.account_name),
                "opportunity_name": self._format_empty_value(assessment.opportunity_name),
                "follow_up_note": self._format_empty_value(assessment.follow_up_note),
                "follow_up_note_en": self._format_empty_value(assessment.follow_up_note_en or assessment.follow_up_note),
                "follow_up_next_step": self._format_empty_value(assessment.follow_up_next_step),
                "follow_up_next_step_en": self._format_empty_value(assessment.follow_up_next_step_en or assessment.follow_up_next_step),
                "assessment_flag": self._convert_assessment_flag(assessment.assessment_flag),
                "assessment_description": self._format_empty_value(assessment.assessment_description),
                "assessment_description_en": self._format_empty_value(assessment.assessment_description_en),
                "account_level": assessment.account_level,
                "assessment_flag_raw": assessment.assessment_flag or "",
            }
            
            if is_partner:
                # 合作伙伴：不区分首次/多次，统一统计（都包含绿灯）
                if flag == "red":
                    partner_stats["red"] += 1
                elif flag == "yellow":
                    partner_stats["yellow"] += 1
                elif flag == "green":
                    partner_stats["green"] += 1
            elif is_lead:
                # 线索：不区分首次/多次，统一统计（都包含绿灯）
                if flag == "red":
                    lead_stats["red"] += 1
                elif flag == "yellow":
                    lead_stats["yellow"] += 1
                elif flag == "green":
                    lead_stats["green"] += 1
            else:
                # 客户：按首次/多次分别统计（都包含绿灯）
                if is_first_visit:
                    if flag == "red":
                        first_stats["red"] += 1
                    elif flag == "yellow":
                        first_stats["yellow"] += 1
                    elif flag == "green":
                        first_stats["green"] += 1
                else:
                    if flag == "red":
                        multi_stats["red"] += 1
                    elif flag == "yellow":
                        multi_stats["yellow"] += 1
                    elif flag == "green":
                        multi_stats["green"] += 1

            # 明细按评估 flag 分组
            if flag == "red":
                red_assessments.append(assessment_data)
            elif flag == "yellow":
                yellow_assessments.append(assessment_data)
            elif flag == "green":
                green_assessments.append(assessment_data)
        
        return {
            "red": red_assessments,
            "yellow": yellow_assessments,
            "green": green_assessments,
            "statistics": {
                "first": first_stats,
                "multi": multi_stats,
                "partner": partner_stats,
                "lead": lead_stats,
            },
        }
    
    def _convert_assessment_flag(self, flag: str) -> str:
        """
        将评估标志转换为emoji
        """
        flag_mapping = {
            "red": "🔴",
            "yellow": "🟡", 
            "green": "🟢"
        }
        return flag_mapping.get(flag.lower() if flag else "", "")
    
    def _format_empty_value(self, value: Any) -> str:
        """
        统一处理空值，将None、空字符串等替换为"--"
        
        Args:
            value: 要处理的值
            
        Returns:
            处理后的字符串，空值返回"--"
        """
        if value is None:
            return "--"
        if isinstance(value, str) and not value.strip():
            return "--"
        return str(value).strip()
    
    def _sort_assessments(self, assessments: List[Dict]) -> List[Dict]:
        """
        按照指定规则排序评估数据：红灯>黄灯-团队名称-销售名称
        
        Args:
            assessments: 评估数据列表
            
        Returns:
            排序后的评估数据列表
        """
        def sort_key(assessment):
            # 评估灯光优先级：red=1, yellow=2, 其他=3
            flag_priority = {
                'red': 1,
                'yellow': 2,
                'green': 3
            }
            assessment_flag_raw = assessment.get('assessment_flag_raw', '').lower()
            flag_order = flag_priority.get(assessment_flag_raw, 3)
            
            # 部门名称
            department_name = assessment.get('department_name', '')
            
            # 销售名称
            sales_name = assessment.get('sales_name', '')
            
            return (flag_order, department_name, sales_name)
        
        return sorted(assessments, key=sort_key)
    

    def generate_sales_daily_statistics(self, session: Session, target_date: Optional[date] = None) -> int:
        """
        生成完整销售个人日报数据的主方法
        通过correlation_id关联两张表，获取完整的日报信息
        
        Args:
            session: 数据库会话
            target_date: 目标日期，默认为昨天
            
        Returns:
            int: 处理的销售人员数量
        """
        if target_date is None:
            target_date = (datetime.now() - timedelta(days=1)).date()
        
        logger.info(f"开始生成 {target_date} 的完整销售个人日报数据")
        
        try:
            # 获取完整的日报数据（包括通过correlation_id关联的评估详情）
            complete_reports = self.get_sales_complete_daily_report(session, target_date)
            
            sales_count = len(complete_reports)
            
            if sales_count > 0:
                logger.info(f"成功生成 {target_date} 的完整销售个人日报数据，包含 {sales_count} 个销售人员的数据")
                
                # 统计总的评估明细数量（按红黄绿灯分组）
                total_red_assessments = sum(len(report['red_assessment']) for report in complete_reports)
                total_yellow_assessments = sum(len(report['yellow_assessment']) for report in complete_reports)
                total_green_assessments = sum(len(report['green_assessment']) for report in complete_reports)
                
                logger.info(
                    f"总计: {total_red_assessments} 个红灯评估明细，"
                    f"{total_yellow_assessments} 个黄灯评估明细，"
                    f"{total_green_assessments} 个绿灯评估明细"
                )
                
                # 推送个人日报（只在开关启用时发送卡片）
                from app.core.config import settings
                if settings.CRM_DAILY_REPORT_FEISHU_ENABLED:
                    self._send_sales_daily_report_notifications(session, complete_reports)
                else:
                    logger.info("CRM日报飞书推送功能已禁用，跳过个人日报卡片推送")
            else:
                logger.warning(f"{target_date} 没有找到任何销售个人日报数据")
            
            return sales_count
            
        except Exception as e:
            logger.error(f"生成完整销售个人日报数据失败: {e}")
            raise
    
    def _send_sales_daily_report_notifications(self, session: Session, complete_reports: List[Dict]) -> None:
        """
        向销售人员发送CRM日报飞书卡片通知
        
        Args:
            session: 数据库会话
            complete_reports: 完整的日报数据列表
        """
        
        total_notifications = 0
        successful_notifications = 0
        
        for report in complete_reports:
            try:
                # 转换日期格式为字符串，因为JSON序列化不支持date对象
                # 同时将sales_name字段重命名为recorder，以适配飞书卡片模板
                # 将统计数据组织成statistics数组，以适配飞书卡片模板
                statistics_data = {
                    'end_customer_total_follow_up': report.get('end_customer_total_follow_up', 0),
                    'partner_total_follow_up': report.get('partner_total_follow_up', 0),
                    'lead_total_follow_up': report.get('lead_total_follow_up', 0),
                    'partner_red_count': report.get('partner_red_count', 0),
                    'partner_yellow_count': report.get('partner_yellow_count', 0),
                    'partner_green_count': report.get('partner_green_count', 0),
                    'lead_red_count': report.get('lead_red_count', 0),
                    'lead_yellow_count': report.get('lead_yellow_count', 0),
                    'lead_green_count': report.get('lead_green_count', 0),
                    'first_visit_red_count': report.get('first_visit_red_count', 0),
                    'first_visit_yellow_count': report.get('first_visit_yellow_count', 0),
                    'first_visit_green_count': report.get('first_visit_green_count', 0),
                    'multi_visit_red_count': report.get('multi_visit_red_count', 0),
                    'multi_visit_yellow_count': report.get('multi_visit_yellow_count', 0),
                    'multi_visit_green_count': report.get('multi_visit_green_count', 0)
                }
                
                report_data = {
                    'recorder_id': report.get('recorder_id', ''),
                    'recorder': report.get('recorder', ''),
                    'department_name': report.get('department_name') or report.get('department', ''),
                    'report_date': report['report_date'].isoformat() if hasattr(report.get('report_date'), 'isoformat') else str(report.get('report_date')),
                    'statistics': [statistics_data],  # 将统计数据组织成数组
                    'visit_detail_page': report.get('visit_detail_page', ''),
                    'task_detail_page': report.get('task_detail_page', ''),
                    'red_assessment': report.get('red_assessment', []),
                    'yellow_assessment': report.get('yellow_assessment', []),
                    'green_assessment': report.get('green_assessment', []),
                    'completed_tasks': report.get('completed_tasks', []),
                    'completed_task_count': report.get('completed_task_count', 0),
                    'overdued_tasks': report.get('overdued_tasks', []),
                    'overdued_task_count': report.get('overdued_task_count', 0),
                    'incomplete_tasks': report.get('incomplete_tasks', []),
                    'incomplete_tasks_count': report.get('incomplete_tasks_count', 0),
                }
                
                # 发送飞书通知
                result = platform_notification_service.send_sales_daily_report_notification(
                    db_session=session,
                    daily_report_data=report_data
                )
                
                total_notifications += 1

                if self._daily_push_delivered(result):
                    successful_notifications += 1
                    logger.info(
                        f"成功为销售 {report['recorder']} 发送个人日报飞书通知，"
                        f"推送给本人 {result['success_count']}/{result['recipients_count']} 次"
                    )
                    report_date_value = report_data.get("report_date") or ""
                    recorder_id = report_data.get("recorder_id") or ""
                    report_billing_usage(
                        BillingScenario.CRM_SALES_PERSONAL_DAILY,
                        review_detail=report_data.get("visit_detail_page") or settings.REVIEW_REPORT_HOST,
                        trace_key=f"sales-daily:{report_date_value}:{recorder_id}",
                        operator_user_id=recorder_id or None,
                        log_context=f"sales-daily:{report_date_value}:{recorder_id}",
                    )
                elif result.get("skipped"):
                    logger.info(
                        "Skip billing for sales daily report because push was skipped: "
                        "recorder=%s reason=%s",
                        report.get("recorder"),
                        result.get("skip_reason"),
                    )
                else:
                    logger.warning(
                        f"销售 {report['recorder']} 的日报飞书通知发送失败: {result['message']}"
                    )
                    
            except Exception as e:
                logger.error(
                    f"销售日报通知发送出错: recorder={report.get('recorder', 'Unknown')}, err={str(e)}"
                )
                total_notifications += 1
        
        logger.info(
            f"CRM个人日报飞书通知发送完成: {successful_notifications}/{total_notifications} 个销售人员的个人通知发送成功"
        )
    
    def _generate_and_send_department_daily_reports(self, session: Session, target_date: date) -> None:
        """
        生成并推送部门日报。
        有跟进数据发完整卡片；汇总表有记录但全 0 发「无跟进」短文本；
        汇总表无对应记录发「统计任务未写入」短文本（与确实无数据区分）。
        
        Args:
            session: 数据库会话
            target_date: 目标日期
        """
        from app.core.config import settings
        
        logger.info(f"[部门日报] 开始生成并推送 {target_date} 的部门日报")
        
        # 从 OAuth 服务获取所有部门及其负责人
        all_departments_with_managers = oauth_client.get_departments_with_leaders()
        
        # 有负责人的部门
        department_names_with_managers = [
            department_name
            for department_name, managers in (all_departments_with_managers or {}).items()
            if department_name and managers
        ]
        # 配置了 department_review 群的部门（无论有没有负责人都要推送到群）
        department_names_with_review_group = platform_notification_service.get_department_names_with_review_group(
            db_session=session
        )
        # 合并：有负责人 或 有配置群 的部门均需处理
        department_names_to_process = sorted(
            set(department_names_with_managers) | set(department_names_with_review_group)
        )

        if not department_names_to_process:
            logger.warning(
                f"{target_date} 未找到任何有负责人或配置了 review 群的部门，跳过部门日报推送"
            )
            return

        department_reports_with_summary = self.aggregate_department_reports(
            session=session,
            target_date=target_date,
            department_names=department_names_to_process,
        )
        department_reports_with_summary_by_name = {
            report.get("department_name"): report
            for report in department_reports_with_summary
            if report.get("department_name")
        }

        all_department_reports: List[Dict[str, Any]] = []
        for department_name in department_names_to_process:
            existing_report = department_reports_with_summary_by_name.get(department_name)
            if existing_report:
                all_department_reports.append(existing_report)
                continue

            empty_report = self._aggregate_single_department(
                department_name=department_name,
                target_date=target_date,
                session=session,
            )
            all_department_reports.append(empty_report)
            logger.warning(
                f"部门 {department_name} 在 crm_department_daily_summary 中无 {target_date} 记录，"
                "视为统计任务未写入"
            )
        
        if not all_department_reports:
            logger.warning(f"{target_date} 没有找到任何部门，跳过部门日报推送")
            return
        
        # 检查飞书推送开关（只在发送时检查，不影响计算逻辑）
        if not settings.CRM_DAILY_REPORT_FEISHU_ENABLED:
            logger.info("CRM日报飞书推送功能已禁用，跳过部门日报推送（但数据已生成）")
            return
        
        total_departments = 0
        successful_departments = 0
        with_follow_up_count = 0
        without_follow_up_count = 0
        missing_summary_count = 0

        for department_report in all_department_reports:
            try:
                # 获取该部门的负责人信息
                department_name = department_report.get('department_name')
                managers = all_departments_with_managers.get(department_name) if department_name else None

                if not department_name:
                    logger.warning(f"[部门日报] 跳过无部门名称的日报数据: {department_report}")
                    continue

                has_follow_up = self.daily_report_has_follow_up(department_report)
                summary_missing = self.daily_report_summary_missing(department_report)
                if has_follow_up:
                    with_follow_up_count += 1
                elif summary_missing:
                    missing_summary_count += 1
                else:
                    without_follow_up_count += 1
                # 有配置 review 群则推送到群（无论是否有负责人）；无群时推送给负责人
                # 有跟进发完整卡片；有记录但全 0 发无跟进短文本；无记录发任务未写入短文本
                result = platform_notification_service.send_department_daily_report_notification(
                    db_session=session,
                    department_report_data=department_report,
                    recipients=managers,
                )
                total_departments += 1

                if self._daily_push_delivered(result):
                    successful_departments += 1
                    if has_follow_up:
                        data_status = "有跟进(卡片)"
                    elif summary_missing:
                        data_status = "无汇总行(文本)"
                    else:
                        data_status = "无跟进(文本)"
                    logger.info(
                        f"成功为部门 {department_report['department_name']} ({data_status}) 发送日报飞书通知，"
                        f"推送 {result['success_count']}/{result['recipients_count']} 次"
                    )
                    if has_follow_up:
                        operator_user_id = None
                        if managers:
                            first_manager = managers[0] if isinstance(managers, list) else None
                            if isinstance(first_manager, dict):
                                operator_user_id = first_manager.get("userId") or None
                        from app.services.notification_scene_catalog import (
                            SCENE_DEPARTMENT_DAILY,
                            VARIANT_KPI_CARD,
                        )
                        from app.services.notification_stages import bill_context

                        bill_context(
                            SCENE_DEPARTMENT_DAILY,
                            VARIANT_KPI_CARD,
                            review_detail=department_report.get("visit_detail_page")
                            or settings.REVIEW_REPORT_HOST,
                            operator_user_id=operator_user_id,
                            log_context=f"department={department_name} date={target_date.isoformat()}",
                            date=target_date.isoformat(),
                            department=department_name,
                        )
                    else:
                        logger.info(
                            "Skip billing for empty department daily report: department=%s date=%s",
                            department_name,
                            target_date.isoformat(),
                        )
                elif result.get("skipped"):
                    logger.info(
                        "Skip billing for department daily report because push was skipped: "
                        "department=%s date=%s reason=%s",
                        department_name,
                        target_date.isoformat(),
                        result.get("skip_reason"),
                    )
                else:
                    logger.warning(
                        f"部门 {department_report['department_name']} 的日报飞书通知发送失败: {result['message']}"
                    )
                    
            except Exception as e:
                logger.error(
                    f"部门日报通知发送出错: department={department_report.get('department_name', 'Unknown')}, err={str(e)}"
                )
                total_departments += 1
        
        logger.info(
            f"CRM部门日报飞书通知发送完成: {successful_departments}/{total_departments} 个部门的通知发送成功 "
            f"(有跟进: {with_follow_up_count}, 无跟进: {without_follow_up_count}, "
            f"无汇总行: {missing_summary_count})"
        )

    def send_department_daily_report_for_department(
        self,
        session: Session,
        target_date: date,
        department_name: str,
    ) -> Dict[str, Any]:
        """
        仅针对指定部门生成并推送一次部门日报（用于补发/重推）。
        有跟进发完整卡片；有汇总记录但全 0 发无跟进短文本；无汇总记录发任务未写入短文本。
        推送路由与定时任务一致（review 群或负责人）。
        """
        from app.core.config import settings

        department_name = (department_name or "").strip()
        if not department_name:
            return {
                "success": False,
                "message": "部门名称不能为空",
                "recipients_count": 0,
                "success_count": 0,
            }
        if not settings.CRM_DAILY_REPORT_FEISHU_ENABLED:
            return {
                "success": False,
                "message": "CRM日报飞书推送已关闭",
                "recipients_count": 0,
                "success_count": 0,
            }
        reports = self.aggregate_department_reports(
            session=session,
            target_date=target_date,
            department_names=[department_name],
        )
        report = next((r for r in reports if (r.get("department_name") or "").strip() == department_name), None)
        if not report:
            report = self._aggregate_single_department(
                department_name=department_name,
                target_date=target_date,
                session=session,
            )
        managers = None
        all_departments_with_managers = oauth_client.get_departments_with_leaders()
        if all_departments_with_managers:
            managers = all_departments_with_managers.get(department_name)
        result = platform_notification_service.send_department_daily_report_notification(
            db_session=session,
            department_report_data=report,
            recipients=managers,
        )
        return result

    def _generate_and_send_company_daily_report(self, session: Session, target_date: date) -> None:
        """
        生成并推送公司日报。
        有跟进数据发完整卡片；汇总表有记录但全 0 发「无跟进」短文本；
        汇总表无公司级记录发「统计任务未写入」短文本。
        
        Args:
            session: 数据库会话
            target_date: 目标日期
        """
        from app.core.config import settings
        
        logger.info(f"[公司日报] 开始生成并推送 {target_date} 的公司日报")
        
        # 生成公司汇总报告（无论开关是否启用，都执行计算逻辑）
        company_report = self.aggregate_company_report(session, target_date)
        
        # 检查飞书推送开关（只在发送时检查，不影响计算逻辑）
        if not settings.CRM_DAILY_REPORT_FEISHU_ENABLED:
            logger.info("CRM日报飞书推送功能已禁用，跳过公司日报推送（但数据已生成）")
            return
        
        try:
            has_follow_up = self.daily_report_has_follow_up(company_report)
            summary_missing = self.daily_report_summary_missing(company_report)
            result = platform_notification_service.send_company_daily_report_notification(
                db_session=session,
                company_report_data=company_report
            )
            
            if self._daily_push_delivered(result):
                if has_follow_up:
                    push_kind = "有跟进(卡片)"
                elif summary_missing:
                    push_kind = "无汇总行(文本)"
                else:
                    push_kind = "无跟进(文本)"
                logger.info(
                    f"成功发送公司日报飞书通知（{push_kind}），"
                    f"推送成功 {result['success_count']}/{result['recipients_count']} 次"
                )
                if has_follow_up:
                    from app.services.notification_scene_catalog import (
                        SCENE_COMPANY_DAILY,
                        VARIANT_KPI_CARD,
                    )
                    from app.services.notification_stages import bill_context

                    bill_context(
                        SCENE_COMPANY_DAILY,
                        VARIANT_KPI_CARD,
                        review_detail=company_report.get("visit_detail_page")
                        or settings.REVIEW_REPORT_HOST,
                        operator_user_id=result.get("operator_user_id") or None,
                        date=target_date.isoformat(),
                    )
                else:
                    logger.info(
                        "Skip billing for empty company daily report: date=%s",
                        target_date.isoformat(),
                    )
            elif result.get("skipped"):
                logger.info(
                    "Skip billing for company daily report because push was skipped: "
                    "date=%s reason=%s",
                    target_date.isoformat(),
                    result.get("skip_reason"),
                )
            else:
                logger.warning(f"公司日报飞书通知发送失败: {result['message']}")
                
        except Exception as e:
            logger.error(f"发送公司日报飞书通知时出错: {str(e)}")
        
        logger.info("CRM公司日报飞书通知发送完成")

    @staticmethod
    def _empty_department_or_company_statistics() -> Dict[str, int]:
        """团队/公司日报 statistics 空结构（与有数据时字段对齐）。"""
        return {
            "end_customer_total_follow_up": 0,
            "first_visit_red_count": 0,
            "first_visit_yellow_count": 0,
            "first_visit_green_count": 0,
            "end_customer_total_first_visit": 0,
            "multi_visit_red_count": 0,
            "multi_visit_yellow_count": 0,
            "multi_visit_green_count": 0,
            "end_customer_total_multi_visit": 0,
            "partner_total_follow_up": 0,
            "partner_red_count": 0,
            "partner_yellow_count": 0,
            "partner_green_count": 0,
            # 线索：卡片侧只展示总数与红黄绿（不区分首次/多次）
            "lead_total_follow_up": 0,
            "lead_red_count": 0,
            "lead_yellow_count": 0,
            "lead_green_count": 0,
        }

    @staticmethod
    def _daily_push_delivered(result: Optional[Dict[str, Any]]) -> bool:
        """推送是否真正发出至少一次。

        kpi_card 关闭时返回 success=True、skipped=True、success_count=0，不能当发送成功。
        """
        if not isinstance(result, dict) or result.get("skipped"):
            return False
        if not result.get("success"):
            return False
        try:
            return int(result.get("success_count") or 0) > 0
        except (TypeError, ValueError):
            return False

    @staticmethod
    def daily_report_has_follow_up(report_data: Optional[Dict[str, Any]]) -> bool:
        """
        判断部门/公司日报是否有跟进数据。
        口径：客户 + 伙伴 + 线索跟进总数 > 0（与空卡/短文本分流、计费一致）。
        """
        if not report_data:
            return False
        statistics = report_data.get("statistics") or []
        stats = statistics[0] if statistics else {}
        if not isinstance(stats, dict):
            return False
        total = (
            int(stats.get("end_customer_total_follow_up") or 0)
            + int(stats.get("partner_total_follow_up") or 0)
            + int(stats.get("lead_total_follow_up") or 0)
        )
        return total > 0

    @staticmethod
    def weekly_report_has_data(report_data: Optional[Dict[str, Any]]) -> bool:
        """
        周报是否已生成 KPI（Aldebaran ``data.metadata.has_data``）。

        - true：有 Review1s/Review5 KPI；数字为 0 表示真实无进展，仍计费
        - false / 缺字段：本周未产出，不计费
        模板重组后也可读顶层 ``has_data``。
        """
        if not isinstance(report_data, dict):
            return False
        raw = report_data.get("has_data")
        metadata = report_data.get("metadata")
        if isinstance(metadata, dict) and "has_data" in metadata:
            raw = metadata.get("has_data")
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)):
            return int(raw) == 1
        return str(raw or "").strip().lower() in {"true", "1", "yes"}

    @staticmethod
    def weekly_report_should_bill(
        result: Optional[Dict[str, Any]],
        report_data: Optional[Dict[str, Any]],
    ) -> bool:
        """周报卡片真正发出且本周已生成 KPI 时才计费。说明文本和跳过推送都不计。"""
        return CRMStatisticsService._daily_push_delivered(
            result
        ) and CRMStatisticsService.weekly_report_has_data(report_data)

    @staticmethod
    def daily_report_summary_missing(report_data: Optional[Dict[str, Any]]) -> bool:
        """
        汇总表是否缺少对应记录。
        True：任务未写入/延迟（与「有记录但全 0」区分）；缺省字段视为已有记录。
        """
        if report_data is None:
            return True
        return report_data.get("has_summary_record") is False

    @classmethod
    def _statistics_from_department_summary(
        cls,
        record: Optional[CRMDepartmentDailySummary],
    ) -> Dict[str, int]:
        """从 crm_department_daily_summary 记录映射到卡片 statistics。"""
        if record is None:
            return cls._empty_department_or_company_statistics()
        return {
            "end_customer_total_follow_up": record.end_customer_total_count or 0,
            "first_visit_red_count": record.end_customer_first_visit_red_count or 0,
            "first_visit_yellow_count": record.end_customer_first_visit_yellow_count or 0,
            "first_visit_green_count": record.end_customer_first_visit_green_count or 0,
            "end_customer_total_first_visit": record.end_customer_first_visit_count or 0,
            "multi_visit_red_count": record.end_customer_regular_visit_red_count or 0,
            "multi_visit_yellow_count": record.end_customer_regular_visit_yellow_count or 0,
            "multi_visit_green_count": record.end_customer_regular_visit_green_count or 0,
            "end_customer_total_multi_visit": record.end_customer_regular_visit_count or 0,
            "partner_total_follow_up": record.partner_total_count or 0,
            "partner_red_count": record.partner_red_count or 0,
            "partner_yellow_count": record.partner_yellow_count or 0,
            "partner_green_count": record.partner_green_count or 0,
            "lead_total_follow_up": record.lead_total_count or 0,
            "lead_red_count": record.lead_red_count or 0,
            "lead_yellow_count": record.lead_yellow_count or 0,
            "lead_green_count": record.lead_green_count or 0,
        }
    
    def aggregate_department_reports(
        self,
        session: Session,
        target_date: Optional[date] = None,
        department_names: Optional[List[str]] = None,
    ) -> List[Dict]:
        """
        按部门汇总日报数据（基于 crm_department_daily_summary 表）
        
        Args:
            session: 数据库会话
            target_date: 目标日期，默认为昨天
            department_names: 仅汇总指定部门（为空则汇总全部部门）
            
        Returns:
            List[Dict]: 部门日报数据列表
        """
        if target_date is None:
            target_date = (datetime.now() - timedelta(days=1)).date()
        
        logger.info(f"开始从 crm_department_daily_summary 表汇总 {target_date} 的部门日报数据")
        
        # 汇总表由上游按与 CRM_DAILY_REPORT_VISIT_DATE_FIELD 相同口径写入，此处仍按 report_date 读取
        query = select(CRMDepartmentDailySummary).where(
            CRMDepartmentDailySummary.report_date == target_date,
            CRMDepartmentDailySummary.summary_type == "department",
        )
        if department_names:
            query = query.where(CRMDepartmentDailySummary.department_name.in_(department_names))
        records: List[CRMDepartmentDailySummary] = session.exec(query).all()
        
        if not records:
            logger.warning(f"{target_date} 在 crm_department_daily_summary 中没有找到任何部门级日报数据")
            return []
        
        department_reports: List[Dict[str, Any]] = []
        method_counts_by_department = self._load_visit_method_counts_by_department(
            session,
            target_date,
            department_names=department_names,
        )
        
        for record in records:
            department_name = record.department_name or ""
            if not department_name:
                continue
            
            # 统计字段：直接使用汇总表中的结果（对齐 CRMDepartmentDailySummary 新字段定义）
            total_stats = self._statistics_from_department_summary(record)
            
            page_urls = self._build_department_daily_page_urls(
                department_name=department_name,
                stat_date=target_date,
            )
            department_report = {
                "department_name": department_name,
                "report_date": record.report_date,
                "has_summary_record": True,
                # 统计数组：供卡片模板展示数值类指标
                "statistics": [total_stats],
                # 红黄绿灯评估汇总内容
                "red_assessment": [{
                    "assessment_description": record.summary_red or "",
                    "assessment_description_en": record.summary_red or "",
                }],
                "yellow_assessment": [{
                    "assessment_description": record.summary_yellow or "",
                    "assessment_description_en": record.summary_yellow or "",
                }],
                "green_assessment": [{
                    "assessment_description": record.summary_green or "",
                    "assessment_description_en": record.summary_green or "",
                }],
                **page_urls,
            }
            
            self._enrich_department_report_with_todo_stats(
                session,
                department_report,
                stat_date=target_date,
            )
            self._enrich_report_with_visit_methods(
                session,
                department_report,
                target_date=target_date,
                department_name=department_name,
                method_counts_by_department=method_counts_by_department,
            )
            department_reports.append(department_report)
        
        logger.info(f"完成 {target_date} 的部门日报汇总（基于 crm_department_daily_summary），共 {len(department_reports)} 个部门")
        
        return department_reports
    
    def _aggregate_single_department(
        self,
        department_name: str,
        target_date: date,
        session: Optional[Session] = None,
    ) -> Dict[str, Any]:
        """
        为汇总表无对应行的部门生成空的部门日报结构（数值为 0，标记 has_summary_record=False）。
        该结构与 aggregate_department_reports 返回的元素保持一致，推送侧据此发任务未写入短文本。
        """
        # 统计字段格式需与 aggregate_department_reports 中保持一致
        total_stats = self._empty_department_or_company_statistics()
        
        # 为了兼容飞书卡片的数据结构，即使没有数据，也构造空的红黄绿灯汇总记录
        page_urls = self._build_department_daily_page_urls(
            department_name=department_name,
            stat_date=target_date,
        )
        empty_assessment = {
            "assessment_description": "",
            "assessment_description_en": "",
        }
        department_report: Dict[str, Any] = {
            "department_name": department_name,
            "report_date": target_date,
            "has_summary_record": False,
            "statistics": [total_stats],
            "red_assessment": [empty_assessment.copy()],
            "yellow_assessment": [empty_assessment.copy()],
            "green_assessment": [empty_assessment.copy()],
            **page_urls,
        }

        if session is not None:
            self._enrich_department_report_with_todo_stats(
                session,
                department_report,
                stat_date=target_date,
            )
            self._enrich_report_with_visit_methods(
                session,
                department_report,
                target_date=target_date,
                department_name=department_name,
            )
        else:
            department_report.update(self._empty_department_todo_task_stats())
            department_report["visit_methods"] = "当日无跟进记录。"

        return department_report
    
    def aggregate_company_report(self, session: Session, target_date: Optional[date] = None) -> Dict:
        """
        汇总公司级日报数据（基于 crm_department_daily_summary 表）
        
        Args:
            session: 数据库会话
            target_date: 目标日期，默认为昨天
            
        Returns:
            Dict: 公司汇总日报数据
        """
        if target_date is None:
            target_date = (datetime.now() - timedelta(days=1)).date()
        
        logger.info(f"开始从 crm_department_daily_summary 表汇总 {target_date} 的公司日报数据")
        
        from app.core.config import settings
        
        # 汇总表由上游按与 CRM_DAILY_REPORT_VISIT_DATE_FIELD 相同口径写入，此处仍按 report_date 读取
        query = select(CRMDepartmentDailySummary).where(
            CRMDepartmentDailySummary.report_date == target_date,
            CRMDepartmentDailySummary.summary_type == "company",
        )
        record: Optional[CRMDepartmentDailySummary] = session.exec(query).first()
        
        # 统计字段和结构与部门日报保持一致，便于共享同一飞书模板
        has_summary_record = record is not None
        if not record:
            logger.warning(
                f"{target_date} 在 crm_department_daily_summary 中没有找到公司级日报数据，"
                "视为统计任务未写入"
            )
            total_stats = self._empty_department_or_company_statistics()
            summary_red = ""
            summary_yellow = ""
            summary_green = ""
        else:
            total_stats = self._statistics_from_department_summary(record)
            summary_red = record.summary_red or ""
            summary_yellow = record.summary_yellow or ""
            summary_green = record.summary_green or ""

        from app.utils.push_page_urls import build_visit_list_page_url

        visit_detail_page = build_visit_list_page_url(
            start_date=target_date.isoformat(),
            end_date=target_date.isoformat(),
        )

        # 公司日报结构与部门日报保持一致：
        # - statistics: 数值汇总
        # - red/yellow/green_assessment: 公司层面的红黄绿灯评估汇总文案
        company_report = {
            "report_date": target_date,
            "has_summary_record": has_summary_record,
            "statistics": [total_stats],
            "visit_detail_page": visit_detail_page,
            "red_assessment": [
                {
                    "assessment_description": summary_red,
                    "assessment_description_en": summary_red,
                }
            ],
            "yellow_assessment": [
                {
                    "assessment_description": summary_yellow,
                    "assessment_description_en": summary_yellow,
                }
            ],
            "green_assessment": [
                {
                    "assessment_description": summary_green,
                    "assessment_description_en": summary_green,
                }
            ],
        }
        self._enrich_report_with_visit_methods(
            session,
            company_report,
            target_date=target_date,
        )
        
        logger.info("公司日报汇总完成（基于 crm_department_daily_summary）")
        
        return company_report
    
    def _convert_to_company_assessment(self, assessment: Dict) -> Dict:
        """
        将完整评估详情转换为公司级评估详情（移除跟进记录字段）
        
        Args:
            assessment: 完整的评估详情
            
        Returns:
            Dict: 公司级评估详情（不包含跟进字段）
        """
        return {
            'account_name': assessment.get('account_name', ''),
            'opportunity_names': assessment.get('opportunity_names', ''),
            'assessment_flag': assessment.get('assessment_flag', ''),
            'assessment_description': assessment.get('assessment_description', ''),
            'account_level': assessment.get('account_level', ''),
            'sales_name': assessment.get('sales_name', ''),
            'department_name': assessment.get('department_name', ''),
            'assessment_flag_raw': assessment.get('assessment_flag_raw', '')  # 保留用于排序
            # 移除: follow_up_note, follow_up_next_step
        }

    
    def _get_weekly_report_url(self, execution_id: str, report_type: str) -> str:
        """
        根据execution_id和report_type构建周报报告链接
        
        Args:
            execution_id: 报告执行ID
            report_type: 报告类型，如review1s, review1, review5
            
        Returns:
            str: 报告链接
        """
        try:
            from app.utils.push_page_urls import (
                build_weekly_review_1_page_url,
                build_weekly_review_5_page_url,
            )

            if report_type in ("review1s", "review1"):
                return build_weekly_review_1_page_url(execution_id)
            if report_type == "review5":
                return build_weekly_review_5_page_url(execution_id)

            logger.warning(f"未知的报告类型: {report_type}，使用默认链接")
            from app.core.config import settings

            return f"{settings.REVIEW_REPORT_HOST}"
                
        except Exception as e:
            logger.error(f"构建周报报告链接失败: {e}")
            from app.core.config import settings

            return f"{settings.REVIEW_REPORT_HOST}"

    def _get_weekly_report_info(self, session: Session, report_type: str, report_date: str, department_name: str = None) -> Optional[Dict]:
        """
        获取周报报告信息（包括execution_id）
        
        Args:
            session: 数据库会话
            report_type: 报告类型，如review1s,review1,review5
            report_date: 报告日期
            department_name: 部门名称，None表示公司级报告
            
        Returns:
            Dict: 包含execution_id的报告信息，如果未找到返回None
        """
        try:
            from app.utils.date_utils import get_week_of_year
            from app.repositories.crm_report_index import CRMReportIndexRepo
            
            # 计算周数和年份
            week_of_year, year = get_week_of_year(report_date)
            
            # 查询报告索引
            report_repo = CRMReportIndexRepo()
            
            if department_name:
                # 部门级报告
                report = report_repo.get_weekly_report_by_department(
                    session, report_type, week_of_year, year, department_name
                )
                logger.info(f"部门级报告: {report}")
            else:
                # 公司级报告
                report = report_repo.get_weekly_report_by_company(
                    session, report_type, week_of_year, year
                )
                logger.info(f"公司级报告: {report}")
            
            if report and report.execution_id:
                return {
                    'execution_id': report.execution_id,
                    'report_type': report.report_type,
                    'department_name': report.department_name
                }
            else:
                logger.warning(f"未找到 {report_type} 报告")
                return None
                
        except Exception as e:
            logger.error(f"获取周报报告信息失败: {e}")
            return None

    def _get_sales_quadrants_data(self, execution_id: str) -> Optional[Dict]:
        """
        获取销售四象限数据
        
        Args:
            execution_id: 报告执行ID
            
        Returns:
            Dict: 销售四象限数据，如果获取失败返回None
        """
        try:
            from app.services.sales_quadrants_service import sales_quadrants_service
            
            # 调用外部接口获取销售四象限数据
            sales_quadrants = sales_quadrants_service.get_sales_quadrants(execution_id)
            
            if sales_quadrants:
                # 处理四象限数据，将每个数组中的销售名字用 | 拼接
                processed_quadrants = {}
                for quadrant_key, sales_list in sales_quadrants.items():
                    if isinstance(sales_list, list):
                        # 过滤空字符串并用 | 连接
                        filtered_list = [name.strip() for name in sales_list if name and name.strip()]
                        processed_quadrants[quadrant_key] = " | ".join(filtered_list) if filtered_list else "--"
                    else:
                        # 如果不是列表，用--填充
                        processed_quadrants[quadrant_key] = "--"
                
                logger.info(f"销售四象限数据处理完成: {processed_quadrants}")
                return processed_quadrants
            
            return sales_quadrants
                
        except Exception as e:
            logger.error(f"获取销售四象限数据失败: {e}")
            return None


# 创建服务实例
crm_statistics_service = CRMStatisticsService()
