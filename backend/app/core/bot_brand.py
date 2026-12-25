"""用户可见的机器人品牌名渲染。

内部协议标识（如 sia_chat、sia_ai_interaction）不使用这里的名称。
"""

from app.core.config import settings

DEFAULT_BOT_NAME = "Sia"


def bot_name() -> str:
    return (settings.BOT_NAME or "").strip() or DEFAULT_BOT_NAME


def brand(text: str) -> str:
    """将模板中的默认品牌名 Sia 替换为当前 BOT_NAME。"""
    if not text:
        return text
    name = bot_name()
    if name == DEFAULT_BOT_NAME:
        return text
    # 先保护已渲染的配置名，避免 BOT_NAME 含 Sia（如 Sia Pro）时重复替换。
    marker = "\x00BOT_NAME\x00"
    return (
        text.replace(name, marker)
        .replace(DEFAULT_BOT_NAME, name)
        .replace(marker, name)
    )
