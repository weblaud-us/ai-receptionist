"""core/integrations/speechify.py: the dashboard's Speechify voice list, and the per-country default voice."""


from config import settings
from core.integrations import speechify
from core.voices import default_voice, voice_for


def test_voices_are_english_with_their_accent_and_staff_picks_first():
    rows = [
        {"id": "imogen_32", "display_name": "Imogen", "gender": "female", "locale": "en-GB", "staff_pick_rank": 2,
         "preview_audio": "https://cdn.example/imogen.mp3", "type": "shared",
         "tags": ["gender:female", "age:middle-aged", "style:serene", "use-case:voice-agent", "label:new-voice"]},
        {"id": "beatrice_32", "display_name": "Beatrice", "gender": "female", "locale": "en-GB", "staff_pick_rank": 1},
        {"id": "zed", "display_name": "Zed", "gender": "male", "locale": "en-GB"},
        {"id": "pierre", "display_name": "Pierre", "gender": "male", "locale": "fr-FR"},
        {"id": "", "display_name": "No id"},
    ]
    voices = sorted((v for v in map(speechify._shape, rows) if v), key=speechify._order)
    assert [v["voice_id"] for v in voices] == ["beatrice_32", "imogen_32", "zed"]
    assert voices[1] == {"voice_id": "imogen_32", "name": "Imogen", "preview_url": "https://cdn.example/imogen.mp3",
                         "gender": "female", "accent": "British",
                         "description": "middle aged, serene, made for voice agents",
                         "category": "speechify", "staff_pick_rank": 2}
    assert speechify.accent_of("en-AU") == "Australian" and speechify.accent_of("en_IE") == "Irish"


def test_default_voice_follows_the_country(monkeypatch):
    monkeypatch.setattr(settings, "SPEECHIFY_VOICE_ID", "harper_32")
    monkeypatch.setattr(settings, "SPEECHIFY_VOICE_ID_GB", "beatrice_32")
    monkeypatch.setattr(settings, "SPEECHIFY_VOICE_ID_AU", "")      # unset: the platform default
    assert default_voice("speechify", "GB") == "beatrice_32"
    assert default_voice("speechify", "IE") == "beatrice_32"          # Irish practices borrow the British voice
    assert default_voice("speechify", "AU") == "harper_32"            # none set for AU yet: the platform default
    assert voice_for("speechify", "deepgram", "aura-2-pandora-en", "GB") == "beatrice_32"
    assert voice_for("speechify", "speechify", "imogen_32", "GB") == "imogen_32"


async def test_no_key_means_no_list(monkeypatch):
    monkeypatch.setattr(settings, "SPEECHIFY_API_KEY", "")
    speechify.reset_cache()
    assert await speechify.list_voices() == []
