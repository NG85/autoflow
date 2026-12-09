"""日/周拜访报告 Markdown 投递：解析部门、收件人，发飞书卡片或 post。"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from sqlmodel import Session

if TYPE_CHECKING:
    from app.services.notification_company import CompanyRun

from app.platforms.constants import (
    PLATFORM_DINGTALK,
    PLATFORM_FEISHU,
    PLATFORM_LARK,
    PLATFORM_WECOM,
)
from app.platforms.notification_types import (
    PERM_DAILY_REPORT_TEAM_RECEIVE,
    PERM_WEEKLY_REPORT_TEAM_RECEIVE,
)
from app.repositories.department_mirror import department_mirror_repo
from app.services.notification_delivery_preference import filter_opted_out_recipients
from app.services.notification_scene_catalog import (
    SCENE_COMPANY_DAILY,
    SCENE_COMPANY_WEEKLY,
    SCENE_DEPARTMENT_DAILY,
    SCENE_DEPARTMENT_WEEKLY,
    VARIANT_SUMMARY_MD,
)
from app.services.report_push_policy import load_report_push_policy

logger = logging.getLogger(__name__)

COMPANY_SCENES = frozenset({SCENE_COMPANY_DAILY, SCENE_COMPANY_WEEKLY})
DEPARTMENT_SCENES = frozenset({SCENE_DEPARTMENT_DAILY, SCENE_DEPARTMENT_WEEKLY})
DAILY_SCENES = frozenset({SCENE_COMPANY_DAILY, SCENE_DEPARTMENT_DAILY})
WEEKLY_SCENES = frozenset({SCENE_COMPANY_WEEKLY, SCENE_DEPARTMENT_WEEKLY})


def no_record_message(
    *,
    weekly: bool,
    report_date: Optional[date] = None,
    week_start: Optional[date] = None,
    week_end: Optional[date] = None,
    department_name: str = "",
    summary_missing: bool = False,
) -> str:
    """与定时任务短文本一致：没有 Markdown 正文时仍发一条无记录说明。"""
    from app.services.platform_notification_service import PlatformNotificationService

    dept = (department_name or "").strip() or None
    if weekly:
        return PlatformNotificationService._format_ungenerated_weekly_report_text(
            start_date=week_start,
            end_date=week_end,
            department_name=dept,
        )
    return PlatformNotificationService._format_empty_daily_report_text(
        report_date=report_date,
        department_name=dept,
        summary_missing=summary_missing,
    )


def parse_iso_date(value: Any, *, field: str) -> date:
    if isinstance(value, date):
        return value
    raw = str(value or "").strip()
    if not raw:
        raise ValueError(f"{field} is required")
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{field} must be YYYY-MM-DD") from exc


def _weekly_profile_leader_department_names(db_session: Session) -> set[str]:
    """周报定时任务在 OAuth 部门负责人为空时的档案回退。"""
    from app.repositories.user_profile import user_profile_repo

    names: set[str] = set()
    dept_managers = user_profile_repo.get_all_departments_with_managers(db_session)
    for dept_name, manager in (dept_managers or {}).items():
        name = str(dept_name or "").strip()
        if not name or manager is None:
            continue
        oauth_user = getattr(manager, "oauth_user", None)
        open_id = getattr(oauth_user, "open_id", None)
        platform = getattr(oauth_user, "provider", None)
        if open_id and platform:
            names.add(name)
    return names


def department_names_for_report_push(db_session: Session, *, weekly: bool) -> set[str]:
    """与部门日/周报定时任务相同的部门名称集合：有负责人，或配置了部门日报群。"""
    from app.services.oauth_service import oauth_client
    from app.services.platform_notification_service import platform_notification_service

    leaders = oauth_client.get_departments_with_leaders() or {}
    if weekly and not leaders:
        names = _weekly_profile_leader_department_names(db_session)
    elif weekly:
        names = {str(name).strip() for name in leaders if str(name or "").strip()}
    else:
        names = {
            str(name).strip()
            for name, managers in leaders.items()
            if str(name or "").strip() and managers
        }

    groups = platform_notification_service.get_department_names_with_review_group(
        db_session=db_session
    )
    names.update(str(name).strip() for name in groups if str(name or "").strip())
    return names


def resolve_department(
    db_session: Session,
    *,
    department_id: Optional[str] = None,
    department_name: Optional[str] = None,
) -> Tuple[str, str]:
    dept_id = str(department_id or "").strip()
    dept_name = str(department_name or "").strip()
    if dept_id and not dept_name:
        dept_name = department_mirror_repo.get_department_name_by_id(db_session, dept_id) or ""
    if dept_name and not dept_id:
        ids = department_mirror_repo.get_department_ids_by_name(db_session, dept_name)
        dept_id = ids[0] if ids else ""
    return dept_id, dept_name


def department_ids_for_opt_out(
    db_session: Session,
    *,
    department_id: str,
    department_name: str,
) -> List[str]:
    if department_id:
        return [department_id]
    if department_name:
        return department_mirror_repo.get_department_ids_by_name(db_session, department_name) or [""]
    return [""]


def resolve_markdown_targets(
    db_session: Session,
    *,
    scene: str,
    variant: str,
    department_id: str = "",
    department_name: str = "",
    run: Optional["CompanyRun"] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
    """返回 (recipients, groups, skip_reason)。群和个人都要发（“有群只发群”已在这里处理）。

    传 run 时由它决定受众来源（现行或流水线），并记下被退订滤掉、被群接替的人。
    部门场景的 run 是 DepartmentRun（见 department_run）。
    """
    from app.services.platform_notification_service import platform_notification_service

    if scene not in COMPANY_SCENES and scene not in DEPARTMENT_SCENES:
        return [], [], "unsupported_scene"
    policy = load_report_push_policy()
    named_ids = policy.override_user_ids(scene, variant)
    groups: List[Dict[str, Any]] = []

    def named_recipients() -> List[Dict[str, Any]]:
        return platform_notification_service.recipients_from_user_ids(
            db_session, named_ids, recipient_type="variant_override"
        )

    def company_legacy() -> List[Dict[str, Any]]:
        # 指定了 recipient_user_ids 就只发给这些人，不再走定时任务的默认资格。
        if named_ids:
            return named_recipients()
        if scene == SCENE_COMPANY_WEEKLY:
            return platform_notification_service.get_recipients_for_company_weekly_report(db_session)
        return platform_notification_service.get_recipients_for_company_daily_report(db_session)

    def department_legacy() -> List[Dict[str, Any]]:
        # 部门场景指定了名单也只发名单，不改发部门群。
        if named_ids:
            return named_recipients()
        recipients = platform_notification_service.resolve_department_report_recipients(
            db_session, department_name
        )
        perm = (
            PERM_WEEKLY_REPORT_TEAM_RECEIVE
            if scene == SCENE_DEPARTMENT_WEEKLY
            else PERM_DAILY_REPORT_TEAM_RECEIVE
        )
        return platform_notification_service._filter_recipients_by_receive_permission(
            db_session,
            recipients,
            perm,
            report_kind=f"{scene} {variant}",
        )

    def department_groups() -> List[Dict[str, Any]]:
        if named_ids:
            return []
        return platform_notification_service._get_group_chats_by_department(
            department_id=department_id or None,
            department_name=department_name,
            notification_type="department_review",
            db_session=db_session,
            review_scope="report",
        )

    dept_ids = department_ids_for_opt_out(
        db_session, department_id=department_id, department_name=department_name
    )

    def opt_out(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return filter_opted_out_recipients(
            db_session,
            items,
            scene=scene,
            variant=variant,
            department_ids=dept_ids,
        )

    if scene in COMPANY_SCENES:
        recipients = (run.recipients(company_legacy) if run is not None else company_legacy()) or []
        recipients = run.filter_preference(recipients, opt_out) if run is not None else opt_out(recipients)
    else:
        if not department_name and _needs_department(run, named_ids, variant):
            return [], [], "department_required"
        if run is not None:
            recipients, groups = run.resolve(department_legacy, department_groups, opt_out)
        else:
            recipients, groups = opt_out(department_legacy()), department_groups()
            if groups:
                recipients = []
    if not recipients and not groups:
        return [], [], "no_deliverable_recipients"
    return recipients, groups, None


def _needs_department(run: Optional["CompanyRun"], named_ids: List[str], variant: str) -> bool:
    """只发指定名单时不需要部门；流水线模式看变体受众里是否只有指定名单。"""
    if run is not None and run.uses_pipeline:
        targets = (run.policy.audience_for(variant) or {}).get("targets") or []
        return any(isinstance(t, dict) and t.get("kind") != "named_users" for t in targets) or not targets
    return not named_ids


def department_run(
    db_session: Session,
    *,
    scene: str,
    variant: str,
    trigger_key: str,
    department_id: str = "",
    department_name: str = "",
):
    """部门 Markdown 推送的 run：查群按请求里的部门 id，退订按本部门。"""
    from app.services.notification_department import DepartmentRun, DepartmentSubject

    subject = DepartmentSubject(
        department_name=department_name,
        group_department_id=department_id or None,
        opt_out_department_ids=department_ids_for_opt_out(
            db_session, department_id=department_id, department_name=department_name
        ),
    )
    return DepartmentRun.for_department(db_session, scene, variant, trigger_key, subject)


def send_markdown_messages(
    db_session: Session,
    *,
    content: str,
    title: Optional[str],
    delivery: str,
    recipients: List[Dict[str, Any]],
    groups: List[Dict[str, Any]],
    ops_cc_scene: Optional[str] = None,
    ops_cc_variant: Optional[str] = None,
    demo_cc_source: Optional[str] = None,
    on_group: Optional[Callable[[Dict[str, Any], Optional[str]], None]] = None,
) -> Dict[str, Any]:
    from app.services.platform_notification_service import (
        ops_cc_scene_allowed,
        platform_notification_service,
    )

    delivery_mode = (delivery or "card").strip().lower() or "card"
    failed: List[Dict[str, Any]] = []
    ops_cc_wanted = bool(ops_cc_scene) and ops_cc_scene_allowed(ops_cc_scene, ops_cc_variant)
    if ops_cc_wanted or demo_cc_source:
        try:
            card = platform_notification_service.build_feishu_markdown_card(content, title=title)
        except Exception as exc:
            logger.warning(
                "CC markdown card build failed ops_scene=%s demo=%s: %s",
                ops_cc_scene,
                demo_cc_source,
                exc,
                exc_info=True,
            )
            card = None
        else:
            if ops_cc_wanted:
                try:
                    platform_notification_service._ops_cc_platform_card(
                        card,
                        scene=ops_cc_scene,
                        variant=ops_cc_variant,
                        dingtalk_text=content,
                    )
                except Exception as exc:
                    logger.warning(
                        "Ops CC markdown failed scene=%s variant=%s: %s",
                        ops_cc_scene,
                        ops_cc_variant,
                        exc,
                        exc_info=True,
                    )
            if demo_cc_source:
                try:
                    platform_notification_service._demo_cc_platform_card(
                        card,
                        source=demo_cc_source,
                        dingtalk_text=content,
                    )
                except Exception as exc:
                    logger.warning(
                        "Demo CC markdown failed source=%s: %s",
                        demo_cc_source,
                        exc,
                        exc_info=True,
                    )
    success_count = 0
    if groups:
        success_count = _send_markdown_to_groups(
            platform_notification_service,
            groups,
            content,
            title=title,
            delivery=delivery_mode,
            on_result=on_group,
        )
        if not recipients:
            return {
                "success_count": success_count,
                "failed_recipients": failed,
                "sent_to_groups": True,
                "recipients_count": len(groups),
            }

    for recipient in recipients:
        uid = str(recipient.get("user_id") or recipient.get("userId") or "").strip()
        if not uid:
            failed.append({"recipient": recipient.get("name"), "message": "missing user_id"})
            continue
        try:
            result = platform_notification_service.send_platform_notification(
                db_session,
                recipient_user_id=uid,
                content=content,
                content_type="markdown",
                title=title,
                delivery=delivery_mode,
            )
        except Exception as exc:
            logger.warning("markdown report send failed user=%s: %s", uid, exc, exc_info=True)
            failed.append({"recipient_user_id": uid, "message": str(exc)})
            continue
        if result.get("success"):
            success_count += 1
        else:
            failed.append({"recipient_user_id": uid, "message": result.get("message")})
    return {
        "success_count": success_count,
        "failed_recipients": failed,
        "sent_to_groups": bool(groups),
        "recipients_count": len(recipients) + len(groups),
    }


def _send_markdown_to_groups(
    service,
    groups: List[Dict[str, Any]],
    content: str,
    *,
    title: Optional[str],
    delivery: str,
    on_result: Optional[Callable[[Dict[str, Any], Optional[str]], None]] = None,
) -> int:
    by_platform: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for group in groups:
        platform = str(group.get("platform") or "").strip()
        if platform:
            by_platform[platform].append(group)
    success = 0
    for platform, chats in by_platform.items():
        if platform in (PLATFORM_FEISHU, PLATFORM_LARK):
            if delivery == "post":
                payload = service.build_feishu_post_markdown(content, title=title)
                msg_type = "post"
            else:
                payload = service.build_feishu_markdown_card(content, title=title)
                msg_type = "interactive"
        elif platform == PLATFORM_DINGTALK:
            payload = content
            msg_type = "text"
        elif platform == PLATFORM_WECOM:
            from app.platforms.wecom.text_notice import build_link_notice_from_markdown

            payload = build_link_notice_from_markdown(
                content,
                title=title or "",
                desc=(title or "通知")[:16],
                task_prefix="md",
            )
            msg_type = "template_card"
        else:
            if on_result is not None:
                for chat in chats:
                    if chat.get("chat_id"):
                        on_result(chat, f"Unsupported platform: {platform}")
            continue
        success += service._send_content_to_group_chats(
            platform=platform,
            group_chats=chats,
            content=payload,
            msg_type=msg_type,
            on_result=on_result,
        )
    return success


def empty_push_result(
    *,
    scene: str,
    variant: str,
    skipped: bool = False,
    skip_reason: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    result = {
        "success": True,
        "skipped": skipped,
        "sent": False,
        "scene": scene,
        "variant": variant,
        "recipients_count": 0,
        "success_count": 0,
        "failed_recipients": [],
    }
    if skip_reason:
        result["skip_reason"] = skip_reason
    if extra:
        result.update(extra)
    return result
