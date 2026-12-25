"""动态 BOT_NAME 品牌名渲染。"""

from app.core.bot_brand import brand, bot_name
from app.core.config import settings


def test_bot_name_falls_back_to_default(monkeypatch):
    monkeypatch.setattr(settings, "BOT_NAME", "")
    assert bot_name() == "Sia"
    assert brand("欢迎使用 Sia") == "欢迎使用 Sia"


def test_brand_uses_configured_bot_name(monkeypatch):
    monkeypatch.setattr(settings, "BOT_NAME", "小赛")
    assert bot_name() == "小赛"
    assert brand("欢迎使用 Sia") == "欢迎使用 小赛"

    from app.rag.chat.chat_flow import get_prompt_by_language

    prompt = get_prompt_by_language("identity_brief", "zh")
    assert "小赛" in prompt
    assert "Sia" not in prompt


def test_brand_does_not_double_replace_when_name_contains_sia(monkeypatch):
    monkeypatch.setattr(settings, "BOT_NAME", "Sia Pro")
    assert brand("You are Sia") == "You are Sia Pro"
    assert brand("You are Sia Pro") == "You are Sia Pro"


def test_site_setting_default_description_uses_bot_name(monkeypatch):
    monkeypatch.setattr(settings, "BOT_NAME", "小赛")
    from app.site_settings import SiteSetting

    monkeypatch.setattr(SiteSetting, "update_db_cache", lambda *args, **kwargs: None)
    monkeypatch.setattr(SiteSetting, "_SiteSettingProxy__db_cache", {})
    assert (
        SiteSetting.get_setting("description")
        == "Sales Intelligent Assistant (小赛)"
    )


def test_system_user_oauth_name_follows_bot_name(monkeypatch):
    from unittest.mock import patch

    monkeypatch.setattr(settings, "BOT_NAME", "小赛")
    with patch(
        "app.auth.registration.oauth_registration_client.register_user",
        return_value=None,
    ) as oauth_register:
        from app.auth.registration import register_system_user_via_oauth

        register_system_user_via_oauth(email="sia@aptsell.ai")
    assert oauth_register.call_args.kwargs["name"] == "小赛"


def test_visit_record_remarks_prefix_follows_bot_name(monkeypatch):
    from unittest.mock import MagicMock, patch

    from app.api.routes.crm.visit_records.router import verify_visit_record

    monkeypatch.setattr(settings, "BOT_NAME", "小赛")
    quality_out = {
        "followup_record": "拜访正文",
        "followup_record_zh": "拜访正文",
        "followup_record_en": "Visit body",
        "next_steps": "下周发方案",
        "next_steps_zh": "下周发方案",
        "next_steps_en": "Send proposal",
        "followup_quality_level_zh": "合格",
        "followup_quality_reason_zh": "要素完整",
        "followup_quality_level_en": "qualified",
        "followup_quality_reason_en": "Complete",
        "next_steps_quality_level_zh": "合格",
        "next_steps_quality_reason_zh": "明确",
        "next_steps_quality_level_en": "qualified",
        "next_steps_quality_reason_en": "Clear",
    }
    with (
        patch(
            "app.crm.save_engine.get_visit_method_candidates",
            return_value=["线上会议"],
        ),
        patch(
            "app.crm.save_engine.process_visit_record_content_reliable",
            return_value=quality_out,
        ),
        patch(
            "app.crm.save_engine.extract_risk_and_visit_method_from_content",
            return_value=("预算紧张", "线上会议"),
        ),
    ):
        resp = verify_visit_record(
            db_session=MagicMock(),
            user=MagicMock(),
            followup_content="线上会议聊方案，客户预算紧张",
            followup_record=None,
            next_steps=None,
            remarks="",
            visit_communication_method="",
        )
    assert resp["data"]["remarks"] == "[小赛提取] 预算紧张"
