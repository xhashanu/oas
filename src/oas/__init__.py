"""OAS v2.0 - Outreach Agent System Execution Plane & Google Workspace Host."""

from oas.config import DynamicConfigStore, RuntimeConfig, Settings, get_settings

__version__ = "2.0.0"

__all__ = [
    "DynamicConfigStore",
    "RuntimeConfig",
    "Settings",
    "__version__",
    "get_settings",
]
