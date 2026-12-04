"""第 4b 期第一步：公司场景接入流水线（受众解析、发送记录、影子、切换、计费与旁路声明、页面授权）。"""

from typing import Any, Dict, List, Optional, Sequence
from unittest.mock import patch

from sqlmodel import select

from app.api.routes import notification as notification_routes
from app.api.routes.notification_schemas import NotificationPolicyPreviewRequest
from app.models.notification_delivery import NotificationDelivery
from app.services.company_today_highlights import (
    company_highlight_viewer_can_read,
    resolve_company_highlight_recipients,
    viewer_is_company_highlight_recipient,
)
from app.services.notification_company import resolve_company_audience
from app.services.notification_policy_store import (
    cutover_payload,
    load_active_policy,
    set_cutover_mode,
)
from app.services.notification_policy_versions import activate_policy_version, save_policy_version
from app.services.notification_registry import (
    PATH_CARD,
    PATH_EMPTY_TEXT,
    PATH_MARKDOWN,
    PATH_PLACEHOLDER,
    SCENE_LEADER_MEETING_REVIEW_CXO_CARD,
    get_registration,
)
from app.services.notification_scene_catalog import (
    SCENE_COMPANY_DAILY,
    SCENE_COMPANY_HIGHLIGHTS,
    SCENE_COMPANY_WEEKLY,
    VARIANT_KPI_CARD,
    VARIANT_SUMMARY_MD,
    VARIANT_TODAY_HIGHLIGHTS,
    VARIANT_VISIT_REPORT,
)
from app.services.notification_stages import billing_trace_key, bypass_params, per_recipient_billing
from app.services.platform_notification_service import platform_notification_service
from app.services.report_markdown_dispatch import resolve_markdown_targets
from tests.test_notification_snapshot_company import _ids, _with_named_list, _world

DAILY_EMPTY = {
    "report_date": "2026-11-23",
    "has_summary_record": True,
    "statistics": [{"end_customer_total_follow_up": 0}],
}
WEEKLY_EMPTY = {"start_date": "2026-11-16", "end_date": "2026-11-22", "has_data": False}


class _User:
    id = "00000000-0000-0000-0000-000000000001"


def _keys(recipients: Optional[Sequence[Dict[str, Any]]]) -> Any:
    if recipients is None:
        return None
    return sorted((str(r.get("open_id")), str(r.get("platform")), str(r.get("type"))) for r in recipients)


def _activate(run, scene: str, body: Dict[str, Any]) -> None:
    saved = save_policy_version(
        run.session, scene, body, expected_version=0, note=None, created_by=None
    )
    activate_policy_version(
        run.session, scene, saved["version"], expected_active_version=0, confirm_access_change=True
    )


def _rows(run, scene: str, mode: str = "live") -> List[NotificationDelivery]:
    return list(
        run.session.exec(
            select(NotificationDelivery).where(
                NotificationDelivery.scene == scene, NotificationDelivery.mode == mode
            )
        ).all()
    )


def _with_markdown_override(world, scene: str, variant: str, *keys: str):
    world.site_settings["report_push_policy"] = {
        scene: {variant: {"enabled": True, "recipient_user_ids": [str(world.people[k].user_id) for k in keys]}}
    }
    return world


# ---- 受众解析与现行一致 ------------------------------------------------------------


def test_kpi_card_resolution_matches_legacy_permission_holders():
    for configured in (True, False):
        world = _world()
        world.wecom_configured = configured
        with world.running() as run:
            for scene, legacy in (
                (SCENE_COMPANY_DAILY, platform_notification_service.get_recipients_for_company_daily_report),
                (SCENE_COMPANY_WEEKLY, platform_notification_service.get_recipients_for_company_weekly_report),
            ):
                resolved = resolve_company_audience(
                    run.session, load_active_policy(run.session, scene), variant=VARIANT_KPI_CARD,
                    apply_preference=False,
                )
                assert _keys(resolved.users) == _keys(legacy(run.session))


def test_markdown_variant_resolution_matches_legacy_with_and_without_override():
    cases = [
        (SCENE_COMPANY_DAILY, VARIANT_SUMMARY_MD, ()),
        (SCENE_COMPANY_DAILY, VARIANT_SUMMARY_MD, ("named_only", "cfo", "named_no_oauth")),
        (SCENE_COMPANY_WEEKLY, VARIANT_VISIT_REPORT, ()),
        (SCENE_COMPANY_WEEKLY, VARIANT_VISIT_REPORT, ("vp", "coo")),
    ]
    for scene, variant, named in cases:
        world = _world()
        if named:
            _with_markdown_override(world, scene, variant, *named)
        world.opt_out("cfo", scene, variant=variant)
        with world.running() as run:
            legacy, _groups, _skip = resolve_markdown_targets(run.session, scene=scene, variant=variant)
            resolved = resolve_company_audience(
                run.session, load_active_policy(run.session, scene), variant=variant
            )
            assert _keys(resolved.users) == _keys(legacy), (scene, variant, named)
            # kpi_card 不看 Markdown 变体的名单
            kpi = resolve_company_audience(
                run.session, load_active_policy(run.session, scene), variant=VARIANT_KPI_CARD,
                apply_preference=False,
            )
            assert all(r.get("type") != "variant_override" for r in kpi.users)


def test_highlights_and_cxo_card_resolution_keep_none_and_empty_semantics():
    cases = {
        "no_named_list": (_world(), None),
        "narrow_to_ceo_and_vp": (_world(), ["ceo", "vp"]),
        "narrow_to_nobody": (_world(), ["vp"]),
        "narrow_empty_list": (_world(), []),
        "named_list": (_with_named_list(_world(), "named_only", "cfo", "named_no_oauth"), None),
        "named_narrow": (_with_named_list(_world(), "named_only", "cfo", "named_no_oauth"), ["cfo", "ceo"]),
        "named_outside": (_with_named_list(_world(), "named_only", "cfo"), ["ceo"]),
        "only_no_oauth": (_with_named_list(_world(), "named_no_oauth"), None),
    }
    for label, (world, wanted) in cases.items():
        with world.running() as run:
            ids = None if wanted is None else _ids(world, *wanted)
            legacy = resolve_company_highlight_recipients(run.session, ids)
            for scene, variant in (
                (SCENE_COMPANY_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS),
                (SCENE_LEADER_MEETING_REVIEW_CXO_CARD, ""),
            ):
                resolved = resolve_company_audience(
                    run.session, load_active_policy(run.session, scene), variant=variant,
                    request_user_ids=ids, apply_preference=False,
                )
                assert _keys(resolved.users) == _keys(legacy), (label, scene)


def test_cxo_card_ignores_opt_out_but_highlights_apply_it():
    world = _world()
    world.opt_out("ceo", SCENE_COMPANY_HIGHLIGHTS, variant=VARIANT_TODAY_HIGHLIGHTS)
    world.opt_out("ceo", SCENE_LEADER_MEETING_REVIEW_CXO_CARD)
    with world.running() as run:
        highlights = resolve_company_audience(
            run.session, load_active_policy(run.session, SCENE_COMPANY_HIGHLIGHTS), variant=VARIANT_TODAY_HIGHLIGHTS
        )
        card = resolve_company_audience(
            run.session, load_active_policy(run.session, SCENE_LEADER_MEETING_REVIEW_CXO_CARD)
        )
    assert "ou_ceo" not in {r["open_id"] for r in highlights.users}
    assert [r["open_id"] for r in highlights.opted_out] == ["ou_ceo"]
    assert "ou_ceo" in {r["open_id"] for r in card.users}
    assert card.opted_out == []


# ---- 发送记录、影子、切换 ---------------------------------------------------------


def _send_daily_and_weekly(run) -> Dict[str, Any]:
    daily = platform_notification_service.send_company_daily_report_notification(
        db_session=run.session, company_report_data=dict(DAILY_EMPTY)
    )
    weekly = platform_notification_service.send_company_weekly_report_notification(
        db_session=run.session, company_weekly_report_data=dict(WEEKLY_EMPTY)
    )
    return {"daily": daily, "weekly": weekly}


def test_company_kpi_sends_are_identical_in_every_mode_and_shadow_has_no_diff():
    outputs = {}
    for mode in ("legacy", "shadow", "pipeline"):
        world = _world()
        world.opt_out("cfo", SCENE_COMPANY_DAILY, variant=VARIANT_KPI_CARD)
        with world.running() as run:
            if mode != "legacy":
                set_cutover_mode(run.session, SCENE_COMPANY_DAILY, mode)
                set_cutover_mode(run.session, SCENE_COMPANY_WEEKLY, mode)
            results = _send_daily_and_weekly(run)
            live = _rows(run, SCENE_COMPANY_DAILY)
            outputs[mode] = {
                "deliveries": run.delivery_rows(),
                "success": (results["daily"]["success_count"], results["weekly"]["success_count"]),
                "live": sorted((r.target_name, r.status, r.suppressed_by or "") for r in live),
                "shadow_rows": len(_rows(run, SCENE_COMPANY_DAILY, "shadow"))
                + len(_rows(run, SCENE_COMPANY_WEEKLY, "shadow")),
                "shadow_runs": cutover_payload(run.session, SCENE_COMPANY_DAILY)["shadow"]["runs"],
                "head": (live[0].entity_type, live[0].entity_id, live[0].trigger_key, live[0].variant),
            }
    assert outputs["legacy"]["deliveries"]
    for mode in ("shadow", "pipeline"):
        for key in ("deliveries", "success", "live", "head"):
            assert outputs[mode][key] == outputs["legacy"][key], (mode, key)
    assert ("CFO", "skipped", "opted_out") in outputs["legacy"]["live"]
    assert outputs["legacy"]["head"] == ("company", "company", "2026-11-23", VARIANT_KPI_CARD)
    assert outputs["shadow"]["shadow_rows"] == 0
    assert outputs["shadow"]["shadow_runs"] == 1


def test_shadow_records_diff_when_active_policy_differs():
    world = _world()
    with world.running() as run:
        vp = str(world.people["vp"].user_id)
        _activate(run, SCENE_COMPANY_DAILY, {"audience": {"targets": [{"kind": "named_users", "user_ids": [vp]}]}})
        set_cutover_mode(run.session, SCENE_COMPANY_DAILY, "shadow")
        platform_notification_service.send_company_daily_report_notification(
            db_session=run.session, company_report_data=dict(DAILY_EMPTY)
        )
        shadow = _rows(run, SCENE_COMPANY_DAILY, "shadow")
        delivered = {d["target"] for d in run.delivery_rows()}
    assert "vp" not in delivered
    statuses = {(r.target_name, r.status) for r in shadow}
    assert ("VP", "pipeline_only") in statuses
    assert ("CEO", "legacy_only") in statuses


def test_pipeline_mode_sends_to_active_policy_audience_and_records_version():
    world = _world()
    with world.running() as run:
        vp = str(world.people["vp"].user_id)
        _activate(run, SCENE_COMPANY_DAILY, {"audience": {"targets": [{"kind": "named_users", "user_ids": [vp]}]}})
        set_cutover_mode(run.session, SCENE_COMPANY_DAILY, "pipeline")
        result = platform_notification_service.send_company_daily_report_notification(
            db_session=run.session, company_report_data=dict(DAILY_EMPTY)
        )
        delivered = {d["target"] for d in run.delivery_rows()}
        live = _rows(run, SCENE_COMPANY_DAILY)
    assert delivered == {"vp"}
    assert result["success_count"] == 1
    assert {(r.target_name, r.policy_version, r.audience_id) for r in live} == {("VP", 1, "inline")}


def test_pipeline_mode_reads_variant_switch_from_active_policy():
    world = _world()
    with world.running() as run:
        _activate(run, SCENE_COMPANY_WEEKLY, {"variants": {"kpi_card": {"enabled": False}}})
        before = platform_notification_service.send_company_weekly_report_notification(
            db_session=run.session, company_weekly_report_data=dict(WEEKLY_EMPTY)
        )
        set_cutover_mode(run.session, SCENE_COMPANY_WEEKLY, "pipeline")
        after = platform_notification_service.send_company_weekly_report_notification(
            db_session=run.session, company_weekly_report_data=dict(WEEKLY_EMPTY)
        )
    assert before.get("skipped") is not True
    assert after["skip_reason"] == "kpi_card_disabled"


def test_variant_audience_only_applies_to_that_variant():
    world = _world()
    with world.running() as run:
        vp = str(world.people["vp"].user_id)
        _activate(
            run,
            SCENE_COMPANY_DAILY,
            {
                "audience": {"targets": [{"kind": "oauth_permission", "permission": "notification:daily_report_company:receive"}]},
                "variants": {"summary_md": {"audience": {"targets": [{"kind": "named_users", "user_ids": [vp]}]}}},
            },
        )
        policy = load_active_policy(run.session, SCENE_COMPANY_DAILY)
        md = resolve_company_audience(run.session, policy, variant=VARIANT_SUMMARY_MD)
        kpi = resolve_company_audience(run.session, policy, variant=VARIANT_KPI_CARD)
    assert [r["open_id"] for r in md.users] == ["ou_vp"]
    assert "ou_vp" not in {r["open_id"] for r in kpi.users}
    assert policy.audience_label(VARIANT_SUMMARY_MD) == ("inline", None)


# ---- 预览 ----------------------------------------------------------------------


def test_preview_supports_company_scenes_with_draft_diff_and_narrowing():
    world = _world()
    with world.running() as run, patch.object(
        notification_routes, "_user_has_function_permission", lambda _uid, _perm: True
    ):
        vp = str(world.people["vp"].user_id)
        draft = {"variants": {"summary_md": {"audience": {"targets": [{"kind": "named_users", "user_ids": [vp]}]}}}}
        data = notification_routes.preview_notification_policy(
            NotificationPolicyPreviewRequest(scene=SCENE_COMPANY_DAILY, variant=VARIANT_SUMMARY_MD, draft=draft),
            _User(),
            run.session,
        )["data"]
        narrowed = notification_routes.preview_notification_policy(
            NotificationPolicyPreviewRequest(
                scene=SCENE_COMPANY_HIGHLIGHTS,
                variant=VARIANT_TODAY_HIGHLIGHTS,
                context={"recipient_user_ids": _ids(world, "ceo")},
            ),
            _User(),
            run.session,
        )["data"]
    assert [u["name"] for u in data["will_send"]] == ["VP"]
    assert data["audience_id"] == "inline"
    assert {d["status"] for d in data["diff"]} == {"added", "removed"}
    assert len(data["active"]["will_send"]) > 1
    assert [u["name"] for u in narrowed["will_send"]] == ["CEO"]
    assert narrowed["gate"]["closed_by"] == ["variant_disabled"]


# ---- 页面授权 ------------------------------------------------------------------


def test_access_reads_each_scene_active_audience():
    world = _world()
    with world.running() as run, patch(
        "app.services.company_today_highlights._viewer_has_executive_role", lambda _uid: False
    ):
        ceo, vp = (str(world.people[k].user_id) for k in ("ceo", "vp"))
        before = (company_highlight_viewer_can_read(run.session, ceo), company_highlight_viewer_can_read(run.session, vp))
        _activate(
            run, SCENE_COMPANY_HIGHLIGHTS, {"audience": {"targets": [{"kind": "named_users", "user_ids": [vp]}]}}
        )
        after = (company_highlight_viewer_can_read(run.session, ceo), company_highlight_viewer_can_read(run.session, vp))
        extracts = (
            viewer_is_company_highlight_recipient(run.session, ceo, scene=SCENE_LEADER_MEETING_REVIEW_CXO_CARD),
            viewer_is_company_highlight_recipient(run.session, vp, scene=SCENE_LEADER_MEETING_REVIEW_CXO_CARD),
        )
    assert before == (True, False)
    assert after == (False, True)
    # 例会抽取读例会管理评价卡的受众，没改仍是 cxo
    assert extracts == (True, False)


# ---- 计费段与旁路段声明 -----------------------------------------------------------


def test_bypass_declarations_match_previous_hardcoded_values():
    expected = {
        (SCENE_COMPANY_DAILY, VARIANT_KPI_CARD, PATH_CARD): (SCENE_COMPANY_DAILY, VARIANT_KPI_CARD, "company daily report"),
        (SCENE_COMPANY_DAILY, VARIANT_KPI_CARD, PATH_EMPTY_TEXT): (None, None, "company daily report empty text"),
        (SCENE_COMPANY_DAILY, VARIANT_SUMMARY_MD, PATH_MARKDOWN): (
            SCENE_COMPANY_DAILY, VARIANT_SUMMARY_MD, "company daily report"
        ),
        (SCENE_COMPANY_DAILY, VARIANT_SUMMARY_MD, PATH_PLACEHOLDER): (None, None, None),
        (SCENE_COMPANY_WEEKLY, VARIANT_KPI_CARD, PATH_CARD): (SCENE_COMPANY_WEEKLY, VARIANT_KPI_CARD, "company weekly report"),
        (SCENE_COMPANY_WEEKLY, VARIANT_KPI_CARD, PATH_EMPTY_TEXT): (None, None, "company weekly report empty text"),
        (SCENE_COMPANY_WEEKLY, VARIANT_VISIT_REPORT, PATH_MARKDOWN): (
            SCENE_COMPANY_WEEKLY, VARIANT_VISIT_REPORT, "company weekly report"
        ),
        (SCENE_COMPANY_WEEKLY, VARIANT_VISIT_REPORT, PATH_PLACEHOLDER): (None, None, None),
        (SCENE_COMPANY_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS, PATH_CARD): (
            SCENE_COMPANY_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS, "company today highlights"
        ),
        (SCENE_LEADER_MEETING_REVIEW_CXO_CARD, "", PATH_CARD): (None, None, None),
    }
    for key, want in expected.items():
        got = bypass_params(*key)
        assert (got["ops_cc_scene"], got["ops_cc_variant"], got["demo_cc_source"]) == want, key


def test_billing_declarations_match_previous_trace_keys():
    assert billing_trace_key(SCENE_COMPANY_DAILY, VARIANT_KPI_CARD, date="2026-11-23") == "company-daily:2026-11-23"
    assert billing_trace_key(SCENE_COMPANY_WEEKLY, VARIANT_KPI_CARD, end_date="2026-11-22") == "weekly-company:2026-11-22"
    for scene, kpi, md, ctx in (
        (SCENE_COMPANY_DAILY, VARIANT_KPI_CARD, VARIANT_SUMMARY_MD, {"date": "2026-11-23"}),
        (SCENE_COMPANY_WEEKLY, VARIANT_KPI_CARD, VARIANT_VISIT_REPORT, {"end_date": "2026-11-22"}),
        ("department_daily", VARIANT_KPI_CARD, VARIANT_SUMMARY_MD, {"date": "2026-11-23", "department": "销售一部"}),
        ("department_weekly", VARIANT_KPI_CARD, VARIANT_VISIT_REPORT, {"end_date": "2026-11-22", "department": "销售一部"}),
    ):
        assert billing_trace_key(scene, md, **ctx) == billing_trace_key(scene, kpi, **ctx) is not None
        reg = get_registration(scene)
        assert {spec.scenario for spec in reg.billing} == {reg.billing[0].scenario}
    assert billing_trace_key("department_daily", VARIANT_KPI_CARD, date="2026-11-23", department="销售一部") == (
        "department-daily:2026-11-23:销售一部"
    )
    assert billing_trace_key("department_weekly", VARIANT_KPI_CARD, end_date="2026-11-22", department="销售一部") == (
        "weekly-department:2026-11-22:销售一部"
    )
    assert per_recipient_billing(SCENE_COMPANY_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS) == {
        "audience": "company",
        "quota_check": True,
    }
    assert per_recipient_billing(SCENE_LEADER_MEETING_REVIEW_CXO_CARD, "") is None
    assert get_registration("department_daily").billing_unit == "per_context"


def test_company_weekly_billing_goes_through_stage():
    calls = []
    with patch(
        "app.services.feishu_billing_facade.report_billing_usage",
        lambda scenario, **kwargs: calls.append((scenario, kwargs)),
    ):
        from app.services.notification_stages import bill_context

        bill_context(
            SCENE_COMPANY_WEEKLY,
            VARIANT_KPI_CARD,
            review_detail="https://example/weekly",
            log_context="trace_key=weekly-company:2026-11-22",
            end_date="2026-11-22",
        )
    assert len(calls) == 1
    scenario, kwargs = calls[0]
    assert scenario.value == "crm_team_weekly_report"
    assert kwargs["trace_key"] == "weekly-company:2026-11-22"
    assert kwargs["log_context"] == "trace_key=weekly-company:2026-11-22"
    assert kwargs["operator_user_id"] is None
