"""部门群匹配现行规则快照：类型、部门 id / 名称、含子部门、client_id、平台。"""

from app.services.platform_notification_service import PlatformNotificationService
from tests.notification_snapshot_support import NotificationWorld, assert_matches_snapshot


def _world() -> NotificationWorld:
    world = NotificationWorld()
    world.department("d_east", "华东区")
    world.department("d_east1", "华东一部", "d_east")
    world.department("d_east1_a", "华东一部A组", "d_east1", "d_east")
    world.department("d_west", "华西区")

    world.group_entry("oc_all_default", department_id="d_east1")
    world.group_entry("oc_all", department_id="d_east1", notification_type="all")
    world.group_entry("oc_brief", department_id="d_east1", notification_type="visit_record")
    world.group_entry("oc_review", department_id="d_east1", notification_type="department_review")
    world.group_entry(
        "oc_review_visits", department_id="d_east1", notification_type="department_review_visits"
    )
    world.group_entry(
        "oc_review_reports", department_id="d_east1", notification_type="department_review_reports"
    )
    world.group_entry("oc_by_name", department_name="华东一部", notification_type="department_review")
    world.group_entry(
        "oc_parent_children",
        department_id="d_east",
        notification_type="department_review",
        include_children=True,
    )
    world.group_entry(
        "oc_parent_only", department_id="d_east", notification_type="department_review"
    )
    world.group_entry(
        "oc_wrong_client",
        department_id="d_east1",
        notification_type="department_review",
        client_id="cli_other_app",
    )
    world.group_entry(
        "oc_no_client", department_id="d_east1", notification_type="department_review", client_id=None
    )
    world.group_entry(
        "lk_review", platform="lark", department_id="d_east1", notification_type="department_review"
    )
    world.group_entry(
        "cid_review", platform="dingtalk", department_id="d_east1", notification_type="department_review"
    )
    world.group_entry(
        "wr_review",
        platform="wecom",
        department_id="d_east1",
        notification_type="department_review",
        client_id="wecom_bot",
    )
    world.group_entry("oc_west", department_id="d_west", notification_type="all")
    return world


QUERIES = [
    ("visit_review", {"notification_type": "department_review", "review_scope": "visit"}),
    ("visit_brief", {"notification_type": "visit_record"}),
    ("report_review", {"notification_type": "department_review", "review_scope": "report"}),
    ("review_no_scope", {"notification_type": "department_review"}),
]

SUBJECTS = [
    ("east1_by_id", {"department_id": "d_east1", "department_name": "华东一部"}),
    ("east1_by_name_only", {"department_name": "华东一部"}),
    ("east1_a_child", {"department_id": "d_east1_a", "department_name": "华东一部A组"}),
    ("east_parent", {"department_id": "d_east", "department_name": "华东区"}),
    ("unknown_id_no_name", {"department_id": "UNKNOWN"}),
]


def test_department_group_matching_matrix():
    world = _world()
    matrix = {}
    with world.running() as run:
        service = PlatformNotificationService()
        for subject_name, subject in SUBJECTS:
            for query_name, query in QUERIES:
                groups = service._get_group_chats_by_department(
                    db_session=run.session, **subject, **query
                )
                matrix[f"{subject_name}/{query_name}"] = sorted(
                    f"{g['platform']}:{g['chat_id']}" for g in groups
                )
        without_session = service._get_group_chats_by_department(
            department_id="d_east1_a",
            department_name="华东一部A组",
            notification_type="department_review",
            review_scope="visit",
        )
        matrix["east1_a_child/visit_review/no_db_session"] = sorted(
            f"{g['platform']}:{g['chat_id']}" for g in without_session
        )
        matrix["department_names_with_review_group"] = sorted(
            service.get_department_names_with_review_group(run.session)
        )
    assert_matches_snapshot("department_groups__matching_matrix", matrix)
