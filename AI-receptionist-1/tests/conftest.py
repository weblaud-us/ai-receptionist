"""
Test setup.

Environment variables are set BEFORE anything imports `config`, and they override any local
.env file, so tests never use real credentials. MongoDB is an in-memory mock (mongomock-motor);
it enforces unique indexes, which is what the double-booking test relies on.
"""

import os

from cryptography.fernet import Fernet

_TEST_ENV = {
    "APP_ENV": "development",
    "DEBUG": "false",
    "LOG_LEVEL": "WARNING",
    "LOG_FORMAT": "text",
    "SECRET_KEY": "test-secret-key-0123456789abcdef0123456789",
    "ADMIN_SECRET_KEY": "",
    "ADMIN_PASSWORD": "",
    "CORS_ORIGINS": "",
    "WEBHOOK_BASE_URL": "https://receptionist.example.com",
    "CALL_BASE_URL": "https://receptionist.example.com",
    "VERIFY_TWILIO_SIGNATURE": "true",
    "VERIFY_TWILIO_WS_SIGNATURE": "true",
    "TWILIO_AUTH_TOKEN": "test-twilio-auth-token",
    "TWILIO_ACCOUNT_SID": "",
    "TWILIO_PHONE_NUMBER": "",
    "META_APP_SECRET": "test-meta-app-secret",
    "META_WA_ACCESS_TOKEN": "",
    "META_WA_VERIFY_TOKEN": "test-verify-token",
    "LIVEKIT_URL": "wss://livekit.example.com",
    "LIVEKIT_API_KEY": "APItestkey",
    "LIVEKIT_API_SECRET": "test-livekit-secret-0123456789abcdef",
    "OPENAI_API_KEY": "sk-test",
    "ELEVENLABS_API_KEY": "",
    "SENTRY_DSN": "",
    "MONGODB_DB_NAME": "receptionist_test",
    "HOTEL_TIMEZONE": "Asia/Dhaka",
    "ENABLE_WHATSAPP": "true",
    "ENABLE_ONE_DAY_BOOKING_REMINDER": "false",
    "ENABLE_CALL_RECORDING": "false",
    "DEEPGRAM_API_KEY": "",
    "CARTESIA_API_KEY": "",
    "SPEECHIFY_API_KEY": "",                  # a real key in .env must never reach a test
    "KOKORO_BASE_URL": "",
    "VOICE_TTS_FALLBACKS": "elevenlabs,cartesia,deepgram,kokoro,openai",
    "VOICE_STT_MODEL": "flux-general-en",      # the default; a local .env may still say nova-3
    "VOICE_LANGUAGE_SWITCH": "true",
    "CARTESIA_MODEL": "sonic-3",
    "LIVEKIT_AGENT_NAME": "receptionist",      # a local .env names its own dev worker (receptionist-dev)
    "SALES_AGENT_NAME": "sales-caller",
    "TRANSFER_PHONE_NUMBER": "",
    "TRANSFER_HOURS": "",
    "OWNER_NOTIFY_WHATSAPP": "",
    "HOTEL_NAME": "Grand Azure Hotel",
    "RECEPTIONIST_NAME": "Aria",
    "REQUIRE_ADMIN_MFA": "false",
    "SALES_REQUIRE_SIMULATION": "false",      # turned on by the launch checklist tests
    "ENABLE_TENANT_JOBS": "false",
    "GOOGLE_OAUTH_CLIENT_ID": "",
    "GOOGLE_OAUTH_CLIENT_SECRET": "",
    "TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode(),   # throwaway per run (production requires one, SEC-16)
    "TWILIO_SMS_FROM": "",
    "RESEND_API_KEY": "",
    "REDIS_URL": "",                 # tests that need Redis install a fake (the `redis` fixture)
    "ANTHROPIC_API_KEY": "",
    "METRICS_TOKEN": "",
    "AUTH_RATE_PER_IP_MIN": "0",     # exercised explicitly in test_phase3_infra.py
    "API_RATE_PER_TENANT_MIN": "600",
    "OUTBOUND_DIALER_ENABLED": "false",   # a local .env may switch the dialer on; tests opt in explicitly
    "SALES_TENANT_ID": "",
    # Phase 5: billing and provisioning off unless a test switches them on
    "STRIPE_SECRET_KEY": "",
    "STRIPE_WEBHOOK_SECRET": "",
    "SIGNUP_ENABLED": "false",
    "NUMBER_PROVISIONING_ENABLED": "false",
    "TELEPHONY_PROVIDER": "",
    "DASHBOARD_URL": "",
    "PLATFORM_DASHBOARD_URL": "",
    "LEGAL_SITE_URL": "",
    "EMAIL_LINK_BASE_URL": "",
    "EMAIL_ASSET_BASE_URL": "",
    "EMAIL_FOOTER_ADDRESS": "",
    "ADMIN_USERNAME": "admin",       # the legacy env-admin tests sign in as "admin"
}
os.environ.update(_TEST_ENV)

import functools  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
from datetime import timezone  # noqa: E402

import pytest  # noqa: E402
from mongomock_motor import AsyncMongoMockClient  # noqa: E402

import database.mongodb as mongodb  # noqa: E402


def real_eval_key(name: str) -> str:
    """A real API key for the evals: EVAL_<name>, else <name> from .env (the test settings blank them)."""
    key = os.environ.get(f"EVAL_{name}", "")
    if not key:
        from pathlib import Path

        env_file = Path(__file__).resolve().parents[1] / ".env"
        if env_file.exists():
            from dotenv import dotenv_values

            key = dotenv_values(env_file).get(name) or ""
    return key


def claude_eval_skip(model: str) -> str:
    """Why an eval of `model` can't run ("" = it can): a Claude model needs a real Anthropic key, or the
    session would quietly answer on the OpenAI backup and the eval would grade the wrong model."""
    if model.strip().lower().startswith("claude") and not real_eval_key("ANTHROPIC_API_KEY").startswith("sk-ant-"):
        return f"{model} needs a real Anthropic key (EVAL_ANTHROPIC_API_KEY or ANTHROPIC_API_KEY in .env)"
    return ""


def use_real_llm_keys(monkeypatch) -> str:
    """Point the settings at the real OpenAI and Anthropic keys; returns the OpenAI key (the judge's)."""
    from agent import session_factory
    from config import settings

    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setattr(settings, name, real_eval_key(name))
    monkeypatch.setattr(session_factory, "_openai_client", None)
    monkeypatch.setattr(session_factory, "_anthropic_client", None)
    return settings.OPENAI_API_KEY


@functools.lru_cache(maxsize=1)
def livekit_agents_importable() -> bool:
    """
    livekit-agents' native libraries crash the interpreter on import on some Windows builds.
    Probe in a child process so a crash can't take pytest down; LiveKit-dependent test modules
    skip themselves when this is False (they always run in CI on Linux).
    """
    try:
        return subprocess.run([sys.executable, "-c", "import livekit.agents"], capture_output=True,
                              timeout=180).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@pytest.fixture
async def db():
    """A fresh in-memory database with the production indexes, installed as get_db()."""
    client = AsyncMongoMockClient()
    database = client[os.environ["MONGODB_DB_NAME"]]
    await mongodb._create_indexes(database)
    previous = mongodb._db
    mongodb._db = database
    try:
        yield database
    finally:
        mongodb._db = previous


@pytest.fixture
def db_clock(monkeypatch):
    """Set the in-memory database's clock: `db_clock(when)`. mongomock drops TTL-indexed rows against
    the real clock, so a test written for a fixed day (e.g. slot locks, which expire two days after
    their block) breaks once that day is past. Tests that freeze "now" pin the database to it too."""
    import mongomock

    def pin(when):
        moment = when.astimezone(timezone.utc).replace(tzinfo=None) if when.tzinfo else when
        monkeypatch.setattr(mongomock, "utcnow", lambda: moment)

    return pin


@pytest.fixture(autouse=True)
def _fresh_shared_state():
    """Rate limits, dedupe and the metrics cache live in process memory in tests: start each test clean."""
    from core import dedupe, metrics, platform_settings, ratelimit, resilience
    from core.services import pms_cache

    platform_settings.reset_for_tests()
    ratelimit.memory.reset()
    resilience.reset()
    dedupe.reset()
    metrics.reset_cache()
    pms_cache.reset_for_tests()
    yield


@pytest.fixture(autouse=True)
def _no_pricing_network(monkeypatch):
    """Call-cost estimates never reach Twilio's pricing API in tests (some tests set Twilio credentials for
    other reasons): it answers 503, so the fallback table is used. tests/test_carrier_rates.py swaps in its own."""
    import httpx

    from core.billing import carrier_rates

    monkeypatch.setattr(carrier_rates, "_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(503))))


@pytest.fixture
async def redis():
    """An in-memory Redis installed as core.redis.get_redis() for the test."""
    import fakeredis.aioredis

    from core import redis as redis_store

    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    redis_store.use_for_tests(client)
    try:
        yield client
    finally:
        redis_store.use_for_tests(None)
        await client.aclose()


@pytest.fixture
def app(db):
    """The FastAPI app without its lifespan (no real DB connection, no background services)."""
    from main import app as fastapi_app

    return fastapi_app


@pytest.fixture
def client(app):
    from fastapi.testclient import TestClient

    return TestClient(app)  # not used as a context manager → lifespan is not started
