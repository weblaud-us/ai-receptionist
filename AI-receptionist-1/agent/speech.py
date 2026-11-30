"""
Clean LLM text before it is spoken (Roadmap Task 1.5, plan A2.6).

LiveKit's built-in transforms already drop markdown and emoji; this covers what they don't:
web addresses, '&', bullets and stray symbols that TTS would read aloud ("asterisk", "hash").

Numbers are spoken the way an Australian or British receptionist says them, whatever the voice
(Deepgram Aura has no text normalisation of its own; Cartesia reads these just as well):
    10:30am      → "ten thirty in the morning"      14:00 → "two in the afternoon"   12pm → "midday"
    $250 / £85   → "two hundred and fifty dollars" / "eighty-five pounds"
    $49.50       → "forty-nine dollars and fifty cents"
    0412 345 678 → "oh four one two, three four five, six seven eight"
    jane.smith@gmail.com → "jane dot smith at gmail dot com"     W1G 8YW → "W one G, eight Y W"

The text arrives as a token stream, so cleaning is safe on any partial chunk, and number
normalisation holds back only a trailing run that could still be part of a number ("10", ":30",
" am") until the next non-number text arrives: about one token of delay, and only around digits.
"""

from __future__ import annotations

import logging
import re
from typing import Any, AsyncIterable, AsyncIterator, Callable, Iterable, List, Optional

logger = logging.getLogger(__name__)

_URL_RE = re.compile(r"https?://\S+|www\.\S+")
_SYMBOLS_RE = re.compile(r"[*#_`~|<>\[\]{}•▪◦●]")


def clean_for_speech(text: str) -> str:
    if not text:
        return text
    text = _URL_RE.sub("our website", text)
    text = text.replace("&", " and ")
    text = _SYMBOLS_RE.sub(" ", text)
    # Collapse runs of spaces we introduced, but keep a single leading/trailing space: chunk
    # boundaries carry the word spacing ("Let" + " me" + " check").
    return re.sub(r" {2,}", " ", text)


# ── Numbers ──────────────────────────────────────────────────────────────────

_CURRENCY = {"$": ("dollar", "dollars", "cent", "cents"), "£": ("pound", "pounds", "penny", "pence"),
             "€": ("euro", "euros", "cent", "cents")}
_PRICE_RE = re.compile(r"(?<![\w$£€])(?:AU|A|US|NZ)?([$£€])\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{2}))?(?![\d,])")
_TIME_RE = re.compile(r"(?<![\d:])([01]?\d|2[0-3]):([0-5]\d)(?:\s?([aApP])\.?\s?[mM]\.?)?(?![\d:])")
_AMPM_RE = re.compile(r"(?<![\d:])(1[0-2]|0?[1-9])\s?([aApP])\.?\s?[mM]\.?(?![a-zA-Z])")
_PHONE_RE = re.compile(r"(?<![\w$£€.,:])\+?\d(?:[ \-]?\d){7,14}(?![\w])")
_EMAIL_RE = re.compile(r"(?<![\w.+-])([\w.+-]+)@([\w-]+(?:\.[\w-]+)+)(?![\w-])")
_POSTCODE_RE = re.compile(r"\b(GIR ?0AA|[A-Z]{1,2}\d[A-Z\d]?) ?(\d[A-Z]{2})\b")

# A trailing run that may still grow into one of the above: hold it back.
_HOLD_RE = re.compile(
    r"(?:(?:AU|A|US|NZ)?[$£€]|\+|\b(?:AU|A|US|NZ))?\d[\d ,.:\-]*(?:\s?[aApP]\.?\s?(?:[mM]\.?)?)?\s?$"
    r"|(?:(?:AU|A|US|NZ)?[$£€]|\+)\s?$"
    r"|\b[A-Z]{1,2}\d[A-Z\d]? ?(?:\d[A-Z]?)?$")          # a UK postcode's first half ("W1G", "W1G 8")
MAX_HOLD = 40

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
         "seventeen eighteen nineteen").split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_DIGIT = {str(i): w for i, w in enumerate(("oh one two three four five six seven eight nine").split())}


def number_words(n: int) -> str:
    """British / Australian style: 120 → "one hundred and twenty", 1250 → "one thousand two hundred and fifty"."""
    if n < 0:
        return "minus " + number_words(-n)
    if n < 20:
        return _ONES[n]
    if n < 100:
        tens, ones = divmod(n, 10)
        return _TENS[tens] + (f"-{_ONES[ones]}" if ones else "")
    if n < 1000:
        hundreds, rest = divmod(n, 100)
        return f"{_ONES[hundreds]} hundred" + (f" and {number_words(rest)}" if rest else "")
    for size, name in ((1_000_000_000, "billion"), (1_000_000, "million"), (1000, "thousand")):
        if n >= size:
            big, rest = divmod(n, size)
            tail = "" if not rest else (f" and {number_words(rest)}" if rest < 100 else f" {number_words(rest)}")
            return f"{number_words(big)} {name}{tail}"
    return str(n)


def _price(m: re.Match) -> str:
    one, many, sub_one, sub_many = _CURRENCY[m.group(1)]
    whole = int(m.group(2).replace(",", ""))
    out = f"{number_words(whole)} {one if whole == 1 else many}"
    cents = int(m.group(3) or 0)
    if cents:
        out += f" and {number_words(cents)} {sub_one if cents == 1 else sub_many}"
    return out


def _clock(hour: int, minute: int, half: str) -> str:
    """A time the way a receptionist says it. `half` is "a", "p" or "" (24-hour morning, no suffix)."""
    if half == "a" and hour == 12:
        return "midnight" if not minute else f"twelve {_minutes(minute)} at night"
    if half == "p" and hour == 12 and not minute:
        return "midday"
    words = number_words(hour) + (f" {_minutes(minute)}" if minute else "")
    if half == "a":
        return f"{words} in the morning"
    if half == "p":
        return f"{words} in the {'evening' if 6 <= hour <= 11 else 'afternoon'}"
    return words if minute else f"{words} o'clock"


def _minutes(minute: int) -> str:
    return f"oh {_ONES[minute]}" if minute < 10 else number_words(minute)


def _full_stop(m: re.Match) -> str:
    """The "." an "am." / "a.m." swallowed, when it also ended the sentence (end of text, or a capital next)."""
    if not m.group(0).endswith("."):
        return ""
    rest = m.string[m.end():]
    return "." if not rest or re.match(r"\s+[A-Z\"'(]", rest) else ""


def _time(m: re.Match) -> str:
    hour, minute, half = int(m.group(1)), int(m.group(2)), (m.group(3) or "").lower()
    if not half:
        if hour == 0:
            hour, half = 12, "a"
        elif hour >= 13:
            hour, half = hour - 12, "p"
        elif hour == 12:
            half = "p"
    return _clock(hour, minute, half) + _full_stop(m)


def _ampm(m: re.Match) -> str:
    return _clock(int(m.group(1)), 0, m.group(2).lower()) + _full_stop(m)


def _digit_groups(raw: str) -> List[str]:
    groups = [g for g in re.split(r"[ \-]", raw.lstrip("+")) if g]
    if len(groups) == 1:                      # one unbroken run: group it the way people read it
        d = groups[0]
        if len(d) == 10:
            return [d[:4], d[4:7], d[7:]]     # AU mobile 0412 345 678, UK landline-ish
        if len(d) == 11:
            return [d[:5], d[5:8], d[8:]]     # UK 07700 900 123
        return [d[i:i + 3] for i in range(0, len(d), 3)]
    return groups


def _phone(m: re.Match) -> str:
    raw = m.group(0)
    spoken = ", ".join(" ".join(_DIGIT[c] for c in g) for g in _digit_groups(raw))
    return ("plus " if raw.startswith("+") else "") + spoken


def _email(m: re.Match) -> str:
    def say(part: str) -> str:
        part = part.replace(".", " dot ").replace("-", " dash ").replace("_", " underscore ").replace("+", " plus ")
        return " ".join(part.split())
    return f"{say(m.group(1))} at {say(m.group(2))}"


def _postcode(m: re.Match) -> str:
    def say(code: str) -> str:
        return " ".join(_ONES[int(c)] if c.isdigit() else c for c in code.replace(" ", ""))
    return f"{say(m.group(1))}, {say(m.group(2))}"


def normalize_numbers(text: str) -> str:
    """Times, prices, phone numbers, emails and UK postcodes in words a TTS reads naturally. Complete
    text only (the guards and NumberBuffer hold back a word that may still be growing)."""
    if not text or not (any(c.isdigit() for c in text) or "@" in text):
        return text
    text = _EMAIL_RE.sub(_email, text)
    if not any(c.isdigit() for c in text):
        return text
    text = _POSTCODE_RE.sub(_postcode, text)
    text = _PRICE_RE.sub(_price, text)
    text = _TIME_RE.sub(_time, text)
    text = _AMPM_RE.sub(_ampm, text)
    return _PHONE_RE.sub(_phone, text)


class NumberBuffer:
    """Feed it stream chunks; it returns what is safe to speak now and keeps a possible number."""

    def __init__(self) -> None:
        self._buf = ""

    def push(self, chunk: str) -> str:
        self._buf += chunk
        m = _HOLD_RE.search(self._buf)
        if m and len(self._buf) - m.start() <= MAX_HOLD:
            ready, self._buf = self._buf[:m.start()], self._buf[m.start():]
        else:
            ready, self._buf = self._buf, ""
        return normalize_numbers(ready)

    def flush(self) -> str:
        rest, self._buf = self._buf, ""
        return normalize_numbers(rest)


# ── Clinical guard (audit VOICE-05) ──────────────────────────────────────────
# The prompt forbids medicines, doses and diagnoses; this is the last line of defence if the model
# says one anyway. It holds back only the last couple of words (no sentence buffering, so no added
# latency), and on a hit says one safe line instead and drops the rest of that sentence.

_MEDICINES = (r"ibuprofen|paracetamol|acetaminophen|panadol|panadeine|nurofen|advil|aspirin|codeine|tramadol|"
              r"oxycodone|amoxicillin|amoxycillin|augmentin|metronidazole|penicillin|clindamycin|antibiotics?|"
              r"painkillers?|pain ?killers?|anti-?inflammator(?:y|ies)|orajel|bonjela|clove oil")
_CONDITIONS = r"abscess|infection|infected|cavity|cavities|decay|gum disease|periodontitis|gingivitis|a crack|cracked|dry socket|pulpitis"
_GUARD_RE = re.compile(
    rf"\b(?:{_MEDICINES})\b"
    r"|\b\d+(?:\.\d+)?\s?(?:mg|milligrams?|mcg|micrograms?|ml|millilitres?|milliliters?)\b"
    r"|\b(?:\d+|one|two|three|four)\s(?:tablets?|capsules?|pills?)\b"
    rf"|\b(?:you(?:'ve| have)?|it(?:'s| is)|that(?:'s| is)|sounds like|could be|might be|probably)\s+"
    rf"(?:(?:probably|likely|just|definitely|possibly|got|have|has|an?|be|like)\s+){{0,3}}(?:{_CONDITIONS})\b",
    re.I)
_SENTENCE_END_RE = re.compile(r"[.!?](?:\s|$)")
SAFE_LINE = " The dentist will advise you on that when they see you."
GUARD_WINDOW_WORDS = 6          # the longest phrase: "you have probably got an abscess"
_WORD_RE = re.compile(r"\S+")
_STARTER_RE = re.compile(r"^(?:you(?:'ve)?|it(?:'s)?|that(?:'s)?|sounds|could|might|probably|take|"
                         r"\d[\d.,]*|one|two|three|four)$", re.I)


def _hold_from(buf: str, starter: re.Pattern[str] = _STARTER_RE, window: int = GUARD_WINDOW_WORDS) -> int:
    """Where to stop releasing text: the earliest word in the window that could start a match, or
    the last word if it may still be growing ("ibu" → "ibuprofen"). Everything else goes now."""
    words = list(_WORD_RE.finditer(buf))
    if not words:
        return len(buf)
    hold = len(buf) if buf[-1].isspace() else words[-1].start()
    for w in words[-window:]:
        if starter.match(w.group(0).strip(".,!?;:")):
            return min(hold, w.start())
    return hold


class PhraseGuard:
    """Feed it stream chunks; a sentence that matches `pattern` is replaced by `safe_line`. Holds back
    only the last few words that could still start a match (`starter`, `window`): no sentence
    buffering, so no added latency."""

    label = "Phrase guard"

    def __init__(self, pattern: re.Pattern[str], safe_line: str, *, starter: re.Pattern[str], window: int,
                 on_hit: Optional[Callable[[str], None]] = None) -> None:
        self._pattern, self._safe_line, self._starter, self._window = pattern, safe_line, starter, window
        self._buf = ""
        self._skipping = False
        self._on_hit = on_hit

    def _scan(self, final: bool) -> str:
        out = ""
        while True:
            if self._skipping:
                end = _SENTENCE_END_RE.search(self._buf)
                if not end:
                    if final:
                        self._buf = ""
                    return out
                self._buf = self._buf[end.end():]
                self._skipping = False
                out += " " if self._buf and not self._buf.startswith(" ") else ""
                continue
            m = self._pattern.search(self._buf)
            if m:
                logger.warning("%s replaced speech (matched %r)", self.label, m.group(0)[:40])
                if self._on_hit:
                    self._on_hit(m.group(0))
                start = max(self._buf.rfind(".", 0, m.start()), self._buf.rfind("?", 0, m.start()),
                            self._buf.rfind("!", 0, m.start()))
                out += self._buf[:start + 1] + self._safe_line   # what came before this sentence, then the safe line
                self._buf = self._buf[m.end():]
                self._skipping = True
                continue
            if final:
                out, self._buf = out + self._buf, ""
                return out
            # Release everything except what could still turn into a match: from the earliest
            # trigger word in the last few words ("you…", "I'm…", "400…"), or an unfinished word.
            cut = self.hold_from(self._buf)
            out, self._buf = out + self._buf[:cut], self._buf[cut:]
            return out

    def hold_from(self, buf: str) -> int:
        return _hold_from(buf, self._starter, self._window)

    def push(self, chunk: str) -> str:
        self._buf += chunk
        return self._scan(final=False)

    def flush(self) -> str:
        return self._scan(final=True)


class ToolTextGuard:
    """Text no caller should hear (comparison report item 8, after Dograh's spoken_tool_call_guard.py): a tool
    call the model wrote out as text instead of calling it, `{...}` JSON, `[pauses]`-style stage directions and
    `snake_case` tool names with their arguments. clean_for_speech only strips the brackets, so without this
    "book_appointment({"slot_id": ...})" would be read out as "book appointment slot id…". This happens more on
    the fallback LLM. Runs first, on the raw stream: braces and brackets are dropped with everything inside
    them (quote-aware), and the trailing word is held until it's whole, so a name split across chunks
    ("book_" + "appointment") is still caught. An e-mail address with an underscore is kept."""

    MAX_SKIP = 2000          # an unclosed brace this long is malformed: stop dropping
    MAX_HOLD = 300

    _IDENT = r"(?:\bfunctions\.|(?<![@.\w]))[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b(?![\w.+-]*@)"
    _CALL_RE = re.compile(_IDENT + r"(?:\s*\([^()]*\))?\.?")
    _OPEN_CALL_RE = re.compile(_IDENT + r"\s*\([^()]*$")

    def __init__(self, on_drop: Optional[Callable[[str], None]] = None) -> None:
        self.on_drop = on_drop
        self._buf = ""
        self._closer = ""          # "}" or "]" while skipping
        self._depth = 0
        self._skipped = 0
        self._in_str = False
        self._esc = False
        self.dropped = False

    def _hit(self, what: str) -> None:
        if not self.dropped:
            logger.warning("Dropped %s from the agent's speech", what)
        self.dropped = True
        if self.on_drop:
            self.on_drop(what)

    def _skip(self, ch: str) -> None:
        self._skipped += 1
        if self._closer == "}" and self._in_str:
            if self._esc:
                self._esc = False
            elif ch == "\\":
                self._esc = True
            elif ch == '"':
                self._in_str = False
        elif self._closer == "}" and ch == '"':
            self._in_str = True
        elif ch == ("{" if self._closer == "}" else "["):
            self._depth += 1
        elif ch == self._closer:
            self._depth -= 1
        if self._depth == 0 or self._skipped > self.MAX_SKIP:
            self._depth, self._closer, self._in_str, self._esc = 0, "", False, False

    def push(self, text: str) -> str:
        kept: List[str] = []
        for ch in text or "":
            if self._depth:
                self._skip(ch)
            elif ch in "{[":
                self._hit("JSON" if ch == "{" else "a bracketed aside")
                self._closer, self._depth, self._skipped = ("}" if ch == "{" else "]"), 1, 0
            else:
                kept.append(ch)
        text = self._buf + "".join(kept)
        cut = len(text)
        if (m := self._OPEN_CALL_RE.search(text)) and len(text) - m.start() <= self.MAX_HOLD:
            cut = m.start()                                   # "book_appointment(slot=…" waits for its ")"
        else:
            space = max(text.rfind(" "), text.rfind("\n"))
            if space < len(text) - 1:
                cut = space + 1 if space >= 0 else 0          # the last word may still be growing
            if len(text) - cut > self.MAX_HOLD:
                cut = len(text)
        ready, self._buf = text[:cut], text[cut:]
        return self._strip(ready)

    def flush(self) -> str:
        rest, self._buf = self._buf, ""
        self._depth, self._closer = 0, ""
        return self._strip(rest)

    def _strip(self, text: str) -> str:
        if not text:
            return text
        out = self._CALL_RE.sub("", text)
        if out != text:
            self._hit("a tool name")
        return out


class ClinicalGuard(PhraseGuard):
    """Replaces medicine / dose / diagnosis talk with SAFE_LINE."""

    label = "Clinical guard"

    def __init__(self, on_hit: Optional[Callable[[str], None]] = None) -> None:
        super().__init__(_GUARD_RE, SAFE_LINE, starter=_STARTER_RE, window=GUARD_WINDOW_WORDS, on_hit=on_hit)


# ── Honesty guard (owner's rule, 2026-11-29) ─────────────────────────────────
# The agent doesn't open by saying it's an AI, but it never claims to be a person and never denies being
# an AI. The prompts say so; this is the last line of defence if the model says it anyway. An honest
# "I'm an AI assistant, not a robot" passes, and so does "a real person will call you back".

_IM = r"\bi(?:['’]m|\s+am)\s+"
_HONESTY_RE = re.compile(
    _IM + r"(?:a\s+|an\s+)?(?:real|actual|live)\s+(?:person|human|receptionist|woman|man)\b"
    r"|" + _IM + r"(?:a\s+|only\s+|just\s+)?(?:human|person)\b"
    r"|" + _IM + r"not\s+(?:a\s+|an\s+)?(?:ai|a\.i\.|robot|bot|machine|computer|automated|artificial|recording|"
    r"virtual\s+assistant)\b"
    r"|\byou(?:['’]re|\s+are)\s+(?:talking|speaking)\s+(?:to|with)\s+(?:a\s+)?(?:real\s+)?(?:person|human)\b",
    re.I)
HONESTY_LINE = " I'm an AI assistant, actually."
HONESTY_WINDOW_WORDS = 7         # the longest phrase: "you are speaking with a real person"
_HONESTY_STARTER_RE = re.compile(r"^(?:i['’]m|you['’]re)$", re.I)
_PRONOUN_RE = re.compile(r"^(?:i|you)$", re.I)
_BE_RE = re.compile(r"^(?:am|are)$", re.I)


class HonestyGuard(PhraseGuard):
    """Replaces a claim to be a person (or a denial of being an AI) with HONESTY_LINE. "I" and "you" are
    everywhere, so only "I'm", "you're", or "I"/"you" before "am"/"are" (or still last) is held back:
    "I can book that…" streams straight on."""

    label = "Honesty guard"

    def __init__(self, on_hit: Optional[Callable[[str], None]] = None) -> None:
        super().__init__(_HONESTY_RE, HONESTY_LINE, starter=_HONESTY_STARTER_RE, window=HONESTY_WINDOW_WORDS,
                         on_hit=on_hit)

    def hold_from(self, buf: str) -> int:
        words = list(_WORD_RE.finditer(buf))
        if not words:
            return len(buf)
        growing = not buf[-1].isspace()           # the last word may still be half a word ("a" → "am")
        hold = words[-1].start() if growing else len(buf)
        recent = words[-self._window:]
        for i, w in enumerate(recent):
            word = w.group(0).strip(".,!?;:")
            if self._starter.match(word):
                return min(hold, w.start())
            if not _PRONOUN_RE.match(word):
                continue
            if i + 1 == len(recent):
                return min(hold, w.start())       # "I" / "you" is the last word: wait for the next one
            nxt = recent[i + 1].group(0).strip(".,!?;:").lower()
            partial = growing and i + 2 == len(recent)
            if _BE_RE.match(nxt) or (partial and ("am".startswith(nxt) or "are".startswith(nxt))):
                return min(hold, w.start())
        return hold


_HESITATION_RE = re.compile(r"(?<![\w'-])(?:u+m+|u+h+|e+r+m+|e+r+)(?![\w'-])[,.]?\s*", re.IGNORECASE)


class HesitationLimiter:
    """An occasional "um" sounds human; one in every reply sounds like a bad actor. Per call: at most one
    hesitation every `every` replies, and never in a reply that reads back digits (a number being confirmed
    must sound sure). Call `begin_reply()` once per reply."""

    def __init__(self, every: int = 3) -> None:
        self.every = every
        self._since = every               # replies since the last kept "um": the first one may keep one
        self._kept_this_reply = False

    def begin_reply(self) -> None:
        self._since += 1
        self._kept_this_reply = False

    def __call__(self, text: str) -> str:
        if not text or not _HESITATION_RE.search(text):
            return text
        reading_back = any(c.isdigit() for c in text)

        def keep_or_drop(m: re.Match) -> str:
            if not reading_back and not self._kept_this_reply and self._since >= self.every:
                self._kept_this_reply, self._since = True, 0
                return m.group(0)
            return ""
        return _HESITATION_RE.sub(keep_or_drop, text)


def pronouncer(entries: Iterable[Any]) -> Callable[[str], str]:
    """A practice's "say it like this" list as a function on spoken text: whole words, any case
    ("Mosman" → "Moz-man"). Longest first, so "Dr Okafor" wins over "Okafor"."""
    table: dict[str, str] = {}
    for e in entries or []:
        word = str(getattr(e, "word", None) or (e.get("word") if isinstance(e, dict) else "") or "").strip()
        say = str(getattr(e, "say", None) or (e.get("say") if isinstance(e, dict) else "") or "").strip()
        if word and say:
            table[word.lower()] = say
    if not table:
        return lambda s: s
    pattern = re.compile(r"(?<![\w'-])(" + "|".join(re.escape(w) for w in sorted(table, key=len, reverse=True))
                         + r")(?![\w'-])", re.IGNORECASE)
    return lambda s: pattern.sub(lambda m: table[m.group(1).lower()], s) if s else s


class _PassThrough:
    """NumberBuffer's interface, doing nothing: a reply in another language keeps its digits for the voice,
    which reads them in that language (English number words in a Bengali sentence would sound absurd)."""

    def push(self, chunk: str) -> str:
        return chunk

    def flush(self) -> str:
        return ""


async def clean_stream(text: AsyncIterable[str], on_guard: Optional[Callable[[str], None]] = None,
                       on_honesty: Optional[Callable[[str], None]] = None,
                       say_as: Optional[Callable[[str], str]] = None,
                       hesitations: Optional[HesitationLimiter] = None,
                       english: bool = True) -> AsyncIterator[str]:
    """Everything between the model and the voice, for one reply: symbols out, the clinical and honesty
    guards, the "um" limiter (per call), numbers in words, then the practice's own pronunciations
    (`say_as`). The guards hold back a word that may still be growing, so the later steps see whole words.
    `english=False` (a call switched to another language): no English number words and no "um" limiter."""
    tool_text = ToolTextGuard()
    clinical = ClinicalGuard(on_guard)
    honesty = HonestyGuard(on_honesty)
    numbers: Any = NumberBuffer() if english else _PassThrough()
    say = say_as or (lambda s: s)
    if not english:
        hesitations = None
    limit = hesitations or (lambda s: s)
    if hesitations is not None:
        hesitations.begin_reply()
    async for chunk in text:
        ready = numbers.push(limit(honesty.push(clinical.push(clean_for_speech(tool_text.push(chunk))))))
        if ready:
            yield say(ready)
    tail = limit(honesty.push(clinical.push(clean_for_speech(tool_text.flush())) + clinical.flush()) + honesty.flush())
    rest = numbers.push(tail) + numbers.flush()
    if rest:
        yield say(rest)


def honesty_counter(state: object) -> Callable[[str], None]:
    """on_honesty for clean_stream: counts the replacements on the call record."""
    def hit(_matched: str) -> None:
        try:
            state.honesty_guard_hits += 1          # type: ignore[attr-defined]
        except AttributeError:
            pass
    return hit
