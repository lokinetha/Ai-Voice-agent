"""Block until PostgreSQL accepts connections. Exits with an error after 60 seconds."""

from __future__ import annotations

import asyncio
import sys
import time

import asyncpg
from shared.config.settings import settings

TIMEOUT_SECONDS = 60


async def main() -> None:
    url = settings.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    if not url:
        sys.exit("DATABASE_URL is required")
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while True:
        try:
            connection = await asyncpg.connect(url, timeout=5)
        except asyncpg.InvalidPasswordError:
            # Waiting cannot fix this one.
            sys.exit(
                "PostgreSQL rejected the password. POSTGRES_PASSWORD only takes effect when the "
                "database volume is first created; see 'Troubleshooting' in README.md."
            )
        except (OSError, TimeoutError, asyncpg.PostgresError) as exc:
            if time.monotonic() > deadline:
                sys.exit(f"PostgreSQL is not reachable after {TIMEOUT_SECONDS} s: {exc}")
            await asyncio.sleep(1)
        else:
            await connection.close()
            return


asyncio.run(main())
