"""OAS - Outreach Agent System for toolbox24.org"""

__version__ = "1.0.0"
__author__ = "Ashanul / taza24"

from oas.config import settings
from oas.db import init_db, close_db, get_db, get_prod_db
from oas.auth import verify_api_key, verify_dashboard_key, verify_agent_key, create_access_token
from oas.guardrails import enforce_tier, get_warmup_status, check_daily_limits, TIER_LIMITS
from oas.skills.outreach_engine import OutreachEngineSkill
from oas.skills.programmatic_updater import ProgrammaticUpdaterSkill
from oas.skills.executive_reporting import ExecutiveReportingSkill

__all__ = [
    "settings",
    "init_db",
    "close_db",
    "get_db",
    "get_prod_db",
    "verify_api_key",
    "verify_dashboard_key",
    "verify_agent_key",
    "create_access_token",
    "enforce_tier",
    "get_warmup_status",
    "check_daily_limits",
    "TIER_LIMITS",
    "OutreachEngineSkill",
    "ProgrammaticUpdaterSkill",
    "ExecutiveReportingSkill",
]