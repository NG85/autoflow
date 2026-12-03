"""推送发送记录：拜访卡片和商机评估每个目的地一行，含群和被接替的个人。"""

from datetime import datetime, timedelta
from typing import List, Optional
from unittest.mock import patch

from sqlmodel import select

from app.core.config import settings
from app.models.crm_sales_visit_records import CRMSalesVisitRecord
from app.models.notification_delivery import NotificationDelivery
from app.services import visit_opportunity_review_push as vor_module
from app.services.notification_deliveries import (
    DeliveryBatch,
    compute_batch_id,
    purge_expired_deliveries,
    visit_trigger_key,
)
from app.services.platform_notification_service import PlatformNotificationService
from app.services.visit_opportunity_review_push import handle_visit_opportunity_review_push
from tests.notification_snapshot_support import NotificationWorld
from tests.test_notification_snapshot_visit_card import (
    RECORD_ID,
    _base_world,
    _visit_record,
    _with_review_and_brief_groups,
)


def _rows(session) -> List[NotificationDelivery]:
    return list(session.exec(select(NotificationDelivery)).all())


def _summary(world: NotificationWorld, rows: List[NotificationDelivery]) -> List[tuple]:
    labels = {str(p.user_id): p.key for p in world.people.values()}
    return sorted(
        (
            row.target_type,
            labels.get(row.target_id, row.target_id),
            row.role,
            row.status,
            row.suppressed_by,
        )
        for row in rows
    )


def _send_visit(world: NotificationWorld, *, trigger_key: Optional[str] = None, dispatch=None):
    record = _visit_record()
    with world.running() as run:
        ctx = (
            patch.object(PlatformNotificationService, "_dispatch_platform_message", dispatch)
            if dispatch
            else _null()
        )
        with ctx:
            result = PlatformNotificationService().send_visit_record_notification(
                run.session,
                record_id=RECORD_ID,
                recorder_name=record["recorder"],
                recorder_id=record["recorder_id"],
                visit_record=record,
                trigger_key=trigger_key,
            )
        return result, _rows(run.session)


class _null:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_visit_card_records_people_groups_and_replaced_roles():
    world = _with_review_and_brief_groups(_base_world())
    result, rows = _send_visit(world, trigger_key=visit_trigger_key(0))

    assert result["recipients_count"] == 3
    assert _summary(world, rows) == [
        ("group", "oc_brief_east1", "brief_group", "sent", None),
        ("group", "oc_review_east1", "review_group", "sent", None),
        ("user", "cc_child", "configured_cc", "skipped", "review_group"),
        ("user", "cc_dept", "configured_cc", "skipped", "review_group"),
        ("user", "cc_global", "configured_cc", "skipped", "review_group"),
        ("user", "cc_user", "configured_cc", "sent", None),
        ("user", "collab", "collaborative_participant", "sent", None),
        ("user", "lead", "leader", "skipped", "review_group"),
        ("user", "rec", "recorder", "sent", None),
    ]
    expected_batch = compute_batch_id("visit_record", "visit_card", "visit", RECORD_ID, "rev:0")
    assert {row.batch_id for row in rows} == {expected_batch}
    assert {row.trigger_key for row in rows} == {"rev:0"}
    assert {row.mode for row in rows} == {"live"}
    assert all(row.platform == "feishu" for row in rows)


def test_group_failure_is_recorded_without_touching_personal_status():
    world = _with_review_and_brief_groups(_base_world())

    def dispatch(_self, receive_id, _token, content, platform, receive_id_type="open_id", **_):
        if receive_id_type == "chat_id":
            raise RuntimeError("bot not in chat")
        return {"code": 0}

    result, rows = _send_visit(world, dispatch=dispatch)

    assert result["card_push_status"] == "pushed"
    assert result["recipients_count"] == 3
    groups = sorted((r.target_id, r.status, r.error) for r in rows if r.target_type == "group")
    assert groups == [
        ("oc_brief_east1", "failed", "bot not in chat"),
        ("oc_review_east1", "failed", "bot not in chat"),
    ]


def test_personal_failure_is_recorded_with_retryable_flag():
    world = _base_world()

    def dispatch(_self, receive_id, _token, content, platform, receive_id_type="open_id", **_):
        if receive_id == "ou_lead":
            raise RuntimeError("network timeout")
        return {"code": 0}

    result, rows = _send_visit(world, dispatch=dispatch)

    assert result["card_push_status"] == "partial_pushed"
    lead = [r for r in rows if r.role == "leader"]
    assert len(lead) == 1
    assert lead[0].status == "failed"
    assert lead[0].retryable is True
    assert "network timeout" in (lead[0].error or "")


def test_retry_reuses_original_batch():
    world = _base_world()
    record = _visit_record()
    with world.running() as run:
        service = PlatformNotificationService()
        service.send_visit_record_notification(
            run.session,
            record_id=RECORD_ID,
            recorder_name=record["recorder"],
            recorder_id=record["recorder_id"],
            visit_record=record,
            trigger_key=visit_trigger_key(2),
        )
        first = {row.batch_id for row in _rows(run.session)}
        lead_identity = world._oauth_identity("lead", "feishu")
        service.send_visit_record_notification(
            run.session,
            record_id=RECORD_ID,
            recorder_name=record["recorder"],
            recorder_id=record["recorder_id"],
            visit_record=record,
            recipients_by_platform_override={"feishu": [{**lead_identity, "type": "leader"}]},
            skip_group_notifications=True,
            total_recipients_count_override=4,
            previously_failed_count=1,
            trigger_key=visit_trigger_key(2),
        )
        rows = _rows(run.session)

    assert len(first) == 1
    assert {row.batch_id for row in rows} == first
    assert sum(1 for row in rows if row.role == "leader") == 2


def test_record_failure_does_not_break_push():
    world = _base_world()
    with patch.object(DeliveryBatch, "build_models", side_effect=RuntimeError("db down")):
        result, rows = _send_visit(world)
    assert result["card_push_status"] == "pushed"
    assert rows == []


def test_opportunity_review_records_people_and_groups():
    world = _with_review_and_brief_groups(_base_world())
    record = _visit_record()
    with world.running() as run:
        CRMSalesVisitRecord.__table__.create(run.session.get_bind())
        run.session.add(CRMSalesVisitRecord(id=1, record_id=RECORD_ID))
        run.session.commit()
        with patch.object(settings, "VISIT_OPPORTUNITY_REVIEW_PUSH_ENABLED", True), patch.object(
            vor_module, "_crm_visit_record_row_to_push_dict", lambda _row: dict(record)
        ), patch.object(vor_module, "fill_sales_visit_record_fields", lambda data, _s: data):
            handle_visit_opportunity_review_push(
                run.session,
                record_id=RECORD_ID,
                content="MD[opportunity-review]",
                report_id="rpt_9",
            )
        rows = _rows(run.session)

    assert _summary(world, rows) == [
        ("group", "oc_brief_east1", "brief_group", "sent", None),
        ("group", "oc_review_east1", "review_group", "sent", None),
        ("user", "cc_child", "configured_cc", "skipped", "review_group"),
        ("user", "cc_dept", "configured_cc", "skipped", "review_group"),
        ("user", "cc_global", "configured_cc", "skipped", "review_group"),
        ("user", "cc_user", "configured_cc", "sent", None),
        ("user", "collab", "collaborative_participant", "sent", None),
        ("user", "lead", "leader", "skipped", "review_group"),
        ("user", "rec", "recorder", "sent", None),
    ]
    assert {row.scene for row in rows} == {"visit_opportunity_review"}
    assert {row.trigger_key for row in rows} == {"report:rpt_9"}


def test_disabled_opportunity_review_records_nothing():
    world = _with_review_and_brief_groups(_base_world())
    with world.running() as run:
        with patch.object(settings, "VISIT_OPPORTUNITY_REVIEW_PUSH_ENABLED", False):
            handle_visit_opportunity_review_push(
                run.session, record_id=RECORD_ID, content="MD[opportunity-review]"
            )
        assert _rows(run.session) == []


def test_purge_removes_rows_past_retention():
    world = NotificationWorld()
    with world.running() as run:
        now = datetime(2026, 12, 2, 12, 0, 0)
        for days, target in ((200, "old"), (10, "recent")):
            run.session.add(
                NotificationDelivery(
                    batch_id="b",
                    scene="visit_record",
                    target_type="user",
                    target_id=target,
                    status="sent",
                    created_at=now - timedelta(days=days),
                )
            )
        run.session.commit()
        deleted = purge_expired_deliveries(run.session, retention_days=180, now=now)
        remaining = [row.target_id for row in _rows(run.session)]
    assert deleted == 1
    assert remaining == ["recent"]


def test_purge_deletes_in_batches():
    world = NotificationWorld()
    with world.running() as run:
        now = datetime(2026, 12, 2, 12, 0, 0)
        for i in range(5):
            run.session.add(
                NotificationDelivery(
                    batch_id="b",
                    scene="visit_record",
                    target_type="user",
                    target_id=f"old{i}",
                    status="sent",
                    created_at=now - timedelta(days=200),
                )
            )
        run.session.commit()
        deleted = purge_expired_deliveries(run.session, retention_days=180, now=now, batch_size=2)
        remaining = _rows(run.session)
    assert deleted == 5
    assert remaining == []


def test_purge_disabled_when_retention_is_zero():
    world = NotificationWorld()
    with world.running() as run:
        assert purge_expired_deliveries(run.session, retention_days=0) == 0
