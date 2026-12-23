"""Notification & admin policy API routes (modularized by domain)."""

import logging
from fastapi import APIRouter

from app.crm.save_engine import (
    _crm_visit_record_row_to_push_dict,
    push_visit_record_message,
    report_visit_record_billing,
)
from app.services.visit_record_card_push_status import (
    VisitRecordCardPushStatus,
    get_visit_record_card_push_delivery,
    get_visit_record_card_push_status,
    should_skip_duplicate_card_push_callback,
    update_visit_record_card_push_delivery,
)
from app.services.visit_record_card_resend import (
    _load_document_content_for_visit_record_card,
    _revision_from_trigger_key,
    resend_visit_record_card_batch,
)

logger = logging.getLogger(__name__)

from app.api.routes.notification.common import (
    _doc,
    _user_has_function_permission,
    _require_notification_scene_permission,
    _require_known_scene,
    _policy_write_call,
    _require_policy_edit,
    _require_scenes_view,
)
from app.api.routes.notification.push_handlers import (
    router as _push_handlers_router,
    EVENT_REVIEW_INITIAL_EDIT,
    EVENT_REVIEW_LEAD_REVIEW,
    REVIEW_STAGE_CONFIG,
    _normalize_recipient_user_ids,
    _resolve_review_recipients_by_stage,
    _build_review_session_jump_url,
    _append_query_params,
    _build_comment_notification_message,
    _build_sales_task_created_message,
    _handle_visit_record_card_push,
    _visit_card_batch_id,
    _save_visit_record_card_payload,
    _resolve_daily_no_followup_check_date,
    _build_daily_no_followup_reminder_jump_url,
    _build_daily_no_followup_reminder_message,
    _resolve_daily_no_followup_reminder_recipients,
    _recorder_ids_with_visit_on_date,
    _handle_daily_no_followup_reminder_push,
    _build_review_session_message,
    _dispatch_text_notification_batch,
    _handle_review_session_push,
    _handle_weekly_followup_comment_push,
    _handle_visit_record_comment_push,
    _handle_sales_task_created_push,
    _handle_platform_notification_push,
    _handle_company_today_highlights_push,
    _handle_department_today_highlights_push,
    _handle_sales_today_highlights_push,
    _handle_weekly_visit_report_push,
    _handle_daily_visit_report_push,
    _handle_visit_opportunity_review_push,
    _handle_leader_meeting_review_cxo_card_push,
    _handle_leader_meeting_review_card_push,
    push_notification_api,
)
from app.api.routes.notification.scenes_and_preview import (
    router as _scenes_and_preview_router,
    list_notification_scenes,
    get_notification_scene,
    list_notification_target_kinds,
    preview_notification_recipients,
    preview_notification_policy,
    _company_preview_data,
    _department_preview_resolver,
    _personal_preview_resolver,
    _context_preview_data,
)
from app.api.routes.notification.deliveries import (
    router as _deliveries_router,
    list_notification_deliveries,
    get_notification_delivery_batch,
    retry_notification_delivery_batch,
    list_notification_shadow_diffs,
    requeue_visit_record_card_api,
)
from app.api.routes.notification.policies_and_audiences import (
    router as _policies_and_audiences_router,
    list_notification_scene_versions,
    get_notification_scene_cutover,
    update_notification_scene_cutover,
    create_notification_scene_version,
    activate_notification_scene_version,
    fork_notification_scene_audience,
    list_notification_audiences,
    get_notification_audience,
    create_notification_audience,
    create_notification_audience_version,
    activate_notification_audience_version,
)
from app.api.routes.notification.rules_groups_and_preferences import (
    router as _rules_groups_and_preferences_router,
    _cc_rule_call,
    list_notification_cc_rules,
    match_notification_cc_rules,
    create_notification_cc_rule,
    update_notification_cc_rule,
    delete_notification_cc_rule,
    _group_binding_call,
    list_notification_group_bindings,
    create_notification_group_binding,
    update_notification_group_binding,
    delete_notification_group_binding,
    list_notification_entity_groups,
    list_my_notification_preferences,
    update_my_notification_preference,
)

router = APIRouter(prefix="/notification")
router.include_router(_scenes_and_preview_router)
router.include_router(_deliveries_router)
router.include_router(_policies_and_audiences_router)
router.include_router(_rules_groups_and_preferences_router)
router.include_router(_push_handlers_router)
