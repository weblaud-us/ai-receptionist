"""
The languages a call can switch to (owner's decision 2026-11-30: on for every practice).

The greeting is always English. When a caller asks for another language, or clearly can't use English,
the agent calls `switch_language` (agent/receptionist.py) and the rest of the call runs in it:
Deepgram Nova-3 listens in that language and Cartesia speaks it. A language is offered only when both
support it, so the table is their intersection (Cartesia sonic-3's 42 languages, all of which Nova-3
transcribes; checked 2026-11-30 against developers.deepgram.com/docs/models-languages-overview and
docs.cartesia.ai). Sonic 3.6 adds Urdu, so Urdu is offered only when CARTESIA_MODEL is a sonic-3.6 model.

    lang = find("Bangla")          # Language(code="bn", name="Bengali", native="বাংলা")
    supported()                    # every Language a call can switch to right now
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from config import settings

ENGLISH = "en"


@dataclass(frozen=True)
class Language:
    code: str                 # ISO 639-1, what Deepgram and Cartesia both take
    name: str                 # English name, for the prompt, logs and the staff summary
    native: str               # how its speakers write it, so the model can confirm in it
    aliases: tuple[str, ...] = ()


_TABLE: tuple[Language, ...] = (
    Language("ar", "Arabic", "العربية"),
    Language("bg", "Bulgarian", "български"),
    Language("bn", "Bengali", "বাংলা", ("bangla",)),
    Language("cs", "Czech", "čeština"),
    Language("da", "Danish", "dansk"),
    Language("de", "German", "Deutsch"),
    Language("el", "Greek", "Ελληνικά"),
    Language("es", "Spanish", "español"),
    Language("fi", "Finnish", "suomi"),
    Language("fr", "French", "français"),
    Language("gu", "Gujarati", "ગુજરાતી"),
    Language("he", "Hebrew", "עברית"),
    Language("hi", "Hindi", "हिन्दी"),
    Language("hr", "Croatian", "hrvatski"),
    Language("hu", "Hungarian", "magyar"),
    Language("id", "Indonesian", "Bahasa Indonesia", ("bahasa",)),
    Language("it", "Italian", "italiano"),
    Language("ja", "Japanese", "日本語"),
    Language("ka", "Georgian", "ქართული"),
    Language("kn", "Kannada", "ಕನ್ನಡ"),
    Language("ko", "Korean", "한국어"),
    Language("ml", "Malayalam", "മലയാളം"),
    Language("mr", "Marathi", "मराठी"),
    Language("ms", "Malay", "Bahasa Melayu"),
    Language("nl", "Dutch", "Nederlands", ("flemish",)),
    Language("no", "Norwegian", "norsk"),
    Language("pa", "Punjabi", "ਪੰਜਾਬੀ", ("panjabi",)),
    Language("pl", "Polish", "polski"),
    Language("pt", "Portuguese", "português"),
    Language("ro", "Romanian", "română", ("moldovan",)),
    Language("ru", "Russian", "русский"),
    Language("sk", "Slovak", "slovenčina"),
    Language("sv", "Swedish", "svenska"),
    Language("ta", "Tamil", "தமிழ்"),
    Language("te", "Telugu", "తెలుగు"),
    Language("th", "Thai", "ไทย"),
    Language("tl", "Tagalog", "Tagalog", ("filipino", "pilipino")),
    Language("tr", "Turkish", "Türkçe"),
    Language("uk", "Ukrainian", "українська"),
    Language("vi", "Vietnamese", "Tiếng Việt"),
    # Mandarin only: Cartesia has no Cantonese voice language, so "Cantonese" is not offered.
    Language("zh", "Mandarin Chinese", "中文", ("mandarin", "chinese", "putonghua")),
)
_SONIC_36: tuple[Language, ...] = (Language("ur", "Urdu", "اردو"),)
_ENGLISH = Language(ENGLISH, "English", "English")


def supported() -> tuple[Language, ...]:
    """The languages a call can switch to with the configured voice model (English not included)."""
    extra = _SONIC_36 if settings.CARTESIA_MODEL.startswith("sonic-3.6") else ()
    return _TABLE + extra


def _norm(text: str) -> str:
    return re.sub(r"[^a-z]", "", (text or "").lower())


def find(name_or_code: str) -> Optional[Language]:
    """The language for "Bengali", "bangla", "bn", "Mandarin Chinese"…; English included. None = not offered."""
    key = _norm(name_or_code)
    if not key:
        return None
    if key in ("en", "english"):
        return _ENGLISH
    for lang in supported():
        if key in (lang.code, _norm(lang.name), *(_norm(a) for a in lang.aliases)):
            return lang
    return None


def is_english(code: Optional[str]) -> bool:
    return (code or ENGLISH).lower().startswith(ENGLISH)


def display_name(code: Optional[str]) -> str:
    lang = find(code or "")
    return lang.name if lang else (code or "English")


def names_for_prompt() -> str:
    """'Arabic, Bengali, …' for the prompt's Languages section."""
    return ", ".join(lang.name for lang in supported())
