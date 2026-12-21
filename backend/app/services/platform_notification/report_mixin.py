import logging
from collections import defaultdict
from typing import List, Dict, Any, Callable, Optional, Tuple




from sqlmodel import Session
from app.repositories.department_mirror import department_mirror_repo
from app.platforms.constants import (
    PLATFORM_WECOM,
)
from app.platforms.notification_types import (
    PERM_DAILY_REPORT_PERSONAL_RECEIVE,
    PERM_DAILY_REPORT_TEAM_RECEIVE,
    PERM_WEEKLY_REPORT_TEAM_RECEIVE,
)

logger = logging.getLogger("app.services.platform_notification_service")


from app.services.platform_notification.helpers import (
    _iso_text,
    _card_bypass_kwargs,
    _text_bypass_kwargs,
)


class NotificationReportMixin:
    def send_sales_daily_report_notification(
        self,
        db_session: Session,
        daily_report_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """发送CRM销售个人日报飞书卡片通知"""
        
        recorder_id = daily_report_data.get("recorder_id")
        recorder_name = daily_report_data.get("recorder")
        if not recorder_name:
            logger.warning("Daily report data missing recorder name")
            return {
                "success": False,
                "message": "Missing recorder name in daily report data",
                "recipients_count": 0,
                "success_count": 0
            }
        
        # 从日报数据中提取部门信息
        department_name = daily_report_data.get("department_name")

        from app.services.notification_delivery_preference import filter_opted_out_recipients
        from app.services.notification_personal import PersonalRun
        from app.services.notification_registry import ROLE_SELF
        from app.services.notification_scene_catalog import SCENE_SALES_DAILY, VARIANT_KPI_CARD

        scene_run, skipped = self._start_company_kpi_run(
            db_session, SCENE_SALES_DAILY, daily_report_data.get("report_date")
        )
        if skipped:
            logger.info("Skip sales daily report push: kpi_card disabled")
            return skipped

        # 先取未经权限筛的本人：现行模式按个人日报接收权限判断，流水线按生效受众判断
        owners = self.get_recipients_for_sales_daily_report(
            db_session=db_session,
            recorder_name=recorder_name,
            recorder_id=recorder_id,
            department_name=department_name,
            required_permission=None,
        )
        owner = owners[0] if owners else None
        run = PersonalRun.for_owner(
            scene_run, str((owner or {}).get("user_id") or ""), role=ROLE_SELF
        )
        recipient, _reason = run.resolve(
            owner,
            legacy_admits=lambda r: bool(
                self._filter_recipients_by_receive_permission(
                    db_session, [r], PERM_DAILY_REPORT_PERSONAL_RECEIVE, report_kind="sales daily report"
                )
            ),
            legacy_opt_out=lambda items: filter_opted_out_recipients(
                db_session,
                items,
                scene=SCENE_SALES_DAILY,
                variant=VARIANT_KPI_CARD,
                department_ids=[""],
            ),
        )
        recipients = [recipient] if recipient else []

        if not recipients:
            if owner is not None:
                run.finish([])
            logger.warning(f"No recipients found for sales daily report of {recorder_name}")
            return {
                "success": False,
                "message": f"No recipients found for sales daily report of {recorder_name}",
                "recipients_count": 0,
                "success_count": 0
            }
        
        template_vars = self._convert_daily_report_data_for_feishu(db_session, daily_report_data)
        template_id_by_platform = self._get_template_id_by_platform("sales_daily_report")
        recipients_by_platform = self._group_recipients_by_platform(recipients)
        result = self._send_notifications_by_platform(
            recipients_by_platform=recipients_by_platform,
            template_id_by_platform=template_id_by_platform,
            template_vars=template_vars,
            notification_type="sales daily report"
        )
        run.finish(recipients, result.get("failed_recipients") or [])
        return result


    def _send_report_to_department_review_groups_or_recipients(
        self,
        db_session: Session,
        department_name: str,
        recipients: Optional[List[Dict[str, Any]]],
        template_id_by_platform: Dict[str, str],
        template_vars: Dict[str, Any],
        notification_type: str,
        report_kind: str = "department report",
        *,
        groups: Optional[List[Dict[str, Any]]] = None,
        on_group: Optional[Callable[[Dict[str, Any], Optional[str]], None]] = None,
    ) -> Dict[str, Any]:
        """
        部门类报告推送：优先 department_review 群；有群则只打群（飞书/钉钉/企微同一规则），
        未配置群才推个人。notification_type 用于日志；report_kind 用于无接收人文案。

        调用方传了 groups 表示受众已解析好（含“有群只发群”），群和个人都照发。
        """
        recipients, groups = self._department_report_destinations(db_session, department_name, recipients, groups)
        if not recipients and not groups:
            return self._no_department_report_recipients(department_name, report_kind)
        group_result = None
        if groups:
            by_platform = defaultdict(list)
            for g in groups:
                p = g.get("platform")
                if p:
                    by_platform[p].append(g)
            success_count = 0
            for platform, group_chats in by_platform.items():
                if not self._validate_platform_support(platform):
                    continue
                template_id = template_id_by_platform.get(platform) or ""
                # 企微群：无飞书 template_id 也可发 KPI 精简卡
                if platform == PLATFORM_WECOM or template_id:
                    n = self._send_card_to_group_chats(
                        platform=platform,
                        group_chats=group_chats,
                        template_id=template_id,
                        template_vars=template_vars,
                        msg_type="interactive",
                        notification_type=notification_type,
                        on_result=on_group,
                    )
                    success_count += n
            group_result = self._department_group_result(success_count, report_kind)
        if not recipients:
            return group_result
        recipients_by_platform = self._group_recipients_by_platform(recipients)
        user_result = self._send_notifications_by_platform(
            recipients_by_platform=recipients_by_platform,
            template_id_by_platform=template_id_by_platform,
            template_vars=template_vars,
            notification_type=notification_type,
        )
        return self._merge_department_results(group_result, user_result)


    def _department_report_destinations(
        self,
        db_session: Session,
        department_name: str,
        recipients: Optional[List[Dict[str, Any]]],
        groups: Optional[List[Dict[str, Any]]],
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        if groups is not None:
            return list(recipients or []), list(groups)
        found = self._department_review_report_groups(db_session, department_name)
        return ([] if found else list(recipients or [])), found


    def _department_review_report_groups(self, db_session: Session, department_name: str) -> List[Dict[str, Any]]:
        return self._get_group_chats_by_department(
            department_id=None,
            department_name=department_name,
            notification_type="department_review",
            db_session=db_session,
            review_scope="report",
        )


    @staticmethod
    def _no_department_report_recipients(department_name: str, report_kind: str) -> Dict[str, Any]:
        logger.warning("No recipients and no review group for %s of %s", report_kind, department_name)
        return {
            "success": False,
            "message": f"No recipients found for {report_kind} of {department_name}",
            "recipients_count": 0,
            "success_count": 0,
        }


    @staticmethod
    def _department_group_result(success_count: int, report_kind: str, *, text: bool = False) -> Dict[str, Any]:
        what = f"{report_kind} text" if text else report_kind
        return {
            "success": success_count > 0,
            "message": (
                f"Pushed {what} to {success_count} review group(s)"
                if success_count
                else "No review groups sent"
            ),
            "recipients_count": success_count,
            "success_count": success_count,
        }


    @staticmethod
    def _merge_department_results(
        group_result: Optional[Dict[str, Any]], user_result: Dict[str, Any]
    ) -> Dict[str, Any]:
        if group_result is None:
            return user_result
        success_count = int(group_result.get("success_count") or 0) + int(user_result.get("success_count") or 0)
        return {
            **user_result,
            "success": success_count > 0,
            "message": f"{group_result.get('message')}; {user_result.get('message')}",
            "recipients_count": int(group_result.get("recipients_count") or 0)
            + int(user_result.get("recipients_count") or 0),
            "success_count": success_count,
        }


    @staticmethod
    def _format_empty_daily_report_text(
        *,
        report_date: Any,
        department_name: Optional[str] = None,
        summary_missing: bool = False,
    ) -> str:
        """部门/公司日报短文本：无跟进 vs 汇总表无记录（任务未写入）。"""
        if hasattr(report_date, "isoformat"):
            date_str = report_date.isoformat()
        else:
            date_str = str(report_date or "").strip() or "--"
        if summary_missing:
            suffix = "未查询到当日统计数据，可能是统计任务延迟或异常。"
        else:
            suffix = "当日无跟进记录。"
        if department_name:
            return f"【部门日报】{department_name}（{date_str}）：{suffix}"
        return f"【公司日报】（{date_str}）：{suffix}"


    @staticmethod
    def _format_report_date_value(value: Any) -> str:
        if hasattr(value, "isoformat"):
            try:
                return value.isoformat()
            except Exception:
                return str(value).strip()
        return str(value or "").strip()


    @staticmethod
    def _format_ungenerated_weekly_report_text(
        *,
        start_date: Any = None,
        end_date: Any = None,
        department_name: Optional[str] = None,
    ) -> str:
        """部门/公司周报短文本：Aldebaran has_data=false（本周未生成 KPI）。"""
        start = NotificationReportMixin._format_report_date_value(start_date)
        end = NotificationReportMixin._format_report_date_value(end_date)
        if start and end:
            period = f"{start} ~ {end}"
        else:
            period = start or end or "--"
        if department_name:
            return f"【部门周报】{department_name}（{period}）：未查询到周报数据，可能是任务延迟或异常。"
        return f"【公司周报】（{period}）：未查询到周报数据，可能是任务延迟或异常。"


    def _send_report_text_to_department_review_groups_or_recipients(
        self,
        db_session: Session,
        department_name: str,
        recipients: Optional[List[Dict[str, Any]]],
        message_text: str,
        report_kind: str = "department daily report",
        *,
        groups: Optional[List[Dict[str, Any]]] = None,
        on_group: Optional[Callable[[Dict[str, Any], Optional[str]], None]] = None,
    ) -> Dict[str, Any]:
        """
        部门类报告文本推送：与卡片同一规则——有 review 群只打群（各渠道一致），否则个人。
        调用方传了 groups 表示受众已解析好，群和个人都照发。
        """
        recipients, groups = self._department_report_destinations(db_session, department_name, recipients, groups)
        if not recipients and not groups:
            return self._no_department_report_recipients(department_name, report_kind)
        group_result = None
        if groups:
            by_platform = defaultdict(list)
            for g in groups:
                p = g.get("platform")
                if p:
                    by_platform[p].append(g)
            success_count = 0
            for platform, group_chats in by_platform.items():
                if not self._validate_platform_support(platform):
                    continue
                n = self._send_text_to_group_chats(
                    platform=platform,
                    group_chats=group_chats,
                    text=message_text,
                    on_result=on_group,
                )
                success_count += n
            group_result = self._department_group_result(success_count, report_kind, text=True)
        if not recipients:
            return group_result
        user_result = self.send_text_notification_to_recipients(
            recipients=recipients,
            message_text=message_text,
            notification_type=f"{report_kind} empty text",
        )
        return self._merge_department_results(group_result, user_result)


    def send_department_daily_report_notification(
        self,
        db_session: Session,
        department_report_data: Dict[str, Any],
        recipients: Optional[List[Dict[str, Any]]] = None
    ) -> Dict[str, Any]:
        """发送部门日报通知：有跟进发卡片；有汇总记录但全 0 发无跟进短文本；无汇总记录发任务未写入短文本。"""
        from app.services.crm_statistics_service import CRMStatisticsService

        department_name = department_report_data.get("department_name")
        if not department_name:
            logger.warning("Department report data missing department name")
            return {
                "success": False,
                "message": "Missing department name in department report data",
                "recipients_count": 0,
                "success_count": 0
            }
        from app.services.notification_scene_catalog import SCENE_DEPARTMENT_DAILY

        run, skipped = self._start_department_kpi_run(
            db_session, SCENE_DEPARTMENT_DAILY, department_name, recipients, department_report_data.get("report_date")
        )
        if skipped:
            logger.info("Skip department daily report push: kpi_card disabled")
            return skipped

        recipients, groups = self._department_kpi_audience(
            db_session, run, PERM_DAILY_REPORT_TEAM_RECEIVE, "department daily report"
        )
        if not CRMStatisticsService.daily_report_has_follow_up(department_report_data):
            summary_missing = CRMStatisticsService.daily_report_summary_missing(department_report_data)
            message_text = self._format_empty_daily_report_text(
                report_date=department_report_data.get("report_date"),
                department_name=department_name,
                summary_missing=summary_missing,
            )
            logger.info(
                "Department daily report sending text instead of card: %s reason=%s",
                department_name,
                "summary_missing" if summary_missing else "no_follow_up",
            )
            result = self._send_report_text_to_department_review_groups_or_recipients(
                db_session=db_session,
                department_name=department_name,
                recipients=recipients,
                message_text=message_text,
                report_kind="department daily report",
                groups=groups,
                on_group=run.on_group,
            )
            run.finish(recipients, result.get("failed_recipients") or [], groups=groups)
            return result
        template_vars = self._convert_daily_report_data_for_feishu(db_session, department_report_data)
        if "report_date" in template_vars and hasattr(template_vars["report_date"], "isoformat"):
            template_vars["report_date"] = template_vars["report_date"].isoformat()
        template_id_by_platform = self._get_template_id_by_platform("department_daily_report")
        result = self._send_report_to_department_review_groups_or_recipients(
            db_session=db_session,
            department_name=department_name,
            recipients=recipients,
            template_id_by_platform=template_id_by_platform,
            template_vars=template_vars,
            notification_type="department report",
            report_kind="department daily report",
            groups=groups,
            on_group=run.on_group,
        )
        run.finish(recipients, result.get("failed_recipients") or [], groups=groups)
        return result


    def _start_department_kpi_run(
        self,
        db_session: Session,
        scene: str,
        department_name: str,
        leaders: Optional[List[Dict[str, Any]]],
        trigger: Any,
    ):
        """部门 kpi_card：变体开关在流水线模式读生效策略。返回 (run, 跳过结果)。"""
        from app.services.notification_department import DepartmentRun, DepartmentSubject
        from app.services.notification_scene_catalog import VARIANT_KPI_CARD
        from app.services.report_push_policy import kpi_card_disabled_result, skip_kpi_card_result

        subject = DepartmentSubject(
            department_name=department_name,
            group_department_id=None,
            opt_out_department_ids=department_mirror_repo.get_department_ids_by_name(db_session, department_name),
            leaders=leaders,
        )
        run = DepartmentRun.for_department(db_session, scene, VARIANT_KPI_CARD, _iso_text(trigger), subject)
        skipped = skip_kpi_card_result(scene)
        if run.uses_pipeline:
            skipped = None if run.variant_enabled(skipped is None) else kpi_card_disabled_result()
        return run, skipped


    def _department_kpi_audience(self, db_session: Session, run, permission: str, report_kind: str):
        """返回 (个人, 群)。个人负责人需过 team receive 资格；department_review 群不校验。"""
        from app.services.notification_delivery_preference import filter_opted_out_recipients

        subject = run.subject
        return run.resolve(
            lambda: self._filter_recipients_by_receive_permission(
                db_session,
                self.resolve_department_report_recipients(db_session, subject.department_name, subject.leaders),
                permission,
                report_kind=report_kind,
            ),
            lambda: self._department_review_report_groups(db_session, subject.department_name),
            lambda items: filter_opted_out_recipients(
                db_session,
                items,
                scene=run.scene,
                variant=run.variant,
                department_ids=subject.opt_out_department_ids,
            ),
        )


    def send_company_daily_report_notification(
        self,
        db_session: Session,
        company_report_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """发送公司日报通知：有跟进发卡片；有汇总记录但全 0 发无跟进短文本；无汇总记录发任务未写入短文本。"""
        from app.services.crm_statistics_service import CRMStatisticsService
        
        from app.services.notification_scene_catalog import SCENE_COMPANY_DAILY, VARIANT_KPI_CARD
        from app.services.notification_registry import PATH_CARD, PATH_EMPTY_TEXT

        run, skipped = self._start_company_kpi_run(
            db_session, SCENE_COMPANY_DAILY, company_report_data.get("report_date")
        )
        if skipped:
            logger.info("Skip company daily report push: kpi_card disabled")
            return skipped

        recipients = self._company_kpi_recipients(
            db_session, run, lambda: self.get_recipients_for_company_daily_report(db_session)
        )

        if not recipients:
            run.finish([])
            logger.warning(f"No recipients found for company daily report")
            return {
                "success": False,
                "message": f"No recipients found for company daily report",
                "recipients_count": 0,
                "success_count": 0,
                "operator_user_id": None,
            }

        first = recipients[0] if recipients else None
        operator_user_id = (
            (first.get("userId") or first.get("user_id") or None)
            if isinstance(first, dict)
            else None
        )

        if not CRMStatisticsService.daily_report_has_follow_up(company_report_data):
            summary_missing = CRMStatisticsService.daily_report_summary_missing(company_report_data)
            message_text = self._format_empty_daily_report_text(
                report_date=company_report_data.get("report_date"),
                summary_missing=summary_missing,
            )
            logger.info(
                "Company daily report sending text instead of card: reason=%s",
                "summary_missing" if summary_missing else "no_follow_up",
            )
            result = self.send_text_notification_to_recipients(
                recipients=recipients,
                message_text=message_text,
                notification_type="company daily report empty text",
                **_text_bypass_kwargs(SCENE_COMPANY_DAILY, VARIANT_KPI_CARD, PATH_EMPTY_TEXT),
            )
            run.finish(recipients, result.get("failed_recipients") or [])
            result["operator_user_id"] = operator_user_id
            return result
        
        template_vars = self._convert_daily_report_data_for_feishu(db_session, company_report_data)
        if "report_date" in template_vars and hasattr(template_vars["report_date"], "isoformat"):
            template_vars["report_date"] = template_vars["report_date"].isoformat()
        template_id_by_platform = self._get_template_id_by_platform("company_daily_report")
        recipients_by_platform = self._group_recipients_by_platform(recipients)
        result = self._send_notifications_by_platform(
            recipients_by_platform=recipients_by_platform,
            template_id_by_platform=template_id_by_platform,
            template_vars=template_vars,
            notification_type="company daily report",
            **_card_bypass_kwargs(SCENE_COMPANY_DAILY, VARIANT_KPI_CARD, PATH_CARD),
        )
        run.finish(recipients, result.get("failed_recipients") or [])
        result["operator_user_id"] = operator_user_id
        return result


    def _start_company_kpi_run(self, db_session: Session, scene: str, trigger: Any):
        """kpi_card 的变体开关：流水线模式读生效策略，否则读现行配置。返回 (run, 跳过结果)。"""
        from app.services.notification_company import CompanyRun
        from app.services.notification_scene_catalog import VARIANT_KPI_CARD
        from app.services.report_push_policy import kpi_card_disabled_result, skip_kpi_card_result

        run = CompanyRun.start(db_session, scene, VARIANT_KPI_CARD, _iso_text(trigger))
        skipped = skip_kpi_card_result(scene)
        if run.uses_pipeline:
            skipped = None if run.variant_enabled(skipped is None) else kpi_card_disabled_result()
        return run, skipped


    def _company_kpi_recipients(self, db_session: Session, run, legacy) -> List[Dict[str, Any]]:
        from app.services.notification_delivery_preference import filter_opted_out_recipients

        recipients = run.recipients(legacy) or []
        return run.filter_preference(
            recipients,
            lambda items: filter_opted_out_recipients(
                db_session, items, scene=run.scene, variant=run.variant, department_ids=[""]
            ),
        )


    def send_weekly_report_notification(
        self,
        db_session: Session,
        department_report_data: Dict[str, Any],
        recipients: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """发送部门周报：has_data 发卡片；未生成发短文本。"""
        from app.services.crm_statistics_service import CRMStatisticsService

        department_name = department_report_data.get("department_name")
        if not department_name:
            logger.warning("Department weekly report data missing department name")
            return {
                "success": False,
                "message": "Missing department name in department weekly report data",
                "recipients_count": 0,
                "success_count": 0
            }
        from app.services.notification_scene_catalog import SCENE_DEPARTMENT_WEEKLY

        run, skipped = self._start_department_kpi_run(
            db_session, SCENE_DEPARTMENT_WEEKLY, department_name, recipients, department_report_data.get("end_date")
        )
        if skipped:
            logger.info("Skip department weekly report push: kpi_card disabled")
            return skipped

        recipients, groups = self._department_kpi_audience(
            db_session, run, PERM_WEEKLY_REPORT_TEAM_RECEIVE, "department weekly report"
        )
        if not CRMStatisticsService.weekly_report_has_data(department_report_data):
            message_text = self._format_ungenerated_weekly_report_text(
                start_date=department_report_data.get("start_date"),
                end_date=department_report_data.get("end_date"),
                department_name=department_name,
            )
            logger.info(
                "Department weekly report sending text instead of card: %s reason=not_generated",
                department_name,
            )
            result = self._send_report_text_to_department_review_groups_or_recipients(
                db_session=db_session,
                department_name=department_name,
                recipients=recipients,
                message_text=message_text,
                report_kind="department weekly report",
                groups=groups,
                on_group=run.on_group,
            )
            run.finish(recipients, result.get("failed_recipients") or [], groups=groups)
            return result
        template_vars = self._convert_weekly_report_data_for_feishu(db_session, department_report_data)
        template_id_by_platform = self._get_template_id_by_platform("department_weekly_report")
        result = self._send_report_to_department_review_groups_or_recipients(
            db_session=db_session,
            department_name=department_name,
            recipients=recipients,
            template_id_by_platform=template_id_by_platform,
            template_vars=template_vars,
            notification_type="weekly report",
            report_kind="department weekly report",
            groups=groups,
            on_group=run.on_group,
        )
        run.finish(recipients, result.get("failed_recipients") or [], groups=groups)
        return result


    def send_company_weekly_report_notification(
        self,
        db_session: Session,
        company_weekly_report_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """发送公司周报：has_data 发卡片；未生成发短文本。"""
        from app.services.crm_statistics_service import CRMStatisticsService

        from app.services.notification_scene_catalog import SCENE_COMPANY_WEEKLY, VARIANT_KPI_CARD
        from app.services.notification_registry import PATH_CARD, PATH_EMPTY_TEXT

        run, skipped = self._start_company_kpi_run(
            db_session, SCENE_COMPANY_WEEKLY, company_weekly_report_data.get("end_date")
        )
        if skipped:
            logger.info("Skip company weekly report push: kpi_card disabled")
            return skipped

        all_recipients = self._company_kpi_recipients(
            db_session, run, lambda: self.get_recipients_for_company_weekly_report(db_session)
        )

        if not all_recipients:
            run.finish([])
            logger.warning(f"No recipients found for company weekly report")
            return {
                "success": False,
                "message": f"No recipients found for company weekly report",
                "recipients_count": 0,
                "success_count": 0
            }

        if not CRMStatisticsService.weekly_report_has_data(company_weekly_report_data):
            message_text = self._format_ungenerated_weekly_report_text(
                start_date=company_weekly_report_data.get("start_date"),
                end_date=company_weekly_report_data.get("end_date"),
            )
            logger.info("Company weekly report sending text instead of card: reason=not_generated")
            result = self.send_text_notification_to_recipients(
                recipients=all_recipients,
                message_text=message_text,
                notification_type="company weekly report empty text",
                **_text_bypass_kwargs(SCENE_COMPANY_WEEKLY, VARIANT_KPI_CARD, PATH_EMPTY_TEXT),
            )
            run.finish(all_recipients, result.get("failed_recipients") or [])
            return result
        
        template_vars = self._convert_weekly_report_data_for_feishu(db_session, company_weekly_report_data)
        template_id_by_platform = self._get_template_id_by_platform("company_weekly_report")
        recipients_by_platform = self._group_recipients_by_platform(all_recipients)
        result = self._send_notifications_by_platform(
            recipients_by_platform=recipients_by_platform,
            template_id_by_platform=template_id_by_platform,
            template_vars=template_vars,
            notification_type="company weekly report",
            **_card_bypass_kwargs(SCENE_COMPANY_WEEKLY, VARIANT_KPI_CARD, PATH_CARD),
        )
        run.finish(all_recipients, result.get("failed_recipients") or [])
        return result


    def _convert_weekly_report_data_for_feishu(self, db_session: Session, report_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        将周报数据转换为飞书卡片所需的格式（所有数值和日期转换为字符串）
        
        Args:
            db_session: 数据库会话
            report_data: 原始周报数据
            
        Returns:
            转换后的数据，所有数值和日期字段都转换为字符串
        """
        def _deep_convert(obj: Any) -> Any:
            """递归把数值/date/datetime 转为字符串，适配嵌套结构的周报接口返回。"""
            if isinstance(obj, (int, float)) and not isinstance(obj, bool):
                return str(obj)
            if hasattr(obj, "isoformat"):
                # date/datetime
                try:
                    return obj.isoformat()
                except Exception:
                    return str(obj)
            if isinstance(obj, dict):
                return {k: _deep_convert(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [_deep_convert(v) for v in obj]
            return obj

        converted_data = _deep_convert(report_data)
        
        # 添加字段名映射，用于卡片展示
        from app.services.crm_config_service import add_field_mapping_to_data
        converted_data = add_field_mapping_to_data(converted_data, db_session, "周报")
        
        return converted_data


    def _convert_daily_report_data_for_feishu(self, db_session: Session, report_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        将日报数据转换为飞书卡片所需的格式（所有数值和日期转换为字符串）
        
        Args:
            db_session: 数据库会话
            report_data: 原始日报数据
            
        Returns:
            转换后的数据，所有数值和日期字段都转换为字符串
        """
        import copy

        converted_data = copy.deepcopy(report_data)
        
        # 处理statistics数组中的数值字段
        if 'statistics' in converted_data and isinstance(converted_data['statistics'], list):
            for stats in converted_data['statistics']:
                if isinstance(stats, dict):
                    for key, value in stats.items():
                        # 将所有数值转换为字符串（跳过 bool）
                        if isinstance(value, (int, float)) and not isinstance(value, bool):
                            stats[key] = str(value)
        
        # 处理其他可能的数值和日期字段
        for key, value in converted_data.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool) and key not in ['statistics']:
                converted_data[key] = str(value)
            elif hasattr(value, 'isoformat'):  # 处理date对象
                converted_data[key] = value.isoformat()
        
        # 添加字段名映射，用于卡片展示
        from app.services.crm_config_service import add_field_mapping_to_data
        converted_data = add_field_mapping_to_data(converted_data, db_session, "日报")
        
        return converted_data


    def send_sales_task_notification(
        self,
        db_session: Session,
        task_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """发送销售任务卡片通知"""
        
        task_assignee_id = task_data.get("assignee_id")
        task_assignee_name = task_data.get("assignee_name")
        if not task_assignee_name and not task_assignee_id:
            logger.warning("Sales task data missing assignee name and id")
            return {
                "success": False,
                "message": "Missing assignee name and id in sales task data",
                "recipients_count": 0,
                "success_count": 0
            }
        
        # 获取推送对象 - 销售任务只推送给任务负责人
        recipients = self.get_recipients_for_sales_task(
            db_session=db_session,
            task_assignee_name=task_assignee_name,
            task_assignee_id=task_assignee_id
        )
        
        if not recipients:
            logger.warning(f"No recipients found for sales task of {task_assignee_name}")
            return {
                "success": False,
                "message": f"No recipients found for {task_assignee_name}",
                "recipients_count": 0,
                "success_count": 0
            }
        
        template_vars = self._convert_sales_task_data_for_feishu(db_session, task_data)
        template_id_by_platform = self._get_template_id_by_platform("sales_task")
        recipients_by_platform = self._group_recipients_by_platform(recipients)
        return self._send_notifications_by_platform(
            recipients_by_platform=recipients_by_platform,
            template_id_by_platform=template_id_by_platform,
            template_vars=template_vars,
            notification_type="sales task"
        )


    def _convert_sales_task_data_for_feishu(self, db_session: Session, task_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        将销售任务数据转换为飞书卡片所需的格式（所有数值和日期转换为字符串）
        
        Args:
            db_session: 数据库会话
            task_data: 原始销售任务数据
            
        Returns:
            转换后的数据，所有数值和日期字段都转换为字符串
        """
        converted_data = task_data.copy()
        
        # 处理数值字段
        for key, value in converted_data.items():
            if isinstance(value, (int, float)):
                converted_data[key] = str(value)
            elif hasattr(value, 'isoformat'):  # 处理date对象
                converted_data[key] = value.isoformat()
        
        # 添加字段名映射，用于卡片展示
        from app.services.crm_config_service import add_field_mapping_to_data
        converted_data = add_field_mapping_to_data(converted_data, db_session, "销售任务")
        
        return converted_data

