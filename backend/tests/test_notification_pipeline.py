"""推送流水线（第 2 期）：商机评估的影子比对、切换、批次重推，以及策略预览与发送记录接口。"""

from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlmodel import select

from app.api.routes import notification as notification_routes
from app.api.routes.notification_schemas import (
    NotificationCutoverUpdateRequest,
    NotificationPolicyPreviewRequest,
)
from app.core.config import settings
from app.crm import save_engine
from app.models.crm_sales_visit_records import CRMSalesVisitRecord
from app.models.notification_delivery import NotificationDelivery
from app.models.notification_policy import (
    NotificationDeliveryPayload,
    NotificationPolicyVersion,
    NotificationSceneCutover,
)
from app.models.user_oauth_account import UserOAuthAccount
from app.services import notification_pipeline as pipeline_module
from app.services import visit_opportunity_review_push as vor_module
from app.services.notification_deliveries import compute_batch_id, purge_expired_deliveries
from app.services.notification_policy_store import (
    PolicyValidationError,
    get_cutover_mode,
    load_active_policy,
    set_cutover_mode,
    validate_policy_body,
)
from app.services.notification_retry import RetryUnavailable, retry_batch
from app.services.visit_opportunity_review_push import handle_visit_opportunity_review_push
from tests.notification_snapshot_support import (
    NotificationWorld,
    dingtalk,
    feishu,
    lark,
    wecom,
)
from tests.test_notification_snapshot_visit_card import (
    RECORD_ID,
    _base_world,
    _visit_record,
    _with_review_and_brief_groups,
)

SCENE = "visit_opportunity_review"
CONTENT = "MD[opportunity-review]\n\n商机推进评估正文"


class _User:
    id = "00000000-0000-0000-0000-000000000001"


def _allow(allowed: bool = True, seen: Optional[List[str]] = None):
    def check(_uid, perm):
        if seen is not None:
            seen.append(perm)
        return allowed

    return patch.object(notification_routes, "_user_has_function_permission", check)


@contextmanager
def _visit_context(run, record: Dict[str, Any]):
    CRMSalesVisitRecord.__table__.create(run.session.get_bind())
    run.session.add(CRMSalesVisitRecord(id=1, record_id=RECORD_ID))
    run.session.commit()
    to_dict = lambda _row: dict(record)  # noqa: E731
    fill = lambda data, _s: data  # noqa: E731
    from app.services import visit_record_card_resend

    with patch.object(settings, "VISIT_OPPORTUNITY_REVIEW_PUSH_ENABLED", True), patch.object(
        vor_module, "_crm_visit_record_row_to_push_dict", to_dict
    ), patch.object(vor_module, "fill_sales_visit_record_fields", fill), patch.object(
        save_engine, "_crm_visit_record_row_to_push_dict", to_dict
    ), patch.object(save_engine, "fill_sales_visit_record_fields", fill), patch.object(
        notification_routes, "_crm_visit_record_row_to_push_dict", to_dict
    ), patch.object(
        visit_record_card_resend, "_crm_visit_record_row_to_push_dict", to_dict
    ):
        yield


def _push(run, *, report_id: str = "rpt_1") -> Dict[str, Any]:
    return handle_visit_opportunity_review_push(
        run.session,
        record_id=RECORD_ID,
        content=CONTENT,
        title="商机评估",
        report_id=report_id,
    )


def _rows(session, mode: Optional[str] = None) -> List[NotificationDelivery]:
    stmt = select(NotificationDelivery)
    if mode:
        stmt = stmt.where(NotificationDelivery.mode == mode)
    return list(session.exec(stmt).all())


def _label(world: NotificationWorld, target_id: str) -> str:
    for person in world.people.values():
        if str(person.user_id) == target_id:
            return person.key
    return world.label_for(target_id)


def _run_mode(
    world: NotificationWorld,
    mode: str,
    *,
    record: Optional[Dict[str, Any]] = None,
    before: Optional[Callable[[Any], None]] = None,
) -> Dict[str, Any]:
    record = record or _visit_record()
    with world.running() as run, _visit_context(run, record):
        if mode != "legacy":
            set_cutover_mode(run.session, SCENE, mode)
        if before:
            before(run)
        result = _push(run)
        cutover = run.session.exec(select(NotificationSceneCutover)).first()
        return {
            "result": result,
            "sends": run.delivery_rows(),
            "live": [
                (r.target_type, _label(world, r.target_id), r.role, r.status, r.policy_version, r.audience_id)
                for r in _rows(run.session, "live")
            ],
            "shadow": [
                (_label(world, r.target_id), r.role, r.status, r.error) for r in _rows(run.session, "shadow")
            ],
            "cutover": (cutover.shadow_runs, cutover.shadow_diff_runs) if cutover else None,
        }


def _world_policy(world: NotificationWorld, policy: Dict[str, Any]) -> NotificationWorld:
    world.site_settings["visit_record_push_policy"] = policy
    return world


def _platform_world() -> NotificationWorld:
    world = NotificationWorld()
    world.department("d_east1", "华东一部")
    world.person("rec", "销售小王", lark("rec"))
    world.person("lead", "王经理", dingtalk("lead"))
    world.person("cc_wecom", "企微抄送", wecom("cc_wecom"))
    world.reporting_leaders("rec", ("lead", "dingtalk"))
    world.cc_rule("user", ["cc_wecom"], scope_user="rec")
    return world


def _collab_also_cc(groups: bool) -> NotificationWorld:
    world = _base_world()
    if groups:
        _with_review_and_brief_groups(world)
    world.cc_rule("global", ["collab"])
    return world


def _leader_two_platforms_also_cc() -> NotificationWorld:
    world = _base_world()
    world.person("lead", "王经理", feishu("lead", updated=1), lark("lead", updated=2))
    world.cc_rule("user", ["lead"], scope_user="rec")
    return world


def _recorder_latest() -> NotificationWorld:
    world = _base_world()
    world.person("rec", "销售小王", feishu("rec", updated=1), lark("rec", updated=3))
    return world


def _inactive_leader() -> NotificationWorld:
    world = _base_world()
    world.person("lead", "王经理", feishu("lead"), active=False)
    return world


SHADOW_WORLDS = {
    "no_groups": lambda: _base_world(),
    "groups_default_replaces": lambda: _with_review_and_brief_groups(_base_world()),
    "groups_replaces_empty": lambda: _world_policy(
        _with_review_and_brief_groups(_base_world()), {"groups": {"review": {"replaces": []}}}
    ),
    "groups_misplaced_replaces": lambda: _world_policy(
        _with_review_and_brief_groups(_base_world()), {"groups": {"replaces": [], "review": True, "brief": True}}
    ),
    "review_group_disabled": lambda: _world_policy(
        _with_review_and_brief_groups(_base_world()), {"groups": {"review": False}}
    ),
    "policy_switches": lambda: _world_policy(
        _with_review_and_brief_groups(_base_world()),
        {
            "recipients": {"collaborative_participant": False},
            "groups": {"brief": False, "review": {"replaces": []}},
        },
    ),
    "collaborator_also_cc": lambda: _collab_also_cc(False),
    "collaborator_also_cc_with_review_group": lambda: _collab_also_cc(True),
    "leader_two_platforms_also_cc": _leader_two_platforms_also_cc,
    "recorder_latest_platform": _recorder_latest,
    "inactive_leader": _inactive_leader,
    "platforms": _platform_world,
}


def _record_for(name: str) -> Dict[str, Any]:
    if name == "platforms":
        return _visit_record(collaborative_participants=[])
    return _visit_record()


# ---- 影子比对 ------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(SHADOW_WORLDS))
def test_shadow_diff_is_zero_on_snapshot_worlds(name):
    legacy = _run_mode(SHADOW_WORLDS[name](), "legacy", record=_record_for(name))
    shadow = _run_mode(SHADOW_WORLDS[name](), "shadow", record=_record_for(name))

    assert shadow["shadow"] == []
    assert shadow["cutover"] == (1, 0)
    assert shadow["sends"] == legacy["sends"]
    assert shadow["live"] == legacy["live"]


@pytest.mark.parametrize("name", sorted(SHADOW_WORLDS))
def test_pipeline_sends_the_same_as_legacy_on_snapshot_worlds(name):
    legacy = _run_mode(SHADOW_WORLDS[name](), "legacy", record=_record_for(name))
    piped = _run_mode(SHADOW_WORLDS[name](), "pipeline", record=_record_for(name))

    assert piped["sends"] == legacy["sends"]
    assert sorted(row[:4] for row in piped["live"]) == sorted(row[:4] for row in legacy["live"])
    assert piped["result"]["recipients_count"] == legacy["result"]["recipients_count"]
    assert piped["result"]["groups_count"] == legacy["result"]["groups_count"]


def test_disabled_leader_who_is_also_cc_is_a_known_shadow_diff():
    world = _base_world()
    world.cc_rule("user", ["lead"], scope_user="rec")
    _world_policy(world, {"recipients": {"leader": False}})

    shadow = _run_mode(world, "shadow")

    assert "lead" not in {row["target"] for row in shadow["sends"]}
    assert shadow["shadow"] == [
        ("lead", "configured_cc", "pipeline_only", "legacy=-/- pipeline=configured_cc/markdown")
    ]
    assert shadow["cutover"] == (1, 1)


def test_shadow_failure_never_breaks_legacy_send():
    world = _with_review_and_brief_groups(_base_world())
    with patch.object(pipeline_module, "resolve_visit_audience", side_effect=RuntimeError("boom")):
        shadow = _run_mode(world, "shadow")
    legacy = _run_mode(_with_review_and_brief_groups(_base_world()), "legacy")
    assert shadow["sends"] == legacy["sends"]
    assert shadow["cutover"] == (0, 0)


def test_shadow_runs_even_when_legacy_finds_nobody():
    world = NotificationWorld()
    world.department("d_east1", "华东一部")
    record = _visit_record(recorder="无人", recorder_id="ask_nobody", collaborative_participants=[])
    shadow = _run_mode(world, "shadow", record=record)
    assert shadow["result"]["message"] == "No recipients found"
    assert shadow["cutover"] == (1, 0)


# ---- 流水线 --------------------------------------------------------------------


def _activate(run, body: Dict[str, Any], version: int = 1) -> None:
    run.session.add(NotificationPolicyVersion(scene=SCENE, version=version, body=body, is_active=True))
    run.session.commit()


def test_pipeline_records_active_version_and_inline_audience():
    world = _with_review_and_brief_groups(_base_world())
    body = {
        "audience": {
            "targets": [
                {"kind": "instance_role", "roles": ["recorder"]},
                {"kind": "department_group", "group_type": "review", "review_scope": "visit"},
            ]
        }
    }
    piped = _run_mode(world, "pipeline", before=lambda run: _activate(run, body, version=3))

    assert sorted((r[0], r[1], r[2], r[3]) for r in piped["live"]) == [
        ("group", "oc_review_east1", "review_group", "sent"),
        ("user", "rec", "recorder", "sent"),
    ]
    assert {(r[4], r[5]) for r in piped["live"]} == {(3, "inline")}
    assert piped["result"]["policy_version"] == 3


def test_pipeline_target_scope_limits_who_matches():
    world = _base_world()
    body = {
        "audience": {
            "targets": [
                {"kind": "instance_role", "roles": ["recorder"]},
                {
                    "kind": "instance_role",
                    "roles": ["leader"],
                    "scope": {"level": "department", "department_id": "d_west"},
                },
                {
                    "kind": "instance_role",
                    "roles": ["collaborative_participant"],
                    "scope": {"level": "department", "department_id": "d_east", "include_children": True},
                },
            ]
        }
    }
    piped = _run_mode(world, "pipeline", before=lambda run: _activate(run, body))
    assert sorted(r[1] for r in piped["live"]) == ["collab", "rec"]


def test_pipeline_group_replaces_all_suppresses_everyone():
    world = _with_review_and_brief_groups(_base_world())
    body = {
        "audience": {
            "targets": [
                {"kind": "instance_role", "roles": ["recorder", "leader"]},
                {"kind": "department_group", "group_type": "brief"},
            ],
            "suppress": [{"rule": "group_replaces_all"}],
        }
    }
    piped = _run_mode(world, "pipeline", before=lambda run: _activate(run, body))
    assert sorted((r[1], r[3]) for r in piped["live"]) == [
        ("lead", "skipped"),
        ("oc_brief_east1", "sent"),
        ("rec", "skipped"),
    ]


def test_legacy_mode_ignores_active_version():
    world = _base_world()
    body = {"audience": {"targets": [{"kind": "instance_role", "roles": ["recorder"]}]}}
    legacy = _run_mode(world, "legacy", before=lambda run: _activate(run, body))
    assert len({r[1] for r in legacy["live"]}) > 1


def test_cutover_mode_defaults_to_legacy_and_rejects_unsupported_scenes():
    world = NotificationWorld()
    with world.running() as run:
        assert get_cutover_mode(run.session, SCENE) == "legacy"
        with pytest.raises(ValueError):
            set_cutover_mode(run.session, "weekly_followup_comment", "shadow")
        set_cutover_mode(run.session, SCENE, "shadow")
        row = run.session.exec(select(NotificationSceneCutover)).one()
        row.shadow_runs, row.shadow_diff_runs = 5, 2
        run.session.add(row)
        run.session.commit()
        set_cutover_mode(run.session, SCENE, "shadow", note="same mode keeps counters")
        assert (row.shadow_runs, row.shadow_diff_runs) == (5, 2)
        set_cutover_mode(run.session, SCENE, "pipeline")
        assert (row.shadow_runs, row.shadow_diff_runs) == (0, 0)
        assert get_cutover_mode(run.session, SCENE) == "pipeline"


def test_validate_policy_body_reports_paths():
    with pytest.raises(PolicyValidationError) as exc:
        validate_policy_body(SCENE, {"audience": {"targets": [{"kind": "named_users", "user_ids": []}]}})
    assert exc.value.errors
    with pytest.raises(PolicyValidationError):
        validate_policy_body(SCENE, {"audience_ref": "visit_card", "audience": {"targets": []}})
    assert validate_policy_body(SCENE, {"presentation": {"leader": "markdown"}}) == {
        "presentation": {"leader": "markdown"}
    }


def test_active_policy_falls_back_to_compiled_legacy():
    world = _base_world()
    with world.running() as run:
        policy = load_active_policy(run.session, SCENE)
    assert (policy.source, policy.version, policy.audience_id) == ("legacy", None, "visit_card")
    assert {t["kind"] for t in policy.audience["targets"]} == {"instance_role", "cc_rule", "department_group"}


# ---- 批次重推 ------------------------------------------------------------------


def _fail_for(*receive_ids: str, groups: bool = False):
    from app.services.platform_notification_service import PlatformNotificationService

    def dispatch(_self, receive_id, _token, content, platform, receive_id_type="open_id", **_):
        if receive_id in receive_ids or (groups and receive_id_type == "chat_id"):
            raise RuntimeError("network timeout")
        return {"code": 0}

    return patch.object(PlatformNotificationService, "_dispatch_platform_message", dispatch)


def _batch_id(report_id: str = "rpt_1") -> str:
    return compute_batch_id(SCENE, "", "visit", RECORD_ID, f"report:{report_id}")


def test_retry_resends_only_failed_people_into_the_same_batch():
    world = _with_review_and_brief_groups(_base_world())
    world.site_settings["visit_record_push_policy"] = {"groups": {"review": {"replaces": []}}}
    with world.running() as run, _visit_context(run, _visit_record()):
        with _fail_for("ou_lead", groups=True):
            _push(run)
        before = len(run.deliveries)
        payload = run.session.exec(select(NotificationDeliveryPayload)).one()
        assert payload.batch_id == _batch_id()
        assert payload.payload["content"] == CONTENT

        result = retry_batch(run.session, _batch_id())
        resent = run.deliveries[before:]
        again = retry_batch(run.session, _batch_id())
        rows = _rows(run.session)

    assert result["retried"] == 1
    assert result["success_count"] == 1
    assert [(d.target_kind, d.target) for d in resent] == [("user", "lead")]
    assert again["retried"] == 0
    assert {r.batch_id for r in rows} == {_batch_id()}
    lead = [r.status for r in rows if _label(world, r.target_id) == "lead"]
    assert lead == ["failed", "sent"]
    groups = [r.status for r in rows if r.target_type == "group"]
    assert groups == ["failed", "failed"]


def test_retry_moves_person_to_latest_platform_account():
    world = _base_world()
    with world.running() as run, _visit_context(run, _visit_record()):
        with _fail_for("ou_lead"):
            _push(run)
        lead = world.people["lead"]
        stamp = datetime(2026, 6, 1)
        run.session.add(
            UserOAuthAccount(
                uid="lead-lark-new",
                user_id=lead.user_id,
                provider="lark",
                open_id="ou_lead_lark",
                create_time=stamp,
                update_time=stamp,
            )
        )
        run.session.commit()
        before = len(run.deliveries)
        retry_batch(run.session, _batch_id())
        resent = [(d.platform, d.target) for d in run.deliveries[before:]]
    assert resent == [("lark", "ou_lead_lark")]


def test_visit_card_batch_retry_updates_card_status():
    from app.services.platform_notification_service import PlatformNotificationService
    from app.services.visit_record_card_push_status import (
        get_visit_record_card_push_status,
        update_visit_record_card_push_delivery,
    )

    world = _base_world()
    record = _visit_record()
    batch_id = compute_batch_id("visit_record", "visit_card", "visit", RECORD_ID, "rev:0")
    with world.running() as run, _visit_context(run, record):
        with _fail_for("ou_lead"):
            first = PlatformNotificationService().send_visit_record_notification(
                run.session,
                record_id=RECORD_ID,
                recorder_name=record["recorder"],
                recorder_id=record["recorder_id"],
                visit_record=record,
                trigger_key="rev:0",
            )
        update_visit_record_card_push_delivery(
            run.session,
            RECORD_ID,
            first["card_push_status"],
            failed_recipients=first["failed_recipients"],
            total_recipients=first["recipients_count"],
            commit=True,
        )
        notification_routes._save_visit_record_card_payload(
            run.session,
            record_id=RECORD_ID,
            revision_seq=0,
            payload={"is_revised": False, "revision_seq": None},
        )
        before = len(run.deliveries)
        result = retry_batch(run.session, batch_id)
        resent = [d.target for d in run.deliveries[before:]]
        status = get_visit_record_card_push_status(run.session, RECORD_ID)
        rows = _rows(run.session)

    assert first["card_push_status"] == "partial_pushed"
    assert result["retried"] == 1
    assert resent == ["lead"]
    assert str(status) == "pushed"
    assert {r.batch_id for r in rows} == {batch_id}
    assert [r.status for r in rows if _label(world, r.target_id) == "lead"] == ["failed", "sent"]


def test_visit_card_retry_in_pipeline_mode_follows_active_policy():
    from app.services.platform_notification_service import PlatformNotificationService

    world = _base_world()
    # 旧配置关了上级；生效策略里有上级，原批次按生效策略发给了他
    world.site_settings["visit_record_push_policy"] = {"recipients": {"leader": False}}
    record = _visit_record()
    batch_id = compute_batch_id("visit_record", "visit_card", "visit", RECORD_ID, "rev:0")
    with world.running() as run, _visit_context(run, record):
        set_cutover_mode(run.session, "visit_record", "pipeline")
        run.session.add(
            NotificationPolicyVersion(
                scene="visit_record",
                version=1,
                body={"audience": {"targets": [{"kind": "instance_role", "roles": ["recorder", "leader"]}]}},
                is_active=True,
            )
        )
        run.session.commit()
        with _fail_for("ou_lead"):
            PlatformNotificationService().send_visit_record_notification(
                run.session,
                record_id=RECORD_ID,
                recorder_name=record["recorder"],
                recorder_id=record["recorder_id"],
                visit_record=record,
                trigger_key="rev:0",
            )
        notification_routes._save_visit_record_card_payload(
            run.session,
            record_id=RECORD_ID,
            revision_seq=0,
            payload={"is_revised": False, "revision_seq": None},
        )
        before = len(run.deliveries)
        result = retry_batch(run.session, batch_id)
        resent = [d.target for d in run.deliveries[before:]]

    assert result["retried"] == 1
    assert resent == ["lead"]


def test_visit_card_pipeline_falls_back_to_legacy_when_policy_breaks():
    from app.services.platform_notification_service import PlatformNotificationService

    def send(mode):
        world = _with_review_and_brief_groups(_base_world())
        record = _visit_record()
        with world.running() as run, _visit_context(run, record):
            set_cutover_mode(run.session, "visit_record", mode)
            with patch.object(pipeline_module, "resolve_visit_audience", side_effect=RuntimeError("bad policy")):
                result = PlatformNotificationService().send_visit_record_notification(
                    run.session,
                    record_id=RECORD_ID,
                    recorder_name=record["recorder"],
                    recorder_id=record["recorder_id"],
                    visit_record=record,
                )
            return result["card_push_status"], run.delivery_rows()

    assert send("pipeline") == send("legacy")


def test_opportunity_review_pipeline_falls_back_to_legacy_when_policy_breaks():
    with patch.object(vor_module, "resolve_visit_audience", side_effect=RuntimeError("bad policy")) as broken:
        piped = _run_mode(_with_review_and_brief_groups(_base_world()), "pipeline")
    assert broken.called
    legacy = _run_mode(_with_review_and_brief_groups(_base_world()), "legacy")
    assert piped["sends"] == legacy["sends"]
    assert piped["result"]["success_count"] == legacy["result"]["success_count"]


def test_retry_without_payload_is_rejected():
    world = _base_world()
    with world.running() as run, _visit_context(run, _visit_record()):
        with _fail_for("ou_lead"):
            _push(run)
        for row in run.session.exec(select(NotificationDeliveryPayload)).all():
            run.session.delete(row)
        run.session.commit()
        with pytest.raises(RetryUnavailable) as exc:
            retry_batch(run.session, _batch_id())
    assert exc.value.reason == "payload_missing"


def test_purge_also_removes_old_payloads():
    world = NotificationWorld()
    with world.running() as run:
        now = datetime(2026, 12, 2)
        run.session.add(NotificationDeliveryPayload(batch_id="old", scene=SCENE, payload={},
                                                    created_at=now - timedelta(days=200)))
        run.session.add(NotificationDeliveryPayload(batch_id="new", scene=SCENE, payload={},
                                                    created_at=now - timedelta(days=1)))
        run.session.commit()
        purge_expired_deliveries(run.session, retention_days=180, now=now)
        left = [p.batch_id for p in run.session.exec(select(NotificationDeliveryPayload)).all()]
    assert left == ["new"]


# ---- 接口 ----------------------------------------------------------------------


def test_deliveries_and_batch_apis():
    world = _base_world()
    with world.running() as run, _visit_context(run, _visit_record()):
        with _fail_for("ou_lead"):
            _push(run)
        seen: List[str] = []
        with _allow(seen=seen):
            listing = notification_routes.list_notification_deliveries(
                _User(), run.session, scene=SCENE, entity_type=None, entity_id=None,
                user_id=str(world.people["lead"].user_id), batch_id=None, status="failed",
                start=None, end=None, page=1, page_size=20,
            )["data"]
            detail = notification_routes.get_notification_delivery_batch(_batch_id(), _User(), run.session)["data"]
            retried = notification_routes.retry_notification_delivery_batch(
                _batch_id(), _User(), run.session
            )["data"]
            with pytest.raises(HTTPException) as missing:
                notification_routes.get_notification_delivery_batch("nope", _User(), run.session)

    assert listing["total"] == 1
    assert listing["items"][0]["role"] == "leader"
    assert detail["retryable_count"] == 1
    assert detail["has_payload"] is True
    assert detail["status_counts"]["failed"] == 1
    assert retried["retried"] == 1
    assert missing.value.status_code == 404
    assert seen == [
        "notification:deliveries:view",
        "notification:deliveries:view",
        "notification:deliveries:retry",
        "notification:deliveries:view",
    ]


def test_cutover_and_shadow_diff_apis():
    world = _base_world()
    world.cc_rule("user", ["lead"], scope_user="rec")
    _world_policy(world, {"recipients": {"leader": False}})
    with world.running() as run, _visit_context(run, _visit_record()):
        seen: List[str] = []
        with _allow(seen=seen):
            initial = notification_routes.get_notification_scene_cutover(SCENE, _User(), run.session)["data"]
            updated = notification_routes.update_notification_scene_cutover(
                SCENE, NotificationCutoverUpdateRequest(mode="shadow", note="试运行"), _User(), run.session
            )["data"]
            _push(run)
            after = notification_routes.get_notification_scene_cutover(SCENE, _User(), run.session)["data"]
            diffs = notification_routes.list_notification_shadow_diffs(
                _User(), run.session, scene=SCENE, status=None, start=None, end=None, page=1, page_size=20
            )["data"]
            with pytest.raises(HTTPException) as unsupported:
                notification_routes.update_notification_scene_cutover(
                    "weekly_followup_comment", NotificationCutoverUpdateRequest(mode="shadow"), _User(), run.session
                )
            with pytest.raises(HTTPException) as unknown:
                notification_routes.get_notification_scene_cutover("nope", _User(), run.session)

    assert initial["mode"] == "legacy" and initial["supported"] is True
    assert updated["mode"] == "shadow" and updated["note"] == "试运行"
    assert after["shadow"]["runs"] == 1
    assert after["shadow"]["diff_runs"] == 1
    assert after["shadow"]["recent_diff_rows"] == 1
    assert diffs["total"] == 1
    assert diffs["items"][0]["status"] == "pipeline_only"
    assert unsupported.value.status_code == 422
    assert unknown.value.status_code == 404
    assert "notification:policy:edit" in seen


def test_versions_api_lists_history():
    world = NotificationWorld()
    with world.running() as run:
        run.session.add(NotificationPolicyVersion(scene=SCENE, version=1, body={}, is_active=False))
        run.session.add(NotificationPolicyVersion(scene=SCENE, version=2, body={"presentation": {}},
                                                  is_active=True, note="v2"))
        run.session.commit()
        with _allow():
            data = notification_routes.list_notification_scene_versions(SCENE, _User(), run.session)["data"]
            empty = notification_routes.list_notification_scene_versions(
                "visit_record", _User(), run.session
            )["data"]
    assert data["active_version"] == 2
    assert [item["version"] for item in data["items"]] == [2, 1]
    assert empty == {"scene": "visit_record", "active_version": None, "active_source": "legacy", "items": []}


def test_preview_api_returns_audience_and_draft_diff():
    world = _with_review_and_brief_groups(_base_world())
    record = _visit_record()
    draft = {
        "audience": {
            "targets": [
                {"kind": "instance_role", "roles": ["recorder", "leader"]},
                {"kind": "department_group", "group_type": "review", "review_scope": "visit"},
            ]
        }
    }
    with world.running() as run, _visit_context(run, record), patch.object(
        pipeline_module, "load_visit_subject",
        lambda session, rid: pipeline_module.build_visit_subject(session, rid, dict(record)),
    ):
        with _allow():
            active = notification_routes.preview_notification_policy(
                NotificationPolicyPreviewRequest(scene=SCENE, context={"record_id": RECORD_ID}),
                _User(),
                run.session,
            )["data"]
            drafted = notification_routes.preview_notification_policy(
                NotificationPolicyPreviewRequest(scene=SCENE, context={"record_id": RECORD_ID}, draft=draft),
                _User(),
                run.session,
            )["data"]
            with pytest.raises(HTTPException) as invalid:
                notification_routes.preview_notification_policy(
                    NotificationPolicyPreviewRequest(
                        scene=SCENE, context={"record_id": RECORD_ID}, draft={"audience": {"oops": 1}}
                    ),
                    _User(),
                    run.session,
                )
            with pytest.raises(HTTPException) as unsupported:
                notification_routes.preview_notification_policy(
                    NotificationPolicyPreviewRequest(scene="weekly_followup_comment", context={"record_id": RECORD_ID}),
                    _User(),
                    run.session,
                )
        sends_during_preview = list(run.deliveries)

    labels = lambda items: sorted(_label(world, i.get("user_id") or i.get("open_id")) for i in items)  # noqa: E731
    assert labels(active["will_send"]) == ["cc_user", "collab", "rec"]
    assert labels(active["suppressed"]) == ["cc_child", "cc_dept", "cc_global", "lead"]
    assert {g["role"] for g in active["groups"]} == {"review_group", "brief_group"}
    assert active["policy_source"] == "legacy"
    assert drafted["policy_source"] == "draft"
    assert labels(drafted["will_send"]) == ["lead", "rec"]
    assert drafted["suppressed"] == []
    assert sorted((d["status"], d["role"]) for d in drafted["diff"]) == [
        ("added", "leader"),
        ("removed", "brief_group"),
        ("removed", "collaborative_participant"),
        ("removed", "configured_cc"),
    ]
    assert invalid.value.status_code == 422
    assert invalid.value.detail["errors"]
    assert unsupported.value.status_code == 422
    assert sends_during_preview == []


@pytest.mark.parametrize(
    "call",
    [
        lambda s: notification_routes.list_notification_deliveries(
            _User(), s, scene=None, entity_type=None, entity_id=None, user_id=None, batch_id=None,
            status=None, start=None, end=None, page=1, page_size=20,
        ),
        lambda s: notification_routes.get_notification_delivery_batch("b", _User(), s),
        lambda s: notification_routes.retry_notification_delivery_batch("b", _User(), s),
        lambda s: notification_routes.list_notification_scene_versions(SCENE, _User(), s),
        lambda s: notification_routes.get_notification_scene_cutover(SCENE, _User(), s),
        lambda s: notification_routes.update_notification_scene_cutover(
            SCENE, NotificationCutoverUpdateRequest(mode="shadow"), _User(), s
        ),
        lambda s: notification_routes.list_notification_shadow_diffs(
            _User(), s, scene=None, status=None, start=None, end=None, page=1, page_size=20
        ),
        lambda s: notification_routes.preview_notification_policy(
            NotificationPolicyPreviewRequest(scene=SCENE, context={"record_id": RECORD_ID}), _User(), s
        ),
    ],
)
def test_new_apis_require_permission(call):
    world = NotificationWorld()
    with world.running() as run, _allow(False), pytest.raises(HTTPException) as exc:
        call(run.session)
    assert exc.value.status_code == 403
