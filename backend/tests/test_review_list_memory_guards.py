"""Guards for the review/weekly-followup list paths that used to load full rows."""

from app.api.routes.crm.review.router import (
    _INSIGHT_BASIC_LOAD_COLUMNS,
    _INSIGHT_FULL_LOAD_COLUMNS,
)
from app.repositories.crm_review_kpi_metrics import _KPI_LIST_LOAD_COLUMNS
from app.services.crm_review_service import fold_risk_progress_counts
from app.utils.crm_account_tags import account_tags_from_json_value


def test_account_tags_from_json_value_accepts_mysql_text_and_lists():
    payload = '[{"id": "t1", "name": "重点"}, {"id": "", "name": "skip"}, "bad"]'
    tags = account_tags_from_json_value(payload.encode("utf-8"))
    assert [(tag.id, tag.name) for tag in tags] == [("t1", "重点")]
    assert account_tags_from_json_value(None) == []
    assert account_tags_from_json_value("not-json") == []
    assert account_tags_from_json_value({"id": "t1"}) == []


def test_fold_risk_progress_counts_keeps_only_list_kinds():
    rows = [
        ("opp-1", "risk", 3),
        ("opp-1", "PROGRESS", 1),
        ("opp-1", "NOTE", 9),
        ("", "RISK", 4),
        ("opp-2", "opp_summary", 2),
        ("opp-2", "OPP_REQS_INSIGHT", None),
    ]
    assert fold_risk_progress_counts(rows) == {
        "opp-1": {"RISK": 3, "PROGRESS": 1},
        "opp-2": {"OPP_SUMMARY": 2, "OPP_REQS_INSIGHT": 0},
    }


def test_insight_and_kpi_list_columns_skip_unused_heavy_fields():
    insight_names = {column.key for column in _INSIGHT_FULL_LOAD_COLUMNS}
    basic_names = {column.key for column in _INSIGHT_BASIC_LOAD_COLUMNS}
    kpi_names = {column.key for column in _KPI_LIST_LOAD_COLUMNS}

    assert "evidence" not in insight_names
    assert "metadata_" not in insight_names
    assert "resolution_note" not in insight_names
    assert {"summary", "detail_description"} <= basic_names
    assert "updated_at" not in basic_names
    assert "metric_content" in kpi_names
    assert "metric_content_en" in kpi_names
    assert "create_time" not in kpi_names
