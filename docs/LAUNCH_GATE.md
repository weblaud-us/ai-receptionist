# Launch gate: does the agent sound like a person?

Before LaudLine answers a paying practice's phone, it passes these checks, in this order. The goal (owner,
2026-11-29): callers feel they're talking to a person. No agent can promise that nobody ever notices, so the
gate measures it. The one line kept by design: asked sincerely, the agent says it's an AI, and it never claims
to be a person (and it says so up front where the law requires: `core/compliance/ai_disclosure.py`).

## 1. Pick the voices (by ear)

1. `cd AI-receptionist-1 && uv run python -m scripts.voice_bakeoff` and open the `index.html` it prints.
   Judge by the **phone** column (8 kHz, what callers hear).
2. Set `CARTESIA_VOICE_ID_AU` and `CARTESIA_VOICE_ID_GB` in each region's env
   (`deploy/regions/*.env.example` shows where), then re-render the landing sample calls
   (`uv run python -m scripts.render_sample_calls`).
3. `uv run python -m scripts.voice_bakeoff --fillers --no-aura`: listen to every "hmm", "mm-hmm" and "okay"
   in both voices. Remove any that sound wrong from `agent/humanize.py` (`THINKING`, `BACKCHANNEL_*`).
4. For each pilot practice, add the names the voice says wrong under **Assistant → Say it like this**
   (dentists, suburb, street, treatments).

## 2. Automated checks (all must pass)

| Check | How | Pass |
|---|---|---|
| Unit tests, lint, types | `make test` (Linux) | green |
| Conversation evals, both LLMs | `RUN_EVALS=1 … pytest tests/evals -rs` (also nightly: `.github/workflows/evals-nightly.yml`) | 100 % |
| No chatbot phrases | the `seed_dental_no_chatbot_phrases` / small-talk / fee cases | pass |
| Speed, per region (Sydney and London stacks) | 50 calls: `scripts/synthetic_call.py --say question.wav`, then `scripts/latency_report.py --channel phone` | p50 ≤ 0.8 s, p95 ≤ 1.4 s, tool turns ≤ 1.3 s, greeting ≤ 0.7 s |
| Load, per worker host | `scripts/synthetic_call.py --concurrency 20 --ramp 30 --hold 60` | 0 audio stalls (Voice quality page), targets still met |
| Failover drills | during a call, break the Cartesia, then the OpenAI, then the Deepgram key | the call carries on, one voice to the end, the fallback is on the call record |
| Canary | `scripts/synthetic_call.py --heartbeat …` every 15 min in each region (`deploy/monitoring/README.md`) | heartbeats green |

Set `LIVEKIT_NUM_IDLE_PROCESSES` and `LIVEKIT_LOAD_THRESHOLD` from the load test.

## 3. Blind listening test

- **Who:** at least 10 people who don't know how LaudLine works (not the team, not friends who heard about
  it). Ideally Australian and British callers, matching the pilot markets.
- **What:** each makes two calls, in random order: one to the agent and one to a real receptionist reading
  the same practice facts. Same short task each time (book a check-up, ask what a clean costs, ask a question
  the practice can't answer). Calls are live and never recorded (no-recording rule).
- **After each call** they answer, without being told which was which:
  1. Did you talk to a person or an AI? (person / AI / not sure)
  2. How natural did it sound? (1 = robotic, 5 = like a good receptionist)
  3. Anything that felt off? (free text)
- **Pass:** average naturalness for the agent ≥ 4.2, and at least half answer "person" or "not sure" for
  the agent.
- **If it fails:** read the free text, tune (voice choice, pronunciations, `VOICE_PAUSE_FILLER_AFTER_S`,
  `VOICE_BACKCHANNELS`, `VOICE_EXPRESSIVE`, the prompt's "How to speak"), and run it again with new people.
- Try `VOICE_EXPRESSIVE=true` and the "quiet office" ambience (Assistant page) in one round each: keep them
  only if the scores go up.

## 4. Switch the phone features on

After listening to a few real AU and UK phone calls (not browser calls):

- `VOICE_BACKCHANNELS=all`: "mm-hmm" while the caller talks, on phone calls too.
- `VOICE_EXPRESSIVE=true`, if the blind test said so.

## 5. Pilot

One AU and one UK practice for 2 weeks. Each week:

- **Voice quality** page (platform app): reply times, voice switches, audio stalls, the honesty guard
  (must stay 0), the share of callers asking "are you an AI?" (should fall as tuning improves), and early
  hang-ups (under 15 s).
- **Transcript review**: unanswered questions, hand-offs, anything that sounded robotic. Make an eval case
  from each bad call.
- **Unanswered questions** in each practice's dashboard: answer them in Knowledge or Treatments & fees.

## Before the first call in a new market

`docs/COMPLIANCE.md`: counsel confirms the ⚠ VERIFY rows on AI disclosure (said when asked; up front only
where the law requires) for that market.
