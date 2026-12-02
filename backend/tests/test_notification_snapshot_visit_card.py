"""拜访卡片现行推送规则快照：个人、抄送、部门群、接替、卡片样式。

迁移到新流水线前锁定输出；行为有意变化时重写快照并核对 diff。
"""

from contextlib import contextmanager
from typing import Any, Dict, Optional
from unittest.mock import patch

import pytest

from app.services import platform_notification_service as pns_module
from app.services.platform_notification_service import PlatformNotificationService
from app.services.visit_record_insight_reader import (
    PERFORMANCE_VIEW_LEADER,
    PERFORMANCE_VIEW_SALES,
    RECAP_VIEW_LEADER,
    RECAP_VIEW_SALES,
)
from tests.notification_snapshot_support import (
    NotificationWorld,
    assert_matches_snapshot,
    dingtalk,
    feishu,
    lark,
    wecom,
)

RECORD_ID = "vr_001"


def _base_world(*, recorder_account=None, leader_account=None) -> NotificationWorld:
    world = NotificationWorld()
    world.department("d_east", "华东区")
    world.department("d_east1", "华东一部", "d_east")
    world.department("d_west", "华西区")

    world.person("rec", "销售小王", recorder_account or feishu("rec"))
    world.person("lead", "王经理", leader_account or feishu("lead"))
    world.person("collab", "协同小李", feishu("collab"))
    world.person("cc_user", "按人抄送", feishu("cc_user"))
    world.person("cc_dept", "部门抄送", feishu("cc_dept"))
    world.person("cc_child", "含子部门抄送", feishu("cc_child"))
    world.person("cc_parent_only", "父部门不含子部门", feishu("cc_parent_only"))
    world.person("cc_other_dept", "其他部门抄送", feishu("cc_other_dept"))
    world.person("cc_global", "全局抄送", feishu("cc_global"))
    world.person("cc_inactive", "已离职抄送", feishu("cc_inactive"), active=False)
    world.person("cc_disabled", "停用规则抄送", feishu("cc_disabled"))
    world.person("cc_no_oauth", "无账号抄送")

    world.reporting_leaders("rec", ("lead", (leader_account or feishu("lead")).provider))

    world.cc_rule("user", ["cc_user"], scope_user="rec")
    world.cc_rule("department", ["cc_dept"], scope_department_id="d_east1")
    world.cc_rule("department", ["cc_child"], scope_department_id="d_east", include_children=True)
    world.cc_rule("department", ["cc_parent_only"], scope_department_id="d_east")
    world.cc_rule("department", ["cc_other_dept"], scope_department_id="d_west")
    world.cc_rule("global", ["cc_global", "cc_inactive", "cc_no_oauth"])
    world.cc_rule("global", ["cc_disabled"], enabled=False)
    return world


def _visit_record(**overrides: Any) -> Dict[str, Any]:
    record = {
        "record_id": RECORD_ID,
        "recorder": "销售小王",
        "recorder_id": "ask_rec",
        "recorder_department_id": "d_east1",
        "recorder_department_name": "华东一部",
        "form_type": "complete",
        "account_name": "示例客户",
        "visit_communication_method": "面访",
        "collaborative_participants": [
            {"name": "协同小李", "ask_id": "ask_collab"},
            {"name": "外部客户联系人"},
        ],
    }
    record.update(overrides)
    return record


@contextmanager
def _recap_insights():
    insights = {
        RECAP_VIEW_SALES: "sales",
        RECAP_VIEW_LEADER: "leader",
        PERFORMANCE_VIEW_SALES: "perf_sales",
        PERFORMANCE_VIEW_LEADER: "perf_leader",
    }
    with patch.object(
        pns_module, "load_visit_record_insights_by_view", lambda _s, _rid: dict(insights)
    ), patch.object(pns_module, "has_visit_recap_insight", lambda _i: True), patch.object(
        pns_module,
        "load_visit_record_extract_response",
        lambda _s, _rid: {"card_links": ["extract"]},
    ), patch.object(pns_module, "performance_summary_text", lambda value: value or ""):
        yield


def _run(
    world: NotificationWorld,
    *,
    visit_record: Optional[Dict[str, Any]] = None,
    visit_type: str = "form",
    recap: bool = False,
) -> Dict[str, Any]:
    record = visit_record or _visit_record()
    with world.running() as run:
        context = _recap_insights() if recap else _nullcontext()
        with context:
            result = PlatformNotificationService().send_visit_record_notification(
                run.session,
                record_id=RECORD_ID,
                recorder_name=record.get("recorder"),
                recorder_id=record.get("recorder_id"),
                visit_record=record,
                visit_type=visit_type,
            )
        return {
            "result": {
                "card_push_status": str(result.get("card_push_status")),
                "recipients_count": result.get("recipients_count"),
                "success_count": result.get("success_count"),
                "failed": sorted(
                    world.label_for(str(item.get("open_id") or item.get("name")))
                    for item in (result.get("failed_recipients") or [])
                ),
            },
            "deliveries": run.delivery_rows(),
        }


@contextmanager
def _nullcontext():
    yield


def _with_review_and_brief_groups(world: NotificationWorld) -> NotificationWorld:
    world.group_entry("oc_review_east1", department_id="d_east1", notification_type="department_review")
    world.group_entry("oc_brief_east1", department_id="d_east1", notification_type="visit_record")
    return world


def test_default_policy_without_groups():
    assert_matches_snapshot("visit_card__default_no_groups", _run(_base_world()))


def test_link_visit_uses_link_template_for_everyone():
    assert_matches_snapshot(
        "visit_card__link_visit",
        _run(_base_world(), visit_type="link"),
    )


def test_review_and_brief_groups_with_default_replaces():
    world = _with_review_and_brief_groups(_base_world())
    assert_matches_snapshot("visit_card__groups_default_replaces", _run(world))


def test_review_group_with_empty_replaces_keeps_everyone():
    world = _with_review_and_brief_groups(_base_world())
    world.site_settings["visit_record_push_policy"] = {
        "groups": {"review": {"card": "legacy", "replaces": []}}
    }
    assert_matches_snapshot("visit_card__groups_replaces_empty", _run(world))


def test_replaces_written_under_groups_is_ignored():
    world = _with_review_and_brief_groups(_base_world())
    world.site_settings["visit_record_push_policy"] = {
        "groups": {"replaces": [], "review": True, "brief": True}
    }
    assert_matches_snapshot("visit_card__groups_misplaced_replaces", _run(world))


def test_disabled_review_group_sends_no_group_card_and_replaces_nobody():
    world = _with_review_and_brief_groups(_base_world())
    world.site_settings["visit_record_push_policy"] = {"groups": {"review": False}}
    assert_matches_snapshot("visit_card__review_group_disabled", _run(world))


def test_disabled_roles_are_not_pushed():
    world = _base_world()
    world.site_settings["visit_record_push_policy"] = {
        "recipients": {"leader": False, "configured_cc": False}
    }
    assert_matches_snapshot("visit_card__roles_disabled", _run(world))


def test_recap_lite_strategy_for_all_roles_and_groups():
    world = _with_review_and_brief_groups(_base_world())
    world.site_settings["visit_record_push_policy"] = {
        "strategy": "recap_lite",
        "groups": {"review": {"replaces": []}},
    }
    assert_matches_snapshot("visit_card__recap_lite_everywhere", _run(world, recap=True))


def test_recap_lite_only_for_brief_group_changes_brief_to_recap():
    world = _with_review_and_brief_groups(_base_world())
    world.site_settings["visit_record_push_policy"] = {
        "groups": {"brief": {"card": "recap_lite"}}
    }
    assert_matches_snapshot("visit_card__brief_group_recap_lite", _run(world, recap=True))


def test_collaborator_who_is_also_global_cc_gets_the_sales_card():
    world = _base_world()
    world.cc_rule("global", ["collab"])
    assert_matches_snapshot("visit_card__collaborator_also_cc", _run(world))


def test_collaborator_who_is_also_global_cc_survives_review_group():
    world = _with_review_and_brief_groups(_base_world())
    world.cc_rule("global", ["collab"])
    assert_matches_snapshot("visit_card__collaborator_also_cc_with_review_group", _run(world))


def test_leader_also_cc_on_another_platform_gets_two_cards():
    world = _base_world()
    world.person("lead", "王经理", feishu("lead", updated=1), lark("lead", updated=2))
    world.cc_rule("user", ["lead"], scope_user="rec")
    assert_matches_snapshot("visit_card__multi_platform_leader_and_cc", _run(world))


def test_recorder_with_two_platforms_uses_latest_binding():
    world = _base_world()
    world.person("rec", "销售小王", feishu("rec", updated=1), lark("rec", updated=3))
    assert_matches_snapshot("visit_card__recorder_latest_platform", _run(world))


def test_inactive_leader_is_skipped():
    world = _base_world()
    world.person("lead", "王经理", feishu("lead"), active=False)
    assert_matches_snapshot("visit_card__inactive_leader", _run(world))


def test_dingtalk_tenant_uses_dingtalk_form_templates():
    world = NotificationWorld()
    world.department("d_east1", "华东一部")
    world.person("rec", "销售小王", dingtalk("rec"))
    world.person("lead", "王经理", dingtalk("lead"))
    world.reporting_leaders("rec", ("lead", "dingtalk"))
    world.group_entry(
        "cid_review", platform="dingtalk", department_id="d_east1", notification_type="all"
    )
    record = _visit_record(collaborative_participants=[])
    assert_matches_snapshot("visit_card__dingtalk", _run(world, visit_record=record))


@pytest.mark.parametrize("policy", ["legacy", "recap_lite"])
def test_wecom_tenant_cards_and_review_group(policy):
    """企微群不校验 client_id，配了 WECOM_PUSH_BASE_URL 就匹配，并接替上级。"""
    world = NotificationWorld()
    world.department("d_east1", "华东一部")
    world.person("rec", "销售小王", wecom("rec"))
    world.person("lead", "王经理", wecom("lead"))
    world.reporting_leaders("rec", ("lead", "wecom"))
    world.group_entry(
        "wr_review",
        platform="wecom",
        department_id="d_east1",
        notification_type="department_review",
        client_id="wecom_bot",
    )
    world.site_settings["visit_record_push_policy"] = {"strategy": policy}
    record = _visit_record(collaborative_participants=[])
    assert_matches_snapshot(
        f"visit_card__wecom_{policy}",
        _run(world, visit_record=record, recap=policy == "recap_lite"),
    )


def test_wecom_recipients_dropped_when_push_not_configured():
    world = NotificationWorld()
    world.wecom_configured = False
    world.person("rec", "销售小王", wecom("rec"))
    world.person("lead", "王经理", feishu("lead"))
    world.reporting_leaders("rec", ("lead", "feishu"))
    record = _visit_record(collaborative_participants=[])
    assert_matches_snapshot("visit_card__wecom_not_configured", _run(world, visit_record=record))
