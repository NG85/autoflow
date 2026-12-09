"""计费段与旁路段：按场景登记册的声明执行，口径与改造前各发送函数里写死的一致。"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from app.services.notification_registry import (
    BILLING_PER_CONTEXT,
    BILLING_PER_RECIPIENT,
    billing_spec,
    bypass_spec,
)

logger = logging.getLogger(__name__)

# 今日重点按人计费沿用 today_highlights_billing 的 trace 规则（超长 user_id 会压缩）
_HIGHLIGHTS_AUDIENCE = {
    "crm_sales_today_highlights": "sales",
    "crm_department_today_highlights": "department",
    "crm_company_today_highlights": "company",
}


def bypass_params(scene: str, variant: str, path: str) -> Dict[str, Optional[str]]:
    """返回发送函数需要的旁路参数。没声明的路径不抄送。"""
    spec = bypass_spec(scene, variant, path)
    if spec is None:
        return {"ops_cc_scene": None, "ops_cc_variant": None, "demo_cc_source": None}
    return {
        "ops_cc_scene": scene if spec.ops_cc else None,
        "ops_cc_variant": variant if spec.ops_cc else None,
        "demo_cc_source": spec.demo_source,
    }


def billing_trace_key(scene: str, variant: str, **context: Any) -> Optional[str]:
    spec = billing_spec(scene, variant)
    return spec.trace_key.format(**context) if spec else None


def bill_context(
    scene: str,
    variant: str,
    *,
    review_detail: str,
    operator_user_id: Optional[str] = None,
    log_context: Optional[str] = None,
    **context: Any,
) -> Optional[str]:
    """按上下文每期一次上报。是否满足条件由调用方判断；返回上报用的 trace_key。"""
    from app.services.feishu_billing_facade import BillingScenario, report_billing_usage

    spec = billing_spec(scene, variant)
    if spec is None or spec.unit != BILLING_PER_CONTEXT:
        return None
    trace_key = spec.trace_key.format(**context)
    report_billing_usage(
        BillingScenario(spec.scenario),
        review_detail=review_detail,
        trace_key=trace_key,
        operator_user_id=operator_user_id,
        log_context=log_context or trace_key,
    )
    return trace_key


def billing_gate(scene: str, variant: str) -> Optional[Dict[str, Any]]:
    """发送前的计费检查，与日报 / 周报定时任务一致：计费场景未开通则跳过，额度不足则失败。

    通过返回 None；否则返回要并入推送结果的字段。
    """
    from app.services.feishu_billing_facade import (
        FEATURE_NOT_ENABLED_MESSAGE,
        BillingScenario,
        check_billing_quota,
        is_scenario_enabled,
    )

    spec = billing_spec(scene, variant)
    if spec is None or not spec.quota_check:
        return None
    scenario = BillingScenario(spec.scenario)
    if not is_scenario_enabled(scenario):
        logger.warning("Push skipped because billing scenario is disabled: scene=%s variant=%s", scene, variant)
        return {
            "success": True,
            "skipped": True,
            "skip_reason": "billing_scenario_disabled",
            "message": FEATURE_NOT_ENABLED_MESSAGE,
        }
    quota_ok, quota_msg, quota = check_billing_quota(scenario)
    if not quota_ok:
        logger.warning(
            "Push blocked by quota check: scene=%s variant=%s quota=%s msg=%s", scene, variant, quota, quota_msg
        )
        return {
            "success": False,
            "skipped": True,
            "skip_reason": "insufficient_quota",
            "message": quota_msg,
        }
    return None


def per_recipient_billing(scene: str, variant: str) -> Optional[Dict[str, Any]]:
    """按人计费的声明：today_highlights_billing 用的 audience，以及是否发送前查额度。"""
    spec = billing_spec(scene, variant)
    if spec is None or spec.unit != BILLING_PER_RECIPIENT:
        return None
    audience = _HIGHLIGHTS_AUDIENCE.get(spec.scenario)
    if audience is None:
        return None
    return {"audience": audience, "quota_check": spec.quota_check}
