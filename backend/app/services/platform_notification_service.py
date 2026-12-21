import copy
import logging
import re
from collections import defaultdict
from typing import List, Dict, Any, Callable, Iterable, Optional, Tuple

import requests

from uuid import UUID

from app.utils.redis_client import redis_client

from sqlmodel import Session
from app.models.user_oauth_account import (
    oauth_push_receive_id,
    select_latest_oauth_account,
)
from app.repositories.user_profile import user_profile_repo
from app.repositories.department_mirror import department_mirror_repo
from app.platforms.constants import (
    PLATFORM_DINGTALK,
    PLATFORM_FEISHU,
    PLATFORM_LARK,
    PLATFORM_WECOM,
)
from app.site_settings import SiteSetting
from app.platforms.feishu.client import feishu_client
from app.platforms.lark.client import lark_client
from app.platforms.dingtalk.client import dingtalk_client
from app.platforms.wecom.push_client import wecom_push_client
from app.core.config import settings
from app.core.db import savepoint
from app.services.oauth_service import oauth_client
from app.services.visit_record_push_recipients import (
    filter_recipient_list_by_active_open_ids,
    log_skip_inactive_visit_recipient,
)
from app.services.notification_group_bindings import entry_usable_by_current_app
from app.services.notification_deliveries import (
    ENTITY_VISIT,
    STATUS_FAILED,
    STATUS_SENT,
    STATUS_SKIPPED,
    SUPPRESSED_BY_DUPLICATE,
    SUPPRESSED_BY_REVIEW_GROUP,
    DeliveryBatch,
    visit_trigger_key,
)
from app.services.notification_recipient_identity import collapse_to_latest_platform
from app.services.visit_record_cc_resolver import resolve_visit_record_cc_recipients
from app.services.visit_record_card_push_status import (
    resolve_card_push_status_after_retry,
    resolve_card_push_status_from_notification_result,
)
from app.services.visit_record_push_errors import split_failed_recipients_by_retryable
from app.services.notification_policy_store import (
    CUTOVER_LEGACY,
    CUTOVER_PIPELINE,
    CUTOVER_SHADOW,
    get_cutover_mode,
)
from app.services.visit_record_push_policy import (
    CARD_LEGACY,
    CARD_RECAP_LITE,
    DEFAULT_VISIT_RECORD_PUSH_POLICY,
    RECIPIENT_TYPES,
    VALID_CARDS,
    VisitRecordPushPolicy,
    filter_recipients_by_policy,
    load_visit_record_push_policy,
    parse_visit_record_push_policy,
)
from app.services.visit_record_recap_card import (
    RecapLiteCard,
    build_recap_lite_card,
    build_visit_basic_wecom_template_card,
    performance_summary_text,
)
from app.services.visit_record_extract_reader import load_visit_record_extract_response
from app.services.visit_record_insight_reader import (
    PERFORMANCE_VIEW_LEADER,
    PERFORMANCE_VIEW_SALES,
    RECAP_VIEW_LEADER,
    RECAP_VIEW_SALES,
    has_visit_recap_insight,
    load_visit_record_insights_by_view,
    recap_view_for_role,
)
from app.platforms.notification_types import (
    PERM_DAILY_REPORT_COMPANY_RECEIVE,
    PERM_DAILY_REPORT_PERSONAL_RECEIVE,
    PERM_DAILY_REPORT_TEAM_RECEIVE,
    PERM_WEEKLY_REPORT_COMPANY_RECEIVE,
    PERM_WEEKLY_REPORT_TEAM_RECEIVE,
)
from app.utils.im_applink import rewrite_im_content_urls

logger = logging.getLogger(__name__)


from app.services.platform_notification import (
    NotificationCCMixin,
    NotificationCommentAndGenericMixin,
    NotificationRecipientsMixin,
    NotificationReportMixin,
    NotificationTransportMixin,
    NotificationVisitRecordMixin,
)
from app.services.platform_notification.helpers import (
    _report_groups,
    _record_failed_recipient,
    _FULL_LINE_MD_LINK,
    _COMMENT_QUOTE_PREFIXES,
    _INVALID_TENANT_TOKEN_API_CODES,
    _INVALID_TENANT_TOKEN_MARKERS,
    _is_invalid_tenant_token_error,
    _DEPARTMENT_REVIEW_VISIT_TYPES,
    _DEPARTMENT_REVIEW_REPORT_TYPES,
    _department_group_entry_matches_notification_type,
    _parse_cc_provider,
    OPS_CC_DEFAULT_SCENES,
    _parse_ops_cc_provider,
    _parse_demo_cc_provider,
    _parse_ops_cc_scene_entry,
    _configured_ops_cc_scenes,
    ops_cc_scene_allowed,
    _ops_cc_log_source,
    _demo_cc_event_allowed,
    _DEFAULT_CARD_TEMPLATES,
    _DEFAULT_VISIT_RECORD_TEMPLATES,
    _legacy_visit_presentation,
    _push_policy_from_presentation,
    _iso_text,
    _card_bypass_kwargs,
    _text_bypass_kwargs,
    _COMPANY_PERMISSION_RECIPIENT,
)


class PlatformNotificationService(
    NotificationCCMixin,
    NotificationTransportMixin,
    NotificationRecipientsMixin,
    NotificationVisitRecordMixin,
    NotificationReportMixin,
    NotificationCommentAndGenericMixin,
):
    """多平台推送服务 - 基于用户档案进行消息推送，支持飞书、Lark、钉钉和企业微信。"""


# 全局推送服务实例
platform_notification_service = PlatformNotificationService()
