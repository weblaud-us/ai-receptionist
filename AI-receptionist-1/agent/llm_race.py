"""
The LLM fallback, started early instead of after a timeout.

LiveKit's FallbackAdapter only tries the next LLM once the first has failed, or has gone `attempt_timeout`
seconds (6 s here) without a word: a slow turn leaves the caller in silence for that long. Here the
backup starts as soon as the first model has been silent for `hedge_after` seconds (VOICE_LLM_HEDGE_AFTER_S,
1.5 s). The first model keeps going; whichever produces words or a tool call first answers the turn, and
the other is cancelled. If the first one fails outright, the backup starts at once, as before.

    started ──1.5 s, nothing yet──► backup started too ──► first with output speaks, the other is cancelled

A slow turn is not a failure: only an error or the hard timeout marks a model unavailable (and is reported to
agent/health.py through the usual `llm_availability_changed` event), so the next turn still asks the main model first.
On a turn that hedges both models are billed for the prompt; turns that answer within 1.5 s cost nothing extra.
VOICE_LLM_HEDGE_AFTER_S=0 turns this off: the plain one-after-the-other fallback.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from typing import Any, Optional

from livekit.agents import APIConnectionError
from livekit.agents import llm as lk_llm
from livekit.agents.llm.fallback_adapter import (
    DEFAULT_FALLBACK_API_CONNECT_OPTIONS,
    AvailabilityChangedEvent,
    FallbackLLMStream,
)
from livekit.agents.types import NOT_GIVEN, APIConnectOptions, NotGivenOr
from livekit.agents.utils import aio

from agent import turnclock

logger = logging.getLogger(__name__)

_END = object()          # an attempt's queue ends with this, whether it finished, failed or was cancelled


class _Attempt:
    """One model's answer to the turn, read in the background into a queue so the race can watch it."""

    def __init__(self, owner: "HedgedLLMStream", index: int) -> None:
        self.index = index
        self.llm: lk_llm.LLM = owner._fallback_adapter._llm_instances[index]
        self.started_at = asyncio.get_running_loop().time()
        self.chunks: asyncio.Queue[Any] = asyncio.Queue()
        self.decided = asyncio.Event()       # set on the first output, or when the attempt ends
        self.has_output = False
        self.finished = False
        self.error: Optional[BaseException] = None
        self.inner: Optional[lk_llm.LLMStream] = None
        self.task = asyncio.create_task(self._pump(owner), name=f"llm_race.{self.llm.label}")

    async def _pump(self, owner: "HedgedLLMStream") -> None:
        adapter = owner._fallback_adapter
        try:
            async with self.llm.chat(
                chat_ctx=owner._chat_ctx,
                tools=owner._tools,
                parallel_tool_calls=owner._parallel_tool_calls,
                tool_choice=owner._tool_choice,
                extra_kwargs=owner._extra_kwargs,
                conn_options=dataclasses.replace(
                    owner._conn_options,
                    max_retry=adapter._max_retry_per_llm,
                    timeout=adapter._attempt_timeout,
                    retry_interval=adapter._retry_interval,
                ),
            ) as inner:
                self.inner = inner
                inner._retry_on_chunk_sent = adapter._retry_on_chunk_sent
                async for chunk in inner:
                    self.chunks.put_nowait(chunk)
                    if not self.has_output and chunk.has_response():
                        self.has_output = True
                        self.decided.set()
        except asyncio.CancelledError:
            raise
        except Exception as e:        # noqa: BLE001 — kept for the race to judge, never raised from here
            self.error = e
        finally:
            self.finished = True
            self.chunks.put_nowait(_END)
            self.decided.set()

    @property
    def failed(self) -> bool:
        return self.finished and self.error is not None

    @property
    def answered(self) -> bool:
        """It produced output, or finished cleanly with none (an empty reply is still a reply)."""
        return self.has_output or (self.finished and self.error is None)

    async def cancel(self) -> None:
        await aio.cancel_and_wait(self.task)


class HedgedLLMStream(FallbackLLMStream):
    _fallback_adapter: "HedgedFallbackAdapter"

    async def _run(self) -> None:
        adapter = self._fallback_adapter
        statuses = adapter._status
        all_failed = all(not s.available for s in statuses)
        if all_failed:
            logger.error("All LLMs are marked unavailable; trying them all again")
        waiting = [i for i in adapter._llm_order() if statuses[i].available or all_failed]
        loop = asyncio.get_running_loop()
        started: list[_Attempt] = []
        reported: set[int] = set()
        winner: Optional[_Attempt] = None
        turnclock.mark("llm")                           # the turn's timeline: the model was asked (agent/turnclock.py)
        try:
            started.append(_Attempt(self, waiting.pop(0)))
            while winner is None:
                winner = next((a for a in started if a.answered), None)     # earlier = preferred on a tie
                if winner is not None:
                    break
                for a in started:
                    if a.failed and a.index not in reported:
                        reported.add(a.index)
                        logger.warning("LLM %s failed, switching to the next one: %s", a.llm.label, a.error)
                        self._mark_down(a)
                running = [a for a in started if not a.finished]
                if not running:
                    if not waiting:
                        raise APIConnectionError(
                            f"all LLMs failed ({[a.llm.label for a in started]})") from started[-1].error
                    started.append(_Attempt(self, waiting.pop(0)))
                    continue
                wake: Optional[float] = None
                if waiting and len(running) == 1 and adapter.hedge_after > 0:
                    wake = running[0].started_at + adapter.hedge_after
                    if loop.time() >= wake:
                        nxt = _Attempt(self, waiting.pop(0))
                        adapter.hedges += 1
                        logger.info("LLM %s silent for %.1f s; starting %s alongside it",
                                    running[0].llm.label, adapter.hedge_after, nxt.llm.label)
                        started.append(nxt)
                        continue
                await _wait_any(running, None if wake is None else max(0.0, wake - loop.time()))

            turnclock.mark("word", model=getattr(winner.llm, "model", None) or winner.llm.label,
                           hedged=len(started) > 1)
            for a in started:
                if a is not winner and not a.finished:
                    await a.cancel()                    # the slower model: not a failure, just not needed
            if winner.index != started[0].index and not started[0].failed:
                adapter.backup_wins += 1
                logger.info("LLM %s answered before %s", winner.llm.label, started[0].llm.label)
            self._current_stream = winner.inner
            adapter._active_instance = winner.llm

            while (item := await winner.chunks.get()) is not _END:
                self._event_ch.send_nowait(item)
            if winner.error is not None:                 # failed after it had started talking: as the stock adapter
                logger.error("LLM %s failed mid-reply: %s", winner.llm.label, winner.error)
                self._mark_down(winner)
                raise winner.error
            status = statuses[winner.index]
            adapter._attempt_id += 1
            status.selection_id = adapter._attempt_id
        finally:
            for a in started:
                if not a.finished:
                    await a.cancel()

    def _mark_down(self, attempt: _Attempt) -> None:
        status = self._fallback_adapter._status[attempt.index]
        status.selection_id = 0
        if status.available:
            status.available = False
            self._fallback_adapter.emit("llm_availability_changed",
                                        AvailabilityChangedEvent(llm=attempt.llm, available=False))
        self._try_recovery(attempt.llm)


async def _wait_any(attempts: list[_Attempt], timeout: Optional[float]) -> None:
    waiters = [asyncio.ensure_future(a.decided.wait()) for a in attempts]
    try:
        await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for w in waiters:
            w.cancel()


class HedgedFallbackAdapter(lk_llm.FallbackAdapter):
    """LiveKit's LLM FallbackAdapter, but the next model starts after `hedge_after` seconds of silence instead of
    waiting for the first to fail. `hedges` / `backup_wins` count, per adapter (one per call), how often that
    happened and how often the backup was the one that answered."""

    def __init__(self, llm: list[lk_llm.LLM], *, hedge_after: float, attempt_timeout: float) -> None:
        super().__init__(llm, attempt_timeout=attempt_timeout)
        self.hedge_after = hedge_after
        self.hedges = 0
        self.backup_wins = 0

    def chat(
        self,
        *,
        chat_ctx: lk_llm.ChatContext,
        tools: Optional[list[lk_llm.Tool]] = None,
        conn_options: APIConnectOptions = DEFAULT_FALLBACK_API_CONNECT_OPTIONS,
        parallel_tool_calls: NotGivenOr[bool] = NOT_GIVEN,
        tool_choice: NotGivenOr[lk_llm.ToolChoice] = NOT_GIVEN,
        extra_kwargs: NotGivenOr[dict[str, Any]] = NOT_GIVEN,
    ) -> lk_llm.LLMStream:
        return HedgedLLMStream(
            llm=self,
            conn_options=conn_options,
            chat_ctx=chat_ctx,
            tools=tools or [],
            parallel_tool_calls=parallel_tool_calls,
            tool_choice=tool_choice,
            extra_kwargs=extra_kwargs,
        )
