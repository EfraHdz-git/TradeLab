"""One-shot runner for the natgas_central_daily_digest tool.

Runs the tool directly (no Claude, no agent, no server) and prints the result.
Used to develop and debug the scrape. First run pops a Chromium window and logs
in; subsequent runs use cached cookies and are fast.

Usage:
    python tests/try_natgas_central.py
"""

from __future__ import annotations

import asyncio
import json
import sys

# Make 'src' importable when running as a script
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.tools.natgas_central_daily_digest import natgas_central_daily_digest


async def main() -> int:
    # The @tool decorator wraps the function so it takes a single dict arg.
    # Call the wrapped function directly via its handler.
    result = await natgas_central_daily_digest.handler({"instrument": "NATURALGAS"})
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
