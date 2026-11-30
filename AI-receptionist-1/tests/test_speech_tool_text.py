"""agent/speech.py ToolTextGuard: tool calls written out as text, JSON and stage directions are never spoken."""

import pytest

from agent.speech import ToolTextGuard, clean_stream


async def _speak(*chunks: str) -> str:
    async def gen():
        for c in chunks:
            yield c
    return "".join([c async for c in clean_stream(gen())])


def _words(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize("chunks", [
    ('functions.book_appointment({"slot_id": "r1_20261201T1000", "name": "Sam"}) ', "You're booked."),
    ("book_", "appointment(", 'slot_id="r1", name="Sam"', ") You're booked."),
    ('{"tool": "check_availability", ', '"args": {"date": "2026-12-01"}} ', "You're booked."),
    ("[pauses] ", "You're booked."),
])
async def test_a_tool_call_written_as_text_is_not_read_out(chunks):
    assert _words(await _speak(*chunks)) == "You're booked."


async def test_an_email_with_an_underscore_is_still_read_back():
    out = await _speak("Your e-mail is jane_smith@", "gmail.com, is that right?")
    assert "jane" in out and "smith" in out and "gmail" in out


async def test_ordinary_speech_passes_through_unchanged():
    text = "Sure, we have Tuesday at ten thirty in the morning or Wednesday at two. Which suits you?"
    assert _words(await _speak(*[w + " " for w in text.split()])) == text


async def test_quotes_and_braces_inside_json_strings_dont_end_it_early():
    out = await _speak('{"note": "a } inside \\" quotes"} Done.')
    assert _words(out) == "Done."


def test_an_unclosed_brace_stops_dropping_eventually():
    g = ToolTextGuard()
    assert g.push("{" + "x" * (ToolTextGuard.MAX_SKIP + 10)) == ""
    assert "after" in g.push(" after ") + g.flush()
