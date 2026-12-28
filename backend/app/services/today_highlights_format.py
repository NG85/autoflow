"""今日重点卡片共用版式常量与底栏组装。"""

from __future__ import annotations

from typing import Any, Optional, Sequence

# 同行多条蓝链的分隔符（全角竖线，两侧各一空格）。
CARD_LINK_SEPARATOR = " ｜ "


def feishu_week_button_row(buttons: Sequence[tuple[str, str]]) -> Optional[dict[str, Any]]:
    """飞书底栏小按钮行。"""
    columns: list[dict[str, Any]] = []
    for raw_label, raw_url in buttons:
        label = (raw_label or "").strip()
        url = (raw_url or "").strip()
        if not label or not url:
            continue
        columns.append(
            {
                "tag": "column",
                "width": "auto",
                "elements": [
                    {
                        "tag": "button",
                        "type": "default",
                        "size": "small",
                        "text": {"tag": "plain_text", "content": label},
                        "behaviors": [
                            {
                                "type": "open_url",
                                "default_url": url,
                                "pc_url": url,
                                "ios_url": url,
                                "android_url": url,
                            }
                        ],
                    }
                ],
            }
        )
    if not columns:
        return None
    return {
        "tag": "column_set",
        "flex_mode": "flow",
        "columns": columns,
    }


def append_week_execution_footer(
    card: dict[str, Any],
    title: str,
    buttons: Sequence[tuple[str, str]],
) -> dict[str, Any]:
    """飞书 / Lark：分割线下方灰字标题 + 任务 / 拜访 / 例会小按钮。"""
    if not buttons:
        return card
    elements = ((card or {}).get("body") or {}).get("elements")
    if not isinstance(elements, list):
        return card
    row = feishu_week_button_row(buttons)
    if not row:
        return card
    heading = (title or "").strip()
    elements.append({"tag": "hr"})
    if heading:
        elements.append(
            {
                "tag": "markdown",
                "content": f"<font color='grey'>{heading}</font>",
            }
        )
    elements.append(row)
    return card
