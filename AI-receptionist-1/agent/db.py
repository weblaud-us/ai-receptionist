"""One Mongo client per worker process, shared by the receptionist and the sales worker."""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from config import settings
from database import mongodb

logger = logging.getLogger(__name__)

_db_loop: Optional[asyncio.AbstractEventLoop] = None
_prewarmed = False


def prewarm_db() -> bool:
    """
    In a spare call process, before any call (agent/worker.prewarm): open the database connection and read the
    platform settings, so the call doesn't wait for them. A cold connection to Atlas (DNS, TLS, sign-in) took
    seconds, on every call, before the greeting. Synchronous on purpose: no event loop exists yet. Motor binds
    to the call's loop on first use and PyMongo keeps the connections open in its own threads. False (and
    nothing changed) when the database can't be reached: the call then connects as before.
    """
    global _prewarmed
    if not settings.MONGODB_URI:
        return False
    from core import platform_settings

    try:
        mongodb.create_client()
        client = mongodb.get_client().delegate            # PyMongo underneath Motor: synchronous
        client.admin.command("ping")
        doc = client[settings.MONGODB_DB_NAME][platform_settings.COLLECTION].find_one(
            {"_id": platform_settings.env_name()})
        platform_settings.apply_prewarmed(doc or {})
    except Exception:
        logger.warning("Database warm-up failed; the call will connect when it starts", exc_info=True)
        try:
            client = mongodb.get_client()
            if client is not None:
                client.close()
        except Exception:
            pass
        mongodb._client, mongodb._db = None, None
        _prewarmed = False
        return False
    _prewarmed = True
    return True


async def ensure_db() -> None:
    """
    One Mongo client per worker process (Task 1.9.1), created inside the job's event loop and
    reused by later jobs on the same loop. No index builds here — the migration does that.
    Every call starts here, so this is also where the call picks up the settings saved in the platform admin
    (core/platform_settings.py): one read while the caller is still connecting (the process's first read may
    take a few seconds, as it opens the connection; later ones are capped at 1 s). A client opened by
    prewarm_db is adopted as it is: its connections are already open.
    """
    global _db_loop, _prewarmed
    loop = asyncio.get_running_loop()
    from core import platform_settings

    if _prewarmed and mongodb.is_connected() and _db_loop is None:
        _db_loop, _prewarmed = loop, False
        await platform_settings.refresh(0)               # capped at 1 s: the connection is open
        return
    fresh = not (mongodb.is_connected() and _db_loop is loop)
    if fresh:
        if mongodb.is_connected():
            await mongodb.disconnect_db()  # bound to an old loop
        await mongodb.connect_db(ensure_indexes=False)
        _db_loop = loop

    # A new client connects on its first query: give that read the time it takes.
    await platform_settings.refresh(0, timeout=platform_settings.FIRST_READ_TIMEOUT_S if fresh else None)
