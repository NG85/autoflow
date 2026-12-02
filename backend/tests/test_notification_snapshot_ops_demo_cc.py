"""OPS 抄送场景白名单与 DEMO 抄送事件白名单的现行匹配快照。"""

from unittest.mock import patch

from app.core.config import settings
from app.services.platform_notification_service import (
    _demo_cc_event_allowed,
    ops_cc_scene_allowed,
)
from tests.notification_snapshot_support import assert_matches_snapshot

OPS_CALLS = (
    ("company_daily", None),
    ("company_daily", "summary_md"),
    ("company_weekly", None),
    ("company_weekly", "visit_report"),
    ("company_highlights", "today_highlights"),
    ("department_daily", "summary_md"),
    ("department_weekly", "visit_report"),
    ("company_daily_report", None),
    ("", None),
)

OPS_CONFIGS = {
    "unset_uses_default": None,
    "empty_list_uses_default": [],
    "scene_only": ["company_daily"],
    "scene_variant": ["company_daily.summary_md", "department_weekly.visit_report"],
    "alias_and_case": ["Company_Daily_Report", "COMPANY_WEEKLY.VISIT_REPORT"],
    "invalid_entries": ["company_daily.", ".summary_md", "unknown_scene"],
}

DEMO_SOURCES = (
    "visit_record",
    "sales daily report",
    "company daily report",
    "company daily report empty text",
    "department report",
    "department_review",
    "comment notification",
    "company weekly report",
    "department weekly report",
    "",
)

DEMO_CONFIGS = {
    "unset_allows_all": None,
    "empty_allows_all": [],
    "all_token": ["ALL"],
    "exact_match": ["visit_record", "Company Daily Report"],
    "blank_items_only": [" ", ""],
}


def test_ops_cc_scene_matrix():
    data = {}
    for label, configured in OPS_CONFIGS.items():
        with patch.object(settings, "OPS_CC_SCENES", configured):
            data[label] = {
                f"{scene or '<empty>'}.{variant or '*'}": ops_cc_scene_allowed(scene, variant)
                for scene, variant in OPS_CALLS
            }
    assert_matches_snapshot("ops_demo_cc__ops_scenes", data)


def test_demo_cc_event_matrix():
    data = {}
    for label, configured in DEMO_CONFIGS.items():
        with patch.object(settings, "DEMO_CC_EVENTS", configured):
            data[label] = {
                source or "<empty>": _demo_cc_event_allowed(source) for source in DEMO_SOURCES
            }
    assert_matches_snapshot("ops_demo_cc__demo_events", data)
