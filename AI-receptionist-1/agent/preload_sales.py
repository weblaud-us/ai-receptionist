"""Shared module for the sales worker's forkserver: the receptionist's set (agent/preload.py) plus the sales agent.
Same fork-safety rules as agent/preload.py."""

from __future__ import annotations

from agent import preload

SALES_MODULES: tuple[str, ...] = ("agent.sales", "core.outbound.dialer", "core.outbound.sales_tools",
                                  "core.outbound.persona", "core.outbound.playbook")

FAILED = preload.FAILED + preload.load(SALES_MODULES)
