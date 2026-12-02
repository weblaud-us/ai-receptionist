# Pilot launch plan: UK + Ireland now, Spain next

Started 2026-12-02. Goal: put LaudLine in front of a few existing clients on the current server, then do
the full production launch once 3–5 practices are happy with it.

- **Server:** the existing dev-server stack in Germany (`laudline.weblaud.com`, `./deploy/dev-server.sh`),
  with the existing credentials. EU data stays in the EU; UK calls are fast from Germany.
- **Markets, in order:** UK + Ireland (English) now → Spain (first non-English market) → other EU
  countries one at a time. Australia stays in the product, but expect slower replies from a German server.
- **Who:** 🧑 = you (accounts, servers, clients), 🤖 = Claude (code). Tick each box when it's done.

---

## Phase 0 — Commit the pending work 🤖

About 58 changed files from earlier sessions were uncommitted on `main`.

- [x] Backend tests pass (`pytest` in `AI-receptionist-1/`)
- [x] Frontend type check passes (dashboard, platform-dashboard, landing page)
- [x] Committed in logical groups (voice, phone numbers, landing page, deploy/config)
- [x] Pushed to `origin/main` (2026-12-02: `abc6a7c`…`ab9dc39`)

## Phase 1 — Make the Germany server safe for real clients 🧑

Real patients' calls will go through this server, so close the gaps that only mattered a little in testing.

- [ ] **No laptop worker on the live LiveKit project.** Don't run `start.bat` (the voice worker) while the
      pilot is live: LiveKit can hand a real call to your laptop. Long term: a separate LiveKit project for
      local work.
- [ ] **Decide about the shared database.** Local `.env` writes into the live database (`hotel_ai_dev`).
      Either keep it (links e-mailed from your laptop keep opening live accounts) or give local its own
      database name. Either way: no test bookings or fake patients under a real client's practice.
- [ ] **Backups.** Atlas → the cluster → check the tier. M0/M2/M5 have no continuous backup: move to M10, or
      schedule a nightly `mongodump` to storage outside the server.
- [ ] **Uptime alert.** A free monitor (UptimeRobot or Better Stack) on
      `https://api.laudline.weblaud.com/readyz` every minute, alerting your phone.
- [ ] **Sentry** is receiving errors from the API and the worker (trigger one test error and look).
- [ ] **Don't change `SECRET_KEY`.** `TOKEN_ENCRYPTION_KEY` isn't set, so stored secrets (calendar tokens,
      two-factor, clinical notes) are encrypted with a key made from `SECRET_KEY`. Changing it makes them
      unreadable. Carry it over to production later.
- [ ] **Flags off** (you onboard pilot clients yourself), in the live platform admin → Settings:
      "Public sign-up", "Buy phone numbers automatically" and "Sales dialer master switch" (or in the
      server's `.env`: `SIGNUP_ENABLED`, `NUMBER_PROVISIONING_ENABLED`, `OUTBOUND_DIALER_ENABLED` = false).
      Also false in your laptop's `.env`: the admin keeps the server's and the laptop's settings apart.
- [ ] **Deploy rule:** run `./deploy/dev-server.sh` only after practices close (one voice worker: a rebuild
      waits for live calls to end), and only after tests pass.
- [ ] **Pilot agreement** with each practice: what LaudLine does, that calls are transcribed (not
      recorded), where data is stored (Germany, EU), and the DPA from the platform's legal pages.

## Phase 2 — Ireland in the product 🤖

Today the product offers only Australia and the UK (UI-only enforcement plus some backend lists). Ireland
is English-speaking and in the EU: same agent, but every call says "I'm an AI assistant" up front
(EU AI Act; `core/compliance/ai_disclosure.py` already does this for country `IE`).

**Backend (`AI-receptionist-1/`)**
- [x] `core/prompts/verticals/dental.py`: `IE` in `DENTAL_COUNTRIES`; Irish emergency lines (112 or 999,
      nearest emergency department; out-of-hours GP service for non-life-threatening advice ⚠ verify)
- [x] An Irish practice type (`mixed_ie`) for public schemes: medical card (DTSS) and PRSI Dental Treatment Benefit,
      with a facts line ("the team confirms eligibility; never promise what's covered")
- [x] Irish out-of-hours guidance in emergency triage (GP out-of-hours service); Irish voice for phone codes (Polly Niamh)
- [ ] 🧑 Edit the live Terms, Privacy and Subscription pages in the platform's legal editor: they name only
      Australia and the UK (the seed table now has an Ireland column, but live documents aren't re-seeded)
- [x] `core/phone.py`: `IE` in `MARKETS` (national Irish numbers parse)
- [x] `core/tenancy/models.py`: `IE` in `CALL_NOTICE_COUNTRIES`; `accepts_medical_card`, `accepts_prsi` and a `cro_number` (Irish company number)
- [x] `routers/signup.py`: Irish practices are charged in EUR (signup sets the medical card and PRSI flags for `mixed_ie`)
- [x] `core/voices.py`: Irish practices default to the British voice until an Irish one is picked
- [x] `core/services/numbers.py`: number orders for Ireland (Twilio regulatory bundle details: CRO
      company number)
- [x] `core/compliance/legal_docs.py`: the price table shows EUR next to AUD and GBP
- [x] Tests: IE practice gets the up-front AI line, the Irish emergency lines, EUR, Dublin time zone

**Frontends**
- [x] `packages/shared/src/lib/dental.ts`: Ireland in `DENTAL_COUNTRIES`, `Europe/Dublin` default time zone,
      Irish practice type
- [x] `packages/shared/src/lib/format.ts`: `EUR` in `CURRENCIES`
- [x] `platform-dashboard/src/pages/NewBusiness.tsx`: EUR for Irish practices (picking a country also sets its time zone and currency)
- [x] Signup, onboarding, settings (medical card, PRSI, CRO number) and the number picker show Ireland
- [x] Landing page: an Irish page (`/ie/`, AU | UK | IE switch) with EUR prices, Irish sample calls (rendered
      audio: medical card / PRSI, 112 or 999, "virtual assistant" greeting), GDPR and EU hosting copy
- [x] Live demo: an Irish demo practice (Ashgrove Dental, `ten_demo_ie`) in `scripts/seed_web_demo.py`
- [ ] 🧑 Seed it and switch it on: `./deploy/dev-server.sh exec api python -m scripts.seed_web_demo`, then
      `WEB_DEMO_TENANT_IE=ten_demo_ie` in the server's `.env` (until then the Irish page's live demo says
      it isn't available and points to the sample calls)
- [ ] 🧑 Confirm the database (Atlas) region is in the EU: the Irish page says "database, transcripts and
      servers are in Germany, in the EU"
- [ ] 🧑 Decide: the AU and UK pages say "Hosted in Sydney" / "Hosted in London", but the pilot runs in Germany
- [x] Type check and frontend tests pass

**You 🧑**
- [ ] Twilio: an Irish regulatory bundle, then buy an Irish number (+353) for each Irish practice
- [ ] Listen to an Irish test call: the AI line sounds natural right after the greeting

## Phase 3 — Onboard the UK and Irish pilot practices 🧑

For each practice:
- [ ] Created in the platform admin (country GB or IE, dental, practice type, time zone)
- [ ] Phone number assigned; transfer number set (the front desk or the dentist's mobile)
- [ ] Opening hours, Knowledge, Treatments & fees filled in (fees only where the practice is happy to quote)
- [ ] **Assistant → Say it like this:** dentists' names, the street and suburb, treatments
- [ ] 3–5 test calls from your phone: booking, a fee question, an emergency, "can I speak to someone"
- [ ] Owner invited to the dashboard; walk them through Calls and Messages
- [ ] Call forwarding set to **no answer / busy** only at first (their front desk still answers first)
- [ ] After a week: offer after-hours or all-calls forwarding if they're happy

## Phase 4 — Recognise the caller's language 🤖

Today every call starts on Deepgram Flux, which only understands English. A caller who speaks Bangla or
Hindi gets written down as wrong English words, so the agent can't tell, until they ask in English.

- [x] For the caller's first 3 turns a copy of their speech goes to OpenAI `whisper-1` (verbose output names
      the language), in the background beside Flux (`agent/language_spot.py`; Deepgram's own detection
      has no Bengali, Tamil, Urdu, Punjabi or Arabic)
- [x] Only a clear result counts: a language the call can switch to, ≥ 0.8 s of speech, a confident
      transcript, and text in the language's own script (Latin-letter "Hindi" = accented English, ignored);
      two English turns stop the listening
- [x] The agent **asks in that language** first: the call moves to that language's speech-to-text and
      voice, asks "carry on in Bengali?", and reads the reply with whisper too (so "No, English please" is
      understood); on no it switches back to English
- [x] What the caller already said goes into the conversation in their words, in place of Flux's guess
- [x] Prompt fix found by the evals: the agent used to answer Bangla/Hindi/Arabic words in English ("which
      language would you like?"); it now switches straight away when the words are in a language it speaks,
      asks only when English speech-to-text produced nonsense, and keeps accented English in English
- [x] No extra delay for English callers by design (the check never blocks a reply)
- [ ] 🧑 Measure it after deploying: `scripts/latency_report.py` before/after (reply times must not move)
- [x] Tests (`tests/test_language_spot.py`, `tests/test_agent_livekit.py`), plus eval cases: Bangla first
      words, Hindi first words, South Asian English (no switch)
- [ ] 🧑 Update the live **Sub-processors** page (platform legal editor): OpenAI now also receives call audio
      (the caller's first turns, US). The repo copy `docs/legal/SUBPROCESSORS.md` is updated. Switch off
      with `VOICE_LANGUAGE_DETECT=false` if you'd rather not
- [ ] 🧑 Live check: call and speak Bangla, then Hindi, then accented English

## Phase 5 — Spanish as a practice's main language, then the Spanish client 🤖 → 🧑

A Spanish practice's callers must hear Spanish from the first word.

- [ ] A per-practice **main language** setting (default English), in the platform admin and the dashboard
- [ ] Greeting, the AI line ("Soy un asistente de IA"), the transcription notice and other fixed phrases
      translated (Spanish first; built so other languages are a table entry)
- [ ] Speech-to-text in Spanish from the first word (Deepgram Nova-3 `es`); Spanish voice (Cartesia) picked
      by ear with `scripts/voice_bakeoff.py`
- [ ] Prompt: "speak Spanish"; switching to English still works when a caller asks
- [ ] Fillers ("hmm", "vale") in Spanish, or switched off for Spanish
- [ ] Spain in the product: `ES` country, EUR, `Europe/Madrid`, emergency 112, private practice type
- [ ] Decide 🧑: staff summaries and e-mails in Spanish or English for this practice
- [ ] Tests and Spanish eval cases (booking, fees, emergency, "¿eres una persona?")
- [ ] 🧑 Twilio Spanish regulatory bundle and a Spanish number
- [ ] 🧑 Onboard the Spanish client (Phase 3 checklist), test calls in Spanish first

## Phase 6 — Run the pilot (weekly) 🧑

- [ ] **Voice quality** page: reply times, audio stalls, voice switches, how often callers ask "are you an AI?"
- [ ] **Transcript review**: anything robotic, wrong or unhelpful → an eval case (`tests/evals/cases/`)
- [ ] Each practice's **Unanswered questions** answered in their Knowledge
- [ ] A short call with each practice owner every 2 weeks: what they like, what's missing
- [ ] Count happy practices: **3–5 → Phase 7**

## Phase 7 — Full production launch (later)

When 3–5 practices are happy, follow the production setup: [deploy/README.md](deploy/README.md) and
[docs/PRODUCTION_CHECKLIST.md](docs/PRODUCTION_CHECKLIST.md) (new production keys, a production server per
region, tag-based deploys, monitoring, legal sign-off). Pilot data moves to the production database with
the same `SECRET_KEY` (or an explicit `TOKEN_ENCRYPTION_KEY` that includes the old key).
