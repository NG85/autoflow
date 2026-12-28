#!/usr/bin/env python3
"""销售周计划内部修复脚本（dry-run + 审计日志）。

用法示例：
  python scripts/repair_weekly_plan_data.py --action exclude-owner \
      --period-key 2026-W51 --owner-id <owner_id> --reason "离职"
  python scripts/repair_weekly_plan_data.py --action rebuild-report \
      --period-key 2026-W51 --scope-type leader --scope-id <dept_id> [--force-published] [--apply]
  python scripts/repair_weekly_plan_data.py --action patch-submission \
      --period-key 2026-W51 --owner-id <owner_id> --set received_amount=1000.00 \
      --reason "线下核实补录" [--apply]
  python scripts/repair_weekly_plan_data.py --action reset-report-waiting-pushes \
      --period-key 2026-W51 [--apply]

默认 dry-run，仅打印变更计划；只有传 --apply 才落库。所有动作写入审计日志（JSONL）。
exclude-owner 仅限锁定前（锁定后应填名单已冻结）；rebuild-report 默认只重建 failed 报告，
重建已发布报告必须显式传 --force-published，审计日志中标注 force_published。
reset-report-waiting-pushes 只删除旧版本把“报告尚未生成”误记为失败的推送任务，
让报告发布后的首次真实推送重新计为 attempt=1；不会重置真实发送失败记录。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlmodel import Session, select  # noqa: E402

from app.core.db import engine  # noqa: E402
from app.models.crm_weekly_plan import (  # noqa: E402
    REPORT_STATUS_PUBLISHED,
    REPORT_TYPE_FORMAL,
    CRMWeeklyPlanOwner,
    CRMWeeklyPlanReport,
    CRMWeeklyPlanSubmission,
    CRMWeeklyPlanTaskLog,
    TASK_STATUS_SUCCESS,
)
from app.services import crm_weekly_plan_service as core  # noqa: E402
from app.services.crm_weekly_plan_report_service import build_and_store_report  # noqa: E402


def _audit(log_path: Path, record: dict[str, Any]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def main() -> int:
    parser = argparse.ArgumentParser(description="销售周计划数据修复脚本（默认 dry-run）")
    parser.add_argument("--action", required=True, choices=[
        "exclude-owner", "rebuild-report", "patch-submission", "reset-report-waiting-pushes",
    ])
    parser.add_argument("--period-key", required=True)
    parser.add_argument("--owner-id", default=None)
    parser.add_argument("--reason", default="")
    parser.add_argument("--scope-type", default="leader")
    parser.add_argument("--scope-id", default="")
    parser.add_argument("--set", action="append", default=[], help="字段=值，可重复（patch-submission）")
    parser.add_argument("--apply", action="store_true", help="真正写入数据库（默认 dry-run）")
    parser.add_argument(
        "--force-published", action="store_true",
        help="rebuild-report 时允许覆盖已发布（published）的正式报告；默认拒绝",
    )
    parser.add_argument(
        "--audit-log",
        default=os.environ.get("WEEKLY_PLAN_AUDIT_LOG", str(BACKEND_ROOT / "logs" / "weekly_plan_repair_audit.jsonl")),
    )
    args = parser.parse_args()
    log_path = Path(args.audit_log)
    dry_run = not args.apply
    record: dict[str, Any] = {
        "at": _now_iso(),
        "action": args.action,
        "period_key": args.period_key,
        "owner_id": args.owner_id,
        "scope_type": args.scope_type,
        "scope_id": args.scope_id,
        "reason": args.reason,
        "dry_run": dry_run,
        "changes": {},
        "status": "planned",
        "output": {},
    }

    with Session(engine) as session:
        period = core.get_period_by_key(session, args.period_key)
        if period is None:
            record["status"] = "failed"
            record["error"] = "period not found"
            _audit(log_path, record)
            print(json.dumps(record, ensure_ascii=False, indent=2))
            return 1

        if args.action == "exclude-owner":
            if not args.owner_id:
                record["status"] = "failed"
                record["error"] = "missing --owner-id"
            else:
                owner = core.find_owner(session, args.period_key, args.owner_id)
                if owner is None:
                    record["status"] = "failed"
                    record["error"] = "owner not found"
                elif core.resolve_state(period) == core.PERIOD_STATUS_LOCKED:
                    record["status"] = "failed"
                    record["error"] = "period locked: roster and expected_count are frozen"
                else:
                    record["changes"] = {
                        "owner_id": owner.owner_id,
                        "excluded": {"from": owner.excluded, "to": True},
                        "excluded_reason": {"from": owner.excluded_reason, "to": args.reason or "repair"},
                        "expected_count": {"from": period.expected_count},
                    }
                    if not dry_run:
                        owner.excluded = True
                        owner.excluded_reason = args.reason or "repair"
                        owner.excluded_at = core.utcnow()
                        session.add(owner)
                        core.recompute_expected_count(session, period)
                        session.commit()
                        record["changes"]["expected_count"]["to"] = period.expected_count
                        record["status"] = "applied"
                    else:
                        record["status"] = "planned"

        elif args.action == "rebuild-report":
            scope_id = args.scope_id or ("root" if args.scope_type == "cxo" else "")
            if not scope_id:
                record["status"] = "failed"
                record["error"] = "missing --scope-id"
            else:
                existing = session.exec(
                    select(CRMWeeklyPlanReport).where(
                        CRMWeeklyPlanReport.period_key == args.period_key,
                        CRMWeeklyPlanReport.scope_type == args.scope_type,
                        CRMWeeklyPlanReport.scope_id == scope_id,
                        CRMWeeklyPlanReport.report_type == REPORT_TYPE_FORMAL,
                    )
                ).first()
                scope_name = "组织" if args.scope_type == "cxo" else scope_id
                if args.scope_type != "cxo":
                    owner = session.exec(
                        select(CRMWeeklyPlanOwner).where(
                            CRMWeeklyPlanOwner.period_id == period.id,
                            CRMWeeklyPlanOwner.dept_id == scope_id,
                        )
                    ).first()
                    if owner is not None:
                        scope_name = owner.dept_name or scope_id
                record["changes"] = {
                    "report": {
                        "exists": existing is not None,
                        "status_from": existing.status if existing else None,
                        "version_from": existing.version if existing else None,
                    }
                }
                is_published = existing is not None and existing.status == REPORT_STATUS_PUBLISHED
                record["force_published"] = bool(is_published and args.force_published)
                if is_published and not args.force_published:
                    record["status"] = "failed"
                    record["error"] = "report already published; pass --force-published to overwrite"
                elif not dry_run:
                    if existing is not None and existing.status == REPORT_STATUS_PUBLISHED:
                        existing.status = "failed"
                        existing.error_message = "repair rebuild"
                        session.add(existing)
                        session.commit()
                    result = build_and_store_report(
                        session,
                        period,
                        scope_type=args.scope_type,
                        scope_id=scope_id,
                        scope_name=scope_name,
                        report_type=REPORT_TYPE_FORMAL,
                    )
                    record["output"] = {"result_status": result.get("status"), "error": result.get("error")}
                    record["status"] = "applied" if result.get("status") == "published" else "failed"
                else:
                    record["status"] = "planned"

        elif args.action == "reset-report-waiting-pushes":
            waiting_errors = ["preview 报告尚未生成", "正式报告尚未生成"]
            rows = list(session.exec(
                select(CRMWeeklyPlanTaskLog).where(
                    CRMWeeklyPlanTaskLog.period_key == args.period_key,
                    CRMWeeklyPlanTaskLog.task_type.in_(["preview_push", "report_push"]),
                    CRMWeeklyPlanTaskLog.status != TASK_STATUS_SUCCESS,
                    CRMWeeklyPlanTaskLog.error.in_(waiting_errors),
                )
            ).all())
            record["changes"] = {
                "matched_count": len(rows),
                "tasks": [
                    {
                        "idem_key": row.idem_key,
                        "status": row.status,
                        "attempt": row.attempt,
                        "error": row.error,
                    }
                    for row in rows
                ],
            }
            if not dry_run:
                for row in rows:
                    session.delete(row)
                session.commit()
                record["status"] = "applied"
            else:
                record["status"] = "planned"

        elif args.action == "patch-submission":
            if not args.owner_id:
                record["status"] = "failed"
                record["error"] = "missing --owner-id"
            else:
                submission = session.exec(
                    select(CRMWeeklyPlanSubmission).where(
                        CRMWeeklyPlanSubmission.period_id == period.id,
                        CRMWeeklyPlanSubmission.owner_id == args.owner_id,
                    )
                ).first()
                if submission is None:
                    record["status"] = "failed"
                    record["error"] = "submission not found"
                else:
                    allowed = {"unbilled_amount", "overdue_amount", "outstanding_amount", "received_amount", "plan_status", "plan_status_reason"}
                    updates: dict[str, Any] = {}
                    for pair in args.set:
                        if "=" not in pair:
                            continue
                        key, raw = pair.split("=", 1)
                        key = key.strip()
                        if key not in allowed:
                            continue
                        if key.endswith("_amount"):
                            updates[key] = Decimal(raw).quantize(Decimal("0.01"))
                        else:
                            updates[key] = raw.strip()
                    record["changes"] = {
                        "submission_id": str(submission.id),
                        "version_from": submission.version,
                        "fields": {
                            k: {"from": core.fmt_money(getattr(submission, k)) if k.endswith("_amount") else getattr(submission, k), "to": core.fmt_money(v) if k.endswith("_amount") else v}
                            for k, v in updates.items()
                        },
                    }
                    if not dry_run:
                        for k, v in updates.items():
                            setattr(submission, k, v)
                        submission.version += 1
                        submission.amended_by = "repair_script"
                        submission.amend_reason = args.reason or "repair"
                        session.add(submission)
                        session.commit()
                        record["changes"]["version_to"] = submission.version
                        record["status"] = "applied"
                    else:
                        record["status"] = "planned"

    _audit(log_path, record)
    print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0 if record["status"] in ("planned", "applied") else 1


if __name__ == "__main__":
    raise SystemExit(main())
