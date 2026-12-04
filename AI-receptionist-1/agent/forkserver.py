"""
Put our shared module in LiveKit's forkserver (see agent/preload.py for why and the rules it follows).

livekit-agents passes every registered plugin's package to `set_forkserver_preload(...)` when the worker starts
(livekit/agents/worker.py), ahead of its own `_preload_freeze`, which then freezes what they imported. Registering
a plugin whose package is agent.preload is therefore all it takes. Called from the workers' main() only, before
`cli.run_app`. LIVEKIT_SHARED_PRELOAD=false skips it: each call process imports everything itself, as before.
Only Linux uses a forkserver; on Windows / macOS (`spawn`) registering changes nothing.
"""

from __future__ import annotations

from livekit.agents import Plugin

from config import settings

TITLE = "laudline-preload"


class SharedPreload(Plugin):
    def __init__(self, package: str) -> None:
        super().__init__(title=TITLE, version="1", package=package)


def register(package: str = "agent.preload") -> bool:
    """Register `package` for the forkserver. False when switched off. Safe to call twice."""
    if not settings.LIVEKIT_SHARED_PRELOAD:
        return False
    if not any(p.package == package for p in Plugin.registered_plugins):
        Plugin.register_plugin(SharedPreload(package))
    return True
