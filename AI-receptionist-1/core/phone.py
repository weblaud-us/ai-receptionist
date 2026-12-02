"""Phone-number helpers: normalisation, matching and masking."""

import re
from typing import Any, Dict, Optional, Tuple

_NON_DIGITS = re.compile(r"\D")
MARKETS = ("AU", "GB")          # a national number at a practice with no country set is tried in these


def digits(phone: Optional[str]) -> str:
    """Digits only. Strips 'whatsapp:', '+', spaces, dashes and a leading international '00'."""
    d = _NON_DIGITS.sub("", phone or "")
    if d.startswith("00"):
        d = d[2:]
    return d


def phones_match(a: Optional[str], b: Optional[str]) -> bool:
    """
    True when two phone numbers refer to the same line.

    Exact match on digits, or — when one side is written in national format with a leading
    0 (e.g. 01712345678 vs +8801712345678) — a match on the national significant number.
    """
    da, db = digits(a), digits(b)
    if len(da) < 7 or len(db) < 7:
        return False
    if da == db:
        return True
    for local, intl in ((da, db), (db, da)):
        if local.startswith("0") and not intl.startswith("0"):
            national = local.lstrip("0")
            if len(national) >= 7 and intl.endswith(national):
                return True
    return False


def mask_phone(phone: Optional[str]) -> str:
    """'+8801712345678' -> '+880•••••••5678'. Keeps the country prefix and last 4 digits."""
    if not phone:
        return ""
    plus = "+" if phone.strip().startswith("+") else ""
    d = digits(phone)
    if len(d) <= 4:
        return "•" * len(d)
    head = d[:3] if len(d) > 9 else ""
    return f"{plus}{head}{'•' * (len(d) - len(head) - 4)}{d[-4:]}"


def _region_of(phone: Optional[str]) -> str:
    from core.outbound import phones
    info = phones.parse(phone) if phone and phone.strip().startswith("+") else None
    return info.country if info else ""


def caller_number(raw: Any, *, country: str = "", caller_id: Optional[str] = None
                  ) -> Tuple[str, Optional[Dict[str, Any]]]:
    """(number to save, error for the model). A number the model heard and typed in is checked against the
    numbering plan of the practice's country (or the caller ID's, or AU / UK): a misheard or made-up one like
    1234567891011 comes back as an error telling the agent to ask again, and a good one is saved as E.164, the
    same form as the caller ID. No number given: the caller ID, unchanged ("" if there is none), so a withheld
    or odd caller ID never blocks a booking."""
    from core.outbound import phones

    given = str(raw or "").strip()[:32]
    if not given:
        return str(caller_id or "").strip()[:32], None
    if caller_id and phones_match(given, caller_id):
        return caller_id.strip()[:32], None
    region = (country or "").upper() or _region_of(caller_id)
    regions = [region] if region else ([] if given.startswith("+") else list(MARKETS))
    for r in regions or ["AU"]:          # a +number parses the same in any region
        info = phones.parse(given, r)
        if info is not None:
            return info.e164, None
    where = phones.country_name(region) if region and not given.startswith("+") else ""
    offer = " or offer to use the number they're calling from" if caller_id else ""
    return "", {
        "error": "invalid_phone",
        "message": (f"{given} ({len(digits(given))} digits) isn't a valid {where + ' ' if where else ''}phone number, "
                    "so nothing was saved. Don't call it fake. Say you didn't quite catch it, read back what you "
                    f"heard in small groups, and ask them to say it again slowly{offer}. A number from another "
                    "country needs its country code."),
    }
