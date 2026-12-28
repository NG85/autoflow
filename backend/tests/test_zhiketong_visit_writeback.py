"""直客通（ZHIKETONG）拜访记录回写请求生成与网关调用测试。"""

from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

from app.models.wb_visit_requests import (
    ZhiketongVisitContact,
    ZhiketongVisitRecordBatchCreateRequest,
    ZhiketongVisitRecordCreateRequest,
)
from app.services.crm_writeback_service import (
    CrmVisitWritebackClient,
    CrmWritebackService,
)


def _record(**overrides):
    recorder_id = uuid4()
    base = {
        "id": 1,
        "record_id": "visit_001",
        "followup_object_type": "end_customer",
        "followup_object_id": "223126",
        "followup_object_name": "测试酒店",
        "account_id": "223126",
        "account_name": "测试酒店",
        "partner_id": None,
        "partner_name": None,
        "external_collaboration_partner_id": None,
        "external_collaboration_partner_name": None,
        "opportunity_id": "2001",
        "opportunity_name": "测试商机",
        "recorder_id": recorder_id,
        "recorder": "张三",
        "contacts": [{"contact_id": "406", "name": "张三", "position": "总经理"}],
        "contact_id": None,
        "contact_name": None,
        "contact_position": None,
        "visit_communication_date": date(2026, 12, 28),
        "visit_communication_method": "实地拜访",
        "followup_record": "酒店下周提供报价",
        "followup_record_zh": None,
        "followup_content": None,
        "remarks": "与酒店确认报价",
        "field_check_in_id": "7001",
        "collaborative_participants": None,
        "extra": {"todo_ids": ["todo_001", "todo_002"], "blocker_ids": ["blk_001"]},
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _svc_with_wecom(wecom_id="zhangsan"):
    svc = CrmWritebackService()
    svc._resolve_wecom_user_ids = MagicMock(
        side_effect=lambda _session, user_ids: {
            uid: wecom_id for uid in user_ids if uid
        }
    )
    svc._zhiketong_today = MagicMock(return_value=date(2026, 12, 28))
    return svc


def test_generate_zhiketong_maps_standard_fields():
    svc = _svc_with_wecom()
    session = MagicMock()
    record = _record()

    batch = svc.generate_zhiketong_visit_requests(session, [record])
    assert len(batch.visit_records) == 1
    req = batch.visit_records[0]
    assert req.record_id == "visit_001"
    assert req.recorder_id == "zhangsan"
    assert req.followup_object_id == "223126"
    assert req.visit_communication_date == "2026-12-28"
    assert req.visit_communication_method == "实地拜访"
    assert req.contacts[0].contact_id == "406"
    assert req.contacts[0].name == "张三"
    assert req.opportunity_id == "2001"
    assert req.extra == {
        "todo_ids": ["todo_001", "todo_002"],
        "blocker_ids": ["blk_001"],
    }
    assert req.field_check_in_id == "7001"
    assert req.followup_record == "酒店下周提供报价"
    assert req.remarks == "与酒店确认报价"

    payload = req.model_dump(exclude_none=True)
    assert payload["contacts"][0]["contact_id"] == "406"
    assert payload["extra"]["todo_ids"] == ["todo_001", "todo_002"]
    assert "todo_ids" not in payload
    assert "blocker_ids" not in payload
    assert "collaborative_participants" not in payload


def test_generate_zhiketong_falls_back_to_legacy_contact_and_account():
    svc = _svc_with_wecom()
    session = MagicMock()
    record = _record(
        followup_object_type=None,
        followup_object_id=None,
        contacts=None,
        contact_id="406",
        contact_name="张三",
        contact_position="总经理",
        extra=None,
        opportunity_id=None,
        field_check_in_id=None,
        remarks=None,
    )

    batch = svc.generate_zhiketong_visit_requests(session, [record])
    assert len(batch.visit_records) == 1
    req = batch.visit_records[0]
    assert req.followup_object_id == "223126"
    assert req.contacts == [
        ZhiketongVisitContact(contact_id="406", name="张三", position="总经理")
    ]
    payload = req.model_dump(exclude_none=True)
    assert "extra" not in payload
    assert "todo_ids" not in payload
    assert "blocker_ids" not in payload
    assert "opportunity_id" not in payload


def test_generate_zhiketong_skips_when_required_fields_missing():
    svc = _svc_with_wecom()
    session = MagicMock()
    missing_contact = _record(
        id=2, record_id="visit_002", contacts=[{"name": "无ID"}], contact_id=None
    )
    missing_customer = _record(
        id=3,
        record_id="visit_003",
        followup_object_type=None,
        followup_object_id=None,
        account_id=None,
        partner_id=None,
    )
    future = _record(
        id=4, record_id="visit_004", visit_communication_date=date(2026, 12, 29)
    )
    lead = _record(
        id=6,
        record_id="visit_006",
        followup_object_type="lead",
        followup_object_id="lead_1",
        account_id=None,
    )

    batch = svc.generate_zhiketong_visit_requests(
        session, [missing_contact, missing_customer, future, lead]
    )
    assert batch.visit_records == []


def test_generate_zhiketong_passes_visit_method_as_is():
    svc = _svc_with_wecom()
    session = MagicMock()
    record = _record(id=5, record_id="visit_005", visit_communication_method="线上会议")

    batch = svc.generate_zhiketong_visit_requests(session, [record])
    assert len(batch.visit_records) == 1
    assert batch.visit_records[0].visit_communication_method == "线上会议"


def test_generate_zhiketong_skips_empty_visit_method():
    svc = _svc_with_wecom()
    session = MagicMock()
    record = _record(id=7, record_id="visit_007", visit_communication_method=None)

    batch = svc.generate_zhiketong_visit_requests(session, [record])
    assert batch.visit_records == []


def test_generate_zhiketong_passes_collaborative_participants_as_is():
    svc = _svc_with_wecom()
    session = MagicMock()
    participants = [
        {"name": "李四", "ask_id": "ask_lisi"},
        {"name": "外部人", "ask_id": None},
    ]
    record = _record(collaborative_participants=participants)

    batch = svc.generate_zhiketong_visit_requests(session, [record])
    req = batch.visit_records[0]
    assert req.collaborative_participants == participants
    payload = req.model_dump(exclude_none=True)
    assert payload["collaborative_participants"] == participants


def test_generate_zhiketong_parses_collaborative_participants_json_string():
    svc = _svc_with_wecom()
    session = MagicMock()
    participants = [{"name": "李四", "ask_id": "ask_lisi"}]
    record = _record(collaborative_participants='[{"name": "李四", "ask_id": "ask_lisi"}]')

    batch = svc.generate_zhiketong_visit_requests(session, [record])
    assert batch.visit_records[0].collaborative_participants == participants


def test_generate_zhiketong_skips_when_wecom_id_missing():
    svc = CrmWritebackService()
    svc._resolve_wecom_user_ids = MagicMock(return_value={})
    svc._zhiketong_today = MagicMock(return_value=date(2026, 12, 28))
    session = MagicMock()

    batch = svc.generate_zhiketong_visit_requests(session, [_record()])
    assert batch.visit_records == []


def test_generate_zhiketong_dedupes_contacts_and_passes_extra_as_is():
    svc = _svc_with_wecom()
    session = MagicMock()
    extra = {
        "todo_ids": ["todo_001", "todo_001", "todo_002"],
        "blocker_ids": "blk_001, blk_001",
        "ignored": "other",
    }
    record = _record(
        contacts=[
            {"contact_id": "406", "name": "张三"},
            {"contact_id": "406", "name": "重复"},
            {"contact_id": "407", "name": "李四", "position": "经理"},
        ],
        extra=extra,
    )

    batch = svc.generate_zhiketong_visit_requests(session, [record])
    req = batch.visit_records[0]
    assert [c.contact_id for c in req.contacts] == ["406", "407"]
    assert req.extra == extra
    payload = req.model_dump(exclude_none=True)
    assert payload["extra"] == extra


def test_generate_zhiketong_composes_followup_record_and_next_steps():
    svc = _svc_with_wecom()
    session = MagicMock()
    record = _record(
        followup_record="已确认报价区间",
        next_steps="下周一发送正式合同",
    )

    batch = svc.generate_zhiketong_visit_requests(session, [record])
    req = batch.visit_records[0]
    assert req.followup_record == "已确认报价区间\n下周一发送正式合同"


def test_generate_zhiketong_truncates_long_text():
    svc = _svc_with_wecom()
    session = MagicMock()
    record = _record(followup_record="跟" * 4001, remarks="备" * 4001)

    batch = svc.generate_zhiketong_visit_requests(session, [record])
    req = batch.visit_records[0]
    assert len(req.followup_record) == 4000
    assert len(req.remarks) == 4000


def _zhiketong_item(record_id: str) -> ZhiketongVisitRecordCreateRequest:
    return ZhiketongVisitRecordCreateRequest(
        record_id=record_id,
        recorder_id="zhangsan",
        followup_object_id="223126",
        visit_communication_date="2026-12-28",
        visit_communication_method="实地拜访",
        contacts=[
            ZhiketongVisitContact(contact_id="406", name="张三", position="总经理")
        ],
        opportunity_id="2001",
        extra={"todo_ids": ["todo_001"]},
        field_check_in_id="7001",
        followup_record="酒店下周提供报价",
    )


def test_batch_zhiketong_visit_create_posts_batch(monkeypatch):
    captured = []

    class FakeResponse:
        text = '{"created": 1, "updated": 0, "failed": 0, "results": []}'

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "created": 1,
                "updated": 0,
                "failed": 0,
                "results": [
                    {
                        "index": 0,
                        "source_record_id": "visit_001",
                        "status": "success",
                        "record_id": "31",
                        "action": "created",
                        "error": None,
                        "data": {
                            "requestId": "visit_001",
                            "hotelId": 223126,
                            "followUpId": 31,
                            "accountPlanIds": [2001],
                            "actionPlanIds": [357, 358],
                            "blockerIds": [686],
                            "contactIds": [406],
                        },
                    }
                ],
            }

    class FakeClient:
        def __init__(self, timeout=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            captured.append({"url": url, "json": json})
            return FakeResponse()

    monkeypatch.setattr(
        "app.services.crm_writeback_service.httpx.Client", FakeClient
    )

    client = CrmVisitWritebackClient("https://host")
    req = ZhiketongVisitRecordBatchCreateRequest(
        visit_records=[_zhiketong_item("visit_001")]
    )
    result = client.batch_zhiketong_visit_create(req)
    assert result["success"] is True
    assert result["data"]["created"] == 1
    assert captured[0]["url"] == "https://host/crm-http-api/zhiketong/visit-record/batch"
    payload = captured[0]["json"]
    assert payload["partial_fail"] is True
    item = payload["visit_records"][0]
    assert item["record_id"] == "visit_001"
    assert item["recorder_id"] == "zhangsan"
    assert item["contacts"][0]["contact_id"] == "406"
    assert item["extra"]["todo_ids"] == ["todo_001"]
    assert "todo_ids" not in item
    assert "blocker_ids" not in item
    assert "remarks" not in item
    assert "collaborative_participants" not in item
    result_item = result["data"]["results"][0]
    assert result_item["source_record_id"] == "visit_001"
    assert result_item["record_id"] == "31"
    assert result_item["data"]["followUpId"] == 31


def test_batch_zhiketong_visit_create_chunks_over_twenty(monkeypatch):
    captured = []

    class FakeResponse:
        def __init__(self, records):
            self._records = records
            self.text = f'{{"created": {len(records)}}}'

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "created": len(self._records),
                "updated": 0,
                "failed": 0,
                "results": [
                    {
                        "index": i,
                        "source_record_id": rec["record_id"],
                        "status": "success",
                        "data": {"followUpId": i},
                    }
                    for i, rec in enumerate(self._records)
                ],
            }

    class FakeClient:
        def __init__(self, timeout=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            captured.append(json)
            return FakeResponse(json["visit_records"])

    monkeypatch.setattr(
        "app.services.crm_writeback_service.httpx.Client", FakeClient
    )

    client = CrmVisitWritebackClient("https://host")
    req = ZhiketongVisitRecordBatchCreateRequest(
        visit_records=[_zhiketong_item(f"visit_{i:03d}") for i in range(21)]
    )
    result = client.batch_zhiketong_visit_create(req)
    assert result["success"] is True
    assert result["data"]["created"] == 21
    assert len(captured) == 2
    assert len(captured[0]["visit_records"]) == 20
    assert len(captured[1]["visit_records"]) == 1
    assert result["data"]["results"][20]["index"] == 20
    assert result["data"]["results"][20]["source_record_id"] == "visit_020"


def test_batch_zhiketong_visit_create_keeps_failed_result_fields(monkeypatch):
    class FakeResponse:
        text = '{"created": 1, "updated": 0, "failed": 1}'

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "created": 1,
                "updated": 0,
                "failed": 1,
                "results": [
                    {
                        "index": 0,
                        "status": "success",
                        "record_id": "31",
                        "action": "created",
                        "error": None,
                        "data": {"requestId": "visit_001", "followUpId": 31},
                    },
                    {
                        "index": 1,
                        "source_record_id": "visit_002",
                        "status": "failed",
                        "record_id": None,
                        "action": None,
                        "error": "actionPlanIds 中 todo_003 未回写或不属于该酒店",
                        "data": None,
                    },
                ],
            }

    class FakeClient:
        def __init__(self, timeout=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            return FakeResponse()

    monkeypatch.setattr(
        "app.services.crm_writeback_service.httpx.Client", FakeClient
    )

    client = CrmVisitWritebackClient("https://host")
    req = ZhiketongVisitRecordBatchCreateRequest(
        visit_records=[
            _zhiketong_item("visit_001"),
            _zhiketong_item("visit_002"),
        ]
    )
    result = client.batch_zhiketong_visit_create(req)
    assert result["data"]["failed"] == 1
    first, second = result["data"]["results"]
    assert first["source_record_id"] == "visit_001"
    assert first["data"]["followUpId"] == 31
    assert second["source_record_id"] == "visit_002"
    assert second["status"] == "failed"
    assert second["data"] is None


def test_generate_zhiketong_skips_duplicate_record_id():
    svc = _svc_with_wecom()
    session = MagicMock()
    first = _record(id=1, record_id="visit_001")
    second = _record(id=2, record_id="visit_001")

    batch = svc.generate_zhiketong_visit_requests(session, [first, second])
    assert [r.record_id for r in batch.visit_records] == ["visit_001"]


def test_resolve_wecom_user_ids_prefers_platform_userid():
    svc = CrmWritebackService()
    session = MagicMock()
    user_id = uuid4()
    session.exec.return_value.all.return_value = [
        (str(user_id).replace("-", ""), "zhangsan", "union", "open")
    ]

    mapping = svc._resolve_wecom_user_ids(session, [str(user_id)])
    assert mapping[str(user_id)] == "zhangsan"


def test_zhiketong_today_uses_writeback_timezone(monkeypatch):
    class FixedDateTime:
        @classmethod
        def now(cls, tz=None):
            from datetime import datetime as real_datetime

            return real_datetime(2026, 12, 28, 1, 0, 0, tzinfo=tz)

    monkeypatch.setattr(
        "app.services.crm_writeback_service.datetime", FixedDateTime
    )
    assert CrmWritebackService._zhiketong_today() == date(2026, 12, 28)
