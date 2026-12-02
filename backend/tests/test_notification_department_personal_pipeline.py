"""第 4b 期第二步：部门场景与按人生成内容的场景接入流水线（受众、发送记录、影子、切换、预览、样本差异）。"""

from contextlib import contextmanager
from typing import Any, Dict, List
from unittest.mock import patch

from sqlmodel import select

from app.api.routes import notification as notification_routes
from app.api.routes.notification_schemas import NotificationPolicyPreviewRequest
from app.models.notification_delivery import NotificationDelivery
from app.platforms.notification_types import (
    PERM_DAILY_REPORT_PERSONAL_RECEIVE,
    PERM_DAILY_REPORT_TEAM_RECEIVE,
    PERM_WEEKLY_REPORT_TEAM_RECEIVE,
)
from app.services.notification_company import CompanyRun
from app.services.notification_personal import PersonalRun
from app.services.notification_policy_store import cutover_payload, load_active_policy, set_cutover_mode
from app.services.notification_policy_versions import sample_diff
from app.services.notification_registry import (
    PATH_MARKDOWN,
    PATH_PLACEHOLDER,
    ROLE_DEPARTMENT_LEADER,
    ROLE_SELF,
)
from app.services.notification_scene_catalog import (
    SCENE_DEPARTMENT_DAILY,
    SCENE_DEPARTMENT_HIGHLIGHTS,
    SCENE_DEPARTMENT_WEEKLY,
    SCENE_SALES_DAILY,
    VARIANT_KPI_CARD,
    VARIANT_SUMMARY_MD,
    VARIANT_TODAY_HIGHLIGHTS,
    VARIANT_VISIT_REPORT,
)
from app.services.notification_stages import bypass_params
from app.services.oauth_service import oauth_client
from app.services.platform_notification_service import platform_notification_service
from app.services.report_markdown_dispatch import department_run, resolve_markdown_targets, send_markdown_messages
from tests.notification_snapshot_support import NotificationWorld, feishu, lark
from tests.test_notification_company_pipeline import _activate, _rows

DEPT = "华东一部"
DAILY_EMPTY = {
    "department_name": DEPT,
    "report_date": "2026-11-23",
    "has_summary_record": True,
    "statistics": [{"end_customer_total_follow_up": 0}],
}
WEEKLY_EMPTY = {"department_name": DEPT, "start_date": "2026-11-16", "end_date": "2026-11-22", "has_data": False}


class _User:
    id = "00000000-0000-0000-0000-000000000001"


def _world(*, group: bool = False) -> NotificationWorld:
    world = NotificationWorld()
    world.person("mgr", "部门经理", feishu("mgr"))
    world.person("dual", "双平台经理", feishu("dual", updated=1), lark("dual", updated=2))
    world.person("sales", "销售小王", feishu("sales"))
    world.person("named", "指定收件人", feishu("named"))
    world.department("d_east1", DEPT, "d_east")
    world.department("d_east", "华东区")
    world.department_leaders(DEPT, ("mgr", "feishu"), ("dual", "feishu"), ("dual", "lark"))
    world.permission(PERM_DAILY_REPORT_TEAM_RECEIVE, ("mgr", "feishu"))
    world.permission(PERM_WEEKLY_REPORT_TEAM_RECEIVE, ("mgr", "feishu"), ("dual", "lark"))
    world.permission(PERM_DAILY_REPORT_PERSONAL_RECEIVE, ("sales", "feishu"))
    if group:
        world.group_entry("oc_east_report", department_name=DEPT, notification_type="department_review_reports")
    return world


@contextmanager
def _running(world: NotificationWorld):
    def check(user_id: Any, permission: str, **_: Any) -> Dict[str, Any]:
        holders = {str(world.people[key].user_id) for key, _p in world.permission_holders.get(permission, [])}
        return {"function_allowed": str(user_id) in holders}

    with world.running() as run, patch.object(oauth_client, "check_function_permission", check), patch.object(
        notification_routes, "_user_has_function_permission", lambda _uid, _perm: True
    ):
        yield run


def _live(run, scene: str) -> List[tuple]:
    return sorted((r.target_type, r.target_name or r.target_id, r.status, r.suppressed_by or "") for r in _rows(run, scene))


def _send_department_kpi(run) -> None:
    platform_notification_service.send_department_daily_report_notification(
        db_session=run.session, department_report_data=dict(DAILY_EMPTY)
    )
    platform_notification_service.send_weekly_report_notification(
        db_session=run.session, department_report_data=dict(WEEKLY_EMPTY)
    )


# ---- 部门 kpi_card ---------------------------------------------------------------


def test_department_kpi_sends_are_identical_in_every_mode_and_shadow_has_no_diff():
    for group in (False, True):
        outputs = {}
        for mode in ("legacy", "shadow", "pipeline"):
            world = _world(group=group)
            world.opt_out("dual", SCENE_DEPARTMENT_WEEKLY, variant=VARIANT_KPI_CARD, department_id="d_east1")
            with _running(world) as run:
                if mode != "legacy":
                    set_cutover_mode(run.session, SCENE_DEPARTMENT_DAILY, mode)
                    set_cutover_mode(run.session, SCENE_DEPARTMENT_WEEKLY, mode)
                _send_department_kpi(run)
                daily = _rows(run, SCENE_DEPARTMENT_DAILY)
                outputs[mode] = {
                    "deliveries": run.delivery_rows(),
                    "daily": _live(run, SCENE_DEPARTMENT_DAILY),
                    "weekly": _live(run, SCENE_DEPARTMENT_WEEKLY),
                    "head": (daily[0].entity_type, daily[0].entity_id, daily[0].trigger_key, daily[0].variant),
                    "shadow_rows": len(_rows(run, SCENE_DEPARTMENT_DAILY, "shadow"))
                    + len(_rows(run, SCENE_DEPARTMENT_WEEKLY, "shadow")),
                    "shadow_runs": cutover_payload(run.session, SCENE_DEPARTMENT_WEEKLY)["shadow"]["runs"],
                }
        assert outputs["legacy"]["deliveries"], group
        for mode in ("shadow", "pipeline"):
            for key in ("deliveries", "daily", "weekly", "head"):
                assert outputs[mode][key] == outputs["legacy"][key], (group, mode, key)
        assert outputs["legacy"]["head"] == ("department", DEPT, "2026-11-23", VARIANT_KPI_CARD)
        assert outputs["shadow"]["shadow_rows"] == 0, group
        assert outputs["shadow"]["shadow_runs"] == 1, group
        if group:
            # 有群只发群：负责人记为被群接替
            assert outputs["legacy"]["daily"] == [
                ("group", "oc_east_report", "sent", ""),
                ("user", "部门经理", "skipped", "review_group"),
            ]
        else:
            assert outputs["legacy"]["daily"] == [("user", "部门经理", "sent", "")]
            assert ("user", "双平台经理", "skipped", "opted_out") in outputs["legacy"]["weekly"]


def test_department_shadow_records_diff_when_active_policy_drops_permission():
    world = _world()
    with _running(world) as run:
        _activate(
            run,
            SCENE_DEPARTMENT_DAILY,
            {"audience": {"targets": [{"kind": "instance_role", "roles": ["department_leader"]}]}},
        )
        set_cutover_mode(run.session, SCENE_DEPARTMENT_DAILY, "shadow")
        platform_notification_service.send_department_daily_report_notification(
            db_session=run.session, department_report_data=dict(DAILY_EMPTY)
        )
        delivered = {d["target"] for d in run.delivery_rows()}
        shadow = {(r.target_name, r.status) for r in _rows(run, SCENE_DEPARTMENT_DAILY, "shadow")}
    assert "dual" not in delivered
    assert ("双平台经理", "pipeline_only") in shadow


def test_department_pipeline_without_replace_rule_sends_group_and_leaders():
    world = _world(group=True)
    with _running(world) as run:
        _activate(
            run,
            SCENE_DEPARTMENT_DAILY,
            {
                "audience": {
                    "targets": [
                        {"kind": "instance_role", "roles": ["department_leader"], "require_permission": PERM_DAILY_REPORT_TEAM_RECEIVE},
                        {"kind": "department_group", "group_type": "review", "review_scope": "report"},
                    ]
                }
            },
        )
        set_cutover_mode(run.session, SCENE_DEPARTMENT_DAILY, "pipeline")
        platform_notification_service.send_department_daily_report_notification(
            db_session=run.session, department_report_data=dict(DAILY_EMPTY)
        )
        delivered = {(d["target_kind"], d["target"]) for d in run.delivery_rows()}
        live = _live(run, SCENE_DEPARTMENT_DAILY)
        versions = {r.policy_version for r in _rows(run, SCENE_DEPARTMENT_DAILY)}
    assert delivered == {("group", "oc_east_report"), ("user", "mgr")}
    assert live == [("group", "oc_east_report", "sent", ""), ("user", "部门经理", "sent", "")]
    assert versions == {1}


def test_department_pipeline_reads_kpi_variant_switch():
    world = _world()
    with _running(world) as run:
        _activate(run, SCENE_DEPARTMENT_WEEKLY, {"variants": {"kpi_card": {"enabled": False}}})
        set_cutover_mode(run.session, SCENE_DEPARTMENT_WEEKLY, "pipeline")
        result = platform_notification_service.send_weekly_report_notification(
            db_session=run.session, department_report_data=dict(WEEKLY_EMPTY)
        )
        delivered = run.delivery_rows()
    assert result["skip_reason"] == "kpi_card_disabled"
    assert delivered == []


# ---- 部门 Markdown ---------------------------------------------------------------


def _markdown(run, scene: str, variant: str) -> Dict[str, Any]:
    md_run = department_run(
        run.session, scene=scene, variant=variant, trigger_key="2026-11-23", department_id="d_east1", department_name=DEPT
    )
    recipients, groups, skip = resolve_markdown_targets(
        run.session, scene=scene, variant=variant, department_id="d_east1", department_name=DEPT, run=md_run
    )
    if not skip:
        sent = send_markdown_messages(
            run.session,
            content="# 部门日报",
            title="t",
            delivery="card",
            recipients=recipients,
            groups=groups,
            on_group=md_run.on_group,
        )
        md_run.finish(recipients, sent.get("failed_recipients") or [], groups=groups)
    return {"skip": skip, "live": _live(run, scene)}


def test_department_markdown_targets_are_identical_in_every_mode():
    for group, named in ((False, False), (True, False), (True, True)):
        outputs = {}
        for mode in ("legacy", "shadow", "pipeline"):
            world = _world(group=group)
            if named:
                world.site_settings["report_push_policy"] = {
                    SCENE_DEPARTMENT_DAILY: {
                        VARIANT_SUMMARY_MD: {"enabled": True, "recipient_user_ids": [str(world.people["named"].user_id)]}
                    }
                }
            with _running(world) as run, patch.object(
                platform_notification_service,
                "send_platform_notification",
                lambda _db, recipient_user_id, **_k: {"success": True},
            ):
                if mode != "legacy":
                    set_cutover_mode(run.session, SCENE_DEPARTMENT_DAILY, mode)
                result = _markdown(run, SCENE_DEPARTMENT_DAILY, VARIANT_SUMMARY_MD)
                result["groups"] = [d["target"] for d in run.delivery_rows() if d["target_kind"] == "group"]
                result["shadow_rows"] = len(_rows(run, SCENE_DEPARTMENT_DAILY, "shadow"))
                outputs[mode] = result
        for mode in ("shadow", "pipeline"):
            for key in ("skip", "live", "groups"):
                assert outputs[mode][key] == outputs["legacy"][key], (group, named, mode, key)
        assert outputs["shadow"]["shadow_rows"] == 0, (group, named)
        if named:
            # 指定名单只发名单，不发群
            assert outputs["legacy"]["live"] == [("user", "指定收件人", "sent", "")]
            assert outputs["legacy"]["groups"] == []
        elif group:
            assert outputs["legacy"]["groups"] == ["oc_east_report"]


def test_department_markdown_bypass_matches_previous_hardcoded_values():
    for scene, variant, source in (
        (SCENE_DEPARTMENT_DAILY, VARIANT_SUMMARY_MD, "department daily report"),
        (SCENE_DEPARTMENT_WEEKLY, VARIANT_VISIT_REPORT, "department weekly report"),
    ):
        assert bypass_params(scene, variant, PATH_MARKDOWN) == {
            "ops_cc_scene": scene,
            "ops_cc_variant": variant,
            "demo_cc_source": source,
        }
        assert bypass_params(scene, variant, PATH_PLACEHOLDER) == {
            "ops_cc_scene": None,
            "ops_cc_variant": None,
            "demo_cc_source": None,
        }


# ---- 按人生成内容的场景 ------------------------------------------------------------


def _send_sales_kpi(run) -> Dict[str, Any]:
    with patch.object(
        platform_notification_service, "_get_template_id_by_platform", lambda _key: {"feishu": "tpl_sales"}
    ), patch.object(platform_notification_service, "_convert_daily_report_data_for_feishu", lambda _db, data: {}):
        return {
            key: platform_notification_service.send_sales_daily_report_notification(
                run.session, {"recorder": name, "department_name": DEPT, "report_date": "2026-11-23"}
            )
            for key, name in (("sales", "销售小王"), ("mgr", "部门经理"))
        }


def test_sales_kpi_sends_are_identical_in_every_mode_and_shadow_has_no_diff():
    outputs = {}
    for mode in ("legacy", "shadow", "pipeline"):
        world = _world()
        with _running(world) as run:
            if mode != "legacy":
                set_cutover_mode(run.session, SCENE_SALES_DAILY, mode)
            results = _send_sales_kpi(run)
            outputs[mode] = {
                "deliveries": run.delivery_rows(),
                "success": {k: v.get("success_count") for k, v in results.items()},
                "live": _live(run, SCENE_SALES_DAILY),
                "shadow_rows": len(_rows(run, SCENE_SALES_DAILY, "shadow")),
                "entities": sorted((r.entity_type, r.entity_id) for r in _rows(run, SCENE_SALES_DAILY)),
            }
    for mode in ("shadow", "pipeline"):
        for key in ("deliveries", "success", "live", "entities"):
            assert outputs[mode][key] == outputs["legacy"][key], (mode, key)
    assert [d["target"] for d in outputs["legacy"]["deliveries"]] == ["sales"]
    # 经理没有个人日报接收权限：记为不在受众里
    assert outputs["legacy"]["live"] == [
        ("user", "部门经理", "skipped", "not_in_audience"),
        ("user", "销售小王", "sent", ""),
    ]
    assert {e[0] for e in outputs["legacy"]["entities"]} == {"user"}
    assert outputs["shadow"]["shadow_rows"] == 0


def test_sales_kpi_pipeline_follows_policy_permission():
    world = _world()
    with _running(world) as run:
        _activate(
            run,
            SCENE_SALES_DAILY,
            {"variants": {"kpi_card": {"audience": {"targets": [{"kind": "instance_role", "roles": ["self"]}]}}}},
        )
        set_cutover_mode(run.session, SCENE_SALES_DAILY, "pipeline")
        _send_sales_kpi(run)
        delivered = sorted(d["target"] for d in run.delivery_rows())
    assert delivered == ["mgr", "sales"]


def test_personal_run_admits_by_role_scope_and_permission():
    world = _world()
    with _running(world) as run:
        sales = str(world.people["sales"].user_id)
        _activate(
            run,
            SCENE_DEPARTMENT_HIGHLIGHTS,
            {
                "audience": {
                    "targets": [
                        {
                            "kind": "instance_role",
                            "roles": ["department_leader"],
                            "scope": {"level": "department", "department_id": "d_east", "include_children": True},
                        }
                    ]
                }
            },
        )
        set_cutover_mode(run.session, SCENE_DEPARTMENT_HIGHLIGHTS, "pipeline")
        set_cutover_mode(run.session, SCENE_SALES_DAILY, "pipeline")
        owner = {"open_id": "ou_sales", "platform": "feishu", "user_id": sales, "department": DEPT, "name": "销售小王"}
        outsider = {**owner, "department": "华西区"}

        def resolve(scene: str, variant: str, role: str, who: Dict[str, Any]):
            scene_run = CompanyRun.start(run.session, scene, variant, "2026-11-23")
            return PersonalRun.for_owner(scene_run, sales, role=role).resolve(who)

        leader_in_scope = resolve(SCENE_DEPARTMENT_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS, ROLE_DEPARTMENT_LEADER, owner)
        leader_out_of_scope = resolve(
            SCENE_DEPARTMENT_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS, ROLE_DEPARTMENT_LEADER, outsider
        )
        # 场景受众只有负责人角色：本人角色不收
        wrong_role = resolve(SCENE_DEPARTMENT_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS, ROLE_SELF, owner)
        sales_kpi = resolve(SCENE_SALES_DAILY, VARIANT_KPI_CARD, ROLE_SELF, owner)
        mgr_kpi = resolve(SCENE_SALES_DAILY, VARIANT_KPI_CARD, ROLE_SELF, {**owner, "user_id": str(world.people["mgr"].user_id)})
    assert leader_in_scope[0] is not None
    assert leader_out_of_scope == (None, "not_in_audience")
    assert wrong_role == (None, "not_in_audience")
    assert sales_kpi[0] is not None
    assert mgr_kpi == (None, "not_in_audience")


def test_personal_run_records_opt_out_with_scene_department_dimension():
    world = _world()
    world.opt_out("sales", SCENE_SALES_DAILY, variant=VARIANT_TODAY_HIGHLIGHTS)
    with _running(world) as run:
        set_cutover_mode(run.session, SCENE_SALES_DAILY, "shadow")
        sales = str(world.people["sales"].user_id)
        scene_run = CompanyRun.start(run.session, SCENE_SALES_DAILY, VARIANT_TODAY_HIGHLIGHTS, "2026-11-23")
        personal = PersonalRun.for_owner(scene_run, sales, role=ROLE_SELF)
        kept, reason = personal.resolve({"open_id": "ou_sales", "platform": "feishu", "user_id": sales, "name": "销售小王"})
        personal.finish([])
        live = _live(run, SCENE_SALES_DAILY)
        shadow = _rows(run, SCENE_SALES_DAILY, "shadow")
    assert (kept, reason) == (None, "opted_out")
    assert live == [("user", "销售小王", "skipped", "opted_out")]
    assert shadow == []


# ---- 预览与样本差异 ----------------------------------------------------------------


def test_preview_supports_department_and_personal_scenes():
    world = _world(group=True)
    with _running(world) as run:
        department = notification_routes.preview_notification_policy(
            NotificationPolicyPreviewRequest(
                scene=SCENE_DEPARTMENT_DAILY, variant=VARIANT_KPI_CARD, context={"department_name": DEPT}
            ),
            _User(),
            run.session,
        )["data"]
        draft = {"audience": {"targets": [{"kind": "instance_role", "roles": ["department_leader"]}]}}
        drafted = notification_routes.preview_notification_policy(
            NotificationPolicyPreviewRequest(
                scene=SCENE_DEPARTMENT_DAILY, variant=VARIANT_KPI_CARD, context={"department_id": "d_east1"}, draft=draft
            ),
            _User(),
            run.session,
        )["data"]
        personal = notification_routes.preview_notification_policy(
            NotificationPolicyPreviewRequest(
                scene=SCENE_SALES_DAILY,
                variant=VARIANT_KPI_CARD,
                context={"user_id": str(world.people["mgr"].user_id)},
            ),
            _User(),
            run.session,
        )["data"]
    assert [g["chat_id"] for g in department["groups"]] == ["oc_east_report"]
    assert department["will_send"] == []
    assert {d["status"] for d in drafted["diff"]} == {"added", "removed"}
    assert personal["will_send"] == []
    assert [s["reason"] for s in personal["suppressed"]] == ["not_in_audience"]


def test_sample_diff_covers_departments_and_variants():
    world = _world()
    with _running(world) as run:
        before = load_active_policy(run.session, SCENE_DEPARTMENT_DAILY)
        from app.services.notification_policy_store import build_policy

        after = build_policy(
            SCENE_DEPARTMENT_DAILY,
            {"audience": {"targets": [{"kind": "instance_role", "roles": ["department_leader"]}]}},
            source="draft",
            version=None,
            db_session=run.session,
        )
        result = sample_diff(run.session, SCENE_DEPARTMENT_DAILY, before, after)
        personal = sample_diff(
            run.session, SCENE_SALES_DAILY, load_active_policy(run.session, SCENE_SALES_DAILY),
            load_active_policy(run.session, SCENE_SALES_DAILY),
        )
    assert result["supported"] is True
    assert {(s["department_name"], s["variant"]) for s in result["samples"]} == {
        (DEPT, VARIANT_KPI_CARD),
        (DEPT, VARIANT_SUMMARY_MD),
    }
    assert result["summary"]["added"] == 2
    assert personal["supported"] is True and personal["changed_samples"] == 0
    assert personal["sample_size"] == 4


def test_unsupported_preview_context_is_rejected():
    world = _world()
    with _running(world) as run:
        for scene, context in ((SCENE_DEPARTMENT_WEEKLY, {}), (SCENE_DEPARTMENT_HIGHLIGHTS, {})):
            try:
                notification_routes.preview_notification_policy(
                    NotificationPolicyPreviewRequest(scene=scene, context=context), _User(), run.session
                )
            except Exception as exc:
                assert getattr(exc, "status_code", None) == 422, scene
            else:
                raise AssertionError(scene)


# ---- 今日重点端到端（抽取表读取、发卡、计费换成替身，其余走真实会话） --------------------


@contextmanager
def _highlights_stubs(world: NotificationWorld, *, reports_for: tuple = ()):
    """sent 收发卡的 user_id，billed 收计费上报。reports_for 里的人有报告入口（拜访对照卡因此有内容）。"""
    from app.services import department_today_highlights as dept_module
    from app.services import sales_today_highlights as sales_module

    from tests.test_department_today_highlights import _row as leader_row
    from tests.test_sales_today_highlights import _row as sales_row

    sent: Dict[str, List[str]] = {"sales": [], "department": []}
    billed: List[tuple] = []
    # 写在站点配置里：发送方和流水线编译现行策略读的是同一份
    world.site_settings["report_push_policy"] = {
        "sales_daily": {"today_highlights": True},
        "department_highlights": {"today_highlights": True},
    }
    ask = {key: person.ask_id for key, person in world.people.items()}
    sales_rows = [
        sales_row(
            "IMMEDIATE_ACTION",
            {"claim": f"{key} 今天打电话", "why_today": "承诺今天", "todo_id": f"todo-{key}"},
            subject_id=ask[key],
            unique_id=f"s-{key}",
            card_links=[{"key": "immediate_today", "title": "立即处理"}],
        )
        for key in ("sales", "mgr")
    ]
    leader_rows = [leader_row({"claim": "需介入", "related_user_id": "oauth-zhang", "confidence": 0.9}, subject_id=ask["mgr"])]
    report_owners = {ask[key] for key in reports_for}

    def deliver(bucket: str):
        def _send(_session, recipient, _card):
            sent[bucket].append(world.label_for(recipient["open_id"]))
            return {"success": True}

        return _send

    stubs = [
        (sales_module, "check_today_highlights_quota", lambda _audience: (True, "")),
        (sales_module, "load_sales_extract_rows", lambda *_a, **_k: list(sales_rows)),
        (sales_module, "load_display_names", lambda *_a, **_k: {"accounts": {}, "opportunities": {}}),
        (sales_module, "deliver_highlight_card", deliver("sales")),
        (sales_module, "report_today_highlights_usage", lambda audience, **kw: billed.append((audience, kw["user_id"]))),
        (dept_module, "check_today_highlights_quota", lambda _audience: (True, "")),
        (dept_module, "load_department_extract_rows", lambda *_a, **_k: list(leader_rows)),
        (dept_module, "load_display_names", lambda *_a, **_k: {"accounts": {}, "opportunities": {}, "people": {}}),
        (dept_module, "load_leader_visit_watch", lambda *_a, **_k: None),
        (
            dept_module,
            "load_leader_insight_reports",
            lambda _s, oauth_id, _d: [{"title": "周报", "url": "https://example/r"}] if oauth_id in report_owners else [],
        ),
        (dept_module, "build_week_visit_list_url", lambda *_a, **_k: ""),
        (dept_module, "deliver_department_highlight_card", deliver("department")),
        (dept_module, "report_today_highlights_usage", lambda audience, **kw: billed.append((audience, kw["user_id"]))),
    ]
    with _running(world) as run:
        patches = [patch.object(module, name, value) for module, name, value in stubs]
        for item in patches:
            item.start()
        try:
            yield run, sent, billed
        finally:
            for item in reversed(patches):
                item.stop()


def _billed_rows(run, scene: str) -> List[str]:
    return sorted(r.target_name for r in _rows(run, scene) if r.billed)


def test_sales_highlights_are_identical_in_every_mode_and_shadow_has_no_diff():
    from app.services.sales_today_highlights import handle_sales_today_highlights

    outputs = {}
    for mode in ("legacy", "shadow", "pipeline"):
        world = _world()
        world.opt_out("mgr", SCENE_SALES_DAILY, variant=VARIANT_TODAY_HIGHLIGHTS)
        with _highlights_stubs(world) as (run, sent, billed):
            if mode != "legacy":
                set_cutover_mode(run.session, SCENE_SALES_DAILY, mode)
            result = handle_sales_today_highlights(run.session, report_date="2026-10-08")
            outputs[mode] = {
                "sent": sorted(sent["sales"]),
                "billed": sorted(billed),
                "items": sorted((i["subject_id"], i["sent"], i["skip_reason"] or "") for i in result["items"]),
                "live": _live(run, SCENE_SALES_DAILY),
                "billed_rows": _billed_rows(run, SCENE_SALES_DAILY),
                "entities": sorted({(r.entity_type, r.variant, r.trigger_key) for r in _rows(run, SCENE_SALES_DAILY)}),
                "shadow_rows": len(_rows(run, SCENE_SALES_DAILY, "shadow")),
                "shadow_runs": cutover_payload(run.session, SCENE_SALES_DAILY)["shadow"]["runs"],
            }
    for mode in ("shadow", "pipeline"):
        for key in ("sent", "billed", "items", "live", "billed_rows", "entities"):
            assert outputs[mode][key] == outputs["legacy"][key], (mode, key)
    assert outputs["legacy"]["sent"] == ["sales"]
    assert outputs["legacy"]["live"] == [("user", "部门经理", "skipped", "opted_out"), ("user", "销售小王", "sent", "")]
    assert outputs["legacy"]["billed_rows"] == ["销售小王"]
    assert outputs["legacy"]["entities"] == [("user", VARIANT_TODAY_HIGHLIGHTS, "2026-10-08")]
    assert outputs["shadow"]["shadow_rows"] == 0
    # 每个主人一次比对
    assert outputs["shadow"]["shadow_runs"] == 2


def test_sales_highlights_pipeline_skips_owner_outside_policy_scope():
    from app.services.sales_today_highlights import handle_sales_today_highlights

    world = _world()
    with _highlights_stubs(world) as (run, sent, billed):
        sales = str(world.people["sales"].user_id)
        _activate(
            run,
            SCENE_SALES_DAILY,
            {
                "variants": {
                    "today_highlights": {
                        "audience": {
                            "targets": [{"kind": "instance_role", "roles": ["self"], "scope": {"level": "user", "user_id": sales}}]
                        }
                    }
                }
            },
        )
        set_cutover_mode(run.session, SCENE_SALES_DAILY, "shadow")
        handle_sales_today_highlights(run.session, report_date="2026-10-08")
        shadow = {(r.target_name, r.status) for r in _rows(run, SCENE_SALES_DAILY, "shadow")}
        set_cutover_mode(run.session, SCENE_SALES_DAILY, "pipeline")
        sent["sales"].clear()
        result = handle_sales_today_highlights(run.session, report_date="2026-10-09")
        live = {(r.target_name, r.status, r.suppressed_by or "", r.policy_version) for r in _rows(run, SCENE_SALES_DAILY) if r.trigger_key == "2026-10-09"}
    assert shadow == {("部门经理", "legacy_only")}
    assert sent["sales"] == ["sales"]
    assert ("部门经理", "skipped", "not_in_audience", 1) in live
    assert ("销售小王", "sent", "", 1) in live
    assert {i["skip_reason"] for i in result["items"] if not i["sent"]} == {"not_in_audience"}


def test_highlights_switch_follows_policy_version_once_site_setting_is_frozen():
    from app.services.sales_today_highlights import handle_sales_today_highlights

    world = _world()
    with _highlights_stubs(world) as (run, sent, _billed):
        world.site_settings["report_push_policy"] = {"sales_daily": {"today_highlights": False}}
        legacy = handle_sales_today_highlights(run.session, report_date="2026-10-08")
        _activate(
            run,
            SCENE_SALES_DAILY,
            {
                "variants": {
                    "today_highlights": {
                        "enabled": True,
                        "audience": {"targets": [{"kind": "instance_role", "roles": ["self"]}]},
                    }
                }
            },
        )
        set_cutover_mode(run.session, SCENE_SALES_DAILY, "pipeline")
        handle_sales_today_highlights(run.session, report_date="2026-10-09")
    assert legacy["skip_reason"] == "variant_disabled"
    assert sorted(sent["sales"]) == ["mgr", "sales"]


def test_department_highlights_are_identical_in_every_mode_and_shadow_has_no_diff():
    from app.services.department_today_highlights import handle_department_today_highlights

    outputs = {}
    for mode in ("legacy", "shadow", "pipeline"):
        world = _world()
        with _highlights_stubs(world, reports_for=("dual",)) as (run, sent, billed):
            if mode != "legacy":
                set_cutover_mode(run.session, SCENE_DEPARTMENT_HIGHLIGHTS, mode)
            result = handle_department_today_highlights(run.session, report_date="2026-10-12")
            outputs[mode] = {
                "sent": sorted(sent["department"]),
                "billed": sorted(billed),
                "success": result["success_count"],
                "live": _live(run, SCENE_DEPARTMENT_HIGHLIGHTS),
                "billed_rows": _billed_rows(run, SCENE_DEPARTMENT_HIGHLIGHTS),
                "shadow_rows": len(_rows(run, SCENE_DEPARTMENT_HIGHLIGHTS, "shadow")),
            }
    for mode in ("shadow", "pipeline"):
        for key in ("sent", "billed", "success", "live", "billed_rows"):
            assert outputs[mode][key] == outputs["legacy"][key], (mode, key)
    # 经理走需介入路径，双平台经理只有报告入口、走拜访对照路径
    assert outputs["legacy"]["sent"] == ["dual", "mgr"]
    assert outputs["legacy"]["live"] == [("user", "双平台经理", "sent", ""), ("user", "部门经理", "sent", "")]
    assert outputs["legacy"]["billed_rows"] == ["双平台经理", "部门经理"]
    assert outputs["shadow"]["shadow_rows"] == 0


def test_department_highlights_opt_out_is_per_leader_on_both_paths():
    from app.services.department_today_highlights import handle_department_today_highlights

    for mode in ("legacy", "shadow", "pipeline"):
        world = _world()
        # 本人退订：需介入、拜访对照两条路径都挡住，且只记一条
        world.opt_out("mgr", SCENE_DEPARTMENT_HIGHLIGHTS, variant=VARIANT_TODAY_HIGHLIGHTS)
        with _highlights_stubs(world, reports_for=("mgr", "dual")) as (run, sent, billed):
            if mode != "legacy":
                set_cutover_mode(run.session, SCENE_DEPARTMENT_HIGHLIGHTS, mode)
            handle_department_today_highlights(run.session, report_date="2026-10-12")
            live = _live(run, SCENE_DEPARTMENT_HIGHLIGHTS)
            shadow = _rows(run, SCENE_DEPARTMENT_HIGHLIGHTS, "shadow")
        assert sent["department"] == ["dual"], mode
        assert billed == [("department", str(world.people["dual"].user_id))], mode
        assert live == [("user", "双平台经理", "sent", ""), ("user", "部门经理", "skipped", "opted_out")], mode
        assert shadow == [], mode


def test_team_highlights_preference_is_saved_per_leader():
    from app.models.notification_delivery_preference import NotificationDeliveryPreference
    from app.services.notification_delivery_preference import is_opted_out, upsert_preference

    world = _world()
    with _running(world) as run:
        mgr = world.people["mgr"].user_id
        for scene, variant, receive in (
            (SCENE_DEPARTMENT_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS, False),
            (SCENE_DEPARTMENT_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS, True),
            (SCENE_DEPARTMENT_DAILY, VARIANT_KPI_CARD, False),
        ):
            upsert_preference(
                run.session, user_id=mgr, scene=scene, variant=variant, department_id="d_east1", receive=receive
            )
        rows = sorted(
            (r.scene, r.department_id, r.receive)
            for r in run.session.exec(select(NotificationDeliveryPreference)).all()
        )
        receiving = not is_opted_out(
            run.session, user_id=str(mgr), scene=SCENE_DEPARTMENT_HIGHLIGHTS, variant=VARIANT_TODAY_HIGHLIGHTS
        )
    # 团队今日重点传了部门也只记一条本人设置；部门日报仍按部门
    assert rows == [(SCENE_DEPARTMENT_DAILY, "d_east1", False), (SCENE_DEPARTMENT_HIGHLIGHTS, "", True)]
    assert receiving


def test_my_preferences_list_team_highlights_once_per_leader():
    from app.services import notification_preview

    world = _world()
    world.opt_out("mgr", SCENE_DEPARTMENT_HIGHLIGHTS, variant=VARIANT_TODAY_HIGHLIGHTS)
    with _running(world) as run:
        mgr = str(world.people["mgr"].user_id)
        with patch.object(
            notification_preview.user_department_relation_repo,
            "list_leader_departments_for_user",
            lambda *_a: [("d_east1", ""), ("d_east", "")],
        ), patch.object(
            notification_preview, "preview_notification", lambda *_a, **_k: {"eligible": [{"user_id": mgr}]}
        ):
            items = notification_preview.list_eligible_preference_targets(run.session, mgr)
    highlights = [i for i in items if i["scene"] == SCENE_DEPARTMENT_HIGHLIGHTS]
    daily = {i["department_id"] for i in items if i["scene"] == SCENE_DEPARTMENT_DAILY}
    assert [(i["department_id"], i["receive"]) for i in highlights] == [("", False)]
    assert daily == {"d_east1", "d_east"}


def test_department_highlights_pipeline_follows_policy_scope():
    from app.services.department_today_highlights import handle_department_today_highlights

    world = _world()
    world.department("d_west", "华西区")
    with _highlights_stubs(world, reports_for=("dual",)) as (run, sent, billed):
        _activate(
            run,
            SCENE_DEPARTMENT_HIGHLIGHTS,
            {
                "audience": {
                    "targets": [
                        {"kind": "instance_role", "roles": ["department_leader"], "scope": {"level": "department", "department_id": "d_west"}}
                    ]
                }
            },
        )
        set_cutover_mode(run.session, SCENE_DEPARTMENT_HIGHLIGHTS, "pipeline")
        result = handle_department_today_highlights(run.session, report_date="2026-10-12")
        live = _live(run, SCENE_DEPARTMENT_HIGHLIGHTS)
    assert sent["department"] == []
    assert billed == []
    assert result["success_count"] == 0
    # 需介入路径的经理记不在受众里；拜访对照路径不在受众里的人不单独记
    assert live == [("user", "部门经理", "skipped", "not_in_audience")]


def test_delivery_rows_for_department_use_department_entity():
    world = _world()
    with _running(world) as run:
        _send_department_kpi(run)
        rows = run.session.exec(
            select(NotificationDelivery).where(NotificationDelivery.scene == SCENE_DEPARTMENT_WEEKLY)
        ).all()
    assert {(r.entity_type, r.entity_id, r.trigger_key) for r in rows} == {("department", DEPT, "2026-11-22")}
