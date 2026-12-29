"""销售周计划 AI 服务：个人 AI 分析与报告级团队 AI 分析。

- 事实包确定性生成，金额/计数/阶段由 SQL 与服务端计算，模型不参与数值计算；
- 结论必须带白名单 evidence，金额文本与事实包不一致即丢弃；
- 规则维度由服务端确定性计算，模型只补充需要理解的部分；
- 失败或证据全丢时写占位，不阻塞报告发布。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Mapping, Optional, Sequence
from uuid import UUID

from sqlmodel import Session, select

from app.core.config import settings
from app.models.crm_opportunities import CRMOpportunity
from app.models.crm_sales_visit_records import CRMSalesVisitRecord
from app.models.user_profile import UserProfile
from app.models.user_department_relation import UserDepartmentRelation
from app.models.crm_todo_item import CRMTodoItem
from app.models.crm_weekly_plan import (
    AI_STATUS_FAILED,
    AI_STATUS_PENDING,
    AI_STATUS_SUCCESS,
    PLAN_STATUS_NO_COMMITMENT,
    CRMWeeklyPlanAIAnalysis,
    CRMWeeklyPlanItem,
    CRMWeeklyPlanPeriod,
    CRMWeeklyPlanSubmission,
    CRMWeeklySupportRequest,
)
from app.services.crm_weekly_plan_service import (
    as_utc,
    fmt_money,
    plan_week_key_for,
    utcnow,
    week_start_from_key,
)

logger = logging.getLogger(__name__)

PROMPT_VERSION = "weekly_plan_ai_v1"
MEMBER_SUMMARY_PROMPT_VERSION = "weekly_plan_member_summary_v1"
MEMBER_SUMMARY_STATUS_SUCCESS = "success"
MEMBER_SUMMARY_STATUS_FALLBACK = "fallback"
PERSONAL_SECTIONS = ("achievements", "gaps", "risks", "calibration")
TEAM_SECTIONS = ("team_overview", "plan_quality", "risks", "actions")
PLAN_DIMENSIONS = (
    "goal_clarity",
    "action_specificity",
    "result_verifiability",
    "time_reasonableness",
    "opportunity_match",
    "continuity",
    "priority_reasonableness",
)
PLAN_DIMENSION_LABELS = {
    "goal_clarity": "目标明确性",
    "action_specificity": "动作具体性",
    "result_verifiability": "结果可验证性",
    "time_reasonableness": "时间合理性",
    "opportunity_match": "商机匹配性",
    "continuity": "连续性",
    "priority_reasonableness": "优先级合理性",
}
PLACEHOLDER_TEXT = "AI 生成，仅供参考：暂无足够信息"
DISCLAIMER = "AI 生成，仅供参考"

_AMOUNT_RE = re.compile(
    r"(?:[¥￥]\s*([0-9][0-9,]*(?:\.[0-9]+)?))|"
    r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*(万元|万|元)"
)


def _sha256_json(data: Any) -> str:
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _extract_json(raw: str) -> Optional[dict]:
    text = (raw or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"```\s*$", "", text).strip()
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(text[start:end + 1])
                return parsed if isinstance(parsed, dict) else None
            except ValueError:
                return None
    return None


def _normalize_amount_text(token: str, unit: str) -> Decimal:
    value = Decimal(token.replace(",", ""))
    if unit in ("万", "万元"):
        value *= Decimal("10000")
    return value.quantize(Decimal("0.01"))


def _amounts_in_text(text: str) -> list[Decimal]:
    out: list[Decimal] = []
    for match in _AMOUNT_RE.finditer(text or ""):
        token = match.group(1) or match.group(2)
        unit = match.group(3) or ""
        if not token:
            continue
        try:
            out.append(_normalize_amount_text(token, unit))
        except Exception:
            out.append(Decimal("-1"))
    return out


def _collect_amount_values(obj: Any, out: set[Decimal]) -> None:
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            if any(tag in str(key).lower() for tag in ("amount", "received", "unbilled", "outstanding", "overdue")):
                try:
                    out.add(Decimal(str(value)).quantize(Decimal("0.01")))
                except Exception:
                    pass
            else:
                _collect_amount_values(value, out)
    elif isinstance(obj, list):
        for value in obj:
            _collect_amount_values(value, out)


def _evidence_valid(item: Mapping[str, Any], whitelist: set[str]) -> bool:
    evidence = item.get("evidence")
    if not isinstance(evidence, list):
        return False
    if not evidence:
        return False
    for ev in evidence:
        if not isinstance(ev, Mapping):
            return False
        ev_id = str(ev.get("id") or "").strip()
        if not ev_id or ev_id not in whitelist:
            return False
    return True


def _validate_conclusion(
    item: Any,
    *,
    whitelist: set[str],
    fact_amounts: set[Decimal],
) -> Optional[dict]:
    if not isinstance(item, Mapping):
        return None
    text = str(item.get("text") or "").strip()
    if not (5 <= len(text) <= 120):
        return None
    ctype = str(item.get("type") or "inference").strip().lower()
    if ctype not in ("fact", "inference", "suggestion"):
        ctype = "inference"
    confidence = str(item.get("confidence") or "partial").strip().lower()
    if confidence not in ("data_backed", "partial", "insufficient"):
        confidence = "partial"
    if not _evidence_valid(item, whitelist):
        return None
    # 金额校验：文本内所有金额必须来自事实包
    for amount in _amounts_in_text(text):
        if amount not in fact_amounts:
            return None
    evidence = []
    for ev in item.get("evidence") or []:
        source = str(ev.get("source") or "").strip() or "submission"
        # fact 必须能对上 CRM 记录 / 结构化事实；否则降级
        if ctype == "fact" and source not in ("opportunity", "account", "plan_item", "support_request", "submission", "todo", "visit"):
            ctype = "inference"
        evidence.append({
            "source": source,
            "id": str(ev.get("id")),
            "summary": str(ev.get("summary") or "").strip()[:200],
        })
    out = {
        "text": text,
        "type": ctype,
        "confidence": confidence,
        "evidence": evidence,
    }
    if item.get("dimension"):
        out["dimension"] = str(item.get("dimension"))
    if item.get("source"):
        out["source"] = str(item.get("source"))
    return out


def _placeholder_section() -> list[dict]:
    return [{
        "text": PLACEHOLDER_TEXT,
        "type": "inference",
        "confidence": "insufficient",
        "evidence": [],
    }]


# ---- 个人 AI 事实包与规则维度 ---------------------------------------------------

def build_personal_fact_pack(
    session: Session,
    submission: CRMWeeklyPlanSubmission,
    period: Optional[CRMWeeklyPlanPeriod] = None,
    *,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """确定性事实包：只包含有 semantic_role 的字段，不含自定义无语义字段。"""
    items = list(
        session.exec(
            select(CRMWeeklyPlanItem)
            .where(CRMWeeklyPlanItem.submission_id == submission.id)
            .order_by(CRMWeeklyPlanItem.seq)
        ).all()
    )
    supports = list(
        session.exec(
            select(CRMWeeklySupportRequest)
            .where(CRMWeeklySupportRequest.submission_id == submission.id)
            .order_by(CRMWeeklySupportRequest.seq)
        ).all()
    )
    entity_opp_ids = {
        str(i.opportunity_id or i.entity_id)
        for i in items
        if (i.opportunity_id or (i.entity_type == "opportunity" and i.entity_id))
    } | {
        str(s.opportunity_id or s.entity_id)
        for s in supports
        if (s.opportunity_id or (s.entity_type == "opportunity" and s.entity_id))
    }
    opps = []
    if entity_opp_ids:
        rows = session.exec(
            select(CRMOpportunity).where(CRMOpportunity.unique_id.in_(list(entity_opp_ids)))
        ).all()
        for row in rows:
            opps.append({
                "id": str(row.unique_id),
                "name": row.opportunity_name,
                "stage": row.opportunity_stage,
                "amount": fmt_money(row.estimated_tcv_amount) if row.estimated_tcv_amount is not None else None,
                "expected_close_date": row.expected_close_date.isoformat() if row.expected_close_date else None,
                "owner_id": row.owner_id,
            })
    # 销售本人 CRM 用户 ID：crm_todo_items.owner_id 与拜访记录均以 CRM 用户 ID / 用户 UUID 关联
    owner_uuid: Optional[UUID] = None
    try:
        owner_uuid = UUID(str(submission.owner_id))
    except (ValueError, TypeError):
        owner_uuid = None
    crm_user_id = ""
    if owner_uuid is not None:
        profile = session.exec(
            select(UserProfile).where(UserProfile.user_id == owner_uuid)
        ).first()
        if profile is not None and profile.crm_user_id:
            crm_user_id = str(profile.crm_user_id)
        if not crm_user_id:
            rel = session.exec(
                select(UserDepartmentRelation).where(
                    UserDepartmentRelation.user_id == owner_uuid,
                    UserDepartmentRelation.is_active == True,  # noqa: E712
                )
            ).first()
            if rel is not None and rel.crm_user_id:
                crm_user_id = str(rel.crm_user_id)
    open_todos: list[dict[str, Any]] = []
    if crm_user_id:
        todos_rows = session.exec(
            select(CRMTodoItem).where(
                CRMTodoItem.owner_id == crm_user_id,
                CRMTodoItem.is_deleted == False,  # noqa: E712
                CRMTodoItem.status.notin_(["COMPLETED", "CANCELLED"]),
            ).limit(20)
        ).all()
        today = (as_utc(now) or utcnow()).date()
        open_todos = [
            {
                "id": str(t.unique_id),
                "title": t.title,
                "status": t.status,
                "due_date": t.due_date.isoformat() if t.due_date else None,
                "overdue": bool(t.due_date and t.due_date < today),
            }
            for t in todos_rows
        ]

    # 近 14 天拜访记录（按销售本人记录人过滤）
    visits_14d: list[dict[str, Any]] = []
    if owner_uuid is not None:
        today = (as_utc(now) or utcnow()).date()
        since = today - timedelta(days=14)
        try:
            visit_rows = session.exec(
                select(CRMSalesVisitRecord)
                .where(
                    CRMSalesVisitRecord.recorder_id == owner_uuid,
                    CRMSalesVisitRecord.visit_communication_date >= since,
                    CRMSalesVisitRecord.visit_communication_date <= today,
                )
                .order_by(CRMSalesVisitRecord.visit_communication_date.desc())
                .limit(50)
            ).all()
            for v in visit_rows:
                note = (
                    getattr(v, "visit_summary", None)
                    or getattr(v, "followup_content", None)
                    or getattr(v, "visit_purpose", None)
                    or ""
                )
                visits_14d.append({
                    "id": f"visit:{v.id}",
                    "date": v.visit_communication_date.isoformat() if v.visit_communication_date else None,
                    "account_id": v.account_id,
                    "account_name": v.account_name,
                    "opportunity_id": v.opportunity_id,
                    "opportunity_name": v.opportunity_name,
                    "followup_type": v.followup_type,
                    "summary": str(note or "")[:200],
                })
        except Exception:
            visits_14d = []
    facts = {
        "period_key": submission.period_key,
        "plan_week_key": plan_week_key_for(submission.period_key),
        "owner_id": submission.owner_id,
        "owner_name": submission.owner_name,
        "submission": {
            "id": str(submission.id),
            "version": submission.version,
            "received_amount": fmt_money(submission.received_amount),
            "unbilled_amount": fmt_money(submission.unbilled_amount),
            "outstanding_amount": fmt_money(submission.outstanding_amount),
            "overdue_amount": fmt_money(submission.overdue_amount),
            "plan_status": submission.plan_status,
            "plan_status_reason": submission.plan_status_reason,
            "no_support_needed": submission.no_support_needed,
            "data_origin": "sales_confirmed",
        },
        "prior_plan_eval": [],
        "continuity_enabled": False,
        "plan_items": [
            {
                "id": str(i.id),
                "entity_type": i.entity_type,
                "entity_id": i.entity_id,
                "entity_name": i.entity_name,
                "account_id": i.account_id,
                "account_name": i.account_name,
                "opportunity_id": i.opportunity_id,
                "opportunity_name": i.opportunity_name,
                "action": i.action,
                "priority": i.priority,
                "milestone_date": i.milestone_date.isoformat() if i.milestone_date else None,
                "milestone_text": i.milestone_text,
            }
            for i in items
        ],
        "support_requests": [
            {
                "id": str(s.id),
                "entity_type": s.entity_type,
                "entity_id": s.entity_id,
                "entity_name": s.entity_name,
                "account_id": s.account_id,
                "account_name": s.account_name,
                "opportunity_id": s.opportunity_id,
                "opportunity_name": s.opportunity_name,
                "difficulty_text": s.difficulty_text,
                "needs_support": s.needs_support,
                "needs_cross_team": s.needs_cross_team,
                "support_types": list(s.support_types or []),
                "urgency": s.urgency,
                "expect_date": s.expect_date.isoformat() if s.expect_date else None,
            }
            for s in supports
        ],
        "opportunities": opps,
        "crm_user_id": crm_user_id or None,
        "visits_14d": visits_14d,
        "open_todos": open_todos,
    }
    return facts


def fact_whitelist(facts: Mapping[str, Any]) -> set[str]:
    ids: set[str] = set()
    sub = facts.get("submission") or {}
    if sub.get("id"):
        ids.add(f"submission:{sub['id']}")
        ids.add(str(sub["id"]))
    if facts.get("owner_id"):
        ids.add(f"owner:{facts['owner_id']}")
    for item in facts.get("plan_items") or []:
        if item.get("id"):
            ids.add(f"plan_item:{item['id']}")
            ids.add(str(item["id"]))
        if item.get("entity_id"):
            ids.add(str(item["entity_id"]))
    for req in facts.get("support_requests") or []:
        if req.get("id"):
            ids.add(f"support_request:{req['id']}")
            ids.add(str(req["id"]))
        if req.get("entity_id"):
            ids.add(str(req["entity_id"]))
    for opp in facts.get("opportunities") or []:
        if opp.get("id"):
            ids.add(str(opp["id"]))
    for todo in facts.get("open_todos") or []:
        if todo.get("id"):
            ids.add(str(todo["id"]))
            ids.add(f"todo:{todo['id']}")
    for visit in facts.get("visits_14d") or []:
        if visit.get("id"):
            ids.add(str(visit["id"]))
    return ids


def compute_rule_plan_quality(
    facts: Mapping[str, Any],
) -> list[dict[str, Any]]:
    sub = facts.get("submission") or {}
    if sub.get("plan_status") == PLAN_STATUS_NO_COMMITMENT:
        return []
    items = facts.get("plan_items") or []
    if not items:
        return []

    def ev(item_id: str, summary: str) -> list[dict]:
        return [{"source": "plan_item", "id": f"plan_item:{item_id}", "summary": summary}]

    quality: list[dict[str, Any]] = []

    # 目标明确性
    unlinked = [i for i in items if i.get("entity_type") not in ("account", "opportunity") or not i.get("entity_id")]
    if not unlinked:
        goal_result, goal_text = "pass", "计划项均已关联客户/商机"
    elif len(unlinked) == len(items):
        goal_result, goal_text = "fail", "计划项均未关联客户/商机"
    else:
        goal_result, goal_text = "warn", "存在未关联客户/商机的计划项"
    quality.append({
        "dimension": "goal_clarity",
        "result": goal_result,
        "source": "rule",
        "text": goal_text,
        "confidence": "data_backed" if items else "partial",
        "evidence": ev(str((unlinked or items)[0]["id"]), "未关联客户/商机" if unlinked else "已关联客户/商机"),
    })

    # 结果可验证性（动作与预期结果合并填在 action 中）
    def _result_text(item: Mapping[str, Any]) -> str:
        return str(item.get("action") or "").strip()

    empty_results = [i for i in items if not _result_text(i)]
    short_results = [i for i in items if 0 < len(_result_text(i)) < 10]
    if empty_results:
        result_result, result_text, result_item = "fail", "存在缺少预期结果的计划项", empty_results[0]
    elif short_results:
        result_result, result_text, result_item = "warn", "部分预期结果过短，难以验证", short_results[0]
    else:
        result_result, result_text, result_item = "pass", "预期结果可验证", items[0]
    quality.append({
        "dimension": "result_verifiability",
        "result": result_result,
        "source": "rule",
        "text": result_text,
        "confidence": "data_backed",
        "evidence": ev(str(result_item["id"]), result_text),
    })

    # 时间合理性：节点日期不得晚于计划周（下一自然周）周末
    try:
        plan_key = str(facts.get("plan_week_key") or "")
        if not plan_key:
            plan_key = plan_week_key_for(str(facts.get("period_key") or ""))
        plan_week_end = week_start_from_key(plan_key) + timedelta(days=6)
    except Exception:
        plan_week_end = None
    missing_date = [i for i in items if not i.get("milestone_date")]
    out_of_range = []
    if plan_week_end is not None:
        for i in items:
            if i.get("milestone_date"):
                try:
                    if date.fromisoformat(str(i["milestone_date"])) > plan_week_end:
                        out_of_range.append(i)
                except ValueError:
                    pass
    if out_of_range:
        result, text, ev_item = "fail", "存在关键节点晚于计划周周末", out_of_range[0]
    elif missing_date:
        result, text, ev_item = "warn", "部分计划项缺少关键节点日期", missing_date[0]
    else:
        result, text, ev_item = "pass", "计划项均设置了合理的完成时间", items[0]
    quality.append({
        "dimension": "time_reasonableness",
        "result": result,
        "source": "rule",
        "text": text,
        "confidence": "data_backed",
        "evidence": ev(str(ev_item["id"]), text),
    })

    # 商机匹配性（规则部分：是否关联商机）
    linked_opps = [i for i in items if i.get("entity_type") == "opportunity" and i.get("entity_id")]
    quality.append({
        "dimension": "opportunity_match",
        "result": "pass" if linked_opps else "warn",
        "source": "rule",
        "text": "计划已关联商机，可按阶段校验匹配性" if linked_opps else "计划未关联商机，无法校验阶段匹配",
        "confidence": "data_backed" if linked_opps else "partial",
        "evidence": ev(str((linked_opps or items)[0]["id"]), "已关联商机" if linked_opps else "未关联商机"),
    })

    # 优先级合理性（规则：低优先级但关联商机金额较高时提示）
    opp_amount = {}
    for opp in facts.get("opportunities") or []:
        try:
            opp_amount[str(opp.get("id"))] = Decimal(str(opp.get("amount") or "0"))
        except Exception:
            opp_amount[str(opp.get("id"))] = Decimal("0")
    mismatched = []
    for i in items:
        if i.get("priority") == "low" and i.get("entity_type") == "opportunity" and i.get("entity_id"):
            amount = opp_amount.get(str(i.get("entity_id")), Decimal("0"))
            if amount >= Decimal("500000"):
                mismatched.append(i)
    quality.append({
        "dimension": "priority_reasonableness",
        "result": "warn" if mismatched else "pass",
        "source": "rule",
        "text": "高金额商机计划优先级偏低" if mismatched else "计划优先级设置合理",
        "confidence": "data_backed",
        "evidence": ev(str((mismatched or items)[0]["id"]), "优先级 low" if mismatched else "优先级合理"),
    })

    # continuity 在 prior_plan_eval 未接入时关闭，不输出
    return quality


def _heuristic_summary(facts: Mapping[str, Any]) -> str:
    sub = facts.get("submission") or {}
    received = sub.get("received_amount")
    parts = []
    if received is not None:
        parts.append(f"本周已回款 {received} 元")
    if sub.get("plan_status") == PLAN_STATUS_NO_COMMITMENT:
        parts.append("本周暂无承诺计划")
    else:
        parts.append(f"下周计划 {len(facts.get('plan_items') or [])} 条")
    if sub.get("no_support_needed"):
        parts.append("暂无困难与支持需求")
    else:
        parts.append(f"提出支持需求 {len(facts.get('support_requests') or [])} 条")
    return "，".join(parts) + "。"


def _build_personal_prompt(facts: Mapping[str, Any], rule_quality: Sequence[Mapping[str, Any]]) -> str:
    payload = {
        "facts": facts,
        "rule_plan_quality": list(rule_quality),
        "allowed_evidence_ids": sorted(fact_whitelist(facts)),
    }
    return (
        "你是销售经营分析助手。请仅基于以下事实 JSON 生成周计划分析，严格返回 JSON：\n"
        '{"sections": {"achievements": [...], "gaps": [...], "risks": [...], "calibration": [...]}, '
        '"plan_quality": [...], "summary": "..."}\n'
        "要求：\n"
        "1. 每条结论结构 {\"text\":\"5-120字\",\"type\":\"fact|inference|suggestion\","
        "\"confidence\":\"data_backed|partial|insufficient\",\"evidence\":[{\"source\":\"...\",\"id\":\"...\",\"summary\":\"...\"}]}；"
        "evidence.id 必须来自 allowed_evidence_ids。\n"
        "2. 不要编造或推算金额；文本中出现的金额只能是事实包里的数字。\n"
        "3. calibration 条目带 dimension（7 个维度之一）与 source(model)。\n"
        "4. plan_status=no_commitment 时 plan_quality 必须为空数组，且不要输出计划项负面判定。\n"
        "5. summary 不超过 200 字，概括回款、计划与支持需求。\n"
        f"事实 JSON:\n{json.dumps(payload, ensure_ascii=False, default=str)}"
    )


def generate_personal_ai(
    session: Session,
    submission_id: str,
    submission_version: Optional[int] = None,
    *,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """生成或重跑个人 AI 分析（幂等：同版本已有成功结果直接返回）。"""
    from uuid import UUID

    now = as_utc(now) or utcnow()
    try:
        sid = UUID(str(submission_id))
    except (ValueError, TypeError):
        raise ValueError("invalid submission_id")
    submission = session.get(CRMWeeklyPlanSubmission, sid)
    if submission is None:
        raise ValueError("submission not found")
    version = int(submission_version or submission.version)
    row = session.exec(
        select(CRMWeeklyPlanAIAnalysis).where(
            CRMWeeklyPlanAIAnalysis.submission_id == submission.id,
            CRMWeeklyPlanAIAnalysis.submission_version == version,
        )
    ).first()
    if row is not None and row.status == AI_STATUS_SUCCESS:
        return {"status": row.status, "result": row.result_json}
    if row is None:
        row = CRMWeeklyPlanAIAnalysis(
            submission_id=submission.id,
            submission_version=version,
            period_key=submission.period_key,
            owner_id=submission.owner_id,
            status=AI_STATUS_PENDING,
        )
    row.status = AI_STATUS_PENDING
    session.add(row)
    session.commit()

    facts = build_personal_fact_pack(session, submission, now=now)
    fact_hash = _sha256_json(facts)
    rule_quality = compute_rule_plan_quality(facts)
    row.fact_snapshot_hash = fact_hash
    row.fact_snapshot_json = facts
    row.prompt_version = PROMPT_VERSION
    row.model = str(getattr(settings, "ARK_MODEL", "") or "")

    whitelist = fact_whitelist(facts)
    fact_amounts: set[Decimal] = set()
    _collect_amount_values(facts, fact_amounts)

    try:
        from app.utils.ark_llm import call_ark_llm

        raw = call_ark_llm(_build_personal_prompt(facts, rule_quality), temperature=0.2)
    except Exception as exc:
        row.status = AI_STATUS_FAILED
        row.error_message = str(exc)[:1000]
        row.finished_at = now
        session.add(row)
        session.commit()
        logger.warning("weekly_plan personal ai failed submission=%s version=%s: %s", submission.id, version, exc)
        return {"status": AI_STATUS_FAILED, "error_message": row.error_message}

    parsed = _extract_json(raw)
    if parsed is None:
        row.status = AI_STATUS_FAILED
        row.error_message = "模型返回无法解析为 JSON"
        row.finished_at = now
        session.add(row)
        session.commit()
        return {"status": AI_STATUS_FAILED, "error_message": row.error_message}

    sections_out: dict[str, list[dict]] = {}
    raw_sections = parsed.get("sections") if isinstance(parsed.get("sections"), Mapping) else {}
    for key in PERSONAL_SECTIONS:
        validated: list[dict] = []
        for item in raw_sections.get(key) or []:
            clean = _validate_conclusion(item, whitelist=whitelist, fact_amounts=fact_amounts)
            if clean is not None:
                validated.append(clean)
        sections_out[key] = validated or _placeholder_section()

    plan_status = (facts.get("submission") or {}).get("plan_status")
    if plan_status == PLAN_STATUS_NO_COMMITMENT:
        plan_quality: list[dict] = []
    else:
        plan_quality = list(rule_quality)
        seen_dims = {q["dimension"] for q in plan_quality}
        raw_quality = parsed.get("plan_quality")
        if isinstance(raw_quality, list):
            for item in raw_quality:
                if not isinstance(item, Mapping):
                    continue
                dim = str(item.get("dimension") or "").strip()
                if dim not in PLAN_DIMENSIONS or dim in seen_dims or dim == "continuity":
                    continue
                clean = _validate_conclusion(item, whitelist=whitelist, fact_amounts=fact_amounts)
                if clean is None:
                    continue
                result = str(item.get("result") or "warn").lower()
                if result not in ("pass", "warn", "fail"):
                    result = "warn"
                clean["dimension"] = dim
                clean["result"] = result
                clean["source"] = "model"
                plan_quality.append(clean)
                seen_dims.add(dim)

        # calibration 必须落到计划质量检查：将规则非 pass 维度补充为建议
        calibration_items = [
            item for item in sections_out.get("calibration") or []
            if item.get("text") != PLACEHOLDER_TEXT
            and item.get("dimension") in PLAN_DIMENSIONS
            and item.get("dimension") != "continuity"
        ]
        seen_calib_dims = {str(item.get("dimension")) for item in calibration_items}
        for q in plan_quality:
            if q.get("result") == "pass" or q.get("dimension") in seen_calib_dims:
                continue
            calibration_items.append({
                "text": f"{PLAN_DIMENSION_LABELS[q['dimension']]}：{q.get('text')}"[:120],
                "type": "suggestion",
                "dimension": q["dimension"],
                "source": "rule",
                "confidence": q.get("confidence") or "data_backed",
                "evidence": q.get("evidence") or [],
            })
            seen_calib_dims.add(str(q.get("dimension")))
        sections_out["calibration"] = calibration_items or _placeholder_section()

    summary = str(parsed.get("summary") or "").strip()
    if not (5 <= len(summary) <= 200) or any(a not in fact_amounts for a in _amounts_in_text(summary)):
        summary = _heuristic_summary(facts)

    result = {
        "sections": sections_out,
        "plan_quality": plan_quality,
        "summary": summary,
        "disclaimer": DISCLAIMER,
    }
    row.result_json = result
    row.status = AI_STATUS_SUCCESS
    row.error_message = None
    row.finished_at = now
    session.add(row)
    session.commit()
    return {"status": AI_STATUS_SUCCESS, "result": result}


# ---- 团队 / 组织 AI ------------------------------------------------------------

def team_ai_whitelist(facts: Mapping[str, Any]) -> set[str]:
    ids: set[str] = set()
    scope = facts.get("scope") or {}
    if scope.get("id"):
        ids.add(f"dept:{scope['id']}")
        ids.add(str(scope["id"]))
    for team in facts.get("teams") or []:
        if team.get("dept_id"):
            ids.add(f"dept:{team['dept_id']}")
            ids.add(str(team["dept_id"]))
    for owner in facts.get("owners") or []:
        if owner.get("owner_id"):
            ids.add(f"owner:{owner['owner_id']}")
            ids.add(str(owner["owner_id"]))
    for sid in facts.get("submission_ids") or []:
        ids.add(f"submission:{sid}")
        ids.add(str(sid))
    for sid in facts.get("support_ids") or []:
        ids.add(f"support_request:{sid}")
        ids.add(str(sid))
    for sid in facts.get("opportunity_ids") or []:
        ids.add(str(sid))
    return ids


def placeholder_team_ai(model: str = "") -> dict[str, Any]:
    return {
        "sections": {key: _placeholder_section() for key in TEAM_SECTIONS},
        "confidence": "insufficient",
        "evidence": [],
        "disclaimer": DISCLAIMER,
        "model": model,
    }


def generate_team_ai(facts: Mapping[str, Any], scope_name: str = "") -> dict[str, Any]:
    """按报告范围结构化事实生成团队 AI 分析；失败或证据全丢返回占位。"""
    model = str(getattr(settings, "ARK_MODEL", "") or "")
    whitelist = team_ai_whitelist(facts)
    fact_amounts: set[Decimal] = set()
    _collect_amount_values(facts, fact_amounts)
    prompt = (
        "你是销售经营分析助手。请仅基于以下团队结构化事实 JSON 生成团队整体分析，严格返回 JSON：\n"
        '{"sections": {"team_overview": [...], "plan_quality": [...], "risks": [...], "actions": [...]}, "confidence": "data_backed|partial|insufficient"}\n'
        "要求：每条结论结构 {\"text\":\"5-120字\",\"type\":\"fact|inference|suggestion\","
        "\"confidence\":\"data_backed|partial|insufficient\",\"evidence\":[{\"source\":\"...\",\"id\":\"...\",\"summary\":\"...\"}]}；"
        "evidence.id 必须来自 allowed_evidence_ids；不要编造金额或推算数字；"
        "不复述或拼接成员个人分析；固定只输出团队整体判断与管理建议。\n"
        f"范围：{scope_name}\n"
        f"allowed_evidence_ids: {json.dumps(sorted(whitelist), ensure_ascii=False)}\n"
        f"事实 JSON:\n{json.dumps(facts, ensure_ascii=False, default=str)}"
    )
    try:
        from app.utils.ark_llm import call_ark_llm

        raw = call_ark_llm(prompt, temperature=0.2)
    except Exception as exc:
        logger.warning("weekly_plan team ai failed scope=%s: %s", scope_name, exc)
        return placeholder_team_ai(model)
    parsed = _extract_json(raw)
    if parsed is None:
        return placeholder_team_ai(model)
    raw_sections = parsed.get("sections") if isinstance(parsed.get("sections"), Mapping) else {}
    sections: dict[str, list[dict]] = {}
    all_evidence: list[dict] = []
    for key in TEAM_SECTIONS:
        validated: list[dict] = []
        for item in raw_sections.get(key) or []:
            clean = _validate_conclusion(item, whitelist=whitelist, fact_amounts=fact_amounts)
            if clean is not None:
                validated.append(clean)
                all_evidence.extend(clean.get("evidence") or [])
        sections[key] = validated or _placeholder_section()
    confidence = str(parsed.get("confidence") or "partial").lower()
    if confidence not in ("data_backed", "partial", "insufficient"):
        confidence = "partial"
    return {
        "sections": sections,
        "confidence": confidence,
        "evidence": all_evidence[:50],
        "disclaimer": DISCLAIMER,
        "model": model,
    }


# ---- 负责人报告：成员计划 / 支持需求摘要（只复述，不评估） --------------------

def build_member_summary_facts(
    session: Session,
    submission: CRMWeeklyPlanSubmission,
) -> dict[str, Any]:
    items = list(
        session.exec(
            select(CRMWeeklyPlanItem)
            .where(CRMWeeklyPlanItem.submission_id == submission.id)
            .order_by(CRMWeeklyPlanItem.seq)
        ).all()
    )
    supports = list(
        session.exec(
            select(CRMWeeklySupportRequest)
            .where(CRMWeeklySupportRequest.submission_id == submission.id)
            .order_by(CRMWeeklySupportRequest.seq)
        ).all()
    )
    return {
        "owner_id": submission.owner_id,
        "owner_name": submission.owner_name,
        "submission": {
            "id": str(submission.id),
            "version": submission.version,
            "received_amount": fmt_money(submission.received_amount),
            "unbilled_amount": fmt_money(submission.unbilled_amount),
            "outstanding_amount": fmt_money(submission.outstanding_amount),
            "overdue_amount": fmt_money(submission.overdue_amount),
            "plan_status": submission.plan_status,
            "plan_status_reason": submission.plan_status_reason,
            "no_support_needed": submission.no_support_needed,
        },
        "plan_items": [
            {
                "account_name": i.account_name or i.entity_name,
                "opportunity_name": i.opportunity_name,
                "action": i.action,
                "priority": i.priority,
                "milestone_date": i.milestone_date.isoformat() if i.milestone_date else None,
                "milestone_text": i.milestone_text,
            }
            for i in items
        ],
        "support_requests": [
            {
                "account_name": s.account_name or s.entity_name,
                "opportunity_name": s.opportunity_name,
                "difficulty_text": s.difficulty_text,
                "needs_support": s.needs_support,
                "needs_cross_team": s.needs_cross_team,
                "support_types": list(s.support_types or []),
                "urgency": s.urgency,
            }
            for s in supports
        ],
    }


def heuristic_member_summary(facts: Mapping[str, Any]) -> str:
    sub = facts.get("submission") or {}
    parts: list[str] = []
    if sub.get("plan_status") == PLAN_STATUS_NO_COMMITMENT:
        reason = str(sub.get("plan_status_reason") or "").strip()
        parts.append(f"本周暂无承诺计划{('（' + reason + '）') if reason else ''}")
    else:
        items = facts.get("plan_items") or []
        snippets = []
        for item in items[:3]:
            target = item.get("opportunity_name") or item.get("account_name") or "未关联客户"
            action = str(item.get("action") or "").strip()
            snippets.append(f"{target}：{action[:40]}" if action else str(target))
        plan_text = f"下周计划 {len(items)} 条"
        if snippets:
            plan_text += "，" + "；".join(snippets)
        parts.append(plan_text)
    if sub.get("no_support_needed"):
        parts.append("暂无困难与支持需求")
    else:
        supports = facts.get("support_requests") or []
        diffs = [str(s.get("difficulty_text") or "").strip()[:40] for s in supports if s.get("difficulty_text")]
        support_text = f"支持需求 {len(supports)} 条"
        if diffs:
            support_text += "，" + "；".join(diffs[:3])
        parts.append(support_text)
    text = "。".join(parts) + "。"
    return text[:200]


def _build_member_summary_prompt(facts: Mapping[str, Any]) -> str:
    return (
        "你是销售周计划摘要助手。请仅基于以下销售本人填报 JSON，生成一段摘要，严格返回 JSON："
        '{"summary":"..."}\n'
        "要求：\n"
        "1. 只复述和归纳下周计划与需支持事项，可顺带提到回款填报数字。\n"
        "2. 不要评价计划质量，不要给校准建议，不要打分、排名或风险评级。\n"
        "3. 不要编造或推算金额；文本中出现的金额只能是事实包里的数字。\n"
        "4. summary 不超过 200 字。\n"
        f"事实 JSON:\n{json.dumps(facts, ensure_ascii=False, default=str)}"
    )


def generate_member_submission_summary(
    session: Session,
    submission: CRMWeeklyPlanSubmission,
) -> dict[str, Any]:
    """为负责人报告生成单人计划 / 支持需求摘要；失败时回退规则摘要，不抛错。"""
    facts = build_member_summary_facts(session, submission)
    fallback = heuristic_member_summary(facts)
    fact_amounts: set[Decimal] = set()
    _collect_amount_values(facts, fact_amounts)
    model = str(getattr(settings, "ARK_MODEL", "") or "")
    try:
        from app.utils.ark_llm import call_ark_llm

        raw = call_ark_llm(_build_member_summary_prompt(facts), temperature=0.2)
        parsed = _extract_json(raw) or {}
        summary = str(parsed.get("summary") or "").strip()
        invalid_amount = any(amount not in fact_amounts for amount in _amounts_in_text(summary))
        if not (5 <= len(summary) <= 200) or invalid_amount:
            raise ValueError("member summary invalid")
        return {
            "owner_id": submission.owner_id,
            "owner_name": submission.owner_name,
            "summary": summary,
            "status": MEMBER_SUMMARY_STATUS_SUCCESS,
            "source": "model",
            "disclaimer": DISCLAIMER,
            "prompt_version": MEMBER_SUMMARY_PROMPT_VERSION,
            "model": model,
        }
    except Exception as exc:
        logger.warning(
            "weekly_plan member summary fallback owner=%s submission=%s: %s",
            submission.owner_id, submission.id, exc,
        )
        return {
            "owner_id": submission.owner_id,
            "owner_name": submission.owner_name,
            "summary": fallback,
            "status": MEMBER_SUMMARY_STATUS_FALLBACK,
            "source": "heuristic",
            "disclaimer": DISCLAIMER,
            "prompt_version": MEMBER_SUMMARY_PROMPT_VERSION,
            "model": model,
        }


def generate_member_summaries(
    session: Session,
    submissions: Sequence[CRMWeeklyPlanSubmission],
) -> list[dict[str, Any]]:
    return [generate_member_submission_summary(session, sub) for sub in submissions]
