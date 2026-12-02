"""A phone number the agent heard is checked before it's saved: a misheard or made-up one is asked again."""

import json

import pytest

from core.phone import caller_number
from core.repositories import Repos
from core.tools.registry import run_tool
from tests.test_dental_tools import _ctx, _tenant


@pytest.mark.parametrize("raw,country", [
    ("1234567891011", "AU"), ("1234567891011", "GB"), ("041234567", "AU"), ("12345", "AU"),
    ("07700 900123", "GB"),          # Ofcom's range for TV and drama: never a real line
])
def test_a_number_that_cant_exist_is_refused(raw, country):
    number, error = caller_number(raw, country=country)
    assert number == "" and error and error["error"] == "invalid_phone"
    assert "again" in error["message"] and "fake" in error["message"]     # told to re-ask, not to accuse


@pytest.mark.parametrize("raw,country,e164", [
    ("0412 345 678", "AU", "+61412345678"), ("02 9876 5432", "AU", "+61298765432"),
    ("07911 123456", "GB", "+447911123456"), ("020 7946 0018", "GB", "+442079460018"),
    ("+44 7911 123456", "AU", "+447911123456"),        # a visitor's number with its country code
    ("0412345678", "", "+61412345678"),               # practice country unknown: AU / UK are tried
])
def test_a_real_number_is_saved_as_e164(raw, country, e164):
    assert caller_number(raw, country=country) == (e164, None)


def test_no_number_given_falls_back_to_the_caller_id_unchanged():
    assert caller_number("", country="AU", caller_id="+61412345678") == ("+61412345678", None)
    assert caller_number(None, country="AU", caller_id="anonymous") == ("anonymous", None)   # never blocks
    assert caller_number("", country="AU") == ("", None)


def test_the_caller_id_in_national_form_is_the_caller_id():
    assert caller_number("0412 345 678", country="AU", caller_id="+61412345678") == ("+61412345678", None)


def test_the_error_offers_the_calling_number_only_when_there_is_one():
    _, with_id = caller_number("1234567891011", country="AU", caller_id="+61412345678")
    _, without = caller_number("1234567891011", country="AU")
    assert with_id and "calling from" in with_id["message"]
    assert without and "calling from" not in without["message"] and "Australia" in without["message"]


async def _call(ctx, name, args):
    return json.loads(await run_tool(ctx, name, args))


async def test_tools_refuse_a_made_up_number_and_save_nothing(db):
    t = _tenant()
    ctx = _ctx(t, phone=None)
    repos = Repos(db, t.id)
    r = await _call(ctx, "take_message", {"caller_name": "Sam", "callback_number": "1234567891011",
                                          "message": "Please call me back"})
    assert r["error"] == "invalid_phone"
    r = await _call(ctx, "triage_dental_emergency", {"symptom_summary": "toothache", "severity_level": "urgent",
                                                     "swelling_or_bleeding_red_flag": False,
                                                     "callback_phone": "1234567891011"})
    assert r["error"] == "invalid_phone"
    assert await repos.leads.count({}) == 0 and await repos.contacts.count({}) == 0


async def test_an_emergency_is_still_alerted_with_a_bad_number(db):
    r = await _call(_ctx(_tenant(), phone=None), "triage_dental_emergency",
                    {"symptom_summary": "bleeding won't stop", "severity_level": "urgent",
                     "swelling_or_bleeding_red_flag": True, "callback_phone": "1234567891011"})
    assert r["success"] and r["emergency_number"] == "000"


async def test_a_good_number_is_saved_in_e164(db):
    t = _tenant()
    r = await _call(_ctx(t, phone=None), "take_message", {"caller_name": "Sam", "callback_number": "0412 345 678",
                                                          "message": "Call me back"})
    assert r.get("success"), r
    msg = await Repos(db, t.id).messages.find_one({"caller_name": "Sam"})
    assert msg and msg["callback_number"] == "+61412345678"
