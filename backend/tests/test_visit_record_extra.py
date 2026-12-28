"""拜访记录自定义扩展字段 extra。"""

import pytest
from pydantic import ValidationError
from unittest.mock import MagicMock, patch

from app.api.routes.crm.models import (
    CompleteVisitRecordCreate,
    SimpleVisitRecordCreate,
    VisitRecordResponse,
)
from app.crm.save_engine import fill_sales_visit_record_fields
from app.utils.visit_record_export import (
    UnknownVisitRecordExportColumn,
    VISIT_RECORD_EXPORT_COLUMN_KEYS,
    build_export_row,
    resolve_export_columns,
)


def test_extra_stores_object_as_given():
    payload = {"custom_score": 8, "region": "华东", "flags": ["a", "b"]}
    record = CompleteVisitRecordCreate(form_type="complete", extra=payload)
    assert record.extra == payload
    assert record.model_dump(exclude_none=True)["extra"] == payload


def test_simple_form_accepts_extra():
    record = SimpleVisitRecordCreate(
        form_type="simple",
        extra={"channel": "partner"},
    )
    assert record.extra == {"channel": "partner"}


def test_extra_omitted_or_empty_is_none():
    assert CompleteVisitRecordCreate(form_type="complete").extra is None
    assert CompleteVisitRecordCreate(form_type="complete", extra=None).extra is None
    assert CompleteVisitRecordCreate(form_type="complete", extra="").extra is None


@pytest.mark.parametrize(
    "extra",
    [
        "华东",
        '{"region":"华东"}',
        ["region", "华东"],
        1,
        True,
    ],
)
def test_extra_rejects_shapes_outside_the_object(extra):
    with pytest.raises(ValidationError):
        CompleteVisitRecordCreate(form_type="complete", extra=extra)


def test_query_response_returns_extra_object():
    response = VisitRecordResponse.model_validate(
        {"record_id": "rec-1", "extra": {"region": "华东"}}
    )
    assert response.extra == {"region": "华东"}


def test_query_response_treats_non_object_extra_as_empty():
    assert VisitRecordResponse.model_validate({"extra": None}).extra is None
    assert VisitRecordResponse.model_validate({"extra": ["x"]}).extra is None
    assert VisitRecordResponse.model_validate({"extra": '{"region":"华东"}'}).extra == {
        "region": "华东"
    }


@patch(
    "app.services.crm_config_service.add_field_mapping_to_data",
    side_effect=lambda data, *_args, **_kwargs: data,
)
def test_card_payload_omits_extra(_mock_mapping):
    filled = fill_sales_visit_record_fields(
        {
            "account_name": "Acme",
            "is_first_visit": False,
            "is_call_high": False,
            "extra": {"region": "华东"},
        },
        MagicMock(),
    )
    assert "extra" not in filled


def test_export_ignores_extra():
    from tests.test_visit_record_export_columns import _export_item

    assert "extra" not in VISIT_RECORD_EXPORT_COLUMN_KEYS
    row = build_export_row(
        _export_item(extra={"region": "华东"}),
        language="zh",
    )
    assert "extra" not in row
    with pytest.raises(UnknownVisitRecordExportColumn):
        resolve_export_columns(["extra"])
