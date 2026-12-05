"""
Render greetings (and the agent's short "hmm" / "mm-hmm" clips) into the cache before a call needs them (2026-12-04).

    python -m scripts.warm_greetings            # the landing demo's practices
    python -m scripts.warm_greetings --all      # and every active practice

A greeting not in the cache is played from a live synthesis on the first call after a change of words or voice;
cached, it starts the moment the caller is there. For the landing demo, the cached greeting is also what the
browser plays when the visitor taps (core/demo_greeting.py), so it must exist before the first visitor.
deploy/dev-server.sh runs this in the worker container after every deploy. Uses the same voice set-up as a
call (agent/session_factory.py), so the cache keys match. Costs one synthesis per greeting that's missing.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from typing import Any, List

from config import settings

logger = logging.getLogger("scripts.warm_greetings")


async def warm(profile: Any) -> str:
    from agent import greeting, voice_health
    from agent.humanize import ClipSet
    from agent.session_factory import build_tts, primary_tts, spoken_voice
    from agent.speech import pronouncer
    from core import demo_greeting
    from core.services.web_demo import is_demo_tenant

    await voice_health.load()
    tts = build_tts(profile)
    text = profile.greeting_for()
    spoken = pronouncer(profile.tenant.agent.pronunciations)(text)
    key = greeting.cache_key(spoken, tts, spoken_voice(profile))
    cached = await greeting.aload(key) or await greeting.load_shared(key)
    if cached is None:
        await greeting.render(key, spoken, tts)
    state = "cached" if cached is not None else ("rendered" if greeting.load(key) else "FAILED")
    if state != "FAILED" and is_demo_tenant(profile.business_id):
        await demo_greeting.remember(profile.business_id, key, text)
    clips = ClipSet(primary_tts(profile), spoken_voice(profile))
    await clips.prepare()
    return f"{profile.business_name}: greeting {state} ({key}), {len(clips.entries)} sound clips"


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--all", action="store_true", help="every active practice, not only the demo ones")
    args = parser.parse_args()
    from agent.db import ensure_db
    from agent.profile import resolve_profile
    from core.demo_greeting import demo_tenants
    from core.log import configure_logging
    from database.mongodb import get_db

    configure_logging("INFO", settings.LOG_FORMAT)
    await ensure_db()                                  # also applies the settings saved in the platform admin
    ids: List[str] = list(demo_tenants().values())
    if args.all:
        ids += [t["_id"] for t in await get_db().tenants.find({"status": "active"}, {"_id": 1}).to_list(1000)
                if t["_id"] not in ids]
    if not ids:
        print("No practices to warm (no demo practices set up; use --all for every practice).")
        return
    # Outside a call, LiveKit's Cartesia and Deepgram voices have no web session unless one is opened here: without
    # it every greeting and clip in those voices failed ("http session outside of a job context"). Speechify brings
    # its own, which is why the demo practices warmed fine.
    from livekit.agents.utils import http_context

    async with http_context.open():
        for tenant_id in ids:
            try:
                profile = await resolve_profile(tenant_id=tenant_id)
                print(await warm(profile) if profile else f"{tenant_id}: not active, skipped")
            except Exception as e:                     # one practice's voice failing mustn't stop the others
                logger.warning("Warming %s failed", tenant_id, exc_info=True)
                print(f"{tenant_id}: failed ({type(e).__name__})")


if __name__ == "__main__":
    asyncio.run(main())
