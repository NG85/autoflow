"""公司日报、公司周报、CXO 今日重点与例会 CXO 卡片的现行收件人快照。"""

from typing import Any, Dict, List, Optional, Sequence

from app.platforms.notification_types import (
    PERM_DAILY_REPORT_COMPANY_RECEIVE,
    PERM_WEEKLY_REPORT_COMPANY_RECEIVE,
)
from app.services.company_today_highlights import (
    company_highlight_viewer_can_read,
    resolve_company_highlight_recipients,
)
from app.services.notification_delivery_preference import filter_opted_out_recipients
from app.services.notification_scene_catalog import (
    SCENE_COMPANY_DAILY,
    SCENE_COMPANY_HIGHLIGHTS,
    SCENE_COMPANY_WEEKLY,
    VARIANT_KPI_CARD,
    VARIANT_TODAY_HIGHLIGHTS,
)
from app.services.platform_notification_service import platform_notification_service
from tests.notification_snapshot_support import (
    NotificationWorld,
    assert_matches_snapshot,
    dingtalk,
    feishu,
    lark,
    wecom,
)


def _world() -> NotificationWorld:
    world = NotificationWorld()
    world.person("ceo", "CEO", feishu("ceo"))
    world.person("cfo", "CFO", feishu("cfo", updated=1), lark("cfo", updated=2))
    world.person("coo", "COO", dingtalk("coo"))
    world.person("cto", "CTO", wecom("cto"))
    world.person("vp", "VP", feishu("vp"))
    world.person("named_only", "名单专属", lark("named_only"))
    world.person("named_no_oauth", "名单无账号")
    world.permission(
        PERM_DAILY_REPORT_COMPANY_RECEIVE,
        ("ceo", "feishu"),
        ("cfo", "feishu"),
        ("cfo", "lark"),
        ("coo", "dingtalk"),
        ("cto", "wecom"),
    )
    world.permission(
        PERM_WEEKLY_REPORT_COMPANY_RECEIVE,
        ("ceo", "feishu"),
        ("vp", "feishu"),
        ("cto", "wecom"),
    )
    return world


def _with_named_list(world: NotificationWorld, *keys: str) -> NotificationWorld:
    world.site_settings["report_push_policy"] = {
        "company_highlights": {
            "today_highlights": {
                "enabled": True,
                "recipient_user_ids": [str(world.people[k].user_id) for k in keys],
            }
        }
    }
    return world


def _rows(world: NotificationWorld, recipients: Optional[Sequence[Dict[str, Any]]]) -> Any:
    if recipients is None:
        return None
    rows: List[Dict[str, Any]] = []
    for item in recipients:
        rows.append(
            {
                "who": world.label_for(str(item.get("open_id") or "")),
                "platform": item.get("platform"),
                "type": item.get("type"),
                "user_id_is_person": any(
                    str(p.user_id) == str(item.get("user_id") or "")
                    for p in world.people.values()
                ),
            }
        )
    return sorted(rows, key=lambda r: (r["who"], r["platform"] or ""))


def _ids(world: NotificationWorld, *keys: str) -> List[str]:
    return [str(world.people[k].user_id) for k in keys]


def test_company_daily_and_weekly_permission_recipients():
    data: Dict[str, Any] = {}
    for label, configured in (("wecom_configured", True), ("wecom_not_configured", False)):
        world = _world()
        world.wecom_configured = configured
        with world.running() as run:
            data[f"{label}/daily"] = _rows(
                world, platform_notification_service.get_recipients_for_company_daily_report(run.session)
            )
            data[f"{label}/weekly"] = _rows(
                world, platform_notification_service.get_recipients_for_company_weekly_report(run.session)
            )
    assert_matches_snapshot("company__daily_weekly_recipients", data)


def test_company_highlight_recipient_resolution():
    data: Dict[str, Any] = {}
    cases = {
        "no_named_list": (_world(), None),
        "no_named_list/narrow_to_ceo_and_vp": (_world(), ["ceo", "vp"]),
        "no_named_list/narrow_to_nobody": (_world(), ["vp"]),
        "no_named_list/narrow_empty_list": (_world(), []),
        "named_list": (_with_named_list(_world(), "named_only", "cfo", "named_no_oauth"), None),
        "named_list/narrow_to_cfo_and_ceo": (
            _with_named_list(_world(), "named_only", "cfo", "named_no_oauth"),
            ["cfo", "ceo"],
        ),
        "named_list/narrow_outside_list": (
            _with_named_list(_world(), "named_only", "cfo"),
            ["ceo"],
        ),
        "named_list/only_no_oauth": (_with_named_list(_world(), "named_no_oauth"), None),
    }
    for label, (world, wanted) in cases.items():
        with world.running() as run:
            ids = None if wanted is None else _ids(world, *wanted)
            data[label] = _rows(world, resolve_company_highlight_recipients(run.session, ids))
            data[f"{label}/highlights_service"] = _rows(
                world, platform_notification_service.get_recipients_for_company_highlights(run.session)
            ) if wanted is None else "n/a"
    assert_matches_snapshot("company__highlight_recipients", data)


def test_company_opt_out_filter():
    world = _world()
    world.opt_out("ceo", SCENE_COMPANY_DAILY)
    world.opt_out("cfo", SCENE_COMPANY_DAILY, variant=VARIANT_KPI_CARD)
    world.opt_out("coo", SCENE_COMPANY_DAILY, variant="summary_md")
    world.opt_out("cto", SCENE_COMPANY_WEEKLY)
    world.opt_out("ceo", SCENE_COMPANY_HIGHLIGHTS, variant=VARIANT_TODAY_HIGHLIGHTS)
    data: Dict[str, Any] = {}
    with world.running() as run:
        daily = platform_notification_service.get_recipients_for_company_daily_report(run.session)
        weekly = platform_notification_service.get_recipients_for_company_weekly_report(run.session)
        highlights = resolve_company_highlight_recipients(run.session)
        data["daily/kpi_card"] = _rows(
            world,
            filter_opted_out_recipients(
                run.session, daily, scene=SCENE_COMPANY_DAILY, variant=VARIANT_KPI_CARD
            ),
        )
        data["daily/summary_md"] = _rows(
            world,
            filter_opted_out_recipients(
                run.session, daily, scene=SCENE_COMPANY_DAILY, variant="summary_md"
            ),
        )
        data["weekly/kpi_card"] = _rows(
            world,
            filter_opted_out_recipients(
                run.session, weekly, scene=SCENE_COMPANY_WEEKLY, variant=VARIANT_KPI_CARD
            ),
        )
        data["highlights/today_highlights"] = _rows(
            world,
            filter_opted_out_recipients(
                run.session,
                highlights or [],
                scene=SCENE_COMPANY_HIGHLIGHTS,
                variant=VARIANT_TODAY_HIGHLIGHTS,
                department_ids=[""],
            ),
        )
        # 例会 CXO 卡片直接用 resolve_company_highlight_recipients，不做退订过滤。
        data["leader_meeting_cxo_card"] = _rows(world, highlights)
    assert_matches_snapshot("company__opt_out", data)


def test_company_highlight_viewer_recipient_check():
    data: Dict[str, Any] = {}
    for label, world in (
        ("no_named_list", _world()),
        ("named_list", _with_named_list(_world(), "named_only")),
    ):
        with world.running() as run:
            from unittest.mock import patch

            from app.services import company_today_highlights as cth

            with patch.object(cth, "_viewer_has_executive_role", lambda _uid: False):
                data[label] = {
                    key: company_highlight_viewer_can_read(run.session, str(world.people[key].user_id))
                    for key in ("ceo", "cfo", "vp", "named_only", "named_no_oauth")
                }
    assert_matches_snapshot("company__highlight_viewer", data)
