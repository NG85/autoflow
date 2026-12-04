"""CRM entity graph/vector indexing and retrieval are disabled."""

from types import SimpleNamespace

from app.celery import app as celery_app
from app.rag.crm_entity_index import (
    is_crm_entity_metadata,
    is_review_crm_data_type,
    strip_crm_entity_nodes,
    strip_retrieved_graph_node,
)
from app.rag.datasource.crm import CRMDataSource
from app.rag.datasource.review import ReviewDataSource
from app.tasks.cron_jobs import create_crm_daily_datasource
from app.tasks.review_index import index_review_session_data


def test_crm_entity_and_review_metadata_are_retired():
    assert is_crm_entity_metadata({"category": "crm", "crm_data_type": "crm_account"})
    assert is_crm_entity_metadata({"category": "crm", "crm_data_type": "crm_opportunity"})
    assert is_crm_entity_metadata({"category": "crm", "crm_data_type": "crm_review_session"})
    assert is_crm_entity_metadata({"category": "crm", "crm_data_type": "crm_review_snapshot"})
    assert is_crm_entity_metadata({"category": "crm"})
    assert not is_crm_entity_metadata({"category": "playbook"})
    assert is_review_crm_data_type("crm_review_snapshot")
    assert not is_review_crm_data_type("crm_order")


def test_retrieval_drops_crm_entity_and_review_hits():
    account = SimpleNamespace(metadata={"category": "crm", "crm_data_type": "crm_account"})
    review = SimpleNamespace(
        metadata={"category": "crm", "crm_data_type": "crm_review_session"}
    )
    manual = SimpleNamespace(metadata={"category": "general"})
    assert strip_crm_entity_nodes([account, review, manual]) == [manual]

    graph = SimpleNamespace(
        entities=[
            SimpleNamespace(id=1, meta={"crm_data_type": "crm_opportunity"}),
            SimpleNamespace(id=2, meta={"crm_data_type": "crm_review_session"}),
            SimpleNamespace(id=3, meta={}),
        ],
        relationships=[
            SimpleNamespace(
                source_entity_id=1,
                target_entity_id=3,
                meta={"crm_data_type": "crm_opportunity"},
            ),
            SimpleNamespace(
                source_entity_id=2,
                target_entity_id=3,
                meta={"crm_data_type": "crm_review_risk_progress"},
            ),
            SimpleNamespace(source_entity_id=3, target_entity_id=3, meta={}),
        ],
        children=[],
    )
    strip_retrieved_graph_node(graph)
    assert [entity.id for entity in graph.entities] == [3]
    assert [rel.source_entity_id for rel in graph.relationships] == [3]


def test_crm_datasource_yields_no_documents():
    datasource = CRMDataSource(
        session=None,
        knowledge_base_id=1,
        data_source_id=9,
        user_id=None,
        config={},
    )
    assert list(datasource.load_documents()) == []


def test_review_session_index_and_documents_are_disabled():
    datasource = ReviewDataSource(
        db_session=None,
        knowledge_base_id=1,
        data_source_id=1,
        user_id=None,
        review_session_id="rs-disabled",
    )
    assert list(datasource.load_documents()) == []
    assert index_review_session_data.run("rs-disabled", kb_id=2) == {
        "skipped": True,
        "reason": "review_session_index_disabled",
        "session_id": "rs-disabled",
    }


def test_daily_crm_entity_task_is_not_scheduled_and_skips():
    schedule = celery_app.conf.beat_schedule or {}
    assert "create-crm-daily-datasource" not in schedule
    assert all(
        item.get("task") != "app.tasks.cron_jobs.create_crm_daily_datasource"
        for item in schedule.values()
        if isinstance(item, dict)
    )
    assert create_crm_daily_datasource.run() == {
        "skipped": True,
        "reason": "crm_entity_index_disabled",
    }
