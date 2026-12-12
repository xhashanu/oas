"""OAS Autonomous Multi-Agent System package."""

from oas.agents.souls import DEFAULT_AGENT_SOULS, AgentSoulSpec
from oas.agents.tool_registry import AGENT_TOOL_REGISTRY, get_tools_for_agent

__all__ = [
    "AGENT_TOOL_REGISTRY",
    "AgentSoulSpec",
    "DEFAULT_AGENT_SOULS",
    "get_tools_for_agent",
]
