"""第 3 期：部门群绑定表、客户群/商机群（entity_group）、拜访卡片影子与切换、旧配置写入拦截。"""

import copy
from contextlib import contextmanager
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlmodel import Session, SQLModel, create_engine, select

from app.api.admin_routes import site_setting as site_setting_routes
from app.api.routes import notification as notification_routes
from app.api.routes.notification_schemas import (
    NotificationGroupBindingCreateRequest,
    NotificationGroupBindingUpdateRequest,
)
from app.models.notification_delivery import NotificationDelivery
from app.models.notification_group_binding import NotificationConfigAuditLog, NotificationGroupBinding
from app.models.notification_policy import NotificationSceneCutover
from app.services import platform_notification_service as pns_module
from app.services.notification_group_bindings import (
    import_legacy_entries,
    load_group_entries,
    query_entity_groups,
)
from app.services.notification_pipeline import (
    VisitSubject,
    add_suppressed,
    preview_payload,
    resolve_visit_audience,
)
from app.services.notification_deliveries import DeliveryBatch
from app.services.notification_policy_store import build_policy, set_cutover_mode
from app.services.platform_notification_service import PlatformNotificationService
from tests.notification_snapshot_support import (
    APP_IDS,
    NotificationWorld,
    feishu,
    group_binding_migration,
    wecom,
)
from tests.test_notification_pipeline import SHADOW_WORLDS, _record_for, _world_policy
from tests.test_notification_snapshot_visit_card import (
    RECORD_ID,
    _base_world,
    _recap_insights,
    _visit_record,
    _with_review_and_brief_groups,
)

VISIT_SCENE = "visit_record"
OPPORTUNITY_SCENE = "visit_opportunity_review"


class _User:
    id = "00000000-0000-0000-0000-000000000001"


def _allow(allowed: bool = True, seen: Optional[List[str]] = None):
    def check(_uid, perm):
        if seen is not None:
            seen.append(perm)
        return allowed

    return patch.object(notification_routes, "_user_has_function_permission", check)


# ---- 导入 ----------------------------------------------------------------------


def test_migration_maps_every_legacy_field():
    rows = group_binding_migration()._binding_rows(
        [
            {"platform": "Feishu", "chat_id": "oc_1", "client_id": "cli", "department_id": "d1",
             "notification_type": "visit_record", "include_children": True, "name": "群一"},
            {"platform": "lark", "chat_id": "lk_1", "department_name": "华东", "notification_type": "department_review"},
            {"platform": "dingtalk", "chat_id": "cid", "notification_type": "department_review_visits",
             "chat_name": "旧字段名"},
            {"platform": "wecom", "chat_id": "wr", "notification_type": "department_review_reports"},
            {"platform": "feishu", "chat_id": "oc_all"},
            {"platform": "feishu"},
            {"chat_id": "no_platform"},
            "not a dict",
        ]
    )

    assert [(r["platform"], r["chat_id"], r["group_type"], r["sort_order"]) for r in rows] == [
        ("feishu", "oc_1", "brief", 0),
        ("lark", "lk_1", "review", 1),
        ("dingtalk", "cid", "review_visits", 2),
        ("wecom", "wr", "review_reports", 3),
        ("feishu", "oc_all", "all", 4),
    ]
    first = rows[0]
    assert (first["client_id"], first["department_id"], first["include_children"], first["name"]) == (
        "cli", "d1", True, "群一"
    )
    assert rows[2]["name"] == "旧字段名"
    assert rows[1]["include_children"] is False
    assert all(r["enabled"] for r in rows)


def test_service_import_matches_the_migration():
    entries = [
        {"platform": "feishu", "chat_id": "oc_1", "client_id": "cli", "department_id": "d1",
         "notification_type": "department_review", "include_children": True},
        {"platform": "lark", "chat_id": "lk_1", "department_name": "华东"},
    ]
    keys = ("department_id", "department_name", "include_children", "group_type", "platform",
            "client_id", "chat_id", "name", "enabled", "sort_order")
    migrated = [{k: r[k] for k in keys} for r in group_binding_migration()._binding_rows(entries)]
    world = NotificationWorld()
    with world.running() as run:
        assert import_legacy_entries(run.session, entries) == 2
        imported = run.session.exec(select(NotificationGroupBinding).order_by(NotificationGroupBinding.sort_order))
        assert [{k: getattr(r, k) for k in keys} for r in imported] == migrated


# ---- 绑定表是部门群的来源 ------------------------------------------------------------


def _review_world() -> NotificationWorld:
    world = NotificationWorld()
    world.department("d_east1", "华东一部")
    world.group_entry("oc_review", department_id="d_east1", notification_type="department_review")
    world.group_entry("oc_brief", department_id="d_east1", notification_type="visit_record")
    return world


def _groups(service: PlatformNotificationService, session, notification_type: str = "department_review"):
    found = service._get_group_chats_by_department(
        department_id="d_east1",
        department_name="华东一部",
        notification_type=notification_type,
        db_session=session,
        review_scope="visit",
    )
    return sorted(g["chat_id"] for g in found)


def test_disabling_a_binding_removes_the_group():
    world = _review_world()
    with world.running() as run:
        service = PlatformNotificationService()
        assert _groups(service, run.session) == ["oc_review"]
        row = run.session.exec(
            select(NotificationGroupBinding).where(NotificationGroupBinding.chat_id == "oc_review")
        ).one()
        row.enabled = False
        run.session.add(row)
        run.session.commit()
        assert _groups(service, run.session) == []
        assert _groups(service, run.session, "visit_record") == ["oc_brief"]


def test_entries_keep_legacy_shape_and_binding_id():
    world = _review_world()
    with world.running() as run:
        entries = load_group_entries(run.session)
    assert {e["notification_type"] for e in entries} == {"department_review", "visit_record"}
    assert all(e["binding_id"] and e["client_id"] == APP_IDS["feishu"] for e in entries)


def test_wecom_binding_needs_push_base_url_not_client_id():
    world = NotificationWorld()
    world.department("d_east1", "华东一部")
    world.group_entry("wr_review", platform="wecom", department_id="d_east1",
                      notification_type="department_review", client_id=None)
    with world.running() as run:
        assert _groups(PlatformNotificationService(), run.session) == ["wr_review"]
    world.wecom_configured = False
    with world.running() as run:
        assert _groups(PlatformNotificationService(), run.session) == []


def test_falls_back_to_site_setting_when_table_is_missing():
    engine = create_engine("sqlite://")
    legacy = [{"platform": "feishu", "chat_id": "oc_legacy", "client_id": "cli"}]
    with Session(engine) as session, patch.object(
        pns_module.SiteSetting, "get_setting", lambda name: legacy if name == "department_group_chats" else None
    ):
        assert PlatformNotificationService()._get_department_group_chats_config(session) == legacy
        # 查询失败后会话还能继续用
        assert session.exec(text("SELECT 1")).one()[0] == 1


# ---- 绑定接口 ------------------------------------------------------------------


def _create(run, **fields):
    payload = NotificationGroupBindingCreateRequest(
        **{"department_id": "d_east1", "group_type": "review", "platform": "feishu", "chat_id": "oc_new", **fields}
    )
    return notification_routes.create_notification_group_binding(payload, _User(), run.session)["data"]


def test_group_binding_crud_returns_impact_and_writes_audit_log():
    world = NotificationWorld()
    seen: List[str] = []
    with world.running() as run, _allow(seen=seen):
        created = _create(run)
        binding = created["binding"]
        assert binding["client_id"] == APP_IDS["feishu"]
        added = {(i["scene"], i["destination"]) for i in created["impact"]["added"]}
        assert ("visit_record", "review_group") in added
        assert ("department_daily", "review_group") in added
        assert created["impact"]["removed"] == []

        patched = notification_routes.update_notification_group_binding(
            binding["id"], NotificationGroupBindingUpdateRequest(group_type="brief"), _User(), run.session
        )["data"]
        assert {(i["scene"], i["destination"]) for i in patched["impact"]["added"]} == {
            ("visit_record", "brief_group"),
            ("visit_opportunity_review", "brief_group"),
        }
        assert ("department_daily", "review_group") in {
            (i["scene"], i["destination"]) for i in patched["impact"]["removed"]
        }

        listed = notification_routes.list_notification_group_bindings(
            _User(), run.session, department_id="d_east1", platform=None, group_type="brief", enabled=None
        )["data"]
        assert [b["id"] for b in listed] == [binding["id"]]

        deleted = notification_routes.delete_notification_group_binding(binding["id"], _User(), run.session)["data"]
        assert deleted["impact"]["added"] == []
        assert {i["destination"] for i in deleted["impact"]["removed"]} == {"brief_group"}

        logs = run.session.exec(select(NotificationConfigAuditLog).order_by(NotificationConfigAuditLog.created_at))
        actions = [(log.action, log.before is None, log.after is None) for log in logs]
    assert actions == [("create", True, False), ("update", False, False), ("delete", False, True)]
    assert seen == [
        "notification:policy:edit",
        "notification:policy:edit",
        "notification:scenes:view",
        "notification:policy:edit",
    ]


def test_group_binding_validation():
    world = NotificationWorld()
    world.wecom_configured = False
    with world.running() as run, _allow():
        with pytest.raises(HTTPException) as wrong_app:
            _create(run, client_id="cli_other_app")
        with pytest.raises(HTTPException) as no_wecom:
            _create(run, platform="wecom")
        with pytest.raises(HTTPException) as no_department:
            _create(run, department_id=None)
        with pytest.raises(HTTPException) as missing:
            notification_routes.delete_notification_group_binding("nope", _User(), run.session)
        disabled_wecom = _create(run, platform="wecom", enabled=False)["binding"]
        assert run.session.exec(select(NotificationConfigAuditLog)).all()[0].action == "create"
    assert (wrong_app.value.status_code, no_wecom.value.status_code, no_department.value.status_code) == (
        422, 422, 422
    )
    assert missing.value.status_code == 404
    assert disabled_wecom["enabled"] is False


def test_group_binding_writes_need_policy_edit():
    world = NotificationWorld()
    with world.running() as run, _allow(False):
        with pytest.raises(HTTPException) as denied:
            _create(run)
    assert denied.value.status_code == 403


def test_site_settings_rejects_department_group_chats_writes():
    request = site_setting_routes.SettingUpdate(value=[])
    with patch.object(site_setting_routes.SiteSetting, "setting_exists", lambda _n: True), patch.object(
        site_setting_routes.SiteSetting, "update_setting"
    ) as update:
        with pytest.raises(HTTPException) as rejected:
            site_setting_routes.update_site_setting(None, None, "department_group_chats", request)
        site_setting_routes.update_site_setting(None, None, "visit_record_push_policy", request)
    assert rejected.value.status_code == 400
    assert "/notification/group-bindings" in rejected.value.detail
    assert update.call_count == 1


# ---- 客户群、商机群 --------------------------------------------------------------


def _customer_groups(session, rows: List[Dict[str, Any]]) -> None:
    session.exec(
        text(
            "CREATE TABLE feishu_customer_group (entity_type VARCHAR(32), entity_id VARCHAR(64), "
            "customer_id VARCHAR(64), chat_id VARCHAR(128), chat_name VARCHAR(255), status VARCHAR(16))"
        )
    )
    for row in rows:
        session.exec(
            text(
                "INSERT INTO feishu_customer_group VALUES (:entity_type, :entity_id, :customer_id, "
                ":chat_id, :chat_name, :status)"
            ).bindparams(**{"customer_id": None, "chat_name": None, "status": "active", **row})
        )
    session.commit()


CUSTOMER_GROUPS = [
    {"entity_type": "opportunity", "entity_id": "opp_1", "customer_id": "acc_1", "chat_id": "oc_opp_1"},
    {"entity_type": "customer", "entity_id": "acc_1", "customer_id": "acc_1", "chat_id": "oc_acc_1"},
    {"entity_type": "account", "entity_id": "acc_2", "chat_id": "oc_acc_2"},
    {"entity_type": "opportunity", "entity_id": "opp_1", "chat_id": "oc_dissolved", "status": "dissolved"},
    {"entity_type": "opportunity", "entity_id": "opp_2", "chat_id": ""},
]


def test_entity_groups_api_filters_and_normalizes():
    world = NotificationWorld()
    with world.running() as run, _allow():
        _customer_groups(run.session, CUSTOMER_GROUPS)

        def call(**kw):
            args = {"entity_type": None, "entity_id": None, "customer_id": None, **kw}
            data = notification_routes.list_notification_entity_groups(_User(), run.session, **args)["data"]
            return sorted(g["chat_id"] for g in data)

        assert call() == ["oc_acc_1", "oc_acc_2", "oc_opp_1"]
        assert call(entity_type="account") == ["oc_acc_1", "oc_acc_2"]
        assert call(entity_type="opportunity", entity_id="opp_1") == ["oc_opp_1"]
        assert call(customer_id="acc_1") == ["oc_acc_1", "oc_opp_1"]
        account = query_entity_groups(run.session, entity_ids=["acc_1"])
    assert account[0]["entity_type"] == "account"


def test_entity_groups_without_table_is_empty():
    world = NotificationWorld()
    with world.running() as run:
        assert query_entity_groups(run.session, entity_type="opportunity") == []
        assert run.session.exec(select(NotificationGroupBinding)).all() == []


def _subject(**kw) -> VisitSubject:
    base = dict(
        record_id=RECORD_ID, visit_record={}, recorder_name=None, recorder_id=None, recorder_profile=None,
        recorder_user_id=None, department_id=None, department_name=None,
    )
    return VisitSubject(**{**base, **kw})


def _entity_policy(*targets: Dict[str, Any]):
    body = {"audience": {"targets": list(targets)}}
    return build_policy(OPPORTUNITY_SCENE, body, source="version", version=1, legacy={})


def _resolve(world: NotificationWorld, policy, subject: VisitSubject):
    with world.running() as run:
        _customer_groups(run.session, CUSTOMER_GROUPS)
        result = resolve_visit_audience(run.session, policy, subject)
        batch = DeliveryBatch(scene=OPPORTUNITY_SCENE, entity_type="visit", entity_id=RECORD_ID, trigger_key="t")
        add_suppressed(batch, result)
        return result, batch.rows


def _feishu_only_world() -> NotificationWorld:
    world = NotificationWorld()
    world.settings_overrides.update({"LARK_APP_ID": "", "DINGTALK_APP_ID": ""})
    world.wecom_configured = False
    return world


def test_entity_group_resolves_opportunity_then_falls_back_to_account():
    opportunity = {"kind": "entity_group", "entity_type": "opportunity", "fallback_to_account": True}
    result, _ = _resolve(
        _feishu_only_world(), _entity_policy(opportunity), _subject(opportunity_id="opp_1", account_id="acc_1")
    )
    assert [(g["platform"], g["chat_id"], g["role"], g["presentation"]) for g in result.groups] == [
        ("feishu", "oc_opp_1", "entity_group", "markdown")
    ]

    result, _ = _resolve(
        _feishu_only_world(), _entity_policy(opportunity), _subject(opportunity_id="opp_none", account_id="acc_1")
    )
    assert [g["chat_id"] for g in result.groups] == ["oc_acc_1"]

    no_fallback = {"kind": "entity_group", "entity_type": "opportunity"}
    result, _ = _resolve(
        _feishu_only_world(), _entity_policy(no_fallback), _subject(opportunity_id="opp_none", account_id="acc_1")
    )
    assert result.groups == []
    assert result.unavailable == [{"kind": "entity_group", "entity_type": "opportunity", "reason": "no_entity"}]


def test_entity_group_platform_unresolved_is_recorded_as_skipped():
    account = {"kind": "entity_group", "entity_type": "account"}
    result, rows = _resolve(NotificationWorld(), _entity_policy(account), _subject(account_id="acc_2"))
    assert result.groups == []
    assert result.unavailable == [
        {"kind": "entity_group", "entity_type": "account", "reason": "platform_unresolved"}
    ]
    assert [(r["target_id"], r["role"], r["status"], r["error"]) for r in rows] == [
        ("oc_acc_2", "entity_group", "skipped", "platform_unresolved")
    ]
    assert preview_payload(result)["skipped_groups"][0]["reason"] == "platform_unresolved"


# ---- 拜访卡片：影子与切换 ---------------------------------------------------------


def _send_visit_card(run, record: Dict[str, Any], recap: bool) -> Dict[str, Any]:
    context = _recap_insights() if recap else _nullcontext()
    with context:
        return PlatformNotificationService().send_visit_record_notification(
            run.session,
            record_id=RECORD_ID,
            recorder_name=record.get("recorder"),
            recorder_id=record.get("recorder_id"),
            visit_record=record,
            visit_type="form",
        )


@contextmanager
def _nullcontext():
    yield


def _visit_mode(world: NotificationWorld, mode: str, *, record: Dict[str, Any], recap: bool = False):
    with world.running() as run:
        if mode != "legacy":
            set_cutover_mode(run.session, VISIT_SCENE, mode)
        result = _send_visit_card(run, copy.deepcopy(record), recap)
        rows = list(run.session.exec(select(NotificationDelivery)).all())
        cutover = run.session.exec(select(NotificationSceneCutover)).first()
        return {
            "result": {k: result.get(k) for k in ("recipients_count", "success_count", "card_push_status")},
            "sends": run.delivery_rows(),
            "live": sorted(
                (r.target_type, r.target_id, r.role or "", r.status, r.suppressed_by or "")
                for r in rows
                if r.mode == "live"
            ),
            "shadow": [(r.target_id, r.role, r.status, r.error) for r in rows if r.mode == "shadow"],
            "cutover": (cutover.shadow_runs, cutover.shadow_diff_runs) if cutover else None,
        }


def _wecom_world() -> NotificationWorld:
    world = NotificationWorld()
    world.department("d_east1", "华东一部")
    world.person("rec", "销售小王", wecom("rec"))
    world.person("lead", "王经理", wecom("lead"))
    world.reporting_leaders("rec", ("lead", "wecom"))
    world.group_entry("wr_review", platform="wecom", department_id="d_east1",
                      notification_type="department_review", client_id=None)
    return world


VISIT_WORLDS = {
    **{name: (factory, False) for name, factory in SHADOW_WORLDS.items()},
    "recap_lite_all": (
        lambda: _world_policy(_with_review_and_brief_groups(_base_world()), {"strategy": "recap_lite"}),
        True,
    ),
    "recap_mixed_brief_card": (
        lambda: _world_policy(
            _with_review_and_brief_groups(_base_world()),
            {"recipients": {"recorder": "recap_lite"}, "groups": {"brief": "recap_lite", "review": "legacy"}},
        ),
        True,
    ),
    "wecom_review_group": (_wecom_world, False),
    "recorder_feishu_only": (lambda: _base_world(recorder_account=feishu("rec")), False),
}


def _visit_record_for(name: str) -> Dict[str, Any]:
    if name == "wecom_review_group":
        return _visit_record(collaborative_participants=[])
    return _record_for(name) if name in SHADOW_WORLDS else _visit_record()


@pytest.mark.parametrize("name", sorted(VISIT_WORLDS))
def test_visit_card_shadow_diff_is_zero(name):
    factory, recap = VISIT_WORLDS[name]
    record = _visit_record_for(name)
    legacy = _visit_mode(factory(), "legacy", record=record, recap=recap)
    shadow = _visit_mode(factory(), "shadow", record=record, recap=recap)

    assert shadow["shadow"] == []
    assert shadow["cutover"] == (1, 0)
    assert shadow["sends"] == legacy["sends"]
    assert shadow["live"] == legacy["live"]


@pytest.mark.parametrize("name", sorted(VISIT_WORLDS))
def test_visit_card_pipeline_sends_the_same_as_legacy(name):
    factory, recap = VISIT_WORLDS[name]
    record = _visit_record_for(name)
    legacy = _visit_mode(factory(), "legacy", record=record, recap=recap)
    piped = _visit_mode(factory(), "pipeline", record=record, recap=recap)

    assert piped["sends"] == legacy["sends"]
    assert piped["live"] == legacy["live"]
    assert piped["result"] == legacy["result"]


def test_visit_card_retry_stays_on_legacy_path():
    world = _with_review_and_brief_groups(_base_world())
    with world.running() as run:
        set_cutover_mode(run.session, VISIT_SCENE, "pipeline")
        with patch.object(
            PlatformNotificationService, "_resolve_visit_record_via_pipeline", side_effect=AssertionError
        ):
            result = PlatformNotificationService().send_visit_record_notification(
                run.session,
                record_id=RECORD_ID,
                visit_record=_visit_record(),
                recipients_by_platform_override={},
            )
    assert result["recipients_count"] == 0


def test_visit_card_cutover_is_allowed_now():
    world = NotificationWorld()
    with world.running() as run, _allow():
        from app.api.routes.notification_schemas import NotificationCutoverUpdateRequest

        data = notification_routes.update_notification_scene_cutover(
            VISIT_SCENE, NotificationCutoverUpdateRequest(mode="shadow"), _User(), run.session
        )["data"]
    assert data["mode"] == "shadow"


def test_no_session_reads_bindings_through_own_session():
    world = _review_world()
    with world.running():
        found = PlatformNotificationService()._get_group_chats_by_department(
            department_id="d_east1", department_name="华东一部", notification_type="department_review",
            review_scope="visit",
        )
    assert [g["chat_id"] for g in found] == ["oc_review"]


def test_models_are_registered_in_metadata():
    assert {"notification_group_bindings", "notification_config_audit_logs"} <= set(SQLModel.metadata.tables)
