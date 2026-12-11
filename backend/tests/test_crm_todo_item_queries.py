"""任务读取改到 crm_todo_items 之后，查询不再落到历史表。"""

from __future__ import annotations

from datetime import date
import re
from pathlib import Path
from unittest.mock import MagicMock

from app.services.crm_statistics_service import crm_statistics_service
from app.services.leader_intervention_actions import require_active_todo

_LEGACY_TABLE = re.compile(r"\bcrm_todos\b")


def _compiled(statement) -> str:
    return str(statement.compile(compile_kwargs={"literal_binds": True}))


def test_require_active_todo_reads_current_task_table():
    session = MagicMock()
    session.exec.return_value.all.return_value = [("todo-1",)]

    assert require_active_todo(session, "todo-1") == "todo-1"

    sql = _compiled(session.exec.call_args.args[0])
    assert "crm_todo_items" in sql
    assert "is_deleted" in sql
    assert _LEGACY_TABLE.search(sql) is None


def test_sales_daily_card_queries_current_task_table():
    session = MagicMock()
    session.exec.return_value.all.return_value = []

    assert (
        crm_statistics_service._query_crm_todo_items_due_on_date(
            session,
            owner_id="user-1",
            due_date=date(2026, 6, 1),
            completed_only=True,
        )
        == []
    )

    sql = _compiled(session.exec.call_args.args[0])
    assert "crm_todo_items" in sql
    assert "crm_todo_items.status" in sql
    assert _LEGACY_TABLE.search(sql) is None


def test_application_code_does_not_name_the_legacy_task_table():
    root = Path(__file__).resolve().parents[1] / "app"
    hits: list[str] = []
    for path in root.rglob("*.py"):
        if "alembic" in path.parts:
            continue
        if _LEGACY_TABLE.search(path.read_text()):
            hits.append(str(path.relative_to(root)))
    assert hits == []
