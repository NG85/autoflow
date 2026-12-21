"""Compatibility lookup for the app.tasks.cron_jobs facade module."""

import sys
from types import ModuleType


def cron_jobs_module() -> ModuleType:
    return sys.modules["app.tasks.cron_jobs"]
