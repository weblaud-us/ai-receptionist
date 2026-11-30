"""One Mongo client per worker process, shared by the receptionist and the sales worker."""

from __future__ import annotations

import asyncio
from typing import Optional

from database import mongodb

_db_loop: Optional[asyncio.AbstractEventLoop] = None


async def ensure_db() -> None:
    """
    One Mongo client per worker process (Task 1.9.1), created inside the job's event loop and
    reused by later jobs on the same loop. No index builds here — the migration does that.
    Every call starts here, so this is also where the call picks up the settings saved in the platform admin
    (core/platform_settings.py): one read while the caller is still connecting (the process's first read may
    take a few seconds, as it opens the connection; later ones are capped at 1 s).
    """
    global _db_loop
    loop = asyncio.get_running_loop()
    fresh = not (mongodb.is_connected() and _db_loop is loop)
    if fresh:
        if mongodb.is_connected():
            await mongodb.disconnect_db()  # bound to an old loop
        await mongodb.connect_db(ensure_indexes=False)
        _db_loop = loop
    from core import platform_settings

    # A new client connects on its first query: give that read the time it takes.
    await platform_settings.refresh(0, timeout=platform_settings.FIRST_READ_TIMEOUT_S if fresh else None)
