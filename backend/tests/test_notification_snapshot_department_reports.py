"""部门日报、周报、今日重点共用的部门负责人收件人快照。"""

from typing import Any, Dict, List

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
    world.person("mgr", "部门经理", feishu("mgr"))
    world.person("dual", "双平台经理", feishu("dual", updated=1), lark("dual", updated=2))
    world.person("ding", "钉钉经理", dingtalk("ding"))
    world.person("wx", "企微经理", wecom("wx"))
    world.department_leaders("华东一部", ("mgr", "feishu"), ("dual", "feishu"), ("dual", "lark"))
    world.department_leaders("华西区", ("ding", "dingtalk"), ("wx", "wecom"))
    return world


def _rows(world: NotificationWorld, recipients: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(
        (
            {
                "who": world.label_for(str(item.get("open_id") or "")),
                "platform": item.get("platform"),
                "type": item.get("type"),
            }
            for item in recipients
        ),
        key=lambda r: (r["who"], r["platform"] or ""),
    )


def test_department_report_recipients():
    data: Dict[str, Any] = {}
    world = _world()
    with world.running() as run:
        for name in ("华东一部", "华西区"):
            data[f"oauth/{name}"] = _rows(
                world,
                platform_notification_service.resolve_department_report_recipients(run.session, name),
            )
        passed = [
            {**world._oauth_identity("dual", "feishu"), "type": "department_manager"},
            {**world._oauth_identity("dual", "lark"), "type": "department_manager"},
        ]
        data["passed_by_caller"] = _rows(
            world,
            platform_notification_service.resolve_department_report_recipients(
                run.session, "华东一部", recipients=passed
            ),
        )
    world = _world()
    world.wecom_configured = False
    world.person("fs_then_wx", "先飞书后企微", feishu("fs_then_wx", updated=1), wecom("fs_then_wx", updated=2))
    world.department_leaders("华南区", ("fs_then_wx", "feishu"))
    with world.running() as run:
        data["oauth/华西区/wecom_not_configured"] = _rows(
            world,
            platform_notification_service.resolve_department_report_recipients(run.session, "华西区"),
        )
        data["oauth/华南区/latest_wecom_not_configured"] = _rows(
            world,
            platform_notification_service.resolve_department_report_recipients(run.session, "华南区"),
        )
    assert_matches_snapshot("department_reports__recipients", data)
