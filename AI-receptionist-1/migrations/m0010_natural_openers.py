"""
Migration 0010: the seeded offers' openers stop saying "an AI assistant" (2026-11-29). Idempotent.

    python -m migrations.m0010_natural_openers            # dry run: what would change
    python -m migrations.m0010_natural_openers --apply    # deploy/deploy.sh runs this on every deploy

The owner's decision: an opener that says "I'm an AI" puts people off, so the agent says so whenever it
is asked (and up front only where a law requires it, which the agent adds itself:
core/compliance/ai_disclosure.py).

- Only the DRAFT of each offer changes. Published versions never change, and a campaign's sign-off
  covers the words it says, so nothing anyone is calling with changes until a person publishes the new
  version (and re-approves the campaigns that should use it).
- Only text that is still exactly what we seeded changes. An opener a person wrote or edited is never
  touched.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List

from core.log import configure_logging
from core.outbound import offers as of
from database.mongodb import connect_db, disconnect_db, get_db

# What we seeded before (offer_seeds.py / persona.py at the previous release) → the new wording.
PAIRS: Dict[str, str] = {
    "Hi, this is {persona}, an AI assistant from {company}. You asked us for a call about our AI receptionist for {business}. Is now a good time? If you'd rather not hear from us, just say so and I'll take you off our list.":
        "Hi, this is {persona} from {company}. You asked us for a call about our receptionist service for {business}. Is now a good time? If you'd rather not hear from us, just say so and I'll take you off our list.",
    "Hi, it's {persona}, the AI assistant from {company}, calling back as arranged. Is now still a good time? If you'd rather we didn't call, just say so and I'll take you off our list.":
        "Hi, it's {persona} from {company}, calling back as arranged. Is now still a good time? If you'd rather we didn't call, just say so and I'll take you off our list.",
    "Hi, this is {persona}, an AI assistant from {company}, returning your request for a call about our AI receptionist. You can reach us on {callback}. If you'd prefer no more calls, call that number and tell us. Thanks, goodbye.":
        "Hi, this is {persona} from {company}, returning your request for a call about our receptionist service. You can reach us on {callback}. If you'd prefer no more calls, call that number and tell us. Thanks, goodbye.",
    "Hi, this is {persona}, an AI assistant calling from {company}. Am I speaking with the owner or manager of {business}? If you'd rather not get calls like this, just say so and I'll take you off our list.":
        "Hi, this is {persona} from {company}. Have I got the owner or manager of {business}? If you'd rather not get calls like this, just say so and I'll take you off our list.",
    "Hi, this is {persona}, an AI assistant calling from {company}, about missed calls at {business}. Is the owner or manager around? If you'd rather not get calls like this, just say so and I'll take you off our list.":
        "Hi, it's {persona} from {company}, quick one about missed calls at {business}. Is the owner or manager around? If you'd rather not get calls like this, just say so and I'll take you off our list.",
    "Hi, this is {persona}, an AI assistant from {company}. You asked us for a call about custom AI and software for {business}. Is now a good time? If you'd rather not hear from us, just say so and I'll take you off our list.":
        "Hi, this is {persona} from {company}. You asked us for a call about custom AI and software for {business}. Is now a good time? If you'd rather not hear from us, just say so and I'll take you off our list.",
    "Hi, this is {persona}, an AI assistant from {company}, returning your request for a call about custom AI and software. You can reach us on {callback}. If you'd prefer no more calls, call that number and tell us. Thanks, goodbye.":
        "Hi, this is {persona} from {company}, returning your request for a call about custom AI and software. You can reach us on {callback}. If you'd prefer no more calls, call that number and tell us. Thanks, goodbye.",
    "Hi, this is {persona}, an AI assistant calling from {company}, a software studio. Am I speaking with the owner or manager of {business}? If you'd rather not get calls like this, just say so and I'll take you off our list.":
        "Hi, this is {persona} from {company}, a software studio. Have I got the owner or manager of {business}? If you'd rather not get calls like this, just say so and I'll take you off our list.",
    "Hi, this is {persona}, an AI assistant calling from {company} about the software {business} runs on. Is the owner or manager around? If you'd rather not get calls like this, just say so and I'll take you off our list.":
        "Hi, it's {persona} from {company}, quick one about the software {business} runs on. Is the owner or manager around? If you'd rather not get calls like this, just say so and I'll take you off our list.",
    "Hi, this is {persona}, an AI assistant from {company}. You asked us for a call about a website for {business}. Is now a good time? If you'd rather not hear from us, just say so and I'll take you off our list.":
        "Hi, this is {persona} from {company}. You asked us for a call about a website for {business}. Is now a good time? If you'd rather not hear from us, just say so and I'll take you off our list.",
    "Hi, this is {persona}, an AI assistant from {company}, returning your request for a call about a website. You can reach us on {callback}. If you'd prefer no more calls, call that number and tell us. Thanks, goodbye.":
        "Hi, this is {persona} from {company}, returning your request for a call about a website. You can reach us on {callback}. If you'd prefer no more calls, call that number and tell us. Thanks, goodbye.",
    "Hi, this is {persona}, an AI assistant calling from {company}. We build websites, and I couldn't find one for {business}. Am I speaking with the owner or manager? If you'd rather not get calls like this, just say so and I'll take you off our list.":
        "Hi, this is {persona} from {company}. We build websites, and I couldn't find one for {business}. Have I got the owner or manager? If you'd rather not get calls like this, just say so and I'll take you off our list.",
    "Hi, this is {persona}, an AI assistant calling from {company}. I found {business} on social media but not a website of its own. Is the owner or manager around? If you'd rather not get calls like this, just say so and I'll take you off our list.":
        "Hi, this is {persona} from {company}. I found {business} on social media but not a website of its own. Is the owner or manager around? If you'd rather not get calls like this, just say so and I'll take you off our list.",
    "Hi, this is {persona}, an AI assistant calling from {company} about the website for {business}. Am I speaking with the owner or manager? If you'd rather not get calls like this, just say so and I'll take you off our list.":
        "Hi, this is {persona} from {company}, about the website for {business}. Have I got the owner or manager? If you'd rather not get calls like this, just say so and I'll take you off our list.",
}
FIELDS = ("consented_opener", "callback_opener", "voicemail")
BY = "migration:m0010"


def changes(doc: Dict[str, Any]) -> Dict[str, Any]:
    """The $set for one offer draft: each seeded text that's still as seeded, in its new wording."""
    sets: Dict[str, Any] = {}
    for key in FIELDS:
        text = doc.get(key)
        if isinstance(text, str) and text in PAIRS:
            sets[key] = PAIRS[text]
    variants: List[Dict[str, Any]] = [dict(v) for v in doc.get("variants") or []]
    touched = False
    for v in variants:
        text = v.get("cold_opener")
        if isinstance(text, str) and text in PAIRS:
            v["cold_opener"] = PAIRS[text]
            touched = True
    if touched:
        sets["variants"] = variants
    return sets


async def run(db: Any, *, apply: bool, now: datetime | None = None) -> Dict[str, int]:
    now = now or datetime.now(timezone.utc)
    stats = {"offers_updated": 0, "texts_updated": 0, "offers_unchanged": 0}
    async for doc in db[of.OFFERS].find({}):
        sets = changes(doc)
        if not sets:
            stats["offers_unchanged"] += 1
            continue
        stats["offers_updated"] += 1
        stats["texts_updated"] += sum(1 for k in sets if k != "variants") + sum(
            1 for a, b in zip(doc.get("variants") or [], sets.get("variants") or []) if a.get("cold_opener") != b["cold_opener"])
        if apply:
            # updated_at moves, so an editor open on the old draft is told it changed (StaleDraft).
            await db[of.OFFERS].update_one({"_id": doc["_id"]}, {"$set": {**sets, "updated_at": now, "updated_by": BY}})
    return stats


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    args = parser.parse_args()
    configure_logging("INFO", "text")
    await connect_db(ensure_indexes=False)
    try:
        stats = await run(get_db(), apply=args.apply)
    finally:
        await disconnect_db()
    print(("APPLIED: " if args.apply else "DRY RUN: ") + ", ".join(f"{k}={v}" for k, v in stats.items()))


if __name__ == "__main__":
    asyncio.run(main())
