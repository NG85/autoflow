"""场景登记册与只读管理接口：GET /notification/scenes、/scenes/{scene}、/target-kinds。"""

from typing import Any, Dict, get_args
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.routes import notification as notification_routes
from app.api.routes.notification_schemas import PushNotificationRequest
from app.core.config import settings
from app.services import notification_registry as registry
from app.services.notification_scene_catalog import list_scenes
from app.site_settings import SiteSetting

OUT_OF_CATALOG = {
    "visit_opportunity_review",
    "leader_meeting_review_card",
    "leader_meeting_review_cxo_card",
    "weekly_followup_comment",
    "visit_record_comment",
    "sales_task_created",
    "daily_no_followup_reminder",
    "platform_notification",
}


def _push_types() -> set:
    union = get_args(PushNotificationRequest)[0]
    return {model.model_fields["type"].default for model in get_args(union)}


def _settings(values: Dict[str, Any]):
    def get_setting(name: str) -> Any:
        if name in values:
            return values[name]
        raise AttributeError(name)

    return patch.object(SiteSetting, "get_setting", side_effect=get_setting)


class _User:
    id = "u1"


def _allow(allowed: bool = True):
    return patch.object(
        notification_routes, "_user_has_function_permission", lambda _uid, _perm: allowed
    )


def test_every_push_type_is_registered():
    registered = {t for reg in registry.list_registrations() for t in reg.push_types}
    assert _push_types() <= registered


def test_registry_covers_catalog_plus_eight_out_of_catalog_types():
    scenes = {reg.scene for reg in registry.list_registrations()}
    catalog = {spec.scene for spec in list_scenes()}
    assert catalog <= scenes
    assert scenes - catalog == OUT_OF_CATALOG
    assert {reg.scene for reg in registry.list_registrations() if not reg.in_catalog} == OUT_OF_CATALOG


@pytest.mark.parametrize("reg", registry.list_registrations(), ids=lambda r: r.scene)
def test_registration_is_internally_consistent(reg):
    assert set(reg.allowed_kinds) <= set(registry.TARGET_KINDS)
    if registry.KIND_INSTANCE_ROLE in reg.allowed_kinds:
        assert reg.instance_roles
    if reg.presentation_scope == registry.PRESENTATION_PER_DESTINATION:
        assert reg.presentation_options
    if reg.request_list == registry.REQUEST_LIST_CALLER_DEFINED:
        assert reg.allowed_kinds == (registry.KIND_CALLER_LIST,)
    assert registry.scene_policy_schema(reg.scene)["type"] == "object"


def test_visit_card_values_match_design():
    reg = registry.get_registration("visit_record")
    assert reg.context_type == "visit"
    assert reg.default_audience == "visit_card"
    assert reg.gates == ()
    assert reg.allowed_kinds == ("instance_role", "cc_rule", "department_group")
    assert reg.role_priority == ("recorder", "leader", "configured_cc", "collaborative_participant")
    assert reg.suppress == ("group_replaces_roles",)
    assert reg.billing_unit == "per_event"
    assert not reg.ops_cc_scene and not reg.used_for_access

    vor = registry.get_registration("visit_opportunity_review")
    assert vor.default_audience == "visit_card"
    assert set(vor.allowed_kinds) == set(reg.allowed_kinds) | {"entity_group", "entity_owner"}
    assert [g.env for g in vor.gates] == ["VISIT_OPPORTUNITY_REVIEW_PUSH_ENABLED"]
    assert vor.billing_unit == "none"

    cxo = registry.get_registration("company_highlights")
    assert cxo.context_type == "company"
    assert cxo.default_audience == "cxo"
    assert cxo.request_list == "narrow_only"
    assert cxo.billing_unit == "per_recipient"
    assert cxo.ops_cc_scene and cxo.used_for_access


def test_scene_policy_model_accepts_valid_visit_policy():
    model = registry.scene_policy_model("visit_record")
    policy = model.model_validate(
        {
            "audience": {
                "targets": [
                    {"kind": "instance_role", "roles": ["recorder", "leader"]},
                    {"kind": "cc_rule"},
                    {"kind": "department_group", "group_type": "review", "review_scope": "visit"},
                ],
                "suppress": [{"rule": "group_replaces_roles", "roles": ["leader", "configured_cc"]}],
            },
            "presentation": {"recorder": "recap_lite", "brief_group": "text"},
        }
    )
    assert policy.audience.targets[0].roles == ["recorder", "leader"]


@pytest.mark.parametrize(
    "body",
    [
        {"audience": {"targets": [{"kind": "named_users", "user_ids": ["u"]}]}},
        {"audience": {"targets": [{"kind": "instance_role", "roles": ["owner"]}]}},
        {"audience": {"targets": [{"kind": "cc_rule", "unknown": 1}]}},
        {"groups": {"replaces": []}},
        {"presentation": {"brief_group": "legacy"}},
        {"audience_ref": "visit_card", "audience": {"targets": []}},
        {"audience": {"targets": [{"kind": "cc_rule", "scope": {"level": "department"}}]}},
    ],
)
def test_scene_policy_model_rejects_invalid_visit_policy(body):
    with pytest.raises(ValidationError):
        registry.scene_policy_model("visit_record").model_validate(body)


def test_company_scene_schema_only_offers_company_kinds():
    schema = registry.scene_policy_schema("company_highlights")
    kinds = {
        definition["properties"]["kind"]["const"]
        for definition in schema["$defs"].values()
        if "kind" in definition.get("properties", {})
    }
    assert kinds == {"named_users", "oauth_permission"}


def test_compile_default_visit_policy():
    with _settings({}):
        compiled = registry.compile_legacy_policy("visit_record")
    assert compiled["source"] == "legacy"
    assert compiled["body"]["audience_ref"] == "visit_card"
    assert compiled["body"]["presentation"] == {
        "recorder": "legacy",
        "leader": "legacy",
        "configured_cc": "legacy",
        "collaborative_participant": "legacy",
        "review_group": "legacy",
        "brief_group": "text",
    }
    assert compiled["audience"]["body"] == {
        "targets": [
            {"kind": "instance_role", "roles": ["recorder", "leader", "collaborative_participant"]},
            {"kind": "cc_rule"},
            {"kind": "department_group", "group_type": "review", "review_scope": "visit"},
            {"kind": "department_group", "group_type": "brief"},
        ],
        "suppress": [
            {
                "rule": "group_replaces_roles",
                "group_type": "review",
                "roles": ["leader", "configured_cc"],
                "keep_cc_scopes": ["user"],
            }
        ],
    }
    assert compiled["warnings"] == []
    registry.scene_policy_model("visit_record").model_validate(
        {**compiled["body"], "audience_ref": None, "audience": compiled["audience"]["body"]}
    )


def test_compile_flags_misplaced_replaces():
    raw = {"groups": {"replaces": [], "review": True}, "recipients": {"collaborative_participant": False}}
    with _settings({"visit_record_push_policy": raw}):
        compiled = registry.compile_legacy_policy("visit_record")
    assert any("groups.review" in w for w in compiled["warnings"])
    roles = compiled["audience"]["body"]["targets"][0]["roles"]
    assert roles == ["recorder", "leader"]
    assert compiled["audience"]["body"]["suppress"][0]["roles"] == ["leader", "configured_cc"]


def test_compile_opportunity_review_uses_markdown():
    with _settings({}):
        compiled = registry.compile_legacy_policy("visit_opportunity_review")
    assert set(compiled["body"]["presentation"].values()) == {"markdown"}
    assert compiled["audience"]["audience_id"] == "visit_card"


def test_compile_cxo_audience_uses_named_list_with_fallback():
    policy = {"company_highlights": {"today_highlights": {"enabled": True, "recipient_user_ids": ["u1"]}}}
    with _settings({"report_push_policy": policy}):
        compiled = registry.compile_legacy_policy("leader_meeting_review_cxo_card")
    assert compiled["audience"]["body"]["targets"] == [
        {
            "kind": "named_users",
            "user_ids": ["u1"],
            "fallback_permission": "notification:daily_report_company:receive",
        }
    ]


def test_list_scenes_api_returns_all_registered_scenes():
    with _allow(), _settings({}), patch.object(
        settings, "VISIT_OPPORTUNITY_REVIEW_PUSH_ENABLED", True
    ):
        payload = notification_routes.list_notification_scenes(_User(), None)
    assert payload["code"] == 0
    items = {item["scene"]: item for item in payload["data"]}
    assert set(items) == {reg.scene for reg in registry.list_registrations()}
    visit = items["visit_record"]
    assert visit["routing"] == "instance"
    assert {v["variant"] for v in visit["variants"]} == {"visit_card", "recap_lite"}
    assert visit["gate_status"] == "always_on"
    assert visit["active_policy"] == {"source": "legacy", "version": None}
    assert visit["audience"] == {"audience_id": "visit_card", "version": None}
    vor = items["visit_opportunity_review"]
    assert vor["in_catalog"] is False
    assert vor["variants"] == []
    assert vor["gates"][0] == {
        "env": "VISIT_OPPORTUNITY_REVIEW_PUSH_ENABLED",
        "enabled": True,
        "variants": [],
        "scheduled_only": False,
        "note": None,
    }
    assert vor["gate_status"] == "on"


def test_scene_detail_api_includes_policy_schema_and_audience():
    with _allow(), _settings({}):
        payload = notification_routes.get_notification_scene("visit_record", _User(), None)
    data = payload["data"]
    assert data["policy_schema"]["title"] == "VisitRecordPolicy"
    assert data["active_policy"]["body"]["audience_ref"] == "visit_card"
    assert data["audience"]["audience_id"] == "visit_card"
    assert [k["kind"] for k in data["target_kinds"]] == ["instance_role", "cc_rule", "department_group"]


def test_scene_detail_api_accepts_report_slot_alias():
    with _allow(), _settings({}):
        payload = notification_routes.get_notification_scene("company_daily_report", _User(), None)
    assert payload["data"]["scene"] == "company_daily"


def test_scene_detail_api_unknown_scene_is_404():
    with _allow(), pytest.raises(HTTPException) as exc:
        notification_routes.get_notification_scene("nope", _User(), None)
    assert exc.value.status_code == 404


def test_target_kinds_api_lists_params_and_contexts():
    with _allow():
        payload = notification_routes.list_notification_target_kinds(_User())
    kinds = {item["kind"]: item for item in payload["data"]}
    assert set(kinds) == set(registry.TARGET_KINDS)
    group = kinds["department_group"]
    assert set(group["params_schema"]["properties"]) == {"group_type", "review_scope", "scope"}
    assert group["params_schema"]["required"] == ["group_type"]
    assert group["contexts"] == ["visit", "department"]
    assert kinds["caller_list"]["editable"] is False
    assert "visit_opportunity_review" in kinds["entity_group"]["scenes"]


@pytest.mark.parametrize(
    "call",
    [
        lambda: notification_routes.list_notification_scenes(_User(), None),
        lambda: notification_routes.get_notification_scene("visit_record", _User(), None),
        lambda: notification_routes.list_notification_target_kinds(_User()),
    ],
)
def test_read_apis_require_scene_view_permission(call):
    with _allow(False), pytest.raises(HTTPException) as exc:
        call()
    assert exc.value.status_code == 403
