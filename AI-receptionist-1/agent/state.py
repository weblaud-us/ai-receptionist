"""Per-call state: everything the call needs, in memory, so no turn waits on the database."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from agent.profile import VoiceProfile
from core.tools.registry import ToolContext

# A booking beats 'completed', a transfer beats everything.
_OUTCOME_RANK = {"completed": 0, "faq": 1, "cancelled": 2, "message": 3, "rescheduled": 4, "booked": 5,
                 "voicemail": 5, "transferred": 6, "busy": 7}


@dataclass
class CallState:
    call_id: str                              # the LiveKit room name
    profile: VoiceProfile
    channel: str = "phone"                    # "phone" (SIP) | "browser" (dashboard test / WhatsApp call link)
    direction: str = "inbound"                # "inbound" | "outbound" (Phase 4)
    caller_phone: Optional[str] = None        # SIP caller ID; None for browser calls
    dialed_number: Optional[str] = None       # sip.trunkPhoneNumber → the tenant's number
    sip_call_id: Optional[str] = None
    sip_trunk_id: Optional[str] = None
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    started_monotonic: float = field(default_factory=time.monotonic)
    contact: Optional[dict[str, Any]] = None  # caller history, loaded in the background
    transcript: list[dict[str, Any]] = field(default_factory=list)
    turns: list[dict[str, Any]] = field(default_factory=list)      # per-turn latency rows
    tools_used: list[str] = field(default_factory=list)
    greeting_latency_s: Optional[float] = None
    outcome: Optional[str] = None             # booked / transferred / message / cancelled / completed
    ended_reason: Optional[str] = None
    # end_call pushed back ("ask if there's anything else first") at this caller message (its chat id)
    end_call_deferred_at: Optional[str] = None
    # Provider health during this call (Phase 3, Task 3.7): {"llm": 2, "tts": 1}
    provider_errors: dict[str, int] = field(default_factory=dict)
    fallbacks: dict[str, int] = field(default_factory=dict)      # switches to a fallback provider
    transfer: Optional[str] = None            # "ok" | "failed" once transfer_to_human was tried
    # Outbound sales calls (Phase 4): which agent, and what the call belongs to
    agent_name: str = ""                      # empty → settings.LIVEKIT_AGENT_NAME
    campaign_id: Optional[str] = None
    lead_id: Optional[str] = None
    attempt_id: Optional[str] = None
    summary_prompt: Optional[str] = None      # replaces the receptionist's summary instructions
    # Landing-page live demo: the visitor's lead (web_demo_leads), from the server-signed token
    web_demo_lead_id: Optional[str] = None
    # The landing demo's browser played the greeting itself (instant opening): the agent didn't speak it.
    browser_greeting: bool = False
    # How the call got going, in ms from the moment the job arrived (agent/worker.py): connected, db, profile,
    # session, joined (the browser visitor), first_audio. On the call document; scripts/latency_report.py --demo.
    job_started_monotonic: Optional[float] = None
    start_timeline_ms: dict[str, int] = field(default_factory=dict)
    clinical_guard_hits: int = 0              # medicine/diagnosis talk replaced before it was spoken (speech.py)
    honesty_guard_hits: int = 0               # "I'm a real person"-style denials replaced before they were spoken
    fillers_used: list[str] = field(default_factory=list)       # "one moment…" lines already said (agent/fillers.py)
    tool_running: bool = False                # a tool is running: its own "one moment" filler may speak (fillers.py)
    sounds: dict[str, int] = field(default_factory=dict)        # {"pause": 2, "backchannel": 5} (agent/humanize.py)
    ai_asked: int = 0                         # times the caller asked whether they're talking to an AI
    keypad: Any = field(default=None, repr=False)   # phone calls: agent/keypad.Keypad, fed by DtmfWatcher
    keypad_entries: int = 0                   # numbers the caller typed on the keypad (keypad_entry tool)
    # The machine was too busy to send audio on time (agent/health.py). starved = the process barely ran
    # (an overloaded host), as opposed to slow code of our own.
    audio_stalls: int = 0
    audio_stall_max_ms: int = 0
    audio_stalls_starved: int = 0
    # Where each stall happened (up to 10): seconds into the call, ms, kind, CPU, GC, import, code line, host signals.
    audio_stall_details: list[dict[str, Any]] = field(default_factory=list)
    # Stalls by kind: process_stopped / thread_off_cpu / gc / import / busy_code (agent/health.py stall_kind).
    audio_stall_kinds: dict[str, int] = field(default_factory=dict)
    # The host over the whole call (agent/hostwatch.py): steal, CPU busy, CPU/disk/memory pressure, throttling.
    host_signals: Optional[dict[str, Any]] = None
    # The agent's voice paused for a sound from the caller: {"count", "replayed_ms", "lost_ms", ...} (agent/health.py).
    audio_pauses: Optional[dict[str, int]] = None
    # What the caller's browser actually played (landing demo, landing-page live-demo.ts): concealed / stretched
    # audio, packet loss, the worst 2-s window (agent/listener_stats.py).
    listener_audio: Optional[dict[str, Any]] = None
    # The agent stopped for what turned out not to be the caller (echo, a cough, "mm-hmm"), then went on.
    false_interruptions: int = 0
    # The booking/change/cancel waiting for the caller's yes: tool name → (fingerprint of its details, the caller turn
    # it was read back in) (agent/confirm_first.py).
    confirm_pending: dict[str, tuple[str, int]] = field(default_factory=dict)
    # When a slow tool's own "one sec…" line was last said (time.monotonic), for the waiting sounds (agent/humanize.py).
    filler_said_at: Optional[float] = None
    # The language the call is in now: "" = the practice's own; otherwise the code it switched to (core/languages.py).
    language: str = ""
    languages: list[str] = field(default_factory=list)     # every language used, in order (call document)
    # Recognising a non-English caller (agent/language_spot.py): the LanguageSpotter while it listens in, and
    # the language it heard and offered ("bn"), if any.
    spotter: Any = field(default=None, repr=False)
    language_spotted: str = ""

    def mark(self, step: str) -> None:
        """Note when `step` happened, once, in ms since the job arrived (or since this state was made)."""
        if step not in self.start_timeline_ms:
            origin = self.job_started_monotonic or self.started_monotonic
            self.start_timeline_ms[step] = int((time.monotonic() - origin) * 1000)

    @property
    def tenant_id(self) -> str:
        return self.profile.tenant.id

    @property
    def speaking_language(self) -> str:
        """The language the agent speaks right now ("en", "bn"…)."""
        return self.language or self.profile.tts_language or "en"

    def tool_context(self) -> ToolContext:
        tool_channel = "voice" if self.channel == "phone" else "browser"
        return ToolContext(channel=tool_channel, caller_phone=self.caller_phone, call_id=self.call_id,
                           tenant=self.profile.tenant)

    def set_outcome(self, outcome: str, *, override: bool = False) -> None:
        """Keep the most meaningful outcome: a booking beats 'completed', a transfer beats both."""
        if override or self.outcome is None or _OUTCOME_RANK.get(outcome, 0) >= _OUTCOME_RANK.get(self.outcome, 0):
            self.outcome = outcome
