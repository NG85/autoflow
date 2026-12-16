"""Compatibility lookup for the platform_notification_service facade module."""

import sys
from types import ModuleType


def pns_module() -> ModuleType:
    return sys.modules["app.services.platform_notification_service"]
