"""推送管理接口冻结：真实 HTTP 调用生成示例，与 docs/notification-admin-api/ 下的文件比对。

示例按页面顺序在同一个测试库上依次调用，后面的请求用前面写入的数据。
接口有意变化时用 `UPDATE_NOTIFICATION_API_EXAMPLES=1 pytest tests/test_notification_admin_api_examples.py`
重写，核对 diff，并同步前端（ask-anything-fe）。
"""

import json
import os
import re
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import notification as notification_routes
from app.auth.users import current_user
from app.core.db import get_db_session
from app.crm import save_engine
from app.models import User
from app.models.crm_sales_visit_records import CRMSalesVisitRecord
from app.platforms.notification_types import (
    PERM_DAILY_REPORT_COMPANY_RECEIVE,
    PERM_DAILY_REPORT_PERSONAL_RECEIVE,
    PERM_DAILY_REPORT_TEAM_RECEIVE,
)
from app.repositories.visit_record_revisions import visit_record_revisions_repo
from app.services import notification_preview
from app.services.oauth_service import oauth_client
from tests.notification_snapshot_support import NotificationWorld, person_uuid
from tests.test_notification_group_bindings import _customer_groups
from tests.test_notification_pipeline import _batch_id, _fail_for, _push
from tests.test_notification_policy_versions import RECORDER_AND_LEADER, _samples
from tests.test_notification_snapshot_visit_card import (
    RECORD_ID,
    _base_world,
    _visit_record,
    _with_review_and_brief_groups,
)

API_DIR = Path(__file__).parent.parent / "docs" / "notification-admin-api"
UPDATE_ENV = "UPDATE_NOTIFICATION_API_EXAMPLES"
PREFIX = "/api/v1"
ADMIN = person_uuid("admin")
VISIT = "visit_record"
OPPORTUNITY = "visit_opportunity_review"
FIXED_TIME = "2026-12-02T08:00:00"
_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_KEEP_ITEMS = 2


def _world() -> NotificationWorld:
    world = _with_review_and_brief_groups(_base_world())
    world.department_leaders("华东一部", ("lead", "feishu"))
    world.permission(PERM_DAILY_REPORT_TEAM_RECEIVE, ("lead", "feishu"))
    world.permission(PERM_DAILY_REPORT_PERSONAL_RECEIVE, ("rec", "feishu"))
    world.permission(PERM_DAILY_REPORT_COMPANY_RECEIVE, ("cc_global", "feishu"))
    return world


class _Api:
    """按顺序调用接口并记下示例。"""

    def __init__(self, client: TestClient, actor: Dict[str, Any], denied: Dict[str, bool]):
        self.client = client
        self.actor = actor
        self.denied = denied
        self.examples: Dict[str, Dict[str, Any]] = {}

    def call(
        self,
        key: str,
        method: str,
        path: str,
        *,
        query: Optional[Dict[str, Any]] = None,
        body: Any = None,
        status: int = 200,
        note: str = "",
    ) -> Any:
        assert key not in self.examples, key
        response = self.client.request(method, PREFIX + path, params=query, json=body)
        assert response.status_code == status, (key, response.status_code, response.text)
        data = response.json()
        self.examples[key] = {
            "note": note,
            "request": {"method": method, "path": PREFIX + path, "query": query, "body": body},
            "status": status,
            "response": data,
        }
        return data

    @contextmanager
    def as_user(self, key: str) -> Iterator[None]:
        previous = self.actor["id"]
        self.actor["id"] = person_uuid(key)
        try:
            yield
        finally:
            self.actor["id"] = previous

    @contextmanager
    def without_permission(self) -> Iterator[None]:
        self.denied["all"] = True
        try:
            yield
        finally:
            self.denied["all"] = False


@contextmanager
def _api(world: NotificationWorld) -> Iterator[tuple]:
    actor: Dict[str, Any] = {"id": ADMIN}
    denied = {"all": False}
    app = FastAPI()
    app.include_router(notification_routes.router, prefix=PREFIX)
    with world.running() as run, ExitStack() as stack:
        app.dependency_overrides[get_db_session] = lambda: run.session
        app.dependency_overrides[current_user] = lambda: User(
            id=actor["id"], email="admin@example.com", hashed_password="-"
        )

        def holds(user_id: Any, permission: str, **_: Any) -> Dict[str, Any]:
            holders = {str(world.people[k].user_id) for k, _p in world.permission_holders.get(permission, [])}
            return {"function_allowed": str(user_id) in holders}

        lead = str(world.people["lead"].user_id)
        stack.enter_context(patch.object(oauth_client, "check_function_permission", holds))
        stack.enter_context(
            patch.object(
                notification_preview.user_department_relation_repo,
                "list_leader_departments_for_user",
                lambda _s, uid: [("d_east1", "")] if str(uid) == lead else [],
            )
        )
        stack.enter_context(_samples(run, _visit_record()))
        # _samples 自带放行，套在它外面才能让 without_permission 生效
        stack.enter_context(
            patch.object(notification_routes, "_user_has_function_permission", lambda _u, _p: not denied["all"])
        )
        yield _Api(TestClient(app), actor, denied), run


def _record_examples(api: _Api, run, world: NotificationWorld) -> None:
    uid = lambda key: str(world.people[key].user_id)  # noqa: E731

    # ---- 场景目录 ----
    api.call("scenes.list", "GET", "/notification/scenes")
    api.call("scenes.detail", "GET", f"/notification/scenes/{VISIT}")
    api.call("scenes.detail_department", "GET", "/notification/scenes/department_daily")
    api.call("target_kinds.list", "GET", "/notification/target-kinds")

    # ---- 预览 ----
    api.call(
        "preview.visit",
        "POST",
        "/notification/preview",
        body={"scene": OPPORTUNITY, "context": {"record_id": RECORD_ID}},
        note="拜访上下文必填 context.record_id",
    )
    api.call(
        "preview.visit_draft",
        "POST",
        "/notification/preview",
        body={"scene": OPPORTUNITY, "context": {"record_id": RECORD_ID}, "draft": {"audience": RECORDER_AND_LEADER}},
        note="带 draft 时 data 是草稿结果，另附 active（生效版本结果）和 diff",
    )
    api.call(
        "preview.company",
        "POST",
        "/notification/preview",
        body={"scene": "company_daily", "variant": "kpi_card"},
        note="公司上下文不需要 context",
    )
    api.call(
        "preview.department",
        "POST",
        "/notification/preview",
        body={"scene": "department_daily", "variant": "kpi_card", "context": {"department_name": "华东一部"}},
        note="部门上下文必填 context.department_name 或 context.department_id",
    )
    api.call(
        "preview.personal",
        "POST",
        "/notification/preview",
        body={"scene": "sales_daily", "variant": "kpi_card", "context": {"user_id": uid("lead")}},
        note="按人场景必填 context.user_id（内容主人）；这个人没有个人日报接收权限，记为不在受众里",
    )
    api.call(
        "preview.legacy_get",
        "GET",
        "/notification/preview",
        query={"scene": "department_daily", "variant": "kpi_card", "department_name": "华东一部"},
        note="已弃用，改用 POST /notification/preview",
    )

    # ---- 受众 ----
    api.call("audiences.list", "GET", "/notification/audiences")
    api.call("audiences.detail", "GET", "/notification/audiences/visit_card")

    # ---- 场景策略版本与切换 ----
    api.call("versions.list_empty", "GET", f"/notification/scenes/{OPPORTUNITY}/versions", note="还没有版本")
    api.call(
        "versions.create",
        "POST",
        f"/notification/scenes/{OPPORTUNITY}/versions",
        body={
            "body": {"audience": RECORDER_AND_LEADER},
            "expected_version": 0,
            "note": "只发录入人和上级",
            "sample_record_ids": [RECORD_ID],
        },
        note="保存草稿版本，不生效；diff 是样本记录上的名单差异",
    )
    api.call(
        "versions.activate",
        "POST",
        f"/notification/scenes/{OPPORTUNITY}/versions/1/activate",
        body={"expected_active_version": 0},
        note="切换生效版本，回滚也用它",
    )
    api.call("versions.list", "GET", f"/notification/scenes/{OPPORTUNITY}/versions")
    api.call("cutover.get", "GET", f"/notification/scenes/{OPPORTUNITY}/cutover")
    api.call(
        "cutover.update",
        "PUT",
        f"/notification/scenes/{OPPORTUNITY}/cutover",
        body={"mode": "shadow", "note": "先影子比对一周"},
    )

    # ---- 发送记录、补发、影子差异：影子方式下推一次，上级发送失败 ----
    with _fail_for("ou_lead"):
        _push(run)
    batch = _batch_id()
    api.call("deliveries.list", "GET", "/notification/deliveries", query={"scene": OPPORTUNITY, "page_size": 5})
    api.call("deliveries.batch", "GET", f"/notification/deliveries/batches/{batch}")
    api.call(
        "deliveries.retry",
        "POST",
        f"/notification/deliveries/batches/{batch}/retry",
        note="只重推本批次可重试的失败个人，群不重推",
    )
    api.call(
        "shadow_diffs.list",
        "GET",
        "/notification/shadow-diffs",
        query={"scene": OPPORTUNITY},
        note="生效策略只发录入人和上级，现行路径多出的人记 legacy_only",
    )

    # ---- 另存受众、受众版本 ----
    api.call(
        "scenes.fork_audience",
        "POST",
        f"/notification/scenes/{VISIT}/fork-audience",
        body={"audience_id": "visit_card_only", "name": "拜访卡片专用", "expected_version": 0},
        note="复制场景当前引用的受众并生效一个引用新受众的版本，名单不变",
    )
    api.call(
        "audiences.create",
        "POST",
        "/notification/audiences",
        body={"audience_id": "east_visit", "name": "华东拜访", "copy_from": "visit_card"},
    )
    api.call(
        "audiences.version_create",
        "POST",
        "/notification/audiences/east_visit/versions",
        body={"body": RECORDER_AND_LEADER, "expected_version": 1, "sample_record_ids": [RECORD_ID]},
        note="没有场景引用这个受众时 diffs 为空",
    )
    api.call(
        "audiences.version_activate",
        "POST",
        "/notification/audiences/east_visit/versions/2/activate",
        body={"expected_active_version": 1},
    )

    # ---- 抄送规则 ----
    api.call("cc_rules.list", "GET", "/notification/cc-rules", query={"scene": VISIT, "enabled": "true"})
    api.call(
        "cc_rules.match",
        "GET",
        "/notification/cc-rules/match",
        query={"recorder_user_id": uid("rec"), "recorder_department_id": "d_east1"},
    )
    created = api.call(
        "cc_rules.create",
        "POST",
        "/notification/cc-rules",
        body={
            "scope_type": "user",
            "scope_user_id": uid("rec"),
            "recipient_user_ids": [uid("collab")],
            "description": "协同抄送",
        },
    )
    rule_id = created["data"]["rule"]["id"]
    api.call(
        "cc_rules.update",
        "PATCH",
        f"/notification/cc-rules/{rule_id}",
        body={"recipient_user_ids": [uid("lead")], "priority": 5},
        note="传了 recipient_user_ids 就整体替换接收人",
    )
    api.call("cc_rules.delete", "DELETE", f"/notification/cc-rules/{rule_id}")

    # ---- 部门群、客户群 ----
    api.call("group_bindings.list", "GET", "/notification/group-bindings", query={"department_id": "d_east1"})
    binding = api.call(
        "group_bindings.create",
        "POST",
        "/notification/group-bindings",
        body={
            "department_id": "d_west",
            "group_type": "review",
            "platform": "feishu",
            "chat_id": "oc_review_west",
            "name": "华西 review 群",
        },
    )
    binding_id = binding["data"]["binding"]["id"]
    api.call(
        "group_bindings.update",
        "PATCH",
        f"/notification/group-bindings/{binding_id}",
        body={"include_children": True, "enabled": False},
    )
    api.call("group_bindings.delete", "DELETE", f"/notification/group-bindings/{binding_id}")
    _customer_groups(
        run.session,
        [{"entity_type": "opportunity", "entity_id": "opp_1", "customer_id": "acc_1", "chat_id": "oc_opp_1"}],
    )
    api.call("entity_groups.list", "GET", "/notification/entity-groups", query={"entity_type": "opportunity"})

    # ---- 拜访卡片重新入队 ----
    record = run.session.get(CRMSalesVisitRecord, 1)
    record.card_push_status = "failed"
    run.session.add(record)
    run.session.commit()
    with patch.object(save_engine, "notify_aldebaran_visit_record_saved", lambda *_a, **_k: True), patch.object(
        visit_record_revisions_repo, "list_by_record_id", lambda *_a: []
    ):
        api.call(
            "visit_records.requeue",
            "POST",
            f"/notification/visit-records/{RECORD_ID}/requeue",
            note="卡片状态为 failed 的记录重新通知 Aldebaran，由回调重新推卡；可能再计费一次",
        )
        record.card_push_status = "pushed"
        run.session.add(record)
        run.session.commit()
        api.call(
            "visit_records.requeue_not_failed",
            "POST",
            f"/notification/visit-records/{RECORD_ID}/requeue",
            status=409,
            note="卡片状态不是 failed",
        )
        api.call("visit_records.requeue_not_found", "POST", "/notification/visit-records/vr_none/requeue", status=404)

    # ---- 我的通知（当前登录人自己的设置） ----
    with api.as_user("lead"):
        api.call("preferences.list", "GET", "/notification/preferences", note="只列出自己有资格的项")
        api.call(
            "preferences.update",
            "PUT",
            "/notification/preferences",
            body={"scene": "department_highlights", "variant": "today_highlights", "receive": False},
            note="团队今日重点按人退订，不传部门",
        )

    # ---- 错误 ----
    with api.without_permission():
        api.call("errors.forbidden", "GET", "/notification/scenes", status=403, note="缺少接口要求的功能权限")
    api.call("errors.unknown_scene", "GET", "/notification/scenes/nope", status=404)
    api.call(
        "errors.request_validation",
        "PUT",
        f"/notification/scenes/{OPPORTUNITY}/cutover",
        body={"mode": "everything"},
        status=422,
        note="请求体字段不合法：FastAPI 标准格式，detail 是数组",
    )
    api.call(
        "errors.invalid_policy",
        "POST",
        f"/notification/scenes/{OPPORTUNITY}/versions",
        body={"body": {"audience": {"targets": [{"kind": "oauth_permission"}]}}, "expected_version": 1},
        status=422,
        note="策略体不合法：detail.errors 带字段路径",
    )
    api.call(
        "errors.version_conflict",
        "POST",
        f"/notification/scenes/{OPPORTUNITY}/versions",
        body={"body": {"audience": RECORDER_AND_LEADER}, "expected_version": 0},
        status=409,
        note="expected_version 落后于最新版本：重新读取后再保存",
    )
    api.call(
        "errors.active_version_conflict",
        "POST",
        f"/notification/scenes/{OPPORTUNITY}/versions/1/activate",
        body={"expected_active_version": 0},
        status=409,
        note="expected_active_version 与当前生效版本不一致",
    )
    api.call(
        "errors.audience_exists",
        "POST",
        "/notification/audiences",
        body={"audience_id": "east_visit", "copy_from": "visit_card"},
        status=409,
        note="受众 id 已存在",
    )
    api.call(
        "audiences.version_create_access",
        "POST",
        "/notification/audiences/cxo/versions",
        body={"body": {"targets": [{"kind": "named_users", "user_ids": [uid("cc_global")]}]}, "expected_version": 0},
        note="cxo 受众用于页面授权：access_change.required 为 true，生效时要确认",
    )
    api.call(
        "errors.access_change_unconfirmed",
        "POST",
        "/notification/audiences/cxo/versions/1/activate",
        body={"expected_active_version": 0},
        status=409,
        note="改动影响页面授权：带 confirm_access_change=true 重新提交",
    )
    api.call(
        "errors.cutover_unsupported",
        "PUT",
        "/notification/scenes/weekly_followup_comment/cutover",
        body={"mode": "shadow"},
        status=422,
        note="场景还不支持切换",
    )
    api.call(
        "errors.batch_not_found",
        "POST",
        "/notification/deliveries/batches/no-such-batch/retry",
        status=404,
    )


# ---- 规整：随机 id、当前时间换成固定值，长列表只留前两项 -------------------------


def _normalize(examples: Dict[str, Any], world: NotificationWorld) -> Dict[str, Any]:
    known = {str(p.user_id) for p in world.people.values()} | {str(ADMIN)}
    mapping: Dict[str, str] = {}

    def uuid_for(match: re.Match) -> str:
        value = match.group(0)
        if value in known:
            return value
        if value not in mapping:
            mapping[value] = f"00000000-0000-4000-8000-{len(mapping) + 1:012d}"
        return mapping[value]

    def walk(value: Any, *, trim: bool) -> Any:
        if isinstance(value, dict):
            return {k: walk(v, trim=trim) for k, v in value.items()}
        if isinstance(value, list):
            items = [walk(v, trim=trim) for v in value]
            if trim and len(items) > _KEEP_ITEMS + 1:
                return items[:_KEEP_ITEMS] + [f"…另 {len(items) - _KEEP_ITEMS} 项"]
            return items
        if isinstance(value, str):
            if _DATETIME.match(value):
                return FIXED_TIME
            return _UUID.sub(uuid_for, value)
        return value

    return {
        key: {
            "note": item["note"],
            "request": walk(item["request"], trim=False),
            "status": item["status"],
            "response": walk(item["response"], trim=True),
        }
        for key, item in examples.items()
    }


def _notification_openapi(app: FastAPI) -> Dict[str, Any]:
    """只留推送管理接口的请求形状（路径、参数、请求体）和用到的模型。"""
    spec = app.openapi()
    paths: Dict[str, Any] = {}
    for path, methods in sorted(spec["paths"].items()):
        if not path.startswith(PREFIX + "/notification/") or path.endswith("/notification/push"):
            continue
        paths[path] = {
            method: {
                key: op[key]
                for key in ("summary", "description", "deprecated", "x-permission", "parameters", "requestBody", "responses")
                if key in op
            }
            for method, op in methods.items()
        }
    rendered = json.dumps(paths)
    schemas = spec.get("components", {}).get("schemas", {})
    wanted: Dict[str, Any] = {}
    pending = set(re.findall(r"#/components/schemas/(\w+)", rendered))
    while pending:
        name = pending.pop()
        if name in wanted or name not in schemas:
            continue
        wanted[name] = schemas[name]
        pending |= set(re.findall(r"#/components/schemas/(\w+)", json.dumps(schemas[name])))
    return {"paths": paths, "components": {"schemas": dict(sorted(wanted.items()))}}


def _check(name: str, data: Any) -> None:
    path = API_DIR / name
    rendered = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if os.environ.get(UPDATE_ENV) == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rendered, encoding="utf-8")
        return
    assert path.exists(), f"缺少 {path.name}；确认接口正确后用 {UPDATE_ENV}=1 生成"
    assert rendered == path.read_text(encoding="utf-8"), (
        f"{path.name} 与接口不一致；接口有意变化时用 {UPDATE_ENV}=1 重写，核对 diff 并同步前端"
    )


def test_examples_match_live_responses():
    world = _world()
    with _api(world) as (api, run):
        _record_examples(api, run, world)
        examples = _normalize(api.examples, world)
    _check("examples.json", examples)


def test_openapi_request_shapes_are_frozen():
    app = FastAPI()
    app.include_router(notification_routes.router, prefix=PREFIX)
    spec = _notification_openapi(app)
    for path, methods in spec["paths"].items():
        for method, op in methods.items():
            assert op.get("summary"), (method, path)
            if not path.endswith("/notification/preferences"):
                assert op.get("x-permission"), (method, path)
    _check("openapi.json", spec)


def test_every_admin_route_has_an_example():
    app = FastAPI()
    app.include_router(notification_routes.router, prefix=PREFIX)
    routes = {
        (method, route.path)
        for route in app.routes
        if getattr(route, "path", "").startswith(PREFIX + "/notification/")
        and not route.path.endswith("/notification/push")
        for method in getattr(route, "methods", ())
    }
    examples = json.loads((API_DIR / "examples.json").read_text(encoding="utf-8"))
    covered: List[tuple] = []
    for item in examples.values():
        request = item["request"]
        for method, path in routes:
            pattern = "^" + re.sub(r"\{[^}]+\}", "[^/]+", path) + "$"
            if request["method"] == method and re.match(pattern, request["path"]):
                covered.append((method, path))
    assert sorted(routes - set(covered)) == []
