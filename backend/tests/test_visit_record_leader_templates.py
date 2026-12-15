"""拜访卡片：form leader 使用独立模板；link 不区分角色。"""

from unittest.mock import patch

import pytest

from app.platforms.constants import PLATFORM_DINGTALK, PLATFORM_FEISHU, PLATFORM_LARK
from app.services.platform_notification_service import (
    PlatformNotificationService,
    _DEFAULT_VISIT_RECORD_TEMPLATES,
)
from app.site_settings.default import default_settings


@pytest.fixture
def svc():
    with patch(
        "app.services.platform_notification_service.SiteSetting.get_setting",
        return_value={},
    ):
        yield PlatformNotificationService()


@pytest.mark.parametrize("platform", [PLATFORM_FEISHU, PLATFORM_LARK])
def test_form_complete_leader_uses_new_feishu_template(svc, platform):
    assert (
        svc._get_visit_record_template_id("leader", platform, "form", "complete")
        == "AAqp5Ej54nXHy"
    )


@pytest.mark.parametrize("platform", [PLATFORM_FEISHU, PLATFORM_LARK])
def test_form_simple_leader_keeps_existing_feishu_template(svc, platform):
    assert (
        svc._get_visit_record_template_id("leader", platform, "form", "simple")
        == "AAqzQKvKzOW1z"
    )


def test_form_leader_uses_new_dingtalk_template(svc):
    assert (
        svc._get_visit_record_template_id("leader", PLATFORM_DINGTALK, "form")
        == "9b90a9d3-5cfe-42e4-ad57-05d73a9c9a0b.schema"
    )


@pytest.mark.parametrize("platform", [PLATFORM_FEISHU, PLATFORM_LARK])
@pytest.mark.parametrize("recipient_type", ["recorder", "collaborative_participant"])
def test_form_complete_recorder_uses_new_feishu_template(svc, platform, recipient_type):
    assert (
        svc._get_visit_record_template_id(recipient_type, platform, "form", "complete")
        == "AAqp5E4ketCfS"
    )


@pytest.mark.parametrize("recipient_type", ["recorder", "collaborative_participant"])
def test_form_recorder_uses_new_dingtalk_template(svc, recipient_type):
    assert (
        svc._get_visit_record_template_id(recipient_type, PLATFORM_DINGTALK, "form")
        == "2d99d72b-b851-45a8-a018-1d5e263fc71d.schema"
    )


def test_default_visit_record_templates_match_yaml():
    assert default_settings.visit_record_templates.default == _DEFAULT_VISIT_RECORD_TEMPLATES


@pytest.mark.parametrize(
    "recipient_type",
    ["recorder", "leader", "collaborative_participant"],
)
def test_link_uses_same_template_for_all_roles(svc, recipient_type):
    assert (
        svc._get_visit_record_template_id(recipient_type, PLATFORM_FEISHU, "link")
        == "AAqp5EHXFduey"
    )
    assert (
        svc._get_visit_record_template_id(recipient_type, PLATFORM_LARK, "link")
        == "AAqp5EHXFduey"
    )
    assert (
        svc._get_visit_record_template_id(recipient_type, PLATFORM_DINGTALK, "link")
        == "13cff095-f623-4c91-963b-65da703adaa9.schema"
    )
