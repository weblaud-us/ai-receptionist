"""Plan A2.6 and 2026-11-29 §6: numbers spoken the way an AU / UK receptionist says them, on any voice, from a
token stream."""

import pytest

from agent.speech import NumberBuffer, clean_stream, normalize_numbers, number_words


@pytest.mark.parametrize("text,spoken", [
    ("Tuesday at 10:30am?", "Tuesday at ten thirty in the morning?"),
    ("Tuesday at 10:30 AM?", "Tuesday at ten thirty in the morning?"),
    ("How about 9:05 a.m.", "How about nine oh five in the morning."),
    ("At 9am. Then 3pm.", "At nine in the morning. Then three in the afternoon."),
    ("Is 9 a.m. or later okay?", "Is nine in the morning or later okay?"),
    ("We open at 14:00.", "We open at two in the afternoon."),
    ("Is 12:15 okay?", "Is twelve fifteen in the afternoon okay?"),
    ("Is 10:00 okay?", "Is ten o'clock okay?"),
    ("Any time after 3pm works.", "Any time after three in the afternoon works."),
    ("How about 6:30pm?", "How about six thirty in the evening?"),
    ("We close at 12pm today.", "We close at midday today."),
    ("Open until 00:00.", "Open until midnight."),
    ("The consult is $250.", "The consult is two hundred and fifty dollars."),
    ("It's £85 for an exam.", "It's eighty-five pounds for an exam."),
    ("Whitening from $1,250.", "Whitening from one thousand two hundred and fifty dollars."),
    ("A$49.50 deposit", "forty-nine dollars and fifty cents deposit"),
    ("£1 booking fee", "one pound booking fee"),
    ("Call us on 0412 345 678.", "Call us on oh four one two, three four five, six seven eight."),
    ("Or 0412345678", "Or oh four one two, three four five, six seven eight"),
    ("Ring +44 20 7946 0958", "Ring plus four four, two oh, seven nine four six, oh nine five eight"),
    ("UK mobile 07700900123", "UK mobile oh seven seven oh oh, nine oh oh, one two three"),
    ("Is it jane.smith@gmail.com?", "Is it jane dot smith at gmail dot com?"),
    ("Send it to bookings@harbour-line.com.au.", "Send it to bookings at harbour dash line dot com dot au."),
    ("We're at 40 Wimpole Street, W1G 8YW.", "We're at 40 Wimpole Street, W one G, eight Y W."),
])
def test_numbers_are_spoken_naturally(text, spoken):
    assert normalize_numbers(text) == spoken


@pytest.mark.parametrize("n,words", [
    (0, "zero"), (7, "seven"), (15, "fifteen"), (20, "twenty"), (45, "forty-five"), (100, "one hundred"),
    (120, "one hundred and twenty"), (999, "nine hundred and ninety-nine"), (1000, "one thousand"),
    (1005, "one thousand and five"), (4500, "four thousand five hundred"), (18500, "eighteen thousand five hundred"),
    (2_000_000, "two million"),
])
def test_number_words_are_british_style(n, words):
    assert number_words(n) == words


@pytest.mark.parametrize("text", [
    "We're open 9 to 5 on weekdays.",                # plain small numbers
    "It takes about 45 minutes.",
    "Booking for 2026, the 14th of December.",
    "No numbers here at all.",
])
def test_ordinary_numbers_are_left_alone(text):
    assert normalize_numbers(text) == text


def _stream(chunks):
    buf = NumberBuffer()
    out = [buf.push(c) for c in chunks]
    out.append(buf.flush())
    return out


def test_a_time_split_across_tokens_is_held_until_complete():
    out = _stream(["How about Tuesday at ", "10", ":", "30", " am", ", or Wednesday?"])
    assert "".join(out) == "How about Tuesday at ten thirty in the morning, or Wednesday?"
    assert out[0] == "How about Tuesday at "         # text before the number is not delayed


def test_a_price_and_a_phone_number_split_across_tokens():
    assert "".join(_stream(["That's ", "$", "2", "50", " for the consult."])) == \
        "That's two hundred and fifty dollars for the consult."
    assert "".join(_stream(["Your number is 04", "12 345", " 678", ", is that right?"])) == \
        "Your number is oh four one two, three four five, six seven eight, is that right?"


def test_a_postcode_split_across_tokens_is_held_until_complete():
    assert "".join(_stream(["It's ", "W1G", " 8", "YW", " in Marylebone."])) == "It's W one G, eight Y W in Marylebone."


def test_a_practices_pronunciations_apply_to_whole_words_in_any_case():
    from agent.speech import pronouncer

    say = pronouncer([{"word": "Mosman", "say": "Moz-man"}, {"word": "Dr Okafor", "say": "Doctor Oh-KAH-for"},
                      {"word": "Okafor", "say": "Oh-KAH-for"}])
    assert say("We're in Mosman, near mosman wharf.") == "We're in Moz-man, near Moz-man wharf."
    assert say("Dr Okafor or Mrs Okafor?") == "Doctor Oh-KAH-for or Mrs Oh-KAH-for?"     # longest first
    assert say("Mosmanite") == "Mosmanite"                                               # whole words only
    assert pronouncer([])("Mosman") == "Mosman"


def test_pronunciations_are_cleaned_deduplicated_and_capped():
    from core.tenancy.models import MAX_PRONUNCIATIONS, AgentConfig

    a = AgentConfig(pronunciations=[{"word": "  Mosman ", "say": " Moz-man "}, {"word": "mosman", "say": "again"},
                                    {"word": "", "say": "x"}, {"word": "x", "say": ""}])
    assert [p.model_dump() for p in a.pronunciations] == [{"word": "Mosman", "say": "Moz-man"}]
    many = AgentConfig(pronunciations=[{"word": f"w{i}", "say": "s"} for i in range(80)])
    assert len(many.pronunciations) == MAX_PRONUNCIATIONS


async def test_clean_stream_applies_the_practices_pronunciations_after_the_numbers():
    from agent.speech import pronouncer

    async def chunks():
        for c in ["Our Mos", "man clinic is ", "open at 9:30am."]:
            yield c
    say = pronouncer([{"word": "Mosman", "say": "Moz-man"}])
    text = "".join([c async for c in clean_stream(chunks(), say_as=say)])
    assert text == "Our Moz-man clinic is open at nine thirty in the morning."


def test_an_um_now_and_then_but_never_every_reply_and_never_in_a_read_back():
    from agent.speech import HesitationLimiter

    limit = HesitationLimiter(every=3)
    said = []
    for reply in ["Um, let me see.", "Um, sure.", "Uh, okay.", "Um, so we have a few options.", "Er, right."]:
        limit.begin_reply()
        said.append(limit(reply))
    assert said == ["Um, let me see.", "sure.", "okay.", "Um, so we have a few options.", "right."]
    limit.begin_reply()
    limit.begin_reply()
    limit.begin_reply()
    assert limit("Um, that's oh four one two, 345 678?") == "that's oh four one two, 345 678?"   # digits: sound sure
    limit.begin_reply()
    assert limit("Um, um, okay.") == "Um, okay."                                                # one per reply at most
    assert limit("Umbrella is fine.") == "Umbrella is fine."                                    # whole words only


async def test_an_email_from_the_model_is_read_out_whole():
    async def chunks():
        for c in ["Sure, I'll send it to ", "jane", ".", "smith", "@", "gmail", ".com", ", is that right?"]:
            yield c
    text = "".join([c async for c in clean_stream(chunks())])
    assert text == "Sure, I'll send it to jane dot smith at gmail dot com, is that right?"


def test_text_without_digits_streams_through_untouched():
    out = _stream(["Let", " me", " see", " what", " we", " have."])
    assert out[:6] == ["Let", " me", " see", " what", " we", " have."]


def test_a_long_digit_run_is_not_held_forever():
    out = _stream(["1 2 3 4 5 6 7 8 9 " * 6, "done"])
    assert out[0]                                      # past MAX_HOLD it is released


async def test_clean_stream_cleans_and_normalises():
    async def chunks():
        for c in ["**Sure** — ", "the fee is ", "$", "85", ". See www.example.com", " & ", "ring 0412 345 678"]:
            yield c

    text = "".join([c async for c in clean_stream(chunks())])
    assert "eighty-five dollars" in text and "our website" in text and " and " in text and "*" not in text
    assert text.endswith("oh four one two, three four five, six seven eight")
