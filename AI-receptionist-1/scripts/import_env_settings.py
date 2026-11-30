"""
Copy the product settings this machine's .env sets into the platform admin (admin → Settings), once.

    uv run python -m scripts.import_env_settings            # dry run: what would be saved, nothing written
    uv run python -m scripts.import_env_settings --apply    # save them as admin values for this APP_ENV

Only settings in core/platform_settings.EDITABLE whose .env value differs from the code default are copied, for
this process's APP_ENV only (the local machine and the live server share one database, so run it on each server
for its own environment). Values already saved in the admin are kept unless --overwrite. Every copy is in the
settings history as "Imported from .env".

Afterwards it prints the .env lines that are now safe to delete: the admin value wins over .env anyway, and .env
stays the fallback for anything not set in the admin. It never edits .env itself.
"""

from __future__ import annotations

import argparse
import asyncio

from config import settings
from core.log import configure_logging

REASON = "Imported from .env by scripts.import_env_settings"


async def main(apply: bool, overwrite: bool) -> None:
    from core import platform_settings as ps
    from database.mongodb import connect_db, disconnect_db, get_db

    configure_logging(settings.LOG_LEVEL, "text")
    await connect_db(ensure_indexes=False)
    try:
        db = get_db()
        if not await ps.refresh(0, db=db, timeout=30):
            # Without the saved values, "already saved" and the deletable lines would be wrong: stop.
            raise SystemExit("Couldn't read the saved settings from the database. Nothing was saved; don't "
                             "delete anything from .env. Check MONGODB_URI and try again.")
        stored = dict(ps._state["values"])
        found = ps.from_env()
        todo = {k: v for k, v in found.items() if overwrite or k not in stored}
        print(f"Environment: {ps.env_name()}  ({len(found)} product setting(s) set in .env, "
              f"{len(stored)} already saved in the admin)\n")
        if not todo:
            print("Nothing to import.")
        for key, value in todo.items():
            spec = ps.EDITABLE[key]
            print(f"  {'[legal] ' if spec.legal else ''}{key} = {value!r}   ({spec.group}: {spec.label})")
        if todo and apply:
            await ps.save(db, todo, rev=ps._state["rev"], by="script:import_env_settings", by_email="script",
                          reason=REASON, confirm_legal=True)
            print(f"\nSaved {len(todo)} setting(s) in the admin for {ps.env_name()}.")
        elif todo:
            print("\nDry run: nothing saved. Run again with --apply to save these.")
        # Lines that only repeat the code default can go now; the rest once the admin has them.
        in_env = ps.from_env(include_defaults=True)
        safe = sorted(k for k in in_env if k not in found or apply or k in stored)
        if safe:
            print("\nThese .env lines can be deleted (the admin has them, or they only repeat the default):")
            for key in safe:
                print(f"  {key}=")
    finally:
        await disconnect_db()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[1])
    parser.add_argument("--apply", action="store_true", help="save them (default: dry run)")
    parser.add_argument("--overwrite", action="store_true", help="replace values already saved in the admin")
    args = parser.parse_args()
    asyncio.run(main(args.apply, args.overwrite))
