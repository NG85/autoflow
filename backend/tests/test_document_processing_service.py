"""DocumentProcessingService routing: 听记分支不影响原有类型。"""

from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

from app.platforms.feishu.client import FeishuClient
from app.platforms.utils.url_parser import (
    parse_bitable_url,
    parse_dingtalk_notable_url,
    parse_dingtalk_transcribe_url,
    parse_platform_document_url,
)
from app.services.document_processing_service import (
    MINUTES_TRANSCRIPT_UNAVAILABLE_MESSAGE,
    DocumentProcessingService,
)


def _service() -> DocumentProcessingService:
    return DocumentProcessingService()


def test_parse_dingtalk_transcribe_url_only_matches_shanji():
    assert (
        parse_dingtalk_transcribe_url(
            "https://shanji.dingtalk.com/app/transcribes/abc123"
        )
        == "abc123"
    )
    assert parse_dingtalk_transcribe_url("https://feishu.cn/docx/abc123") is None
    assert parse_dingtalk_transcribe_url("https://alidocs.dingtalk.com/i/nodes/x") is None
    assert parse_dingtalk_transcribe_url("123456789") is None


def test_parse_dingtalk_notable_url_uses_sheet_id_param():
    base_id, sheet_id = parse_dingtalk_notable_url(
        "https://alidocs.dingtalk.com/i/nodes/qnYxxx?sheetId=sheet1"
    )
    assert base_id == "qnYxxx"
    assert sheet_id == "sheet1"
    assert parse_dingtalk_notable_url(
        "https://alidocs.dingtalk.com/i/nodes/qnYxxx?sheet=legacy"
    ) == ("qnYxxx", None)


def test_parse_bitable_url_unchanged():
    url_type, token, table_id, view_id = parse_bitable_url(
        "https://example.feishu.cn/base/appToken?table=tblXXX&view=vewYYY"
    )
    assert url_type == "base"
    assert token == "appToken"
    assert table_id == "tblXXX"
    assert view_id == "vewYYY"


def test_room_code_routes_to_conference_handler():
    svc = _service()
    with patch.object(svc, "_handle_dingtalk_conference", return_value={"ok": "conf"}) as conf, patch.object(
        svc, "_handle_dingtalk_transcribe"
    ) as transcribe, patch.object(svc, "_handle_platform_document") as platform, patch.object(
        svc, "_handle_local_document"
    ) as local:
        result = svc.process_document_url("123456789", user_id="u1")

    assert result == {"ok": "conf"}
    conf.assert_called_once_with("123456789")
    transcribe.assert_not_called()
    platform.assert_not_called()
    local.assert_not_called()


def test_transcribe_url_routes_to_transcribe_handler():
    svc = _service()
    url = "https://shanji.dingtalk.com/app/transcribes/task001"
    with patch.object(svc, "_handle_dingtalk_conference") as conf, patch.object(
        svc, "_handle_dingtalk_transcribe", return_value={"ok": "transcribe"}
    ) as transcribe, patch.object(svc, "_handle_platform_document") as platform, patch.object(
        svc, "_handle_local_document"
    ) as local:
        result = svc.process_document_url(url, user_id="u1")

    assert result == {"ok": "transcribe"}
    conf.assert_not_called()
    transcribe.assert_called_once_with(url)
    platform.assert_not_called()
    local.assert_not_called()


def test_feishu_url_routes_to_platform_handler():
    svc = _service()
    url = "https://example.feishu.cn/docx/abc123"
    with patch.object(svc, "_handle_dingtalk_conference") as conf, patch.object(
        svc, "_handle_dingtalk_transcribe"
    ) as transcribe, patch.object(
        svc, "_handle_platform_document", return_value={"ok": "feishu"}
    ) as platform, patch.object(svc, "_handle_local_document") as local:
        result = svc.process_document_url(url, user_id="u1", auth_code="code")

    assert result == {"ok": "feishu"}
    conf.assert_not_called()
    transcribe.assert_not_called()
    platform.assert_called_once_with(url, "u1", "code", "feishu")
    local.assert_not_called()


def test_lark_url_routes_to_platform_handler():
    svc = _service()
    url = "https://example.larksuite.com/docx/abc123"
    with patch.object(svc, "_handle_dingtalk_conference") as conf, patch.object(
        svc, "_handle_dingtalk_transcribe"
    ) as transcribe, patch.object(
        svc, "_handle_platform_document", return_value={"ok": "lark"}
    ) as platform, patch.object(svc, "_handle_local_document") as local:
        result = svc.process_document_url(url, user_id="u1")

    assert result == {"ok": "lark"}
    conf.assert_not_called()
    transcribe.assert_not_called()
    platform.assert_called_once_with(url, "u1", None, "lark")
    local.assert_not_called()


def test_other_http_url_routes_to_local_handler():
    svc = _service()
    url = "https://alidocs.dingtalk.com/i/nodes/abc123"
    with patch.object(svc, "_handle_dingtalk_conference") as conf, patch.object(
        svc, "_handle_dingtalk_transcribe"
    ) as transcribe, patch.object(svc, "_handle_platform_document") as platform, patch.object(
        svc, "_handle_local_document", return_value={"ok": "local"}
    ) as local:
        result = svc.process_document_url(url, user_id="u1")

    assert result == {"ok": "local"}
    conf.assert_not_called()
    transcribe.assert_not_called()
    platform.assert_not_called()
    local.assert_called_once_with(url)


def test_local_storage_path_routes_to_local_handler():
    svc = _service()
    url = "pingcap/data/customer-uploads/report.docx"
    with patch.object(svc, "_handle_dingtalk_conference") as conf, patch.object(
        svc, "_handle_dingtalk_transcribe"
    ) as transcribe, patch.object(svc, "_handle_platform_document") as platform, patch.object(
        svc, "_handle_local_document", return_value={"ok": "local"}
    ) as local:
        result = svc.process_document_url(url, user_id="u1")

    assert result == {"ok": "local"}
    conf.assert_not_called()
    transcribe.assert_not_called()
    platform.assert_not_called()
    local.assert_called_once_with(url)


def test_minutes_read_failure_asks_user_to_switch_to_document_link():
    svc = _service()
    url = "https://xcn4e0le81w4.feishu.cn/minutes/obcnfw63uq57957xholl3y6q"
    client = MagicMock()
    client.get_content_from_source_with_token.return_value = (None, "minutes")
    with patch.object(
        svc.feishu_oauth, "get_access_token_from_redis", return_value="token"
    ), patch(
        "app.services.document_processing_service.get_client_by_url",
        return_value=client,
    ):
        result = svc.process_document_url(url, user_id="u1")

    assert result == {
        "success": False,
        "message": MINUTES_TRANSCRIPT_UNAVAILABLE_MESSAGE,
    }
    client.get_content_from_source_with_token.assert_called_once_with(url, "token")


def test_docx_read_failure_keeps_reauth_message():
    svc = _service()
    url = "https://example.feishu.cn/docx/abc123"
    client = MagicMock()
    client.get_content_from_source_with_token.return_value = (None, "docx")
    with patch.object(
        svc.feishu_oauth, "get_access_token_from_redis", return_value="token"
    ), patch(
        "app.services.document_processing_service.get_client_by_url",
        return_value=client,
    ):
        result = svc.process_document_url(url, user_id="u1")

    assert result["success"] is False
    assert result["message"] == "未获取到feishu内容，请检查链接或重新授权"
    client.get_content_from_source_with_token.assert_called_once_with(url, "token")


def test_feishu_minutes_url_still_parsed_as_minutes():
    url_type, token = parse_platform_document_url(
        "https://example.feishu.cn/minutes/min123"
    )
    assert url_type == "minutes"
    assert token == "min123"


def test_is_dingtalk_room_code_boundary():
    svc = _service()
    assert svc._is_dingtalk_room_code("123456") is True
    assert svc._is_dingtalk_room_code("123456789012") is True
    assert svc._is_dingtalk_room_code("12345") is False
    assert svc._is_dingtalk_room_code("1234567890123") is False
    assert svc._is_dingtalk_room_code("123456a") is False
    assert svc._is_dingtalk_room_code("https://shanji.dingtalk.com/app/transcribes/x") is False


def test_minutes_auth_scope_includes_artifacts_read():
    svc = _service()
    url = "https://example.feishu.cn/minutes/obcnq3b9jl72l83w4f149w9c"
    with patch.object(
        svc.feishu_oauth, "get_access_token_from_redis", return_value=None
    ):
        result = svc.process_document_url(url, user_id="u1")

    assert result["success"] is False
    assert result["data"]["auth_required"] is True
    auth_url = result["data"]["auth_url"]
    scopes = parse_qs(urlparse(auth_url).query).get("scope", [""])[0].split()
    assert "minutes:minutes:readonly" in scopes
    assert "minutes:minutes.transcript:export" in scopes
    assert "minutes:minutes.artifacts:read" in scopes
    assert "minutes:minutes.basic:read" not in scopes


def test_minutes_content_prefers_transcript_without_calling_artifacts():
    client = FeishuClient(app_id="app", app_secret="secret")
    transcript_resp = MagicMock()
    transcript_resp.status_code = 200
    transcript_resp.content = "说话人A: 会议讨论内容".encode("utf-8")
    transcript_resp.raise_for_status.return_value = None

    with patch("app.platforms.base.lark_client.requests.get", return_value=transcript_resp) as mock_get:
        content = client._get_minutes_content("obcnq3b9jl72l83w4f149w9c", "user_token")

    assert content == "说话人A: 会议讨论内容"
    assert mock_get.call_count == 1
    assert mock_get.call_args[0][0].endswith("/minutes/v1/minutes/obcnq3b9jl72l83w4f149w9c/transcript")


def test_minutes_content_falls_back_to_artifacts_when_transcript_fails():
    client = FeishuClient(app_id="app", app_secret="secret")

    transcript_resp = MagicMock()
    transcript_resp.status_code = 404
    transcript_resp.text = '{"code": 2091002, "msg": "resource not found"}'
    transcript_resp.raise_for_status.side_effect = Exception("404 Client Error")

    artifacts_resp = MagicMock()
    artifacts_resp.status_code = 200
    artifacts_resp.raise_for_status.return_value = None
    artifacts_resp.json.return_value = {
        "code": 0,
        "msg": "success",
        "data": {
            "summary": "确认 Q3 交付节点与供应商风险应对方案。",
            "minute_chapters": [
                {
                    "title": "项目进度回顾与风险评估",
                    "start_ms": "31000",
                    "stop_ms": "33000",
                    "summary_content": "1. 交付节点定为 9 月 30 日。\n2. 启动备选供应商评估。",
                }
            ],
            "minute_todos": [
                {
                    "content": "提交资源保障方案",
                    "assignees": ["张三"],
                    "is_done": True,
                    "todo_id": "t1",
                    "operation": "create",
                },
                {
                    "content": "同步备选供应商名单",
                    "assignees": [],
                    "is_done": False,
                },
            ],
            "keywords": ["Q3交付", "供应链风险"],
            "transcript": "",
        },
    }

    with patch(
        "app.platforms.base.lark_client.requests.get",
        side_effect=[transcript_resp, artifacts_resp],
    ) as mock_get:
        content = client._get_minutes_content("obcnq3b9jl72l83w4f149w9c", "user_token")

    assert mock_get.call_count == 2
    assert mock_get.call_args_list[0][0][0].endswith("/minutes/v1/minutes/obcnq3b9jl72l83w4f149w9c/transcript")
    assert mock_get.call_args_list[1][0][0].endswith("/minutes/v1/minutes/obcnq3b9jl72l83w4f149w9c/artifacts")
    assert content is not None
    assert "## 妙记总结\n确认 Q3 交付节点与供应商风险应对方案。" in content
    assert "### 项目进度回顾与风险评估\n1. 交付节点定为 9 月 30 日。\n2. 启动备选供应商评估。" in content
    assert "- [x] 提交资源保障方案（负责人：张三）" in content
    assert "- [ ] 同步备选供应商名单" in content
    assert "## 关键词\nQ3交付、供应链风险" in content


def test_minutes_content_falls_back_to_artifacts_when_transcript_is_whitespace():
    client = FeishuClient(app_id="app", app_secret="secret")

    transcript_resp = MagicMock()
    transcript_resp.status_code = 200
    transcript_resp.content = b"   \n\t  "
    transcript_resp.raise_for_status.return_value = None

    artifacts_resp = MagicMock()
    artifacts_resp.status_code = 200
    artifacts_resp.raise_for_status.return_value = None
    artifacts_resp.json.return_value = {
        "code": 0,
        "msg": "success",
        "data": {
            "summary": "仅包含总结的智能纪要",
        },
    }

    with patch(
        "app.platforms.base.lark_client.requests.get",
        side_effect=[transcript_resp, artifacts_resp],
    ):
        content = client._get_minutes_content("obcnq3b9jl72l83w4f149w9c", "user_token")

    assert content == "## 妙记总结\n仅包含总结的智能纪要"


def test_minutes_artifacts_returns_none_on_api_error_or_empty_data():
    client = FeishuClient(app_id="app", app_secret="secret")

    err_resp = MagicMock()
    err_resp.status_code = 200
    err_resp.raise_for_status.return_value = None
    err_resp.json.return_value = {"code": 2091005, "msg": "permission deny"}

    with patch("app.platforms.base.lark_client.requests.get", return_value=err_resp):
        assert client._get_minutes_artifacts("obcnq3b9jl72l83w4f149w9c", "user_token") is None

    empty_resp = MagicMock()
    empty_resp.status_code = 200
    empty_resp.raise_for_status.return_value = None
    empty_resp.json.return_value = {
        "code": 0,
        "msg": "success",
        "data": {"summary": "", "minute_chapters": [], "minute_todos": [], "keywords": [], "transcript": ""},
    }

    with patch("app.platforms.base.lark_client.requests.get", return_value=empty_resp):
        assert client._get_minutes_artifacts("obcnq3b9jl72l83w4f149w9c", "user_token") is None
