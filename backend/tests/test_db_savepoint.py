from unittest.mock import patch

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from app.core import db as core_db
from app.models.notification_delivery import NotificationDelivery
from app.models.notification_group_binding import NotificationConfigAuditLog, NotificationGroupBinding
from app.models.notification_policy import NotificationDeliveryPayload, NotificationSceneCutover
from app.services.notification_deliveries import DeliveryBatch, save_batch_payload
from app.services.notification_group_bindings import load_group_entries
from app.services.notification_policy_store import get_cutover_mode, record_shadow_run

SCENE = "visit_opportunity_review"
TABLES = [
    NotificationDelivery.__table__,
    NotificationDeliveryPayload.__table__,
    NotificationSceneCutover.__table__,
    NotificationGroupBinding.__table__,
    NotificationConfigAuditLog.__table__,
]


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine, tables=TABLES)
    with Session(engine) as s:
        s.add(NotificationSceneCutover(scene=SCENE, mode="shadow"))
        s.add(NotificationGroupBinding(department_id="d1", group_type="review", platform="feishu", chat_id="oc_1"))
        s.commit()
        yield s


def _no_savepoint(_session):
    raise AssertionError("SAVEPOINT on an autocommit connection")


def test_autocommit_connection_reads_and_writes_without_savepoint(session):
    """Celery 用的 engine 是驱动 autocommit：PostgreSQL 拒绝 SAVEPOINT，TiDB RELEASE 报 1305。"""
    batch = DeliveryBatch(scene=SCENE, entity_type="visit_record", entity_id="vr_1", trigger_key="t1")
    batch.add_user({"open_id": "ou_1", "name": "A", "role": "recorder"}, status="sent", platform="feishu")

    with patch.object(core_db, "driver_autocommit", lambda _s: True), patch.object(
        Session, "begin_nested", _no_savepoint
    ):
        assert get_cutover_mode(session, SCENE) == "shadow"
        assert [e["chat_id"] for e in load_group_entries(session)] == ["oc_1"]
        assert batch.save(session) == 1
        assert save_batch_payload(session, batch_id=batch.batch_id, scene=SCENE, payload={"a": 1})
        record_shadow_run(session, SCENE, has_diff=True)

    row = session.exec(select(NotificationSceneCutover)).one()
    assert (row.shadow_runs, row.shadow_diff_runs) == (1, 1)
    assert len(session.exec(select(NotificationDelivery)).all()) == 1


def test_failed_delivery_write_leaves_session_usable(session):
    batch = DeliveryBatch(scene=SCENE, entity_type="visit_record", entity_id="vr_1", trigger_key="t1")
    batch.add_user({"open_id": "ou_1", "name": "A", "role": "recorder"}, status="sent", platform="feishu")

    with patch.object(core_db, "driver_autocommit", lambda _s: True), patch.object(
        Session, "commit", side_effect=RuntimeError("db down"), autospec=True
    ):
        assert batch.save(session) == 0

    assert session.is_active
    assert get_cutover_mode(session, SCENE) == "shadow"
