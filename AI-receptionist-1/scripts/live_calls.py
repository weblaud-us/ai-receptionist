"""
Live calls on this LiveKit project, for deploys and diagnostics (deploy/dev-server.sh, deploy/diag.sh).

    python -m scripts.live_calls              how many rooms have someone in them, and which
    python -m scripts.live_calls --wait 600   wait until no call is live (at most 600 s); exit 1 if one still is

A room counts as a live call when at least one participant is in it. Rooms from every machine on the project
count (the laptop's test calls too): a deploy that waits for them is never wrong, only sometimes cautious.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

from config import settings

POLL_S = 10.0


async def live_rooms() -> list[tuple[str, int]]:
    """(room name, participants) for every room with someone in it."""
    from livekit import api

    async with api.LiveKitAPI(settings.LIVEKIT_URL, settings.LIVEKIT_API_KEY, settings.LIVEKIT_API_SECRET) as lk:
        rooms = (await lk.room.list_rooms(api.ListRoomsRequest())).rooms
    return [(r.name, r.num_participants) for r in rooms if r.num_participants > 0]


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--wait", type=float, default=0, help="seconds to wait for no live call (0 = just report)")
    args = parser.parse_args()
    if not (settings.LIVEKIT_URL and settings.LIVEKIT_API_KEY and settings.LIVEKIT_API_SECRET):
        print("LiveKit isn't configured: no calls to wait for")
        return 0
    deadline = time.monotonic() + max(0.0, args.wait)
    while True:
        try:
            rooms = await live_rooms()
        except Exception as e:                       # can't tell: don't block a deploy forever on it
            print(f"Couldn't list LiveKit rooms ({type(e).__name__}); carrying on")
            return 0
        if not rooms:
            print("No live calls")
            return 0
        names = ", ".join(f"{name} ({n})" for name, n in rooms[:10])
        if time.monotonic() >= deadline:
            print(f"{len(rooms)} live call(s): {names}")
            return 1 if args.wait else 0
        print(f"Waiting for {len(rooms)} live call(s) to end: {names}")
        await asyncio.sleep(POLL_S)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
