"""第 4a 期：受众与场景策略版本写接口、抄送规则读写与 event_type 改名、拜访策略旧配置写入拦截。"""

from contextlib import contextmanager
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlmodel import select

from app.api.admin_routes import site_setting as site_setting_routes
from app.api.routes import notification as notification_routes
from app.api.routes.notification_schemas import (
    NotificationAudienceCreateRequest,
    NotificationAudienceVersionCreateRequest,
    NotificationCcRuleCreateRequest,
    NotificationCcRuleUpdateRequest,
    NotificationForkAudienceRequest,
    NotificationPolicyVersionCreateRequest,
    NotificationVersionActivateRequest,
)
from app.models.notification_cc_rule import NotificationCcRule
from app.models.notification_group_binding import NotificationConfigAuditLog
from app.services import notification_pipeline as pipeline_module
from app.services.notification_policy_store import load_active_policy, set_cutover_mode
from app.services.notification_policy_versions import referencing_scenes, validate_audience_body
from tests.notification_snapshot_support import NotificationWorld
from tests.test_notification_pipeline import _push, _visit_context
from tests.test_notification_snapshot_visit_card import (
    RECORD_ID,
    _base_world,
    _visit_record,
    _with_review_and_brief_groups,
)

VISIT = "visit_record"
OPPORTUNITY = "visit_opportunity_review"
CXO_SCENES = ["company_highlights", "leader_meeting_review_cxo_card"]
RECORDER_AND_LEADER = {"targets": [{"kind": "instance_role", "roles": ["recorder", "leader"]}]}


class _User:
    id = "00000000-0000-0000-0000-000000000001"


def _allow(allowed: bool = True, seen: Optional[List[str]] = None):
    def check(_uid, perm):
        if seen is not None:
            seen.append(perm)
        return allowed

    return patch.object(notification_routes, "_user_has_function_permission", check)


@contextmanager
def _samples(run, record: Optional[Dict[str, Any]] = None):
    """样本差异用的拜访记录：vr_001。"""
    record = record or _visit_record()
    with _visit_context(run, record), patch.object(
        pipeline_module,
        "load_visit_subject",
        lambda session, rid: pipeline_module.build_visit_subject(session, rid, dict(record))
        if rid == RECORD_ID
        else None,
    ), _allow():
        yield


def _raises(fn, *args, **kwargs) -> HTTPException:
    with pytest.raises(HTTPException) as exc:
        fn(*args, **kwargs)
    return exc.value


def _activate(**kwargs) -> NotificationVersionActivateRequest:
    return NotificationVersionActivateRequest(**kwargs)


# ---- 受众 ----------------------------------------------------------------------


def test_audience_list_and_detail_start_from_legacy_config():
    world = _with_review_and_brief_groups(_base_world())
    with world.running() as run, _allow():
        items = notification_routes.list_notification_audiences(_User(), run.session)["data"]
        detail = notification_routes.get_notification_audience("visit_card", _User(), run.session)["data"]
        missing = _raises(notification_routes.get_notification_audience, "nope", _User(), run.session)

    by_id = {item["audience_id"]: item for item in items}
    assert set(by_id) == {"visit_card", "cxo"}
    assert by_id["cxo"]["scenes"] == CXO_SCENES
    assert detail["source"] == "legacy"
    assert (detail["active_version"], detail["latest_version"], detail["versions"]) == (None, 0, [])
    assert detail["scenes"] == [VISIT, OPPORTUNITY]
    assert {t["kind"] for t in detail["body"]["targets"]} == {"instance_role", "cc_rule", "department_group"}
    assert missing.status_code == 404


def test_create_audience_copies_or_validates():
    world = _base_world()
    with world.running() as run, _allow():
        copied = notification_routes.create_notification_audience(
            NotificationAudienceCreateRequest(audience_id="east_visit", name="华东拜访", copy_from="visit_card"),
            _User(),
            run.session,
        )["data"]
        legacy = notification_routes.get_notification_audience("visit_card", _User(), run.session)["data"]
        fresh = notification_routes.create_notification_audience(
            NotificationAudienceCreateRequest(audience_id="slim", context_type="visit", body=RECORDER_AND_LEADER),
            _User(),
            run.session,
        )["data"]
        duplicate = _raises(
            notification_routes.create_notification_audience,
            NotificationAudienceCreateRequest(audience_id="visit_card", copy_from="cxo"),
            _User(),
            run.session,
        )
        bad_id = _raises(
            notification_routes.create_notification_audience,
            NotificationAudienceCreateRequest(audience_id="Bad-Id", context_type="visit", body=RECORDER_AND_LEADER),
            _User(),
            run.session,
        )
        wrong_kind = _raises(
            notification_routes.create_notification_audience,
            NotificationAudienceCreateRequest(
                audience_id="wrong",
                context_type="visit",
                body={"targets": [{"kind": "named_users", "user_ids": []}]},
            ),
            _User(),
            run.session,
        )

    assert (copied["source"], copied["active_version"], copied["name"]) == ("version", 1, "华东拜访")
    assert copied["body"] == validate_audience_body("visit", legacy["body"], [])
    assert copied["scenes"] == []
    assert copied["versions"][0]["note"] == "copied from visit_card"
    assert [(t["kind"], t["roles"]) for t in fresh["body"]["targets"]] == [("instance_role", ["recorder", "leader"])]
    assert duplicate.status_code == 409 and duplicate.detail["reason"] == "audience_exists"
    assert bad_id.status_code == 422 and bad_id.detail["errors"][0]["path"] == "audience_id"
    assert wrong_kind.status_code == 422
    assert wrong_kind.detail["errors"][0]["path"].startswith("targets")


def test_audience_version_is_a_draft_until_activated_and_pipeline_follows_it():
    world = _with_review_and_brief_groups(_base_world())
    with world.running() as run, _samples(run):
        saved = notification_routes.create_notification_audience_version(
            "visit_card",
            NotificationAudienceVersionCreateRequest(body=RECORDER_AND_LEADER, expected_version=0, note="精简"),
            _User(),
            run.session,
        )["data"]
        still_legacy = load_active_policy(run.session, OPPORTUNITY)
        stale = _raises(
            notification_routes.create_notification_audience_version,
            "visit_card",
            NotificationAudienceVersionCreateRequest(body=RECORDER_AND_LEADER, expected_version=0),
            _User(),
            run.session,
        )
        wrong_active = _raises(
            notification_routes.activate_notification_audience_version,
            "visit_card", 1, _activate(expected_active_version=1), _User(), run.session,
        )
        activated = notification_routes.activate_notification_audience_version(
            "visit_card", 1, _activate(expected_active_version=0), _User(), run.session
        )["data"]
        detail = notification_routes.get_notification_scene(OPPORTUNITY, _User(), run.session)["data"]
        listed = {
            s["scene"]: s for s in notification_routes.list_notification_scenes(_User(), run.session)["data"]
        }
        set_cutover_mode(run.session, OPPORTUNITY, "pipeline")
        result = _push(run)
        sent = run.delivery_rows()

    assert (saved["version"], saved["is_active"], saved["scenes"]) == (1, False, [VISIT, OPPORTUNITY])
    assert saved["access_change"] == {"required": False, "scenes": []}
    assert [d["scene"] for d in saved["diffs"]] == [VISIT, OPPORTUNITY]
    visit_diff = saved["diffs"][0]
    assert visit_diff["supported"] and visit_diff["sample_size"] == 1 and visit_diff["changed_samples"] == 1
    removed = {d["role"] for d in visit_diff["samples"][0]["diff"] if d["status"] == "removed"}
    assert {"review_group", "brief_group", "configured_cc"} <= removed
    assert still_legacy.audience_version is None
    assert stale.status_code == 409 and stale.detail == {"reason": "version_conflict", "latest_version": 1}
    assert wrong_active.status_code == 409 and wrong_active.detail["active_version"] == 0
    assert (activated["active_version"], activated["latest_version"]) == (1, 1)
    assert detail["audience"]["version"] == 1 and detail["audience"]["source"] == "version"
    assert detail["active_policy"]["source"] == "legacy"
    assert listed[OPPORTUNITY]["audience"] == {"audience_id": "visit_card", "version": 1}
    assert result["groups_count"] == 0
    assert {row["target"] for row in sent} == {"rec", "lead"}


def test_audience_change_on_access_scenes_needs_confirmation():
    world = NotificationWorld()
    world.person("ceo", "CEO")
    world.person("cfo", "CFO")
    ceo, cfo = (str(world.people[k].user_id) for k in ("ceo", "cfo"))
    world.site_settings["report_push_policy"] = {
        "company_highlights": {"today_highlights": {"user_ids": [ceo]}}
    }
    body = {"targets": [{"kind": "named_users", "user_ids": [ceo, cfo]}]}
    with world.running() as run, _allow():
        saved = notification_routes.create_notification_audience_version(
            "cxo", NotificationAudienceVersionCreateRequest(body=body, expected_version=0), _User(), run.session
        )["data"]
        unconfirmed = _raises(
            notification_routes.activate_notification_audience_version,
            "cxo", 1, _activate(expected_active_version=0), _User(), run.session,
        )
        confirmed = notification_routes.activate_notification_audience_version(
            "cxo", 1, _activate(expected_active_version=0, confirm_access_change=True), _User(), run.session
        )["data"]

    assert saved["access_change"] == {"required": True, "scenes": CXO_SCENES}
    assert all(d["supported"] is True for d in saved["diffs"])
    assert unconfirmed.status_code == 409
    assert unconfirmed.detail == {"reason": "access_change_unconfirmed", "scenes": CXO_SCENES}
    assert confirmed["body"]["targets"][0]["user_ids"] == [ceo, cfo]


# ---- 场景策略版本 ----------------------------------------------------------------


def test_policy_versions_save_activate_and_roll_back():
    world = _with_review_and_brief_groups(_base_world())
    with world.running() as run, _samples(run):
        legacy_body = dict(load_active_policy(run.session, OPPORTUNITY).body)
        inline = {"presentation": legacy_body["presentation"], "audience": RECORDER_AND_LEADER}
        save = lambda body, expected: notification_routes.create_notification_scene_version(  # noqa: E731
            OPPORTUNITY,
            NotificationPolicyVersionCreateRequest(body=body, expected_version=expected),
            _User(),
            run.session,
        )["data"]
        activate = lambda v, expected: notification_routes.activate_notification_scene_version(  # noqa: E731
            OPPORTUNITY, v, _activate(expected_active_version=expected), _User(), run.session
        )["data"]

        v1 = save(inline, 0)
        conflict = _raises(save, inline, 0)
        unknown_ref = _raises(save, {"audience_ref": "nope"}, 1)
        invalid = _raises(save, {"audience": {"targets": [{"kind": "oauth_permission"}]}}, 1)
        first = activate(1, 0)
        stale = _raises(activate, 1, 0)
        v2 = save(legacy_body, 1)
        activate(2, 1)
        rolled_back = activate(1, 2)
        missing = _raises(activate, 9, 1)

    assert (v1["version"], v1["is_active"]) == (1, False)
    # 没有 review 群接替，上级从被抑制变为收到
    changes = {(d["status"], d["role"]) for d in v1["diff"]["samples"][0]["diff"]}
    assert {("added", "leader"), ("removed", "review_group"), ("removed", "configured_cc")} <= changes
    assert conflict.status_code == 409 and conflict.detail["latest_version"] == 1
    assert unknown_ref.status_code == 422 and unknown_ref.detail["errors"][0]["path"] == "audience_ref"
    assert invalid.status_code == 422
    assert first["versions"]["active_version"] == 1
    assert first["cutover"]["mode"] == "legacy"
    assert stale.status_code == 409 and stale.detail == {"reason": "active_version_conflict", "active_version": 1}
    assert v2["version"] == 2 and v2["diff"]["changed_samples"] == 1
    assert rolled_back["versions"]["active_version"] == 1
    assert missing.status_code == 404


def test_fork_audience_keeps_the_list_and_detaches_the_scene():
    world = _base_world()
    with world.running() as run, _allow():
        before = load_active_policy(run.session, OPPORTUNITY)
        forked = notification_routes.fork_notification_scene_audience(
            OPPORTUNITY,
            NotificationForkAudienceRequest(audience_id="opportunity_audience", name="商机评估", expected_version=0),
            _User(),
            run.session,
        )["data"]
        after = load_active_policy(run.session, OPPORTUNITY)
        visit_refs = referencing_scenes(run.session, "visit_card")
        fork_refs = referencing_scenes(run.session, "opportunity_audience")
        stale = _raises(
            notification_routes.fork_notification_scene_audience,
            OPPORTUNITY,
            NotificationForkAudienceRequest(audience_id="again", expected_version=0),
            _User(),
            run.session,
        )
        no_audience = _raises(
            notification_routes.fork_notification_scene_audience,
            "review_session",
            NotificationForkAudienceRequest(audience_id="again", expected_version=0),
            _User(),
            run.session,
        )

    assert forked["forked_from"] == "visit_card"
    assert forked["versions"]["active_version"] == 1
    assert (after.source, after.version, after.audience_id, after.audience_version) == (
        "version", 1, "opportunity_audience", 1
    )
    assert after.audience == validate_audience_body("visit", before.audience, [])
    assert after.body["presentation"] == before.body["presentation"]
    assert visit_refs == [VISIT]
    assert fork_refs == [OPPORTUNITY]
    assert stale.status_code == 409
    assert no_audience.status_code == 422


def test_write_routes_need_policy_edit_permission():
    world = NotificationWorld()
    calls = [
        lambda s: notification_routes.create_notification_scene_version(
            OPPORTUNITY, NotificationPolicyVersionCreateRequest(body={}, expected_version=0), _User(), s
        ),
        lambda s: notification_routes.activate_notification_scene_version(
            OPPORTUNITY, 1, _activate(expected_active_version=0), _User(), s
        ),
        lambda s: notification_routes.fork_notification_scene_audience(
            OPPORTUNITY, NotificationForkAudienceRequest(audience_id="x_y", expected_version=0), _User(), s
        ),
        lambda s: notification_routes.create_notification_audience(
            NotificationAudienceCreateRequest(audience_id="x_y", copy_from="visit_card"), _User(), s
        ),
        lambda s: notification_routes.create_notification_audience_version(
            "visit_card", NotificationAudienceVersionCreateRequest(body={}, expected_version=0), _User(), s
        ),
        lambda s: notification_routes.activate_notification_audience_version(
            "visit_card", 1, _activate(expected_active_version=0), _User(), s
        ),
        lambda s: notification_routes.create_notification_cc_rule(
            NotificationCcRuleCreateRequest(scope_type="global", recipient_user_ids=["x"]), _User(), s
        ),
        lambda s: notification_routes.update_notification_cc_rule(1, NotificationCcRuleUpdateRequest(), _User(), s),
        lambda s: notification_routes.delete_notification_cc_rule(1, _User(), s),
    ]
    seen: List[str] = []
    with world.running() as run, _allow(False, seen):
        codes = [_raises(call, run.session).status_code for call in calls]
    assert codes == [403] * len(calls)
    assert set(seen) == {"notification:policy:edit"}


# ---- 抄送规则 ------------------------------------------------------------------


def _uid(world: NotificationWorld, key: str) -> str:
    return str(world.people[key].user_id)


def test_cc_rule_crud_writes_scene_id_audit_and_impact():
    world = _base_world()
    with world.running() as run, _allow():
        created = notification_routes.create_notification_cc_rule(
            NotificationCcRuleCreateRequest(
                scope_type="user",
                scope_user_id=_uid(world, "rec"),
                scope_department_id="ignored",
                recipient_user_ids=[_uid(world, "collab"), _uid(world, "collab")],
                description="协同抄送",
            ),
            _User(),
            run.session,
        )["data"]
        rule_id = created["rule"]["id"]
        stored = run.session.get(NotificationCcRule, rule_id)
        updated = notification_routes.update_notification_cc_rule(
            rule_id,
            NotificationCcRuleUpdateRequest(recipient_user_ids=[_uid(world, "lead")], priority=5),
            _User(),
            run.session,
        )["data"]
        disabled = notification_routes.update_notification_cc_rule(
            rule_id, NotificationCcRuleUpdateRequest(enabled=False), _User(), run.session
        )["data"]
        deleted = notification_routes.delete_notification_cc_rule(rule_id, _User(), run.session)["data"]
        gone = run.session.get(NotificationCcRule, rule_id)
        audit = [
            (log.action, log.target_type)
            for log in run.session.exec(select(NotificationConfigAuditLog).order_by(NotificationConfigAuditLog.id))
        ]
        missing = _raises(notification_routes.delete_notification_cc_rule, rule_id, _User(), run.session)

    rule = created["rule"]
    assert (rule["scene"], rule["scope_type"], rule["scope_department_id"]) == (VISIT, "user", None)
    assert rule["recipient_user_ids"] == [_uid(world, "collab")]
    assert stored is not None and stored.event_type == "visit_record"
    assert created["impact"]["scenes"] == [VISIT, OPPORTUNITY]
    assert created["impact"]["recipients_added"] == [_uid(world, "collab")]
    assert updated["impact"]["recipients_added"] == [_uid(world, "lead")]
    assert updated["impact"]["recipients_removed"] == [_uid(world, "collab")]
    assert updated["rule"]["priority"] == 5 and updated["impact"]["scope_changed"] is False
    assert disabled["impact"]["recipients_removed"] == [_uid(world, "lead")]
    assert disabled["impact"]["scope_changed"] is True
    assert deleted["rule"]["id"] == rule_id and gone is None
    assert audit == [("create", "cc_rule"), ("update", "cc_rule"), ("update", "cc_rule"), ("delete", "cc_rule")]
    assert missing.status_code == 404


@pytest.mark.parametrize(
    "fields, message",
    [
        ({"scope_type": "user"}, "scope_user_id"),
        ({"scope_type": "department"}, "scope_department_id"),
        ({"scope_type": "global", "scene": "company_daily"}, "does not support cc rules"),
        ({"scope_type": "user", "scope_user_id": "not-a-uuid"}, "not a valid user id"),
        ({"scope_type": "global", "recipient_user_ids": ["00000000-0000-0000-0000-00000000dead"]}, "unknown users"),
    ],
)
def test_cc_rule_validation(fields, message):
    world = _base_world()
    with world.running() as run, _allow():
        payload = {"recipient_user_ids": [_uid(world, "collab")], **fields}
        error = _raises(
            notification_routes.create_notification_cc_rule,
            NotificationCcRuleCreateRequest(**payload),
            _User(),
            run.session,
        )
        created = run.session.exec(select(NotificationCcRule)).all()
    assert error.status_code == 422
    assert message in error.detail
    assert len(created) == len(world.cc_rules)


def test_cc_rule_list_and_match_include_legacy_event_type():
    world = _base_world()
    world.cc_rule("user", ["cc_other_dept"], scope_user="rec", event_type="visit_record_card")
    world.cc_rule("global", ["cc_parent_only"], event_type="some_other_event")
    with world.running() as run, _allow():
        list_rules = lambda scene: notification_routes.list_notification_cc_rules(  # noqa: E731
            _User(), run.session, scene=scene, scope_type=None, enabled=None
        )["data"]
        listed, everything = list_rules(VISIT), list_rules(None)
        matched = notification_routes.match_notification_cc_rules(
            _User(), run.session, recorder_user_id=_uid(world, "rec"), scene=VISIT, recorder_department_id="d_east1"
        )["data"]
        bad_scene = _raises(
            notification_routes.match_notification_cc_rules,
            _User(), run.session, recorder_user_id=_uid(world, "rec"), scene="company_daily",
            recorder_department_id=None,
        )

    assert len(listed) == len(everything) - 1
    assert all(item["scene"] == VISIT for item in listed)
    names = {r["name"]: r for r in matched["recipients"]}
    # 已离职的人查不到在职档案，名字为空且不可送达
    assert set(names) == {"按人抄送", "部门抄送", "含子部门抄送", "全局抄送", None, "无账号抄送", "其他部门抄送"}
    assert names["其他部门抄送"]["cc_scope"] == "user"
    assert names[None]["user_id"] == _uid(world, "cc_inactive") and names[None]["deliverable"] is False
    assert names["无账号抄送"]["deliverable"] is False
    assert names["按人抄送"]["platform"] == "feishu"
    assert matched["recorder_department_id"] == "d_east1"
    assert bad_scene.status_code == 422


def test_legacy_event_type_rules_still_send():
    world = _base_world()
    world.cc_rules = []
    world.cc_rule("user", ["cc_user"], scope_user="rec", event_type="visit_record_card")
    with world.running() as run, _visit_context(run, _visit_record()):
        set_cutover_mode(run.session, OPPORTUNITY, "pipeline")
        _push(run)
        sent = {row["target"] for row in run.delivery_rows()}
    assert "cc_user" in sent


# ---- 旧配置写入拦截 ----------------------------------------------------------------


def test_site_settings_rejects_push_policy_writes():
    request = site_setting_routes.SettingUpdate(value={})
    with patch.object(site_setting_routes.SiteSetting, "setting_exists", lambda _n: True), patch.object(
        site_setting_routes.SiteSetting, "update_setting"
    ) as update:
        for name in ("visit_record_push_policy", "report_push_policy"):
            with pytest.raises(HTTPException) as rejected:
                site_setting_routes.update_site_setting(None, None, name, request)
            assert rejected.value.status_code == 400, name
            assert "/notification/scenes/{scene}/versions" in rejected.value.detail, name
        site_setting_routes.update_site_setting(None, None, "title", request)
    assert update.call_count == 1
