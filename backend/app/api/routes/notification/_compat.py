"""Compatibility lookup for the app.api.routes.notification facade package."""

import sys
from types import ModuleType


def notification_routes_module() -> ModuleType:
    return sys.modules["app.api.routes.notification"]
