"""本次拜访商机评估现行推送快照：名单沿用拜访卡片，正文是同一份 Markdown。"""

from typing import Any, Dict, Optional
from unittest.mock import patch

from app.core.config import settings
from app.models.crm_sales_visit_records import CRMSalesVisitRecord
from app.services import visit_opportunity_review_push as vor_module
from app.services.visit_opportunity_review_push import handle_visit_opportunity_review_push
from tests.notification_snapshot_support import (
    NotificationWorld,
    assert_matches_snapshot,
    dingtalk,
    lark,
    wecom,
)
from tests.test_notification_snapshot_visit_card import (
    RECORD_ID,
    _base_world,
    _visit_record,
    _with_review_and_brief_groups,
)

CONTENT = "MD[opportunity-review]\n\n商机推进评估正文"


def _run(
    world: NotificationWorld,
    *,
    enabled: bool = True,
    delivery: str = "card",
    visit_record: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    record = visit_record or _visit_record()
    with world.running() as run:
        CRMSalesVisitRecord.__table__.create(run.session.get_bind())
        run.session.add(CRMSalesVisitRecord(id=1, record_id=RECORD_ID))
        run.session.commit()
        with patch.object(settings, "VISIT_OPPORTUNITY_REVIEW_PUSH_ENABLED", enabled), patch.object(
            vor_module, "_crm_visit_record_row_to_push_dict", lambda _row: dict(record)
        ), patch.object(vor_module, "fill_sales_visit_record_fields", lambda data, _s: data):
            result = handle_visit_opportunity_review_push(
                run.session,
                record_id=RECORD_ID,
                content=CONTENT,
                title="商机评估",
                opportunity_id="opp_1",
                delivery=delivery,
            )
        return {
            "result": {
                key: result.get(key)
                for key in (
                    "success",
                    "skipped",
                    "reason",
                    "recipients_count",
                    "groups_count",
                    "success_count",
                )
            },
            "deliveries": run.delivery_rows(),
        }


def test_disabled_push_sends_nothing():
    assert_matches_snapshot(
        "visit_opportunity_review__disabled",
        _run(_with_review_and_brief_groups(_base_world()), enabled=False),
    )


def test_same_people_as_visit_card_without_groups():
    assert_matches_snapshot("visit_opportunity_review__no_groups", _run(_base_world()))


def test_review_and_brief_groups_both_receive_markdown():
    assert_matches_snapshot(
        "visit_opportunity_review__groups_default_replaces",
        _run(_with_review_and_brief_groups(_base_world())),
    )


def test_policy_role_and_group_switches_apply():
    world = _with_review_and_brief_groups(_base_world())
    world.site_settings["visit_record_push_policy"] = {
        "recipients": {"collaborative_participant": False},
        "groups": {"brief": False, "review": {"replaces": []}},
    }
    assert_matches_snapshot("visit_opportunity_review__policy_switches", _run(world))


def test_post_delivery_on_feishu():
    assert_matches_snapshot(
        "visit_opportunity_review__post_delivery",
        _run(_base_world(), delivery="post"),
    )


def test_message_type_per_platform():
    world = NotificationWorld()
    world.department("d_east1", "华东一部")
    world.person("rec", "销售小王", lark("rec"))
    world.person("lead", "王经理", dingtalk("lead"))
    world.person("cc_wecom", "企微抄送", wecom("cc_wecom"))
    world.reporting_leaders("rec", ("lead", "dingtalk"))
    world.cc_rule("user", ["cc_wecom"], scope_user="rec")
    record = _visit_record(collaborative_participants=[])
    assert_matches_snapshot(
        "visit_opportunity_review__platforms",
        _run(world, visit_record=record),
    )
