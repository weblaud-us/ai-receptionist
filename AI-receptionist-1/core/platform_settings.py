"""
Product settings managed in the platform admin (admin → Settings) instead of .env.

Order of precedence for each setting in EDITABLE: **admin value → .env → code default**. Infrastructure, secrets and
security switches are never here: they stay in .env (owner, 2026-11-30). Values are stored per APP_ENV, because the
local machine and the live server share one database:

    platform_settings          {_id: "<APP_ENV>", values: {KEY: value}, rev, updated_at, updated_by}
    platform_settings_history  {env, key, old, new, by, by_email, reason, ip, at}

Every process applies them onto the shared `config.settings` object, which the code reads at call time:
    API            refresh at startup, then every REFRESH_S (run_refresher), and at once after a save
    jobs worker    refresh before each job
    voice / sales  refresh at the start of each call (agent/worker.py, agent/sales.py, agent/confirm.py)

A save is validated by building a whole Settings object with the new values (every field validator and, in
production, `_production_guard` run), so the admin can't save a setting the app would refuse to boot with.
Legal and compliance switches need `confirm_legal` and a written reason, and every change is kept in history.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Literal, Optional, get_args, get_origin

from pydantic import TypeAdapter, ValidationError

from config import Settings, settings

logger = logging.getLogger(__name__)

COLLECTION = "platform_settings"
HISTORY = "platform_settings_history"
REFRESH_S = 30.0
READ_TIMEOUT_S = 1.0           # a refresh once this process has read the settings before
FIRST_READ_TIMEOUT_S = 8.0     # the first read: it also opens the database connection
MIN_REASON = 10


class SettingsError(ValueError):
    """A change the app would refuse (out of range, unknown, unsafe in production)."""


class LegalConfirmationRequired(SettingsError):
    pass


class Conflict(SettingsError):
    """Someone else saved since this page was loaded."""


@dataclass(frozen=True)
class Spec:
    group: str
    label: str
    help: str = ""
    legal: bool = False
    list: bool = False          # a comma-separated list, edited as chips
    restart: bool = False       # only read when a process starts
    labels: tuple = ()          # ((value, label), …): what a choice shows instead of its raw value
    options_from: str = ""      # a text setting picked from a live list (OPTION_SOURCES), e.g. Speechify's voices
    blank: str = ""             # with options_from: the label of the empty value (empty = no empty option)


VOICE, SALES, BILLING, SITE, LEGAL = ("Voice & AI", "Sales dialer", "Signup, trial & billing",
                                      "Site, support & reports", "Compliance")
GROUPS = (VOICE, SALES, BILLING, SITE, LEGAL)


SPEECHIFY_MODEL_LABELS = (
    ("simba-3.5", "Simba 3.5 (recommended): 48 languages"),
    ("simba-3.2", "Simba 3.2: English only, quickest first word"),
    ("simba-3.0", "Simba 3.0: English, German, Spanish, French, Italian, Portuguese"),
)


def _specs(group: str, rows: Iterable[tuple], **common: Any) -> Dict[str, Spec]:
    out: Dict[str, Spec] = {}
    for row in rows:
        key, label, *rest = row
        help_text = rest[0] if rest else ""
        flags = rest[1] if len(rest) > 1 else {}
        out[key] = Spec(group=group, label=label, help=help_text, **{**common, **flags})
    return out


EDITABLE: Dict[str, Spec] = {
    **_specs(VOICE, [
        ("VOICE_LLM_MODEL", "Voice LLM model", "Benchmark with tests/evals before changing it."),
        ("VOICE_LLM_TEMPERATURE", "Voice LLM temperature", "OpenAI models only; Claude uses its default."),
        ("VOICE_LLM_FALLBACK_MODEL", "Fallback LLM model",
         "Keep it on the other provider from the main model (claude-* = Anthropic, else OpenAI)."),
        ("VOICE_LLM_HEDGE_AFTER_S", "Start the fallback after (s)",
         "Seconds the main LLM may stay silent before the fallback starts alongside it. 0 = only after it fails."),
        ("VOICE_LLM_THINKING", "Claude thinking on calls",
         "off = Claude answers without thinking first (sooner). Compare with scripts/llm_benchmark.py and the evals "
         "before switching. Models that always think keep their default."),
        ("OPENAI_MODEL", "Text model", "WhatsApp replies, summaries, the sales copilot."),
        ("OPENAI_TEMPERATURE", "Text model temperature"),
        ("VOICE_STT_MODEL", "Speech-to-text model", "flux-general-en = Deepgram Flux; nova-3 = the previous setup."),
        ("VOICE_STT_FALLBACK", "OpenAI speech-to-text behind Deepgram"),
        ("VOICE_FLUX_EOT_THRESHOLD", "Flux: end-of-turn confidence", "Higher waits longer for callers who pause."),
        ("VOICE_FLUX_EAGER_EOT", "Flux: start a reply early at"),
        ("VOICE_FLUX_EOT_TIMEOUT_MS", "Flux: longest silence before the turn ends (ms)"),
        ("VOICE_LANGUAGE_SWITCH", "Switch language mid-call", "Off = English only; other languages get a message."),
        ("VOICE_TTS_PROVIDER", "Main voice provider"),
        ("VOICE_TTS_FALLBACKS", "Backup voice providers", "In order. A provider without a key is skipped.",
         {"list": True}),
        ("SPEECHIFY_MODEL", "Speechify model",
         "A call switched to a language the model can't speak goes to the next voice.",
         {"labels": SPEECHIFY_MODEL_LABELS}),
        ("SPEECHIFY_VOICE_ID", "Speechify default voice", "Every practice that hasn't picked its own voice.",
         {"options_from": "speechify_voices"}),
        ("SPEECHIFY_VOICE_ID_AU", "Speechify voice, Australia", "",
         {"options_from": "speechify_voices", "blank": "Same as the default voice"}),
        ("SPEECHIFY_VOICE_ID_GB", "Speechify voice, UK and Ireland", "",
         {"options_from": "speechify_voices", "blank": "Same as the default voice"}),
        ("SPEECHIFY_LANGUAGES_OFF", "Languages Speechify doesn't speak",
         "Language codes (bn = Bengali). A call in one of them uses the backup voice (Cartesia).", {"list": True}),
        ("SPEECHIFY_TEXT_NORMALIZATION", "Speechify text normalisation",
         "Off: the agent already writes numbers out, and on adds about a second before each reply."),
        ("CARTESIA_MODEL", "Cartesia model"),
        ("CARTESIA_SPEED", "Cartesia speed", "0 = normal."),
        ("CARTESIA_VOICE_ID", "Cartesia default voice"),
        ("CARTESIA_VOICE_ID_AU", "Cartesia voice, Australia"),
        ("CARTESIA_VOICE_ID_GB", "Cartesia voice, UK"),
        ("DEEPGRAM_TTS_MODEL", "Deepgram voice"),
        ("DEEPGRAM_TTS_MODEL_AU", "Deepgram voice, Australia"),
        ("DEEPGRAM_TTS_MODEL_GB", "Deepgram voice, UK"),
        ("ELEVENLABS_TTS_MODEL", "ElevenLabs model"),
        ("ELEVENLABS_STABILITY", "ElevenLabs stability", "0 = the voice's own setting."),
        ("ELEVENLABS_SPEED", "ElevenLabs speed", "0 = normal."),
        ("ELEVENLABS_VOICE_ID_AU", "ElevenLabs voice, Australia"),
        ("ELEVENLABS_VOICE_ID_GB", "ElevenLabs voice, UK"),
        ("VOICE_TURN_DETECTOR", "Turn detector", "v1 = LiveKit's cloud model; v1-mini = the local one."),
        ("VOICE_INTERRUPT_MODE", "Barge-in", "adaptive stops for \"wait\" and talks through \"mm-hmm\"."),
        ("VOICE_INTERRUPT_MIN_DURATION", "Caller speech before the agent stops (s), phone"),
        ("VOICE_INTERRUPT_MIN_DURATION_BROWSER", "Caller speech before the agent stops (s), browser"),
        ("VOICE_FALSE_INTERRUPTION_TIMEOUT", "Resume after a false interruption (s)"),
        ("VOICE_PREEMPTIVE_TTS", "Start the voice before the turn is confirmed"),
        ("VOICE_ENDPOINTING_MIN_DELAY", "Shortest pause before replying (s)", "Raise if callers get cut off."),
        ("VOICE_ENDPOINTING_MAX_DELAY", "Longest pause before replying (s)"),
        ("VOICE_USER_AWAY_TIMEOUT", "Silence before \"are you still there?\" (s)"),
        ("VOICE_NOISE_CANCELLATION", "Background-voice cancellation"),
        ("VOICE_THINKING_SOUND", "While the agent thinks", "voice = a short \"hmm\"; keyboard = typing; off."),
        ("VOICE_PAUSE_FILLER_AFTER_S", "A reply this slow gets a \"hmm\" (s)"),
        ("VOICE_HOLD_LINE_AFTER_S", "Still waiting: \"One moment\" after (s)", "0 = off."),
        ("VOICE_SORRY_AFTER_S", "Still waiting: \"Sorry, bear with me\" after (s)", "0 = off."),
        ("VOICE_BACKCHANNELS", "\"Mm-hmm\" while the caller talks"),
        ("VOICE_EXPRESSIVE", "Expressive voice (Cartesia sonic-3)"),
        ("VOICE_AMBIENT_SOUND", "Office ambience"),
        ("VOICE_STALL_WARN_MS", "Count audio stalls longer than (ms)"),
    ]),
    **_specs(SALES, [
        ("SALES_COMPANY_NAME", "Company name"),
        ("SALES_PERSONA_NAME", "Sales assistant's name"),
        ("SALES_FOUNDER_NAME", "Who runs the demo"),
        ("SALES_DEMO_SERVICE", "Service demos are booked as"),
        ("SALES_DEMO_MEETING_URL", "Video link in the demo invite"),
        ("SALES_DEMO_LINE", "Public demo number", "Also the callback number left on voicemail."),
        ("SALES_EMAIL_FOOTER", "Sales e-mail footer", "Postal address and opt-out line."),
        ("SALES_CONSENT_CAMPAIGN_ID", "Campaign for \"call me\" sign-ups"),
        ("SALES_MAX_CALL_MINUTES", "Longest sales call (min)"),
        ("SALES_RING_TIMEOUT_S", "Ring for (s)"),
        ("SALES_MAX_CALLS_PER_NUMBER_PER_DAY", "Calls per caller ID per day"),
        ("SALES_COST_PER_MINUTE_USD", "Cost per minute (old attempts, USD)"),
        ("CARRIER_RATES_MAX_AGE_DAYS", "Refresh carrier rates after (days)"),
        ("SALES_CARRIER_WARN_USD_PER_MIN", "Warn above (USD per minute)"),
        ("SALES_TYPICAL_CALL_MINUTES", "Typical call length (min)"),
        ("SALES_NOT_INTERESTED_COOLDOWN_DAYS", "\"Not interested\" cooldown (days)"),
        ("SALES_MIN_HOURS_BETWEEN_CAMPAIGNS", "Hours between two campaigns' calls"),
        ("SALES_MAX_CALLS_PER_PROSPECT_30D", "Calls per prospect in 30 days"),
        ("SALES_SINGLE_CALL_FROM_NUMBERS", "Single calls: caller IDs", "E.164 numbers.", {"list": True}),
        ("SALES_SINGLE_CALLS_PER_DAY", "Single calls per day", "0 = single calls are off."),
        ("SALES_SINGLE_CALLS_MAX_CONCURRENT", "Single calls at once"),
        ("SALES_SINGLE_CALL_MIN_GAP_HOURS", "Hours between single calls to one business"),
        ("SALES_RESEARCH_ENABLED", "Read the lead's website before the call"),
        ("SALES_RESEARCH_TTL_DAYS", "Re-read websites after (days)"),
        ("SALES_RESEARCH_DAILY_USD", "Research budget per day (USD)"),
        ("SALES_AI_ASSIST_ENABLED", "AI offer copilot"),
        ("SALES_AI_ASSIST_DAILY_USD", "Copilot budget per day (USD)"),
        ("SALES_AI_ASSIST_MODEL", "Copilot model", "Empty = the text model."),
        ("SALES_AI_ASSIST_PER_USER_HOUR", "Copilot requests per person per hour"),
        ("SALES_LEAD_MEMORY_ENABLED", "Remember earlier calls with a business"),
        ("SALES_MEMORY_DAYS", "Remember for (days)"),
        ("SALES_COACH_ENABLED", "AI coach reviews every call"),
        ("SALES_COACH_BATCH", "Reviews per learning tick"),
        ("SALES_LEARNING_MODEL", "Learning model", "Empty = the copilot model, then the text model."),
        ("SALES_LEARNING_DAILY_USD", "Learning budget per day (USD)"),
        ("SALES_REVIEW_RETENTION_DAYS", "Keep the coach's notes for (days)"),
        ("SALES_PLAYBOOKS_ENABLED", "Playbooks", "Off = every call uses the reviewed baseline."),
        ("SALES_LEARNING_AUTOPILOT", "The AI may write the next playbook to test"),
        ("SALES_LEARNING_MIN_REVIEWS", "Reviews before a new playbook"),
        ("SALES_EXPERIMENT_SHARE", "Share of calls that try the new playbook"),
        ("SALES_EXPERIMENT_MAX_DAYS", "Longest playbook test (days)"),
        ("SALES_SMART_RETRY_MAX_DELAY_H", "A retry may move up to (hours) for a better time"),
        ("SALES_ALERT_EMAILS", "Alert e-mails", "Auto-pause and number alerts.", {"list": True}),
        ("SALES_DIGEST_HOUR_UTC", "Daily sales e-mail at (UTC hour)"),
        ("PUBLIC_DEMO_CALL_PER_IP_HOUR", "\"Call me\" form: per visitor per hour"),
        ("PUBLIC_DEMO_CALL_MAX_PER_DAY", "\"Call me\" form: per day, everyone"),
    ]),
    **_specs(BILLING, [
        ("SIGNUP_ENABLED", "Public sign-up", "Needs Stripe, e-mail and the legal documents."),
        ("SIGNUP_RATE_PER_IP_HOUR", "Sign-ups per visitor per hour"),
        ("TRIAL_DAYS", "Trial length (days)"),
        ("TRIAL_MINUTES", "Trial minutes", "A hard cap during the trial."),
        ("PAST_DUE_SUSPEND_DAYS", "Suspend after unpaid (days)"),
        ("CANCEL_RETENTION_DAYS", "Keep a cancelled business's data for (days)"),
        ("NUMBER_PROVISIONING_ENABLED", "Buy phone numbers automatically",
         "Off = buy each number in Twilio yourself and assign it in the admin. On = numbers are bought in the "
         "app and charged to your Twilio account; needs the Twilio keys and SIP trunk IDs."),
        ("STRIPE_AUTOMATIC_TAX", "Stripe Tax"),
        ("STRIPE_METER_EVENT_NAME", "Stripe overage meter event"),
        ("STRIPE_PRICE_STARTER_MONTHLY", "Price ID: Starter monthly"),
        ("STRIPE_PRICE_STARTER_ANNUAL", "Price ID: Starter annual"),
        ("STRIPE_PRICE_GROWTH_MONTHLY", "Price ID: Growth monthly"),
        ("STRIPE_PRICE_GROWTH_ANNUAL", "Price ID: Growth annual"),
        ("STRIPE_PRICE_PRO_MONTHLY", "Price ID: Pro monthly"),
        ("STRIPE_PRICE_PRO_ANNUAL", "Price ID: Pro annual"),
        ("STRIPE_PRICE_OVERAGE", "Price ID: overage minutes"),
        ("STRIPE_PRICE_SETUP_FEE", "Price ID: setup fee"),
        ("STRIPE_PRICE_DENTAL_ESSENTIALS_MONTHLY", "Price ID: Dental Essentials monthly"),
        ("STRIPE_PRICE_DENTAL_ESSENTIALS_ANNUAL", "Price ID: Dental Essentials annual"),
        ("STRIPE_PRICE_DENTAL_PRO_MONTHLY", "Price ID: Dental Pro monthly"),
        ("STRIPE_PRICE_DENTAL_PRO_ANNUAL", "Price ID: Dental Pro annual"),
        ("STRIPE_PRICE_DENTAL_SETUP_ESSENTIALS", "Price ID: Dental Essentials onboarding"),
        ("STRIPE_PRICE_DENTAL_SETUP_PRO", "Price ID: Dental Pro onboarding"),
    ]),
    **_specs(SITE, [
        ("DEMO_PHONE_NUMBER", "Demo line on the website"),
        ("SUPPORT_EMAIL", "Support e-mail"),
        ("HELP_CENTER_URL", "Help centre URL"),
        ("STATUS_PAGE_URL", "Status page URL"),
        ("EMAIL_FOOTER_ADDRESS", "Postal address in e-mail footers"),
        ("LEGAL_SITE_URL", "Legal documents site", "Documents are shown at <site>/legal/<key>."),
        ("TERMS_URL", "Terms URL (override)"),
        ("PRIVACY_URL", "Privacy URL (override)"),
        ("SUBSCRIPTION_URL", "Subscription terms URL (override)"),
        ("COOKIES_URL", "Cookies URL (override)"),
        ("DPA_URL", "DPA URL (override)"),
        ("AUP_URL", "Acceptable use URL (override)"),
        ("SLA_URL", "SLA URL (override)"),
        ("SECURITY_URL", "Security URL (override)"),
        ("SUBPROCESSORS_URL", "Subprocessors URL (override)"),
        ("LEGAL_ENTITY_NAME", "Legal entity name"),
        ("PRIVACY_CONTACT_EMAIL", "Privacy contact e-mail"),
        ("DSR_DEADLINE_DAYS", "Data request deadline (days)"),
        ("DAILY_DIGEST_HOUR", "Owner's daily summary at (local hour)"),
        ("MONTHLY_REPORT_ENABLED", "Monthly results e-mail"),
        ("REPORT_HOUR", "Monthly and weekly reports at (local hour)"),
        ("PILOT_REPORT_BCC", "Bcc on pilot reports"),
        ("REVIEW_SAMPLE_PCT", "Share of calls in the review queue (%)", "Pilots: every call."),
        ("WEB_DEMO_ENABLED", "Landing-page live demo"),
        ("WEB_DEMO_TENANT_AU", "Demo practice, Australia (tenant id)"),
        ("WEB_DEMO_TENANT_GB", "Demo practice, UK (tenant id)"),
        ("WEB_DEMO_TENANT_IE", "Demo practice, Ireland (tenant id)"),
        ("WEB_DEMO_MAX_SECONDS", "Demo call length (s)"),
        ("WEB_DEMO_PER_ACCOUNT_DAY", "Demos per Google account per day"),
        ("WEB_DEMO_PER_IP_HOUR", "Demos per visitor per hour"),
        ("WEB_DEMO_MAX_PER_DAY", "Demos per day, everyone"),
        ("WEB_DEMO_LEAD_RETENTION_DAYS", "Keep demo leads for (days)"),
        ("WEB_DEMO_DIARY_RETENTION_HOURS", "Keep demo bookings for (hours)"),
        ("WEB_DEMO_TRANSCRIPT_DAYS", "Keep demo transcripts for (days)"),
        ("PUBLIC_CALL_RATE_PER_IP_HOUR", "Call links: calls per visitor per hour"),
        ("PUBLIC_CALL_MAX_PER_DAY", "Call links: calls per day, everyone"),
    ]),
    **_specs(LEGAL, [
        ("OUTBOUND_DIALER_ENABLED", "Sales dialer master switch",
         "Nothing is dialled while off. Without Redis, the API must restart for this to apply."),
        ("SALES_AI_COLD_COUNTRIES", "AI cold calls allowed in", "Only countries with encoded rules (US, AU, CA, GB).",
         {"list": True}),
        ("SALES_BLOCKED_US_STATES", "US states with no AI cold calls", "", {"list": True}),
        ("SALES_AI_CONSENTED_COUNTRIES", "Countries where consent allows an AI call", "", {"list": True}),
        ("SALES_HUMAN_ASSISTED_COUNTRIES", "Countries for human-assisted B2B calls", "", {"list": True}),
        ("SALES_SINGLE_CALL_COUNTRIES", "Single calls: AI cold call countries", "\"*\" = every country.",
         {"list": True}),
        ("SALES_SINGLE_CALL_MOBILES", "Single calls may ring a mobile (outside the US)"),
        ("SALES_AU_EXTRA_BLOCKED_DATES", "Extra no-call dates, Australia", "ISO dates.", {"list": True}),
        ("SALES_AU_DNCR_WASH_MAX_AGE_DAYS", "AU Do Not Call wash valid for (days)"),
        ("SALES_DNC_REGISTRY_MAX_AGE_DAYS", "Do-not-call list older than this blocks dialling (days)"),
        ("SALES_LINE_TYPE_MAX_AGE_DAYS", "Re-check line type after (days)"),
        ("SALES_REQUIRE_SIMULATION", "Campaigns need passed test calls first"),
        ("TRANSFER_BLOCKED_PREFIXES", "Blocked transfer prefixes", "Premium-rate and toll-fraud ranges.",
         {"list": True}),
        ("AI_DISCLOSURE_UPFRONT_EXTRA", "Extra places that need an AI disclosure up front",
         "Only adds places; the law's list is in code.", {"list": True}),
        ("SMS_ENABLED", "Send SMS", "A product decision: Spam Act / PECR consent rules apply."),
        ("CALL_NOTICE_IN_GREETING", "Transcription notice in the greeting",
         "Callers are told the call is transcribed (AU two-party consent states, UK GDPR). Switch off only after "
         "legal advice. A practice's own notice is still spoken."),
    ], legal=True),
}

# Never shown as values: the admin only says whether each is set.
_SECRET_MARKERS = ("_KEY", "SECRET", "TOKEN", "PASSWORD", "_DSN", "_URI")
_NOT_SECRET_SUFFIXES = ("_TTL_MIN", "_TTL_DAYS")        # token lifetimes, not tokens


def is_secret(key: str) -> bool:
    return any(m in key for m in _SECRET_MARKERS) and not key.endswith(_NOT_SECRET_SUFFIXES)


SECRETS: tuple[str, ...] = tuple(k for k in Settings.model_fields if is_secret(k))

# What each setting was when this process started: its .env value or the code default. Reset returns here.
BOOT_VALUES: Dict[str, Any] = {k: getattr(settings, k) for k in EDITABLE}
_FROM_ENV: frozenset[str] = frozenset(k for k in EDITABLE if k in settings.model_fields_set)
_adapters: Dict[str, TypeAdapter] = {}

_state: Dict[str, Any] = {"loaded_at": 0.0, "rev": 0, "values": {}, "updated_at": None, "updated_by": "",
                          "read_ok": False}
_applied: set[str] = set()


def env_name() -> str:
    return settings.APP_ENV


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _adapter(key: str) -> TypeAdapter:
    if key not in _adapters:
        from typing import Annotated

        field = Settings.model_fields[key]
        typ: Any = Annotated[(field.annotation, *field.metadata)] if field.metadata else field.annotation
        _adapters[key] = TypeAdapter(typ)
    return _adapters[key]


# ── Applying stored values to this process ───────────────────────────────────

def apply(values: Dict[str, Any]) -> None:
    """Put the stored values on `settings`. A key no longer stored goes back to its .env / default value; keys
    this module never set are left alone (tests monkeypatch them). A value that no longer validates is skipped."""
    for key, value in values.items():
        if key not in EDITABLE:
            continue
        try:
            setattr(settings, key, _adapter(key).validate_python(value))
            _applied.add(key)
        except ValidationError:
            logger.warning("Platform setting %s=%r no longer validates; using the .env value", key, value)
    for key in list(_applied - set(values)):
        setattr(settings, key, BOOT_VALUES[key])
        _applied.discard(key)


async def refresh(max_age_s: float = REFRESH_S, *, db: Any = None, timeout: Optional[float] = None) -> bool:
    """Re-read this environment's settings if the last read is older than `max_age_s`. Never raises: without a
    database, or on a slow read, the last values stay. True when the read succeeded.

    The client connects lazily, so a process's first read also pays for DNS, TLS and server selection (seconds
    on Atlas): it gets FIRST_READ_TIMEOUT_S. Until one read has succeeded this process runs on .env values, which
    are wrong once .env no longer has them, so that one must not be cut short. Later reads keep the call path fast.
    """
    now = time.monotonic()
    if now - _state["loaded_at"] < max_age_s:
        return False
    _state["loaded_at"] = now
    limit = timeout if timeout is not None else (READ_TIMEOUT_S if _state["read_ok"] else FIRST_READ_TIMEOUT_S)
    try:
        if db is None:
            from database.mongodb import get_db

            db = get_db()
        doc = await asyncio.wait_for(db[COLLECTION].find_one({"_id": env_name()}), limit)
    except Exception as e:
        logger.warning("Platform settings (%s) not read within %.1f s (%s); keeping the current values%s",
                       env_name(), limit, type(e).__name__,
                       "" if _state["read_ok"] else ": this process runs on its .env values until a read succeeds")
        return False
    _state["read_ok"] = True
    _remember(doc or {})
    return True


def apply_prewarmed(doc: Dict[str, Any]) -> None:
    """A spare call process read this environment's settings synchronously before its call (agent/db.prewarm_db).
    The call still refreshes them when it starts, now with the 1 s cap: the connection is open."""
    _state["loaded_at"] = time.monotonic()
    _state["read_ok"] = True
    _remember(doc)


def _remember(doc: Dict[str, Any]) -> None:
    values = dict(doc.get("values") or {})
    _state.update(rev=int(doc.get("rev") or 0), values=values, updated_at=doc.get("updated_at"),
                  updated_by=doc.get("updated_by") or "")
    apply(values)


async def run_refresher(stop: Optional[asyncio.Event] = None) -> None:
    """The API's background loop: pick up saves made by another replica within REFRESH_S."""
    while stop is None or not stop.is_set():
        await refresh()
        await asyncio.sleep(REFRESH_S)


def reset_for_tests() -> None:
    for key in list(_applied):
        setattr(settings, key, BOOT_VALUES[key])
    _applied.clear()
    _options.clear()
    _state.update(loaded_at=0.0, rev=0, values={}, updated_at=None, updated_by="", read_ok=False)


# ── Validating and saving ────────────────────────────────────────────────────

def validate(values: Dict[str, Any]) -> Dict[str, Any]:
    """`values` (every stored override) checked the way the app checks its config at boot: each field, the
    cross-field rules and, in production, `_production_guard`. Returns them normalised (e.g. "1.5" → 1.5)."""
    unknown = sorted(set(values) - set(EDITABLE))
    if unknown:
        raise SettingsError(f"Not editable here: {', '.join(unknown)}")
    try:
        checked = Settings(**values)
    except ValidationError as e:
        messages = []
        for err in e.errors():
            where = ".".join(str(p) for p in err.get("loc") or ()) or "settings"
            msg = str(err.get("msg") or "").removeprefix("Value error, ")
            messages.append(f"{where}: {msg}" if where != "settings" else msg)
        raise SettingsError("; ".join(messages)) from None
    return {k: getattr(checked, k) for k in values}


def _legal_keys(changes: Dict[str, Any]) -> List[str]:
    return sorted(k for k in changes if k in EDITABLE and EDITABLE[k].legal)


async def save(db: Any, changes: Dict[str, Any], *, rev: int, by: str, by_email: str, reason: str = "",
               confirm_legal: bool = False, ip: str = "") -> Dict[str, Any]:
    """Apply `changes` ({KEY: value, or None to go back to .env}) to this environment's stored settings."""
    if not changes:
        raise SettingsError("Nothing to save")
    unknown = sorted(set(changes) - set(EDITABLE))
    if unknown:
        raise SettingsError(f"Not editable here: {', '.join(unknown)}")
    legal = _legal_keys(changes)
    if legal and (not confirm_legal or len((reason or "").strip()) < MIN_REASON):
        raise LegalConfirmationRequired(
            f"{', '.join(legal)} {'is a legal setting' if len(legal) == 1 else 'are legal settings'}: confirm, "
            f"and say why in at least {MIN_REASON} characters")
    env = env_name()
    doc = await db[COLLECTION].find_one({"_id": env}) or {}
    current_rev = int(doc.get("rev") or 0)
    if rev != current_rev:
        raise Conflict("Someone else saved these settings since you opened the page. Reload and try again.")
    current: Dict[str, Any] = dict(doc.get("values") or {})
    merged = dict(current)
    for key, value in changes.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    merged = validate(merged)
    now = utcnow()
    from pymongo.errors import DuplicateKeyError

    try:
        res = await db[COLLECTION].update_one(
            {"_id": env, "rev": current_rev},
            {"$set": {"values": merged, "rev": current_rev + 1, "updated_at": now, "updated_by": by_email}},
            upsert=current_rev == 0)
    except DuplicateKeyError:
        raise Conflict("Someone else saved these settings at the same moment. Reload and try again.") from None
    if not (res.matched_count or getattr(res, "upserted_id", None)):
        raise Conflict("Someone else saved these settings since you opened the page. Reload and try again.")
    rows = []
    for key in changes:
        old = current.get(key, BOOT_VALUES[key])
        new = merged.get(key, BOOT_VALUES[key])
        if old != new or (key in current) != (key in merged):
            rows.append({"env": env, "key": key, "old": old, "new": new, "reset": key not in merged, "by": by,
                         "by_email": by_email, "reason": (reason or "").strip()[:500], "ip": ip, "at": now,
                         "legal": EDITABLE[key].legal})
    if rows:
        await db[HISTORY].insert_many(rows)
    logger.warning("Platform settings (%s) changed by %s: %s", env, by_email, ", ".join(r["key"] for r in rows))
    _remember({"values": merged, "rev": current_rev + 1, "updated_at": now, "updated_by": by_email})
    from core import demo_greeting

    if demo_greeting.touches_voice(r["key"] for r in rows):
        await demo_greeting.forget()          # the landing demo's greeting was rendered in the old voice
    _state["loaded_at"] = time.monotonic()
    return view()


async def history(db: Any, key: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
    q: Dict[str, Any] = {"env": env_name()}
    if key:
        q["key"] = key
    rows = await db[HISTORY].find(q, {"_id": 0}).sort("at", -1).to_list(limit)
    return rows


# ── What the admin page shows ────────────────────────────────────────────────

def _describe(key: str) -> Dict[str, Any]:
    spec, field = EDITABLE[key], Settings.model_fields[key]
    ann = field.annotation
    item: Dict[str, Any] = {"key": key, "label": spec.label, "help": spec.help, "legal": spec.legal,
                            "restart": spec.restart}
    if ann is bool:
        item["type"] = "bool"
    elif ann is int or ann is float:
        item["type"] = "int" if ann is int else "float"
        for m in field.metadata:
            for attr, name in (("ge", "min"), ("gt", "min"), ("le", "max"), ("lt", "max")):
                if getattr(m, attr, None) is not None:
                    item[name] = getattr(m, attr)
    elif get_origin(ann) is Literal:
        item["type"], item["choices"] = "choice", [c for c in get_args(ann)]
    else:
        item["type"] = "list" if spec.list else "text"
    if spec.options_from and _options.get(spec.options_from):
        # A live list (Speechify's voices). The current value is always offered, so a voice that left the
        # catalogue (or one pasted into .env) still shows and can be kept.
        pairs = list(_options[spec.options_from])
        if spec.blank:
            pairs.insert(0, ("", spec.blank))
        known = {v for v, _ in pairs}
        for extra in (getattr(settings, key), field.default):
            if extra not in known:
                pairs.append((extra, f"{extra} (not in the list)"))
                known.add(extra)
        item["type"], item["choices"] = "choice", [v for v, _ in pairs]
        item["choice_labels"] = {v: label for v, label in pairs}
    elif spec.labels:
        item["choice_labels"] = dict(spec.labels)
    stored = _state["values"]
    item["value"] = getattr(settings, key)
    item["env_value"] = BOOT_VALUES[key]
    item["default"] = field.default
    item["source"] = "admin" if key in stored else (".env" if key in _FROM_ENV else "default")
    return item


# ── Live option lists ────────────────────────────────────────────────────────

OPTIONS_TIMEOUT_S = 5.0
_options: Dict[str, List[tuple]] = {}


def _voice_label(v: Dict[str, Any]) -> str:
    bits = [b for b in (v.get("gender"), v.get("accent")) if b]
    pick = " · Speechify pick" if v.get("staff_pick_rank") else ""
    return f"{v['name']}" + (f" ({', '.join(bits)})" if bits else "") + pick


async def _speechify_voices() -> List[tuple]:
    from core.integrations import speechify

    return [(v["voice_id"], _voice_label(v)) for v in await speechify.list_voices()]


OPTION_SOURCES = {"speechify_voices": _speechify_voices}


async def load_options() -> None:
    """Fill the live lists the admin page picks from (cached by each source). A source that is down or not set
    up keeps its last list, or none: its settings then show as plain text fields. Never raises."""
    for name, source in OPTION_SOURCES.items():
        try:
            rows = await asyncio.wait_for(source(), OPTIONS_TIMEOUT_S)
        except Exception:
            logger.warning("Settings option list %s failed", name, exc_info=True)
            continue
        if rows:
            _options[name] = rows


def view() -> Dict[str, Any]:
    return {
        "env": env_name(),
        "rev": _state["rev"],
        "updated_at": _state["updated_at"],
        "updated_by": _state["updated_by"],
        "groups": [{"name": g, "legal": g == LEGAL,
                    "items": [_describe(k) for k, s in EDITABLE.items() if s.group == g]} for g in GROUPS],
        "secrets": [{"key": k, "set": bool(str(getattr(settings, k, "") or "").strip())} for k in SECRETS],
    }


def from_env(include_defaults: bool = False) -> Dict[str, Any]:
    """Editable settings that this process got from .env (for scripts/import_env_settings.py)."""
    return {k: BOOT_VALUES[k] for k in EDITABLE
            if k in _FROM_ENV and (include_defaults or BOOT_VALUES[k] != Settings.model_fields[k].default)}
