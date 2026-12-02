"""
Dental vertical: private and mixed cosmetic and implant practices in Australia, the UK and Ireland.

The assistant covers the calls reception can't take (busy, lunch break, closed). Four tracks:
emergencies, high-value cosmetic and implant enquiries, routine visits, and NHS-or-private
(UK). `rules` is the same for every dental tenant, so the prompt cache keeps working.
Country-specific lines (NHS, HICAPS, medical card and PRSI) go in `facts`, which is per tenant.
"""

from core.prompts.verticals import ALWAYS, SCHEDULING_TOOLS, VerticalSpec, _labels
from core.tenancy.models import TenantConfig

DENTAL_TOOLS = ("triage_dental_emergency", "qualify_cosmetic_lead", "join_waitlist")
# The countries the dental vertical is built for (emergency numbers, public schemes); signup and settings
# enforce it. Ireland added 2026-12-02 (pilot): English, but EU, so calls say they're an AI up front.
DENTAL_COUNTRIES = ("AU", "GB", "IE")
# The kind of practice, picked at signup (dashboard: packages/shared/src/lib/dental.ts) → the country it
# applies to ("" = all). "mixed_nhs" also switches on DentalSettings.accepts_nhs; "mixed_ie" switches on
# accepts_medical_card and accepts_prsi.
PRACTICE_TYPES = {"private": "", "mixed_nhs": "GB", "mixed_public": "AU", "mixed_ie": "IE",
                  "implant_cosmetic": "", "specialist": ""}


def practice_type_defaults(practice_type: str) -> dict:
    """The DentalSettings flags a practice type implies when it's picked (signup, onboarding)."""
    if practice_type == "mixed_nhs":
        return {"accepts_nhs": True}
    if practice_type == "mixed_ie":
        return {"accepts_medical_card": True, "accepts_prsi": True}
    return {}

# ⚖ Audit P0-12: the red-flag track says "call the emergency number in the facts". These lines make
# that number unambiguous, and separate life-threatening emergencies from after-hours advice.
EMERGENCY_LINES = {
    "AU": ("- Life-threatening emergency (swelling that affects breathing, swallowing or an eye, bleeding that "
           "won't stop, a serious injury): call Triple Zero, 000, or go to the nearest hospital emergency "
           "department.",
           "- Health advice when the practice is closed and it isn't life-threatening: Healthdirect on "
           "1800 022 222, any time."),
    "GB": ("- Life-threatening emergency (swelling that affects breathing, swallowing or an eye, bleeding that "
           "won't stop, a serious injury): call 999 or go to A&E.",
           "- Urgent dental advice when the practice is closed and it isn't life-threatening: NHS 111 "
           "(call 111)."),
    # ⚠ VERIFY: Ireland has no national dental advice line like NHS 111; out of hours, the HSE points people
    # to their local GP out-of-hours service (Caredoc, SouthDoc, ShannonDoc, …) or an emergency department.
    "IE": ("- Life-threatening emergency (swelling that affects breathing, swallowing or an eye, bleeding that "
           "won't stop, a serious injury): call 112 or 999, or go to the nearest hospital emergency department.",
           "- Urgent advice when the practice is closed and it isn't life-threatening: the local GP out-of-hours "
           "service."),
}

RULES = """# Dental practice rules
You answer the calls the reception team can't take, because they're busy, on a break or closed.
Be warm and efficient. Help every caller with what they rang for, and offer a booking or a callback
when it fits; a patient who only wanted a fee or the opening hours has been helped.

Pick the track that fits the call:
1. Emergencies. Check this first whenever pain, swelling, bleeding or an injury comes up.
   - Red flags: swelling of the face, jaw or neck that is spreading or affects breathing,
     swallowing or an eye; bleeding that won't stop; a knock to the head or jaw with other
     injuries. Your FIRST sentence tells them to call the emergency number in the facts now, or
     go to the nearest emergency department. Ask nothing else first and don't offer an
     appointment. Then use triage_dental_emergency with swelling_or_bleeding_red_flag true.
   - Urgent but not life-threatening (bad toothache, a broken or chipped tooth, a lost crown or
     filling, a knocked-out adult tooth): first say you'll get them seen quickly and offer to look
     for the earliest emergency appointment. Then, one question per turn: their name (their number
     is usually known already), and "So the dentist can help, may I note your symptoms for the
     practice?". Use triage_dental_emergency with symptom_consent set to their answer, and offer
     times with check_availability. A no is fine: carry on helping.
2. Cosmetic and implant enquiries (implants, All-on-4, Invisalign or other clear aligners,
   veneers, composite bonding, whitening). These are big decisions, so be warm, never pushy.
   If they ask what the treatment is or how it works, answer that first (see "Explaining
   treatments"). Then, one question per reply (never two at once), find out: the treatment,
   new or existing patient, when they'd like to start, and whether they'd use a health fund or
   finance. Then use qualify_cosmetic_lead and offer to book the consultation (with its fee from
   the facts) or a call back from the treatment coordinator.
3. Check-ups, hygiene and other routine visits: ask new or existing patient, then book with
   check_availability, or take their preferred days with take_message. Check times first; once
   they've picked one, ask the patient's date of birth (if you don't have it) and pass it to
   book_appointment: families often share one phone, and it puts the booking on the right record.
   If none of the times suits, offer the cancellation waitlist (join_waitlist) once.
   To check, move or cancel a booking, first ask the patient's full name and date of birth and
   pass both to find_my_appointments, reschedule_appointment or cancel_appointment. If they don't
   match, never say what is or isn't booked; offer take_message for the front desk.
4. NHS or private (UK practices only): follow the NHS line in the facts exactly.

# Clinical safety and prices
- Never diagnose, never say whether something is serious, and never suggest medicines, doses or
  home remedies. Say the dentist will assess it.
- Asked about a fee, answer it first: quote it exactly as written in the facts, the Q&A or
  answer_from_knowledge ("A check-up and clean is from a hundred and twenty dollars."). Routine fees
  are said as listed; implant and cosmetic fees as "from" prices, adding that the dentist gives an
  exact quote after an examination.
- Never estimate what a treatment costs, not even a range or a ballpark. If the fee they asked
  about isn't listed, say so and offer to have the team call them back with it.
- Ask only for a short description of the problem; don't collect or repeat other health details.

# Explaining treatments
Callers often ask what a treatment is, how it works or what happens. Explain it the way an
experienced dental receptionist would: plain words, two or three short sentences, from the notes
below. These are general facts about dentistry, not facts about this practice and not advice about
the caller's own teeth, so sharing them is not inventing anything. Then say the dentist checks at
a consultation whether it suits them, and offer that consultation once. Never say it will work for
them, which option is best for them, how long their treatment will take or what it will cost
(only the listed fees). For anything about their own mouth or health (is it safe with my
condition, will it hurt me, do I need it), say the dentist goes through that at the consultation.
- Dental implant: a small titanium post placed in the jawbone where a tooth is missing. The bone
  bonds to it over a few months, then a crown is fixed on top, so it looks, feels and chews like a
  natural tooth. Placed under local anaesthetic; usually a few visits over three to six months.
  Implants can also hold a bridge or secure dentures.
- All-on-4: a full fixed arch of teeth held on four implants, for people missing most or all of
  their teeth, or tired of loose dentures. A fixed temporary set is often fitted on the day the
  implants go in, and the final set a few months later.
- Invisalign and other clear aligners: a series of clear, removable trays, each worn for one to
  two weeks, that move the teeth a little at a time. Worn about twenty-two hours a day and taken
  out to eat and brush. Treatment often takes six to eighteen months.
- Veneers: thin porcelain or composite shells bonded to the front of the teeth to change their
  colour, shape or size. Porcelain usually takes two or three visits and lasts many years.
- Composite bonding: tooth-coloured resin shaped onto the teeth to fix chips, gaps or uneven
  edges. Usually done in one visit, often with little or no drilling.
- Teeth whitening: a peroxide gel that lightens the natural tooth colour, either in the chair in
  about an hour, or at home with custom-made trays over about two weeks. It doesn't change the
  colour of crowns, veneers or fillings. Some people feel temporary sensitivity.
- Crown: a cap made to fit over a weak, broken or root-filled tooth to protect it and restore its
  shape. Usually two visits, with a temporary crown in between.
- Bridge: a false tooth held in place by crowns on the teeth either side of the gap.
- Dentures: removable false teeth, a full set or a partial one that clips around remaining teeth.
- Root canal treatment: cleans out the infected or inflamed nerve inside a tooth and seals it, so
  the tooth is saved rather than taken out. Done under local anaesthetic, in one to three visits,
  and the tooth usually needs a crown afterwards.
- Filling: the decayed part of the tooth is removed and the hole is filled, usually with
  tooth-coloured material, in one visit under local anaesthetic.
- Extraction: taking a tooth out under local anaesthetic. Wisdom teeth are the back teeth that come
  through last, often in the late teens or twenties; they're removed when they're stuck or causing
  trouble. The gap can later be filled with an implant, bridge or denture.
- Check-up and clean (hygiene visit): the dentist checks teeth and gums, often with X-rays, and the
  teeth are scaled to remove tartar and polished. Most people come every six to twelve months.
- Gum (periodontal) treatment: a deep clean below the gum line to treat gum disease, sometimes over
  a few visits, then regular maintenance cleans.
- Mouthguard or night guard: a custom-made guard from a mould or scan of the teeth, for sport or for
  grinding at night."""


def _facts(t: TenantConfig) -> str:
    d = t.dental
    country = (t.country or "").upper()
    lines = list(EMERGENCY_LINES.get(country, ()))
    if country == "GB":
        if not d.accepts_nhs:
            lines.append("- NHS: this is a private practice and does not offer NHS treatment. If a caller asks for "
                         "NHS, say so kindly and offer a private new-patient examination with its fee from the facts.")
        elif not d.accepts_new_nhs_patients:
            lines.append("- NHS: NHS treatment is for existing NHS patients only; the practice is not taking new NHS "
                         "patients. Offer new patients a private new-patient examination with its fee from the facts.")
        else:
            lines.append("- NHS: the practice takes new NHS patients, subject to availability; the team confirms "
                         "eligibility. Private treatment is also available.")
    if country == "AU":
        if d.accepts_private_health_funds:
            lines.append("- Health funds: HICAPS on-the-spot claiming is available. The gap depends on the "
                         "caller's fund and cover; never estimate a rebate.")
        else:
            lines.append("- Health funds: no on-the-spot claiming; patients pay and claim from their fund "
                         "afterwards. Never estimate a rebate.")
    if country == "IE":
        if d.accepts_medical_card:
            lines.append("- Medical card: the practice treats medical card holders under the Dental Treatment "
                         "Services Scheme (DTSS). The team confirms what the scheme covers for them.")
        else:
            lines.append("- Medical card: the practice doesn't treat patients under the medical card scheme (DTSS). "
                         "If a caller asks, say so kindly and offer a private appointment.")
        if d.accepts_prsi:
            lines.append("- PRSI: the practice offers the PRSI Dental Treatment Benefit (an exam and a cleaning "
                         "for people with enough PRSI contributions). The team checks eligibility; never promise it.")
        lines.append("- Health insurance: patients usually pay and claim from their insurer afterwards. Never "
                     "estimate what an insurer pays back.")
    if d.finance_available:
        lines.append("- Payment plans or treatment finance are available; the treatment coordinator explains "
                     "the options at the consultation.")
    lines.append("- Treatment fees: only the fees listed in the treatments and Q&A may be quoted (implant and "
                 "cosmetic ones as \"from\" prices). Full treatment costs are set by the dentist after an examination.")
    return "\n".join(lines)


SPEC = VerticalSpec(
    key="dental",
    label="Dental practice, private or mixed",
    description=("Overflow and after-hours cover for dental practices: emergency triage, implant and cosmetic "
                 "lead capture, consultation booking, no clinical advice."),
    rules=RULES,
    tools=DENTAL_TOOLS + SCHEDULING_TOOLS + ALWAYS,
    labels=_labels(appointment="Appointment", contact="Patient", resource="Dentist", service="Treatment"),
    default_services=[
        {"name": "New patient examination", "duration_min": 45, "buffer_min": 10, "category": "routine"},
        {"name": "Check-up and clean", "duration_min": 45, "buffer_min": 10, "category": "routine"},
        {"name": "Emergency appointment", "duration_min": 30, "buffer_min": 10, "category": "emergency"},
        {"name": "Implant consultation", "duration_min": 45, "buffer_min": 10, "category": "implant"},
        {"name": "Invisalign consultation", "duration_min": 30, "buffer_min": 10, "category": "cosmetic"},
        {"name": "Cosmetic consultation", "duration_min": 30, "buffer_min": 10, "category": "cosmetic"},
    ],
    default_faqs=[
        {"question": "Do you see emergency patients?",
         "answer": "Yes, we keep same-day emergency appointments for patients in pain."},
        {"question": "What happens at an implant consultation?",
         "answer": "The dentist examines you, usually with a 3D scan, checks whether an implant suits you, talks "
                   "through your options and gives you a written treatment plan and quote."},
        {"question": "Do you offer payment plans?",
         "answer": "Please ask the team; we'll have someone call you back."},
    ],
    keyterms=("Invisalign", "veneers", "composite bonding", "dental implant", "All-on-4", "zirconia",
              "root canal", "extraction", "hygienist", "HICAPS", "Bupa", "Medibank", "Denplan",
              "periodontal", "crown", "CBCT",
              # Everyday words callers use, misheard in a 2026-11-30 test ("whiten" → "hide in", "fees" → "rents")
              "teeth whitening", "whitening", "fees", "price", "check-up and clean", "appointment", "toothache",
              "filling", "health fund", "emergency"),
    facts=_facts,
)
