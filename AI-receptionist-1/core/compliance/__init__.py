"""
Legal and compliance in the product (Roadmap Phase 6, §11). Market rules and the documents themselves
are in docs/COMPLIANCE.md and docs/legal/; this package is the part code must enforce.

    legal.py          versions of the published documents, sub-processor list, who accepted what
    optout.py         consent revocation from any channel (SMS STOP, WhatsApp, the voice opt-out) → one list
    subjects.py       data subject requests: find / export / erase everything about one phone number
    retention.py      per-business recording retention (transcripts: services/tenant_jobs.purge_transcripts)
    ai_disclosure.py  where a call must say it's an AI up front (everywhere else: whenever asked)

Already enforced elsewhere: the AI said whenever asked and never denied (the prompts, and
agent/speech.HonestyGuard), the transcription notice (TenantConfig.greeting_text), emergency rule and
"ask for a person" in the base prompt (core/prompts/builder.py), the outbound compliance gate
(core/outbound/gate.py), offboarding deletion (core/services/offboarding.py).
"""
