"""
Move AU / UK / IE practices that never picked a voice onto the platform's main voice (VOICE_TTS_PROVIDER:
Speechify Simba 3.5 since 2026-12-03, Deepgram Aura from 2026-12-01, Cartesia before), in the same accent. A practice that picked a voice
itself is left alone.

    uv run python -m scripts.upgrade_voices            # dry run: lists what would change
    uv run python -m scripts.upgrade_voices --apply    # make the change

"Never picked" = no voice id, or its country's stock Aura voice. The moved practices get voice_id "", so
they follow the platform's AU / UK default from then on (SPEECHIFY_VOICE_ID_AU / _GB, DEEPGRAM_TTS_MODEL_AU /
_GB or CARTESIA_VOICE_ID_AU / _GB). The other voices stay in the fallback chain. Needs the main voice's key
(or --force).
"""

from __future__ import annotations

import argparse
import asyncio
from typing import Any, Dict, List

from config import settings
from core.voices import AURA_DEFAULT_FOR_COUNTRY, PLATFORM_VOICES

COUNTRY_VOICE_SETTING = {"speechify": "SPEECHIFY_VOICE_ID", "cartesia": "CARTESIA_VOICE_ID",
                         "deepgram": "DEEPGRAM_TTS_MODEL"}


def needs_upgrade(doc: Dict[str, Any], provider: str = "deepgram") -> bool:
    """AU / UK, on the other platform voice, with no voice of its own (or the stock Aura one): nobody chose it."""
    country = str(doc.get("country") or "").upper()
    stock = AURA_DEFAULT_FOR_COUNTRY.get(country)
    agent = doc.get("agent") or {}
    current = agent.get("voice_provider")
    return (bool(stock) and current in PLATFORM_VOICES and current != provider
            and (agent.get("voice_id") or "") in ("", stock))


async def upgrade(db: Any, *, apply: bool, provider: str = "deepgram") -> List[Dict[str, Any]]:
    """The practices that move to `provider` (and, with apply, move them). Returns [{id, name, country, from}]."""
    moved: List[Dict[str, Any]] = []
    query = {"agent.voice_provider": {"$in": [p for p in PLATFORM_VOICES if p != provider]},
             "country": {"$in": list(AURA_DEFAULT_FOR_COUNTRY)}, "billing.deleted_at": None}
    async for doc in db.tenants.find(query, {"name": 1, "country": 1, "agent": 1}):
        if not needs_upgrade(doc, provider):
            continue
        agent = doc.get("agent") or {}
        moved.append({"id": doc["_id"], "name": doc.get("name", ""), "country": doc.get("country"),
                      "from": f"{agent.get('voice_provider')}:{agent.get('voice_id') or '(default)'}"})
        if apply:
            from core.repositories.base import utcnow

            await db.tenants.update_one({"_id": doc["_id"]}, {"$set": {
                "agent.voice_provider": provider, "agent.voice_id": "", "updated_at": utcnow()}})
    if apply and moved:
        from core.tenancy import invalidate

        invalidate()
    return moved


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="make the change (default: dry run)")
    parser.add_argument("--force", action="store_true", help="even without the main voice's key on this host")
    args = parser.parse_args()
    provider = settings.VOICE_TTS_PROVIDER
    if provider not in PLATFORM_VOICES:
        raise SystemExit(f"VOICE_TTS_PROVIDER is {provider!r}: this script only moves practices to "
                         f"{', '.join(PLATFORM_VOICES)}.")
    if not settings.tts_available(provider) and not args.force:
        raise SystemExit(f"{provider} has no key on this host: practices would just fall back. Set it, or --force.")
    for cc in ("AU", "GB"):
        voice = getattr(settings, f"{COUNTRY_VOICE_SETTING[provider]}_{cc}")
        if not voice:
            print(f"Note: no {cc} voice set for {provider}, so {cc} practices get its platform default voice.")

    from core.log import configure_logging
    from database.mongodb import connect_db, disconnect_db, get_db

    configure_logging("WARNING", "text")
    await connect_db(ensure_indexes=False)
    try:
        moved = await upgrade(get_db(), apply=args.apply, provider=provider)
    finally:
        await disconnect_db()
    for m in moved:
        print(f"  {m['country']}  {m['id']}  {m['name']}  (was {m['from']})")
    verb = "Moved" if args.apply else "Would move"
    print(f"{verb} {len(moved)} practice(s) to {provider}." + ("" if args.apply else " Run with --apply to do it."))


if __name__ == "__main__":
    asyncio.run(main())
