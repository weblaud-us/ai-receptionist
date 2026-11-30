"""
Patient pauses while the caller reads out digits or spells something (plan A2.3).

People pause between groups when they read out a mobile number, a date of birth, a postcode or an
email address, and the normal end-of-turn window cuts them off mid-number. Right after the agent
ASKS for one of those, the next caller turn gets a longer window; once that turn is in, the
tenant's normal window comes back, so the rest of the call stays snappy.

    tuner = attach_turn_tuning(session, normal=lambda: session_factory.endpointing(profile, state.language))

With Deepgram Flux deciding the end of turn, the same turn also gets a more patient Flux (it must be surer
the caller has finished, and waits longer through a silence), then Flux's normal settings come back.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Optional, Union

logger = logging.getLogger(__name__)

# Applied for exactly one caller turn after the agent asks for digits or a spelling.
PATIENT_ENDPOINTING = {"mode": "dynamic", "min_delay": 0.8, "max_delay": 4.0}
PATIENT_FLUX = {"eot_threshold": 0.9, "eot_timeout_ms": 5000}

Normal = Union[dict[str, Any], Callable[[], dict[str, Any]]]

_ASKS_FOR_DIGITS = re.compile(
    r"\b("
    r"(phone|mobile|contact|callback|call[- ]back|best|cell)\s+number"
    r"|number\s+(to|we can|i can)\s+(reach|call|text)"
    r"|date of birth|birth ?date|birthday|\bdob\b"
    r"|post ?code|postal code|zip ?code"
    r"|e-?mail( address)?"
    r"|spell|spelling|letter by letter"
    r"|medicare|nhs number|health fund (number|card)|membership number|card number|reference number"
    r"|booking (number|reference)"
    r")\b",
    re.IGNORECASE,
)


def asks_for_digits(text: str) -> bool:
    """True when the agent's last sentence is a question asking for a number, a date or a spelling."""
    if not text or "?" not in text:
        return False
    # The question itself: the last sentence that ends in "?" (not "I'll text it to your mobile.").
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    questions = [s for s in sentences if s.endswith("?")]
    return bool(questions) and bool(_ASKS_FOR_DIGITS.search(questions[-1]))


class TurnTuner:
    """Framework-free (testable): `apply(opts)` is session.update_options(endpointing_opts=opts);
    `apply_stt(opts)` is the Flux engine's update_options(**opts), when the call uses Flux. `normal` may be
    a function, so a call switched to another language gets back that language's window."""

    def __init__(self, apply: Any, normal: Normal, apply_stt: Optional[Any] = None,
                 normal_stt: Optional[dict[str, Any]] = None) -> None:
        self._apply = apply
        self._normal = normal if callable(normal) else dict(normal)
        self._apply_stt = apply_stt
        self._normal_stt = dict(normal_stt or {})
        self.patient = False

    def normal(self) -> dict[str, Any]:
        return dict(self._normal() if callable(self._normal) else self._normal)

    def _set(self, opts: dict[str, Any], stt_opts: Optional[dict[str, Any]] = None) -> None:
        try:
            self._apply(dict(opts))
        except Exception:                     # noqa: BLE001 — tuning must never break a call
            logger.debug("Couldn't change endpointing", exc_info=True)
        if self._apply_stt is not None and stt_opts:
            try:
                self._apply_stt(dict(stt_opts))
            except Exception:                 # noqa: BLE001
                logger.debug("Couldn't change Flux's end of turn", exc_info=True)

    def _patient(self) -> None:
        self.patient = True
        self._set(PATIENT_ENDPOINTING, PATIENT_FLUX)

    def _back_to_normal(self) -> None:
        self.patient = False
        self._set(self.normal(), self._normal_stt)

    def on_assistant_message(self, text: str) -> None:
        if asks_for_digits(text):
            if not self.patient:
                self._patient()
        elif self.patient:                    # asked something else instead: back to normal
            self._back_to_normal()

    def on_user_message(self) -> None:
        if self.patient:
            self._back_to_normal()


def flux_engine(stt: Any) -> Optional[Any]:
    """The Deepgram Flux engine behind the session's speech-to-text (directly, or first in its fallback chain)."""
    for engine in [stt, *(getattr(stt, "_stt_instances", None) or [])][:2]:
        if engine is not None and type(engine).__name__ == "STTv2" and str(
                getattr(getattr(engine, "_opts", None), "model", "") or getattr(engine, "model", "")).startswith("flux"):
            return engine
    return None


def _text(item: Any) -> str:
    content = getattr(item, "text_content", None)
    if isinstance(content, str):
        return content
    parts = getattr(item, "content", None) or []
    return " ".join(p for p in parts if isinstance(p, str))


def attach_turn_tuning(session: Any, normal: Normal) -> Optional[TurnTuner]:
    if not hasattr(session, "update_options"):
        return None
    flux = flux_engine(getattr(session, "stt", None))
    apply_stt = normal_stt = None
    if flux is not None:
        from config import settings

        apply_stt = lambda opts: flux.update_options(**opts)          # noqa: E731
        normal_stt = {"eot_threshold": settings.VOICE_FLUX_EOT_THRESHOLD,
                      "eot_timeout_ms": settings.VOICE_FLUX_EOT_TIMEOUT_MS}
    tuner = TurnTuner(lambda opts: session.update_options(endpointing_opts=opts), normal, apply_stt, normal_stt)

    @session.on("conversation_item_added")
    def _on_item(ev: Any) -> None:
        item = ev.item
        role = getattr(item, "role", None)
        if role == "assistant":
            tuner.on_assistant_message(_text(item))
        elif role == "user":
            tuner.on_user_message()

    return tuner
