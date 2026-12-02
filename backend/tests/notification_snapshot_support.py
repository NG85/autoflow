"""推送名单快照测试的公共装置。

真实代码从收集名单一路跑到 `_dispatch_platform_message`；只替换数据来源与发送出口：
- 用户档案、OAuth 账号、抄送规则、退订偏好写进内存 SQLite，走真实仓库查询；
- OAuth 汇报链、权限持有人、部门祖先链、站点配置用测试数据返回；
- 发出的每条消息记录成「平台、对象、消息类型、内容摘要」。

快照文件在 tests/snapshots/notification/。行为有意变化时，用
`UPDATE_NOTIFICATION_SNAPSHOTS=1 pytest ...` 重写，并在评审里核对 diff。
"""

from __future__ import annotations

import json
import os
import re
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple
from unittest.mock import patch

from sqlalchemy import BigInteger
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine


@compiles(BigInteger, "sqlite")
def _sqlite_bigint_as_integer(_type, _compiler, **_kw) -> str:
    # SQLite 只对 INTEGER PRIMARY KEY 自增；BigInteger 主键的表（抄送规则等）新增行要靠它
    return "INTEGER"


SNAPSHOT_DIR = Path(__file__).parent / "snapshots" / "notification"
UPDATE_ENV = "UPDATE_NOTIFICATION_SNAPSHOTS"

APP_IDS = {
    "feishu": "cli_feishu_app",
    "lark": "cli_lark_app",
    "dingtalk": "ding_app",
}
WECOM_BASE_URL = "http://sia.test"

VISIT_TEMPLATE_KEYS = (
    "link",
    "form_recorder",
    "form_leader",
    "form_simple_recorder",
    "form_simple_leader",
    "form_complete_recorder",
    "form_complete_leader",
)

_UUID_NAMESPACE = uuid.UUID("5b0f3c8e-1d2a-4c7e-9f00-6a1b2c3d4e5f")
_BASE_TIME = datetime(2026, 1, 1, 9, 0, 0)
_MARKER = re.compile(r"(RECAP\[[^\]]*\]|TEXT\[[^\]]*\]|MD\[[^\]]*\])")


def group_binding_migration():
    """部门群导入用迁移脚本里的同一段转换，快照同时验证导入结果。"""
    import importlib.util

    path = (
        Path(__file__).parent.parent
        / "app/alembic/versions/tidb/c7f3a9e2d4b6_add_notification_group_bindings.py"
    )
    spec = importlib.util.spec_from_file_location("group_binding_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def person_uuid(key: str) -> uuid.UUID:
    return uuid.uuid5(_UUID_NAMESPACE, key)


def assert_matches_snapshot(name: str, data: Any) -> None:
    path = SNAPSHOT_DIR / f"{name}.json"
    rendered = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if os.environ.get(UPDATE_ENV) == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rendered, encoding="utf-8")
        return
    if not path.exists():
        raise AssertionError(
            f"缺少快照 {path.name}；确认行为正确后用 {UPDATE_ENV}=1 生成"
        )
    expected = path.read_text(encoding="utf-8")
    assert rendered == expected, (
        f"快照 {path.name} 不一致；行为有意变化时用 {UPDATE_ENV}=1 重写并核对 diff"
    )


@dataclass
class Account:
    provider: str
    open_id: Optional[str] = None
    user_id_in_platform: Optional[str] = None
    # 越大越新，用于多平台绑定时选最新账号
    updated: int = 1


@dataclass
class Person:
    key: str
    name: str
    department: str = "华东一部"
    active: bool = True
    accounts: List[Account] = field(default_factory=list)

    @property
    def user_id(self) -> uuid.UUID:
        return person_uuid(self.key)

    @property
    def ask_id(self) -> str:
        return f"ask_{self.key}"

    def account(self, provider: str) -> Optional[Account]:
        for item in self.accounts:
            if item.provider == provider:
                return item
        return None


def feishu(key: str, updated: int = 1) -> Account:
    return Account("feishu", open_id=f"ou_{key}", updated=updated)


def lark(key: str, updated: int = 1) -> Account:
    return Account("lark", open_id=f"lk_{key}", updated=updated)


def dingtalk(key: str, updated: int = 1) -> Account:
    return Account("dingtalk", open_id=f"dt_{key}", updated=updated)


def wecom(key: str, updated: int = 1) -> Account:
    return Account("wecom", user_id_in_platform=f"wx_{key}", updated=updated)


@dataclass
class Delivery:
    platform: str
    target_kind: str
    target: str
    msg_type: str
    content: str

    def as_dict(self) -> Dict[str, str]:
        return {
            "platform": self.platform,
            "target_kind": self.target_kind,
            "target": self.target,
            "msg_type": self.msg_type,
            "content": self.content,
        }


def fake_recap_card(tag: str) -> SimpleNamespace:
    marker = f"RECAP[{tag}]"
    return SimpleNamespace(
        title=marker,
        feishu_body=marker,
        header_template="blue",
        feishu_summary=None,
        feishu_action_links=(),
        feishu_extract_actions=(),
        dingtalk_text=marker,
    )


def _fake_build_recap_lite_card(
    record_id: str,
    visit_record: Any,
    *,
    recorder_name: Optional[str] = None,
    is_revised: bool = False,
    insight: Any = None,
    extract_links: Any = None,
    performance_insight: Any = None,
    **_: Any,
) -> SimpleNamespace:
    parts = [str(insight or "none")]
    if extract_links is not None:
        parts.append("extract")
    if performance_insight:
        parts.append(str(performance_insight))
    return fake_recap_card("+".join(parts))


def _fake_wecom_recap_card(recap_card: Any) -> Dict[str, Any]:
    return {"card_type": "text_notice", "main_title": {"title": recap_card.title}}


class NotificationWorld:
    """一份测试数据：人员、汇报链、权限、抄送规则、部门树、站点配置。"""

    def __init__(self) -> None:
        self.people: Dict[str, Person] = {}
        self.leaders: Dict[str, List[Tuple[str, str]]] = {}
        self.permission_holders: Dict[str, List[Tuple[str, str]]] = {}
        self.oauth_department_leaders: Dict[str, List[Tuple[str, str]]] = {}
        self.site_settings: Dict[str, Any] = {
            "visit_record_templates": {
                platform: {key: f"tpl_{platform}_{key}" for key in VISIT_TEMPLATE_KEYS}
                for platform in ("feishu", "lark", "dingtalk")
            }
        }
        self.ancestors: Dict[str, List[str]] = {}
        self.department_names: Dict[str, str] = {}
        self.primary_departments: Dict[str, str] = {}
        self.cc_rules: List[Dict[str, Any]] = []
        self.opt_outs: List[Dict[str, Any]] = []
        self.settings_overrides: Dict[str, Any] = {}
        self.wecom_configured = True
        self.executives: set[str] = set()

    # ---- 声明数据 -------------------------------------------------------

    def person(
        self,
        key: str,
        name: str,
        *accounts: Account,
        department: str = "华东一部",
        active: bool = True,
    ) -> Person:
        item = Person(
            key=key,
            name=name,
            department=department,
            active=active,
            accounts=list(accounts),
        )
        self.people[key] = item
        return item

    def reporting_leaders(self, person_key: str, *leaders: Tuple[str, str]) -> None:
        """OAuth 汇报链（max_levels=1）返回的 leader：(人员 key, 平台)。"""
        self.leaders[person_key] = list(leaders)

    def permission(self, permission: str, *holders: Tuple[str, str]) -> None:
        """OAuth 权限持有人：(人员 key, 平台)。"""
        self.permission_holders[permission] = list(holders)

    def department_leaders(self, department_name: str, *leaders: Tuple[str, str]) -> None:
        """OAuth departments/leaders 返回的部门负责人：(人员 key, 平台)。"""
        self.oauth_department_leaders[department_name] = list(leaders)

    def department(self, dept_id: str, name: str, *ancestor_ids: str) -> None:
        """部门及其祖先链（由近到远，不含自身）。"""
        self.department_names[dept_id] = name
        self.ancestors[dept_id] = list(ancestor_ids)

    def cc_rule(
        self,
        scope_type: str,
        recipients: Sequence[str],
        *,
        scope_user: Optional[str] = None,
        scope_department_id: Optional[str] = None,
        include_children: bool = False,
        enabled: bool = True,
        priority: int = 0,
        event_type: str = "visit_record",
    ) -> None:
        self.cc_rules.append(
            {
                "scope_type": scope_type,
                "recipients": list(recipients),
                "scope_user": scope_user,
                "scope_department_id": scope_department_id,
                "include_children": include_children,
                "enabled": enabled,
                "priority": priority,
                "event_type": event_type,
            }
        )

    def opt_out(
        self, person_key: str, scene: str, variant: str = "", department_id: str = ""
    ) -> None:
        self.opt_outs.append(
            {
                "person": person_key,
                "scene": scene,
                "variant": variant,
                "department_id": department_id,
            }
        )

    def group_entry(
        self,
        chat_id: str,
        *,
        platform: str = "feishu",
        department_id: Optional[str] = None,
        department_name: Optional[str] = None,
        notification_type: Optional[str] = None,
        include_children: Optional[bool] = None,
        client_id: Optional[str] = "__current__",
    ) -> None:
        entry: Dict[str, Any] = {"platform": platform, "chat_id": chat_id, "name": chat_id}
        if client_id == "__current__":
            client_id = APP_IDS.get(platform, f"{platform}_app")
        if client_id is not None:
            entry["client_id"] = client_id
        if department_id is not None:
            entry["department_id"] = department_id
        if department_name is not None:
            entry["department_name"] = department_name
        if notification_type is not None:
            entry["notification_type"] = notification_type
        if include_children is not None:
            entry["include_children"] = include_children
        self.site_settings.setdefault("department_group_chats", []).append(entry)

    # ---- 标签：把收件 ID 还原成人员 key -----------------------------------

    def label_for(self, receive_id: str) -> str:
        for person in self.people.values():
            for account in person.accounts:
                if receive_id in (account.open_id, account.user_id_in_platform):
                    return person.key
        return receive_id

    # ---- 运行 -----------------------------------------------------------

    def _build_session(self) -> Session:
        from app.models.auth import User
        from app.models.notification_cc_rule import (
            NotificationCcRule,
            NotificationCcRuleRecipient,
        )
        from app.models.notification_delivery import NotificationDelivery
        from app.models.notification_group_binding import (
            NotificationConfigAuditLog,
            NotificationGroupBinding,
        )
        from app.models.notification_policy import (
            NotificationAudienceVersion,
            NotificationDeliveryPayload,
            NotificationPolicyVersion,
            NotificationSceneCutover,
        )
        from app.models.notification_delivery_preference import (
            NotificationDeliveryPreference,
        )
        from app.models.user_oauth_account import UserOAuthAccount
        from app.models.user_profile import UserProfile

        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        for model in (
            User,
            UserProfile,
            UserOAuthAccount,
            NotificationCcRule,
            NotificationCcRuleRecipient,
            NotificationDeliveryPreference,
            NotificationDelivery,
            NotificationPolicyVersion,
            NotificationAudienceVersion,
            NotificationSceneCutover,
            NotificationDeliveryPayload,
            NotificationGroupBinding,
            NotificationConfigAuditLog,
        ):
            model.__table__.create(engine)
        session = Session(engine)
        for person in self.people.values():
            session.add(
                User(
                    id=person.user_id,
                    email=f"{person.key}@example.com",
                    hashed_password="-",
                    is_active=person.active,
                )
            )
            session.add(
                UserProfile(
                    user_id=person.user_id,
                    oauth_user_id=person.ask_id,
                    name=person.name,
                    department=person.department,
                    is_active=person.active,
                )
            )
            for index, account in enumerate(person.accounts):
                stamp = _BASE_TIME + timedelta(days=account.updated)
                session.add(
                    UserOAuthAccount(
                        uid=f"{person.key}-{account.provider}-{index}",
                        user_id=person.user_id,
                        provider=account.provider,
                        open_id=account.open_id,
                        user_id_in_platform=account.user_id_in_platform,
                        create_time=stamp,
                        update_time=stamp,
                    )
                )
        session.commit()
        # SQLite 不给 BigInteger 主键自增，显式编号
        recipient_id = 0
        for rule_id, rule_spec in enumerate(self.cc_rules, start=1):
            rule = NotificationCcRule(
                id=rule_id,
                event_type=rule_spec["event_type"],
                scope_type=rule_spec["scope_type"],
                scope_user_id=(
                    self.people[rule_spec["scope_user"]].user_id
                    if rule_spec["scope_user"]
                    else None
                ),
                scope_department_id=rule_spec["scope_department_id"],
                include_children=rule_spec["include_children"],
                enabled=rule_spec["enabled"],
                priority=rule_spec["priority"],
            )
            session.add(rule)
            for key in rule_spec["recipients"]:
                recipient_id += 1
                session.add(
                    NotificationCcRuleRecipient(
                        id=recipient_id,
                        rule_id=rule_id,
                        user_id=self.people[key].user_id,
                    )
                )
        for item in self.opt_outs:
            session.add(
                NotificationDeliveryPreference(
                    user_id=self.people[item["person"]].user_id,
                    scene=item["scene"],
                    variant=item["variant"],
                    department_id=item["department_id"],
                    receive=False,
                )
            )
        for row in group_binding_migration()._binding_rows(
            self.site_settings.get("department_group_chats") or []
        ):
            session.add(NotificationGroupBinding(**row))
        session.commit()
        return session

    def _oauth_identity(self, key: str, platform: str) -> Dict[str, Any]:
        person = self.people[key]
        account = person.account(platform)
        receive_id = ""
        if account is not None:
            receive_id = account.open_id or account.user_id_in_platform or ""
        uid = str(person.user_id)
        return {
            "platform": platform,
            "open_id": receive_id,
            "name": person.name,
            "department": person.department,
            "userId": uid,
            "user_id": uid,
        }

    def _get_setting(self, name: str) -> Any:
        from app.site_settings.default import default_settings

        if name == "department_group_chats":
            # 部门群只从绑定表读；回退到旧配置时快照会因为少了群而变化
            return []
        if name in self.site_settings:
            return self.site_settings[name]
        if hasattr(default_settings, name):
            return getattr(default_settings, name).default
        raise AttributeError(f"Setting {name} does not exist.")

    def _ancestor_chains_bulk(self, _session: Any, dept_ids: Sequence[str]):
        chains: Dict[str, List[Tuple[str, str]]] = {}
        for dept_id in dept_ids:
            if dept_id not in self.department_names:
                continue
            chain = [dept_id, *self.ancestors.get(dept_id, [])]
            chains[dept_id] = [(item, self.department_names.get(item, item)) for item in chain]
        return chains

    def _department_ids_by_name(self, _session: Any, name: str) -> List[str]:
        return [dept_id for dept_id, label in self.department_names.items() if label == name]

    def _primary_departments(self, _session: Any, user_ids: Sequence[str]) -> Dict[str, str]:
        found: Dict[str, str] = {}
        for key, dept_id in self.primary_departments.items():
            uid = str(self.people[key].user_id)
            if uid in {str(item) for item in user_ids}:
                found[uid] = dept_id
        return found

    @contextmanager
    def running(self) -> Iterator["WorldRun"]:
        from app.core.config import settings
        from app.repositories.department_mirror import department_mirror_repo
        from app.repositories.user_department_relation import (
            user_department_relation_repo,
        )
        from app.services import notification_group_bindings as group_bindings_module
        from app.services import platform_notification_service as pns_module
        from app.services import visit_record_recap_card
        from app.services.oauth_service import oauth_client
        from app.site_settings import SiteSetting

        session = self._build_session()
        run = WorldRun(world=self, session=session)

        def reporting_chain(base_user_id: str, max_levels: int = 1, **_: Any):
            # 真实接口返回的 leader 只有平台身份，没有 userId。
            for key, leaders in self.leaders.items():
                if str(self.people[key].user_id) == str(base_user_id):
                    found = []
                    for lk, platform in leaders:
                        identity = self._oauth_identity(lk, platform)
                        identity.pop("userId")
                        identity.pop("user_id")
                        identity["type"] = "leader"
                        identity["receive_id_type"] = "open_id"
                        found.append(identity)
                    return found
            return []

        def departments_with_leaders(**_: Any):
            found: Dict[str, Any] = {}
            for name, leaders in self.oauth_department_leaders.items():
                found[name] = [
                    {
                        **self._oauth_identity(lk, platform),
                        "type": "department_manager",
                        "department": name,
                        "receive_id_type": "open_id",
                    }
                    for lk, platform in leaders
                ] or None
            return found

        def users_by_permission(permission: str, role_codes: Any = None, **_: Any):
            return [
                self._oauth_identity(key, platform)
                for key, platform in self.permission_holders.get(permission, [])
            ]

        def dispatch(
            _service: Any,
            receive_id: str,
            _token: str,
            content: Any,
            platform: str,
            receive_id_type: str = "open_id",
            **kwargs: Any,
        ) -> Dict[str, Any]:
            run.record(platform, receive_id, receive_id_type, kwargs.get("msg_type"), content)
            return {"code": 0}

        overrides = {
            "FEISHU_APP_ID": APP_IDS["feishu"],
            "LARK_APP_ID": APP_IDS["lark"],
            "DINGTALK_APP_ID": APP_IDS["dingtalk"],
            "WECOM_PUSH_BASE_URL": WECOM_BASE_URL if self.wecom_configured else "",
            "WECOM_PUSH_TOKEN": "",
            "OPS_CC_PROVIDER": "off",
            "DEMO_CC_PROVIDER": "off",
            **self.settings_overrides,
        }

        with ExitStack() as stack:
            for name, value in overrides.items():
                stack.enter_context(patch.object(settings, name, value))
            stack.enter_context(patch.object(SiteSetting, "get_setting", self._get_setting))

            @contextmanager
            def world_session():
                yield session

            stack.enter_context(patch.object(group_bindings_module, "_open_session", world_session))
            stack.enter_context(
                patch.object(oauth_client, "get_reporting_chain_leaders", reporting_chain)
            )
            stack.enter_context(
                patch.object(oauth_client, "get_users_by_permission", users_by_permission)
            )
            stack.enter_context(
                patch.object(
                    oauth_client, "get_departments_with_leaders", departments_with_leaders
                )
            )
            stack.enter_context(
                patch.object(
                    department_mirror_repo,
                    "get_ancestor_chains_bulk",
                    self._ancestor_chains_bulk,
                )
            )
            stack.enter_context(
                patch.object(
                    department_mirror_repo,
                    "get_department_ids_by_name",
                    self._department_ids_by_name,
                )
            )
            stack.enter_context(
                patch.object(
                    department_mirror_repo,
                    "get_department_name_by_id",
                    lambda _session, dept_id: self.department_names.get(dept_id),
                )
            )
            stack.enter_context(
                patch.object(
                    user_department_relation_repo,
                    "get_primary_department_by_user_ids",
                    self._primary_departments,
                )
            )
            stack.enter_context(
                patch.object(
                    pns_module.PlatformNotificationService,
                    "_get_tenant_access_token",
                    lambda _self, platform="feishu", *a, **k: f"token-{platform}",
                )
            )
            stack.enter_context(
                patch.object(
                    pns_module.PlatformNotificationService,
                    "_dispatch_platform_message",
                    dispatch,
                )
            )
            stack.enter_context(
                patch.object(pns_module, "build_recap_lite_card", _fake_build_recap_lite_card)
            )
            stack.enter_context(
                patch.object(
                    visit_record_recap_card,
                    "build_visit_recap_wecom_template_card",
                    _fake_wecom_recap_card,
                )
            )
            try:
                yield run
            finally:
                session.close()


@dataclass
class WorldRun:
    world: NotificationWorld
    session: Session
    deliveries: List[Delivery] = field(default_factory=list)

    def record(
        self,
        platform: str,
        receive_id: str,
        receive_id_type: str,
        msg_type: Optional[str],
        content: Any,
    ) -> None:
        kind = "group" if receive_id_type == "chat_id" else "user"
        target = receive_id if kind == "group" else self.world.label_for(receive_id)
        self.deliveries.append(
            Delivery(
                platform=platform,
                target_kind=kind,
                target=target,
                msg_type=str(msg_type or ""),
                content=describe_content(content),
            )
        )

    def delivery_rows(self) -> List[Dict[str, str]]:
        rows = [item.as_dict() for item in self.deliveries]
        return sorted(
            rows,
            key=lambda row: (row["target_kind"], row["platform"], row["target"], row["content"]),
        )


def describe_content(content: Any) -> str:
    """把消息体压成一行可读摘要：模板 id、复盘卡标签、文本或卡片类型。"""
    if isinstance(content, str):
        found = _MARKER.findall(content)
        if found:
            return "text:" + found[0]
        return "text:" + content[:40]
    if isinstance(content, dict):
        if content.get("type") == "template":
            return "template:" + str((content.get("data") or {}).get("template_id"))
        dumped = json.dumps(content, ensure_ascii=False)
        found = _MARKER.findall(dumped)
        if content.get("card_type"):
            label = found[0] if found else "basic"
            return f"wecom_card:{label}"
        if found:
            return "card:" + found[0]
        return "card:" + ",".join(sorted(content.keys()))
    return type(content).__name__
