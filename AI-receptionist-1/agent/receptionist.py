"""
The receptionist Agent (Roadmap Tasks 1.5–1.7).

- Greeting: played from the pre-rendered cache (agent/greeting.py), interruptible, added to the
  chat context so the model knows it already greeted. Not cached yet: one synthesis request, played as it
  arrives and cached. The landing demo's browser may have played it already (instant opening): then it is
  only noted in the conversation and the transcript.
- Speech clean-up: tts_node strips symbols/URLs from the LLM stream before TTS.
- Voice-only tools: end_call, transfer_to_human and switch_language need the LiveKit call itself. All
  business tools come from core.tools.registry via agent/tools.py.
- Languages (owner, 2026-11-30): switch_language hands the call to a ReceptionistAgent in that language,
  with its own speech-to-text, voice and turn detection (core/languages.py); "English" switches back.
- Hearing the language (2026-12-02): for the first turns a copy of the caller's speech goes to
  agent/language_spot.py in the background; on a clear non-English result `offer_language` hands the call
  to that language's agent, which first asks whether to carry on in it, and reads the answer with the same
  model (so "No, English please" is understood too).
- A turn that is only "so…" / "um…" gets no reply: the caller is still finding their words.
- Silence: "are you still there?", then a polite goodbye if the line stays quiet.
- Time limit: the practice's max_call_minutes, with a wrap-up a minute before (CallTimeLimit).
- Keypad: on phone calls the caller can type a number or date of birth (agent/keypad.py, keypad_entry).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from typing import Any, AsyncIterable, Optional

from livekit import api, rtc
from livekit.agents import Agent, ModelSettings, RunContext, StopResponse, function_tool, get_job_context
from livekit.agents import llm as lk_llm

from agent import greeting, language_spot
from agent.persistence import note_said
from agent import transfer as warm
from agent.fillers import speaks_english
from agent.keypad import Keypad, keypad_tool
from agent.prompt import build_voice_prompt
from agent.session_factory import build_stt, build_tts, spoken_voice, turn_handling
from agent.speech import HesitationLimiter, clean_stream, honesty_counter, pronouncer
from agent.state import CallState
from agent.tools import shared_tools
from config import settings
from core import demo_greeting, languages
from core.phone import mask_phone
from core.services.web_demo import is_demo_tenant
from core.tools.hotel import run_in_background

logger = logging.getLogger(__name__)

SILENCE_GOODBYE_AFTER_S = 8.0
HISTORY_WAIT_S = 1.0          # the caller's first reply waits at most this long for their history

# The caller clearly wants to go. English only; other languages rely on the "you asked, they answered" check.
_CLOSERS = re.compile(r"\b(bye|goodbye|cheerio|ta-ra|that'?s all|that'?s it|that'?s everything|nothing else|"
                      # speech-to-text punctuates "No. Thank you." / "No, thanks."
                      r"no[\s,.!-]*thanks|no[\s,.!-]*thank you|all good|all sorted|i'?m done|i'?m good)\b", re.I)
END_CALL_TOO_SOON = "Don't hang up yet. Ask if there's anything else you can help with, and wait for their answer."

# A turn made only of these is someone finding their words ("So…", "Um, and…"): wait, don't answer.
_FILLER_WORDS = frozenset({"so", "um", "umm", "uh", "uhh", "uhm", "er", "erm", "hmm", "hm", "mm", "and", "but",
                           "well", "like", "okay", "ok", "right", "yeah"})
_TRAILING_FILLERS = frozenset({"so", "um", "umm", "uh", "uhh", "uhm", "er", "erm", "hmm", "hm", "mm", "and", "but",
                               "well", "like"})
FILLER_NUDGE_AFTER_S = 4.0
FILLER_NUDGE = ("The caller started to say something and stopped. Invite them to go on in two or three warm "
                "words, like \"Go ahead\" or \"Sorry, go on\". Nothing else.")


def is_filler_only(text: str) -> bool:
    """True for "So…", "Um", "Okay so", "And um": the caller paused mid-thought. "Okay." alone is an answer,
    and "So?" a question, so neither counts."""
    text = (text or "").strip()
    if not text or text.endswith("?"):
        return False
    words = re.findall(r"[a-z']+", text.lower())
    return 0 < len(words) <= 3 and all(w in _FILLER_WORDS for w in words) and words[-1] in _TRAILING_FILLERS


def _switch_prompt(lang: languages.Language) -> str:
    """Added to the instructions of a call switched to `lang`."""
    return (f"# Language now: {lang.name}\nThe caller chose {lang.name} ({lang.native}). From now on speak only "
            f"{lang.name}: simple, warm and polite, the way a local receptionist would. Keep the practice's name "
            "and people's names as they are, and say dates, times and prices clearly. All the rules above still "
            "apply in this language: in particular, never name a medicine, a dose or a diagnosis; say the dentist "
            "will advise them. If they want English again, call switch_language with English.")


VERIFY_WAIT_S = 4.0     # the reply to "carry on in Bengali?" waits this long for the language check's words


def offer_instructions(lang: Optional[languages.Language]) -> str:
    """What the agent says first after the call was handed to the language it heard."""
    name = lang.name if lang else "their language"
    native = f" ({lang.native})" if lang else ""
    return (f"The caller seems to be speaking {name}{native}; their words are in the conversation. In {name}, "
            f"in one short sentence, ask whether they would like to carry on in {name}. If they say yes, carry "
            f"on helping in {name} from where you were. If they'd rather speak English, or they answer in English, "
            "call switch_language with English. Don't greet them again.")


def _messages(chat_ctx: Any) -> list[Any]:
    return [i for i in getattr(chat_ctx, "items", []) if getattr(i, "type", None) == "message"]


def _latest_caller_message(chat_ctx: Any) -> tuple[Optional[Any], Optional[Any]]:
    """The caller's latest message, and the assistant message just before it."""
    msgs = _messages(chat_ctx)
    for i in range(len(msgs) - 1, -1, -1):
        if msgs[i].role == "user" and (msgs[i].text_content or "").strip():
            before = next((m for m in reversed(msgs[:i]) if m.role == "assistant"), None)
            return msgs[i], before
    return None, None


def caller_ready_to_end(chat_ctx: Any) -> bool:
    """True when hanging up now wouldn't cut the caller off: they said goodbye, or they just answered
    a question from us (normally "anything else?"). Only messages up to the caller's latest one are
    read, so it doesn't matter whether this turn's goodbye is in the chat yet."""
    caller, before = _latest_caller_message(chat_ctx)
    if caller is None:
        return False
    if _CLOSERS.search((caller.text_content or "").replace("’", "'")):
        return True
    asked = (before.text_content or "").rstrip() if before is not None else ""
    return asked.endswith(("?", "؟"))


def end_call_check(state: CallState, chat_ctx: Any) -> Optional[str]:
    """None = go ahead and hang up. Otherwise the text for the model: ask before hanging up. Pushes back
    once per caller message, so once the caller has spoken again the call can always end."""
    if caller_ready_to_end(chat_ctx):
        return None
    caller, _ = _latest_caller_message(chat_ctx)
    caller_id = getattr(caller, "id", None) or ""
    if state.end_call_deferred_at is not None and state.end_call_deferred_at != caller_id:
        return None                    # we already pushed back and they've answered since
    state.end_call_deferred_at = caller_id
    logger.info("Call %s: end_call before the caller was done; asking first", state.call_id)
    return END_CALL_TOO_SOON


def _sip_participant(room: rtc.Room) -> Optional[rtc.RemoteParticipant]:
    return next((p for p in room.remote_participants.values()
                 if p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP), None)


async def hang_up(reason: str) -> None:
    """End the call for everyone. Deleting the room disconnects the SIP leg too."""
    job = get_job_context(required=False)
    if job is None:
        return
    try:
        await job.api.room.delete_room(api.DeleteRoomRequest(room=job.room.name))
    except Exception:
        logger.warning("delete_room failed (%s); shutting the job down", reason, exc_info=True)
        job.shutdown(reason=reason)


class ReceptionistAgent(Agent):
    """The receptionist for one call. `language` (a code from core/languages.py) builds it for a call switched
    to that language: its own speech-to-text, voice and turn detection, and a prompt that says so. `resumed`:
    it takes over a call already under way (switch_language), so it doesn't greet again."""

    def __init__(self, state: CallState, *, language: str = "", chat_ctx: Optional[lk_llm.ChatContext] = None,
                 resumed: bool = False, vad: Any = None, offer: bool = False) -> None:
        self.state = state
        self.language = "" if languages.is_english(language) else language
        extra: dict[str, Any] = {}
        if chat_ctx is not None:
            extra["chat_ctx"] = chat_ctx
        if self.language:
            p = state.profile
            extra.update(stt=build_stt(p, vad, language=self.language),
                         tts=build_tts(p, language=self.language),
                         turn_handling=turn_handling(p, getattr(state, "channel", "phone"), language=self.language))
        tools = shared_tools(state.profile)
        if getattr(state, "channel", "phone") == "phone":
            tools = [*tools, keypad_tool(state)]          # browser calls have no keypad
        super().__init__(instructions=self._prompt(), tools=tools, **extra)
        self.resumed = resumed
        self.offer = offer            # handed over because the caller was heard speaking this language: ask first
        self.browser_greeting = False # the landing demo's browser already played the greeting (agent/worker.py)
        self.history_task: Optional[asyncio.Future[Any]] = None   # caller lookup, started by the worker
        self._waited_for_history = resumed                        # a resumed call already has its history
        self._say_as = pronouncer(state.profile.tenant.agent.pronunciations)   # "say it like this"
        self._hesitations = HesitationLimiter()                                # an "um" now and then, not every reply
        self._user_turns = 0
        self._nudge: Optional[asyncio.TimerHandle] = None

    def _prompt(self) -> str:
        prompt = build_voice_prompt(self.state.profile, caller_phone=self.state.caller_phone, contact=self.state.contact)
        lang = languages.find(self.language) if self.language else None
        return f"{prompt}\n\n{_switch_prompt(lang)}" if lang else prompt

    # ── Greeting ────────────────────────────────────────────────────────

    async def on_enter(self) -> None:
        if self.resumed and self.offer:           # heard, not asked for: check before carrying on in it
            self.session.generate_reply(instructions=offer_instructions(languages.find(self.language)))
            return
        if self.resumed:                          # switch_language: carry on in the new language, no greeting
            name = languages.display_name(self.language or "en")
            self.session.generate_reply(instructions=(
                f"Say, in {name}, in one short sentence, that you can carry on in {name}; then continue helping "
                "from where you were. Don't greet them again."))
            return
        text = self.state.profile.greeting_for(self.state.started_at)
        if self.browser_greeting:
            await self._note_greeting(text)
            return
        tts = self.session.tts
        if tts is None:
            if isinstance(self.session.llm, lk_llm.RealtimeModel):  # speech-to-speech: model speaks it
                self.session.generate_reply(instructions=f"Greet the caller with exactly: {text}")
            else:                                                   # text-only sessions (evals)
                self.session.say(text, add_to_chat_ctx=True)
            return
        spoken = self._say_as(text)               # the practice's pronunciations, also in the cached audio
        key = greeting.cache_key(spoken, tts, spoken_voice(self.state.profile))
        cached = await greeting.aload(key) or await greeting.load_shared(key)
        tenant_id = self.state.profile.business_id
        demo = is_demo_tenant(tenant_id)

        async def remember_for_demo() -> None:   # the landing page plays this greeting itself (core/demo_greeting.py)
            if demo:
                await demo_greeting.remember(tenant_id, key, text)

        if cached is not None:
            self.session.say(text, audio=greeting.frames(cached), allow_interruptions=True)
            run_in_background(remember_for_demo())
        else:
            # Not cached yet (new words or a new voice): one request, played as it arrives, cached for the next
            # call. Not cached if the backup voice spoke it.
            fallbacks = self.state.fallbacks.get("tts", 0)
            self.session.say(text, audio=greeting.tee(
                key, spoken, tts, keep=lambda: self.state.fallbacks.get("tts", 0) == fallbacks,
                on_stored=remember_for_demo), allow_interruptions=True)

    async def _note_greeting(self, text: str) -> None:
        """The visitor's browser played the greeting (the landing demo's instant opening): it goes into the
        conversation, so the model knows it greeted, and into the transcript, but isn't spoken again."""
        chat_ctx = self.chat_ctx.copy()
        chat_ctx.add_message(role="assistant", content=text)
        await self.update_chat_ctx(chat_ctx)
        note_said(self.state, "assistant", text)
        self.state.browser_greeting = True

    async def refresh_instructions(self) -> None:
        """Rebuild the prompt once caller history has loaded (only the tail changes)."""
        await self.update_instructions(self._prompt())

    def _cancel_nudge(self) -> None:
        if self._nudge is not None:
            self._nudge.cancel()
            self._nudge = None

    def _nudge_if_still_quiet(self, turn: int) -> None:
        """A few seconds after "So…" with nothing more: invite them to go on, like a person would."""
        self._nudge = None
        session = self.session
        if (self._user_turns != turn or getattr(session, "agent_state", "") != "listening"
                or getattr(session, "user_state", "") == "speaking"):
            return
        session.generate_reply(instructions=FILLER_NUDGE)

    async def on_user_turn_completed(self, turn_ctx: lk_llm.ChatContext, new_message: lk_llm.ChatMessage) -> None:
        """A turn that is only "So…" / "um" gets no reply (they're finding their words), and a nudge if they
        stay quiet. The caller's first reply waits up to HISTORY_WAIT_S for their history, so the answer can
        already use it. The reply works on a copy of the chat made before this hook runs, so the
        new instructions go into that copy too."""
        self._user_turns += 1
        self._cancel_nudge()
        await self._check_language(new_message)
        if speaks_english(self.state) and is_filler_only(new_message.text_content or ""):
            turn = self._user_turns
            with contextlib.suppress(RuntimeError):
                self._nudge = asyncio.get_running_loop().call_later(
                    FILLER_NUDGE_AFTER_S, self._nudge_if_still_quiet, turn)
            raise StopResponse()
        task = self.history_task
        if self._waited_for_history or task is None:
            return
        self._waited_for_history = True
        if not task.done():
            with contextlib.suppress(Exception):      # timeout, or the lookup failed: carry on without it
                await asyncio.wait_for(asyncio.shield(task), HISTORY_WAIT_S)
            if not task.done():           # still loading: it reaches the prompt from the next turn
                return
        if self.state.contact:
            from livekit.agents.voice.generation import update_instructions

            update_instructions(turn_ctx, instructions=self.instructions, add_if_missing=True)

    # ── Hearing the caller's language ───────────────────────────────────

    def stt_node(self, audio: AsyncIterable[rtc.AudioFrame], model_settings: ModelSettings) -> Any:
        spotter = self.state.spotter
        if spotter is None or not spotter.listening:
            return Agent.default.stt_node(self, audio, model_settings)
        return Agent.default.stt_node(self, self._copy_caller_audio(audio, spotter), model_settings)

    async def _copy_caller_audio(self, audio: AsyncIterable[rtc.AudioFrame], spotter: Any) -> AsyncIterable[rtc.AudioFrame]:
        """The frames go on to speech-to-text unchanged; while the spotter listens it gets a copy of those
        that are the caller's (not while the agent itself is talking, unless the caller talks over it)."""
        async for frame in audio:
            if spotter.listening:
                try:
                    session = self.session
                    if (getattr(session, "agent_state", "") != "speaking"
                            or getattr(session, "user_state", "") == "speaking"):
                        spotter.feed(frame)
                except Exception:       # noqa: BLE001 — a copy must never cost the caller their words
                    logger.debug("Language spotter: frame skipped", exc_info=True)
            yield frame

    async def _check_language(self, new_message: lk_llm.ChatMessage) -> None:
        """Send this turn's audio to the language check. In the turn after we asked "carry on in Bengali?",
        wait for it and use its words: speech-to-text may be listening in the wrong language."""
        spotter = self.state.spotter
        if spotter is None or not spotter.listening:
            return
        verifying = spotter.mode == "verify"
        task = spotter.end_turn()
        if task is None:
            return
        if not verifying:
            task.add_done_callback(lambda t, m=new_message: self._on_heard(t, m))
            return
        with contextlib.suppress(Exception):
            heard = await asyncio.wait_for(asyncio.shield(task), VERIFY_WAIT_S)
            if heard is not None and heard.text:
                logger.info("Call %s: reply to the language question read as %s", self.state.call_id, heard.language)
                new_message.content = [heard.text]

    def _on_heard(self, task: "asyncio.Future[Any]", message: lk_llm.ChatMessage) -> None:
        if task.cancelled() or task.exception() is not None:
            return
        heard = task.result()
        lang = language_spot.decide(heard)
        if lang is None:
            return
        try:
            self.offer_language(lang, heard.text, message)
        except Exception:               # noqa: BLE001 — the call carries on in English
            logger.warning("Call %s: couldn't offer %s", self.state.call_id, lang.code, exc_info=True)

    def offer_language(self, lang: languages.Language, said: str, message: Optional[lk_llm.ChatMessage] = None,
                       *, session: Any = None) -> Optional["ReceptionistAgent"]:
        """The caller was heard speaking `lang`: hand the call to that language's agent, which asks before
        carrying on. What they said goes into the conversation in their words, in place of the English
        speech-to-text's guess. None = nothing done (already switched or offered, a tool is running…)."""
        state, spotter = self.state, self.state.spotter
        if spotter is None or spotter.offered or state.language or state.tool_running:
            return None
        session = session or self.session
        if getattr(session, "current_agent", self) is not self:
            return None
        chat_ctx = self.chat_ctx.copy(exclude_instructions=True)
        if message is not None and said:
            for item in chat_ctx.items:
                if isinstance(item, lk_llm.ChatMessage) and item.id == message.id:
                    item.content = [said]
        agent = self.switch_to(lang.name, vad=getattr(session, "vad", None), chat_ctx=chat_ctx, offer=True)
        if not isinstance(agent, ReceptionistAgent):
            return None
        spotter.offer(lang.code)
        state.language_spotted = lang.code
        logger.info("Call %s: caller heard speaking %s, asking in it", state.call_id, lang.code)
        with contextlib.suppress(Exception):
            session.interrupt()
        session.update_agent(agent)
        return agent

    # ── Speech clean-up ─────────────────────────────────────────────────

    def tts_node(self, text: AsyncIterable[str], model_settings: ModelSettings) -> Any:
        return Agent.default.tts_node(
            self, clean_stream(text, on_guard=self._guard_hit, on_honesty=honesty_counter(self.state), say_as=self._say_as,
                               hesitations=self._hesitations, english=languages.is_english(self.state.speaking_language)),
            model_settings)

    def _guard_hit(self, matched: str) -> None:
        self.state.clinical_guard_hits += 1

    # ── Voice-only tools ────────────────────────────────────────────────

    @function_tool()
    async def end_call(self, context: RunContext) -> Optional[str]:
        """End the phone call. Use only after the caller has said they need nothing else and you've said goodbye."""
        too_soon = end_call_check(self.state, self.chat_ctx)
        if too_soon:
            return too_soon
        self.state.set_outcome("completed")
        self.state.ended_reason = "agent_hangup"
        await context.wait_for_playout()  # let the goodbye finish
        if get_job_context(required=False) is None:
            context.session.shutdown()     # text-only test runs
            return None
        await hang_up("agent_hangup")
        return None

    @function_tool()
    async def switch_language(self, context: RunContext, language: str) -> Any:
        """Carry on the call in another language. Use it when the caller asks for a language ("Do you speak
        Bengali?"), or speaks one and isn't comfortable in English. Use "English" to switch back.

        Args:
            language: The language's English name, e.g. "Bengali", "Mandarin", "Arabic", "Vietnamese", "English".
        """
        if self.state.spotter is not None:
            self.state.spotter.stop()           # the caller chose: no more listening in
        return self.switch_to(language, vad=getattr(context.session, "vad", None))

    def switch_to(self, language: str, *, vad: Any = None, chat_ctx: Optional[lk_llm.ChatContext] = None,
                  offer: bool = False) -> Any:
        """The new agent to hand the call to, or what to tell the model when there's no switch (framework-free)."""
        wanted = " ".join(str(language or "").split())[:40] or "that language"
        if not settings.VOICE_LANGUAGE_SWITCH:
            return (f"You can only speak English on this line. Say so kindly in simple English, and offer to take a "
                    f"message noting they speak {wanted}, so the team can call back with an interpreter.")
        lang = languages.find(wanted)
        if lang is None:
            return (f"You can't speak {wanted}. Say so kindly in simple English, help in simple English if they can "
                    f"follow, or offer to take a message noting they speak {wanted}, so the team can call back with "
                    "an interpreter.")
        current = self.state.speaking_language
        if lang.code == current or (languages.is_english(lang.code) and languages.is_english(current)):
            return f"The call is already in {lang.name}. Carry on in {lang.name}."
        try:
            agent = ReceptionistAgent(self.state, language=lang.code,
                                      chat_ctx=chat_ctx or self.chat_ctx.copy(exclude_instructions=True),
                                      resumed=True, vad=vad, offer=offer)
        except Exception:
            logger.warning("Call %s: couldn't switch to %s", self.state.call_id, lang.code, exc_info=True)
            return (f"Your voice can't speak {lang.name} right now. Say so kindly in simple English and offer to take "
                    f"a message noting they speak {lang.name}, so the team can call back.")
        if not self.state.languages:
            self.state.languages.append(current)
        self.state.languages.append(lang.code)
        self.state.language = lang.code
        logger.info("Call %s switched to %s", self.state.call_id, lang.code)
        return agent

    @function_tool()
    async def transfer_to_human(self, context: RunContext, reason: str) -> str:
        """Transfer the caller to a staff member. Use when they ask for a person, are upset, or need
        something you cannot do. Before calling this, tell the caller you are connecting them.

        Args:
            reason: One short sentence for the staff member about what the caller needs.
        """
        profile = self.state.profile
        if not profile.transfer_open():
            return "No one is available to take the call right now. Apologise and offer to take a message."
        job = get_job_context(required=False)
        sip = _sip_participant(job.room) if job else None
        if job is None or sip is None:
            return "Transfers only work on phone calls. Offer to take a message instead."

        await context.wait_for_playout()  # "connecting you now" finishes first
        logger.info("Transferring call %s to %s (%s)", self.state.call_id,
                    mask_phone(profile.transfer_number), reason[:120])
        if warm.warm_enabled(profile.tenant.transfer.warm):
            return await self._warm_transfer(context, sip, reason)
        try:
            await job.api.sip.transfer_sip_participant(api.TransferSIPParticipantRequest(
                room_name=job.room.name,
                participant_identity=sip.identity,
                transfer_to=f"tel:{profile.transfer_number}",
                play_dialtone=False,
            ))
        except Exception:
            logger.warning("SIP transfer failed for call %s", self.state.call_id, exc_info=True)
            self.state.transfer = "failed"
            return "The transfer failed. Apologise and offer to take a message instead."
        self.state.transfer = "ok"
        self.state.set_outcome("transferred", override=True)
        self.state.ended_reason = "transferred"
        return "Transferred. The call has left you; say nothing more."


    async def _warm_transfer(self, context: RunContext, sip: rtc.RemoteParticipant, reason: str) -> str:
        """Ring the practice, brief the staff member while the caller is on hold, then join them."""
        from livekit.agents.beta.workflows import WarmTransferTask, WorkflowInstructions
        from livekit.agents.types import NOT_GIVEN

        profile = self.state.profile
        clinic_line = str((sip.attributes or {}).get("sip.trunkPhoneNumber") or "")   # staff see the practice line
        try:
            await WarmTransferTask(
                sip_call_to=profile.transfer_number,
                sip_trunk_id=settings.LIVEKIT_SIP_OUTBOUND_TRUNK_ID,
                ringing_timeout=warm.RINGING_TIMEOUT_S,
                chat_ctx=self.chat_ctx,
                instructions=WorkflowInstructions(extra=warm.brief_instructions(
                    agent_name=profile.agent_name, business=profile.business_name, reason=reason[:300],
                    emergency="triage_dental_emergency" in self.state.tools_used)),
                sip_number=clinic_line or NOT_GIVEN,
            )
        except Exception as e:            # ToolError: no answer, declined, voicemail, or dialling failed
            logger.info("Warm transfer for call %s didn't connect: %s", self.state.call_id, e)
            self.state.transfer = "failed"
            return warm.NO_ANSWER
        self.state.transfer = "ok"
        self.state.set_outcome("transferred", override=True)
        self.state.ended_reason = "transferred"
        # The staff member is now in this room with the caller. Closing our session would delete
        # the room (and the call), so stay, but deaf and silent. The room closes when either leaves.
        context.session.input.set_audio_enabled(False)
        context.session.output.set_audio_enabled(False)
        return warm.CONNECTED


class UnassignedNumberAgent(Agent):
    """A call to a number no tenant owns (Task 2.4): one neutral sentence, then hang up."""

    def __init__(self, state: CallState) -> None:
        super().__init__(instructions="Say nothing.", tools=[])
        self.state = state

    async def on_enter(self) -> None:
        self.state.set_outcome("unassigned", override=True)
        self.state.ended_reason = "unassigned_number"
        handle = self.session.say(self.state.profile.greeting_text, allow_interruptions=False)
        await handle.wait_for_playout()
        if get_job_context(required=False) is None:
            self.session.shutdown()
            return
        await hang_up("unassigned_number")


BUSY_MESSAGE = "Thanks for calling {name}. All of our lines are busy right now. Please call back in a few minutes."
BUSY_TRANSFER_MESSAGE = "Thanks for calling {name}. All of our lines are busy, so I'm connecting you to the team now."


class BusyLineAgent(Agent):
    """
    The business is already at its concurrent-call limit (Task 3.6). No LLM turn: connect the
    caller to the staff line when one is open, otherwise one polite sentence and hang up.
    """

    outcome = "busy"
    reason = "concurrency_limit"
    message = BUSY_MESSAGE
    transfer_message = BUSY_TRANSFER_MESSAGE

    def __init__(self, state: CallState) -> None:
        super().__init__(instructions="Say nothing.", tools=[])
        self.state = state

    async def on_enter(self) -> None:
        profile = self.state.profile
        self.state.set_outcome(self.outcome, override=True)
        self.state.ended_reason = self.reason
        job = get_job_context(required=False)
        sip = _sip_participant(job.room) if job else None
        if job is not None and sip is not None and profile.transfer_open():
            handle = self.session.say(self.transfer_message.format(name=profile.tenant.name),
                                      allow_interruptions=False)
            await handle.wait_for_playout()
            try:
                await job.api.sip.transfer_sip_participant(api.TransferSIPParticipantRequest(
                    room_name=job.room.name, participant_identity=sip.identity,
                    transfer_to=f"tel:{profile.transfer_number}", play_dialtone=False))
                self.state.transfer = "ok"
                self.state.ended_reason = "transferred"
                return
            except Exception:
                self.state.transfer = "failed"
                logger.warning("Busy-line transfer failed for call %s", self.state.call_id, exc_info=True)
        handle = self.session.say(self.message.format(name=profile.tenant.name), allow_interruptions=False)
        await handle.wait_for_playout()
        if job is None:
            self.session.shutdown()
            return
        await hang_up(self.reason)


UNAVAILABLE_MESSAGE = ("Thanks for calling {name}. We can't take your call right now. "
                       "Please call back a little later. Goodbye.")
UNAVAILABLE_TRANSFER_MESSAGE = "Thanks for calling {name}. I'm connecting you to the team now."


class ServiceUnavailableAgent(BusyLineAgent):
    """
    The business is suspended, cancelled (inside its grace period) or over a hard minute cap (Phase 5).
    Never silence: forward to the staff line when it is open, otherwise one neutral sentence. The
    caller is never told why — billing is between us and the business.
    """

    outcome = "unavailable"
    message = UNAVAILABLE_MESSAGE
    transfer_message = UNAVAILABLE_TRANSFER_MESSAGE

    def __init__(self, state: CallState, reason: str = "suspended") -> None:
        super().__init__(state)
        self.reason = f"billing_{reason}"


PERSON_KEYS = frozenset({"0"})
PERSON_KEY_INSTRUCTIONS = ("The caller pressed 0 on their keypad to reach a person. Say you'll connect them and "
                           "call transfer_to_human now. If no one is available, offer to take a message.")


def wants_person(digit: str) -> bool:
    return (digit or "").strip() in PERSON_KEYS


class DtmfWatcher:
    """
    ⚖ Roadmap §11.2 "don't trap callers": pressing 0 always leads to a person or a message, even if
    the model never heard the request. Keypresses arrive from the SIP leg as DTMF events.
    ⚠ VERIFY on the first real SIP call that the trunk passes DTMF (RFC 2833) through to LiveKit.
    """

    def __init__(self, room: rtc.Room, session: Any, state: CallState) -> None:
        self.session = session
        self.state = state
        self._handled = False
        state.keypad = Keypad()                   # keypad_entry: while it's open, every key is a digit

        @room.on("sip_dtmf_received")
        def _on_dtmf(ev: Any) -> None:
            self.on_digit(getattr(ev, "digit", "") or "")

    def on_digit(self, digit: str) -> bool:
        keypad = getattr(self.state, "keypad", None)
        if keypad is not None and keypad.on_key(digit):   # typing a number: a 0 is a digit, not "a person"
            return False
        if not wants_person(digit) or self._handled or self.state.transfer == "ok":
            return False
        self._handled = True                  # one press is enough; repeated presses don't stack replies
        logger.info("Call %s: caller pressed %s for a person", self.state.call_id, digit)
        self.session.interrupt()
        self.session.generate_reply(instructions=PERSON_KEY_INSTRUCTIONS)
        return True


class SilenceWatcher:
    """
    Roadmap Task 1.6.d. AgentSession marks the user "away" after VOICE_USER_AWAY_TIMEOUT seconds
    of silence on both sides. First we ask if they're still there; if the line stays quiet for
    another SILENCE_GOODBYE_AFTER_S seconds, we say goodbye and hang up.
    """

    def __init__(self, session: Any, state: CallState) -> None:
        self.session = session
        self.state = state
        self._task: Optional[asyncio.Task[None]] = None

        @session.on("user_state_changed")
        def _on_user_state(ev: Any) -> None:
            if ev.new_state == "away":
                if self._task is None or self._task.done():
                    self._task = asyncio.create_task(self._handle())
            elif self._task and not self._task.done():
                self._task.cancel()

    async def _handle(self) -> None:
        if self.state.transfer == "ok":   # a person has the call now; the assistant is muted on purpose
            return
        keypad = getattr(self.state, "keypad", None)
        if keypad is not None and keypad.active:   # quiet because they're typing a number
            return
        with contextlib.suppress(asyncio.CancelledError):
            handle = self.session.generate_reply(
                instructions="The caller has gone quiet. Briefly ask if they're still there.")
            await handle.wait_for_playout()
            await asyncio.sleep(SILENCE_GOODBYE_AFTER_S)
            if self.session.user_state != "away":
                return
            self.state.ended_reason = "silence"
            goodbye = self.session.say("I'll let you go for now. Please call back any time. Goodbye!",
                                       allow_interruptions=False)
            await goodbye.wait_for_playout()
            await hang_up("silence")


CALL_LIMIT_WRAP_UP_BEFORE_S = 60.0   # the wrap-up starts a minute before the practice's limit
CALL_LIMIT_GOODBYE_TIMEOUT_S = 15.0  # the goodbye may not hold the line open longer than this
CALL_LIMIT_WRAP_UP = ("This call is close to its time limit. Finish what you are doing now. If something is still "
                      "open, offer to take a message so the team can call them back. Don't mention a time limit.")
CALL_LIMIT_GOODBYE = ("This call has to end now. In one short sentence, thank the caller, say the team will follow up "
                      "on anything still open, and say goodbye. Don't ask a question.")


class CallTimeLimit:
    """
    The practice's `max_call_minutes` (default 15), enforced: a minute before it, the agent is told to wrap up
    (offer a message for anything still open); at the limit it says goodbye in the call's language and hangs up.
    Without it a caller left on hold music, or a prank call, keeps a line and a worker busy indefinitely.
    A call already handed to a person is never cut off.
    """

    def __init__(self, session: Any, state: CallState, max_seconds: float) -> None:
        self.session = session
        self.state = state
        loop = asyncio.get_running_loop()
        self._handles = [
            loop.call_later(max(max_seconds - CALL_LIMIT_WRAP_UP_BEFORE_S, max_seconds / 2), self._wrap_up),
            loop.call_later(max_seconds, lambda: asyncio.ensure_future(self._end())),
        ]

    def cancel(self) -> None:
        for handle in self._handles:
            handle.cancel()

    def _with_a_person(self) -> bool:
        return self.state.transfer == "ok"

    def _wrap_up(self) -> None:
        if self._with_a_person():
            return
        try:
            self.session.generate_reply(instructions=CALL_LIMIT_WRAP_UP)
        except Exception:
            logger.debug("Time-limit wrap-up failed", exc_info=True)

    async def _end(self) -> None:
        if self._with_a_person():
            return
        logger.info("Call %s reached its %d-minute limit; ending it", self.state.call_id,
                    self.state.profile.tenant.agent.max_call_minutes)
        self.state.ended_reason = "time_limit"
        try:
            goodbye = self.session.generate_reply(instructions=CALL_LIMIT_GOODBYE, allow_interruptions=False)
            await asyncio.wait_for(goodbye.wait_for_playout(), CALL_LIMIT_GOODBYE_TIMEOUT_S)
        except Exception:
            logger.warning("Call %s: time-limit goodbye failed; hanging up anyway", self.state.call_id, exc_info=True)
        await hang_up("time_limit")
