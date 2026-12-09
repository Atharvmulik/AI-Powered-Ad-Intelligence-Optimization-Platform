"""
Command-line Redis + Kafka connectivity check.

Run from the backend/ folder:
    python -m app.scripts.check_infra

Exit code 0 when every ENABLED service is up, 1 otherwise.
"""

from __future__ import annotations

import asyncio
import json
import sys

from app.core.infra_health import check_all
from app.db.session import redis_client


async def _main() -> int:
    result = await check_all()
    print(json.dumps(result, indent=2))
    await redis_client.aclose()
    enabled = [r for r in result.values() if r["status"] != "disabled"]
    return 0 if enabled and all(r["status"] == "up" for r in enabled) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))