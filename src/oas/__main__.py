#!/usr/bin/env python3
"""
Outreach Agent System (OAS) - Main Entry Point
Runs FastAPI + MCP Server (stdio + HTTP/SSE)
"""

import os
import sys
from pathlib import Path

# Ensure src is in path
sys.path.insert(0, str(Path(__file__).parent))

from oas.main import app
import uvicorn

if __name__ == "__main__":
    port = int(os.getenv("OAS_DASHBOARD_PORT", "8766"))
    uvicorn.run(
        "oas.main:app",
        host="127.0.0.1",
        port=port,
        reload=False,
        workers=1,
        log_level=os.getenv("OAS_LOG_LEVEL", "info").lower(),
    )