/**
 * FAQ copy. The front page is deliberately short, so the detail visitors may still want lives here:
 * how forwarding works, what happens after a call, where patient data is stored and how the pilot works.
 * Claims follow the copy rules in README.md (no ZDR unless CLAIM_ZDR, data location with its caveat,
 * no statistics, "pilot" never "free trial"). The AI-disclosure answer follows the 2026-11-29 rule in
 * AI-receptionist-1/core/tenancy/models.py (greeting_text): calls don't open with "I'm an AI"; the agent
 * says so whenever asked and never claims to be a person. Irish calls are the exception (EU AI Act): their
 * greeting says it's the practice's virtual assistant.
 */
import { OVERAGE_PER_MIN, PLANS, TRIAL } from './plans';
import { REGION, money, same, type Region, type Regional } from './regions';
import { BRAND, CLAIM_ZDR, LINKS, legalHref } from './site';

export interface Faq {
  /** Anchor: the answer is at #faq-<id>. */
  id: string;
  q: string;
  a: Regional<string>;
  links?: { label: string; href: string }[];
}

/** Shared with the Safety section, so the claim follows CLAIM_ZDR in one place. */
export const TRAINING_NOTE = CLAIM_ZDR
  ? 'Speech and language providers process calls under zero-data-retention terms and never train on them.'
  : "Your patients' calls are never used to train anyone's AI models.";
const dataAnswer = (law: string, region: Region) =>
  `The database, transcripts and servers are in ${REGION[region].hosting.detail}; speech and language models run where each provider hosts them. ` +
  `Calls are never recorded, only transcribed, and callers hear that before they say anything. Transcripts are deleted after 90 days by default ` +
  `(you can choose 30, 60 or 90), and transcripts and the notes taken from patients are encrypted at rest, readable only by your authorised staff. ` +
  `${TRAINING_NOTE} You can find, export or erase everything held about a patient. ${law} Your practice is the data controller, and we act as ` +
  `your processor under a data processing agreement.`;

const PILOT_ANSWER_DIARY = `The pilot runs for ${TRIAL.days} days with your first ${TRIAL.minutes} minutes included. A card is required and the monthly plan starts on day ${TRIAL.days + 1}; cancel during the pilot and the monthly fee is never charged. The one-time onboarding fee is charged at sign-up and covers call forwarding, the diary connection, your treatment menu and fees, voice and greeting tuning, and a test-call review. You can start with lunch breaks and evenings only, without touching daytime reception.`;

const VOICE_ANSWER = `It speaks in a natural voice, replies in about a second and knows dental words like Invisalign, zirconia and periodontal. It doesn't open by announcing that it's an AI. If a caller asks, it always says it's the practice's AI assistant, and it never claims to be a person. Play the sample calls above and judge for yourself.`;

export const FAQS: Faq[] = [
  {
    id: 'phones',
    q: 'How does it work with our phones?',
    a: same(
      `You keep your existing number. Most phone systems can forward a call when the line is busy or nobody picks up after a set number of rings (four works well), and forward every call over lunch and after hours. Set your opening hours and lunch break in the dashboard, and callers hear the right greeting for the time of day. We set up the forwarding with you during onboarding.`,
    ),
  },
  {
    id: 'voice',
    q: 'Will it sound robotic to my patients?',
    a: {
      au: VOICE_ANSWER,
      uk: VOICE_ANSWER,
      ie: `It speaks in a natural voice, replies in about a second and knows dental words like Invisalign, zirconia and periodontal. As EU law requires, the greeting says it's the practice's virtual assistant; it answers honestly whenever asked and never claims to be a person. Play the sample calls above and judge for yourself.`,
    },
  },
  {
    id: 'person',
    q: 'What if a caller wants to speak to a person?',
    a: same(
      `Add your staff line in the dashboard and Ava transfers callers who ask for a person. Without one, or when nobody is free, she takes a message with a callback number, reads the number back to check it, and your team sees it in the dashboard straight away.`,
    ),
  },
  {
    id: 'control',
    q: 'Can we control what Ava says?',
    a: same(
      `Yes. In the dashboard you set her name, voice and tone, the greeting, your opening hours and lunch break, your treatments and “from” fees, and what callers are told in an emergency. Leave a fee out and she offers a consultation or a callback instead of quoting one.`,
    ),
  },
  {
    id: 'team',
    q: 'Will my receptionists feel threatened?',
    a: same(
      `It takes the calls they can't: when every line is busy, over lunch and after you close. Your team keeps the front desk, and instead of a voicemail backlog they find consults already booked, with notes, in the diary. It's cover, and that's the honest way to introduce it to your team.`,
    ),
  },
  {
    id: 'diary',
    q: 'How does it connect to Cliniko or Dentally?',
    a: {
      au: `Paste a Cliniko API key into the dashboard. ${BRAND} reads your practitioners, appointment types and live availability, keeps lunch clear, and books the right appointment with the right dentist. Dentally is in early access; until it's switched on for your practice, the built-in diary syncs with Google Calendar.`,
      uk: `Dentally is in early access: we connect it during onboarding once your practice is approved. Cliniko practices paste an API key into the dashboard and ${BRAND} books straight into the diary. In the meantime the built-in diary syncs with Google Calendar.`,
      ie: `Dentally is in early access: we connect it during onboarding once your practice is approved. Cliniko practices paste an API key into the dashboard and ${BRAND} books straight into the diary. In the meantime the built-in diary syncs with Google Calendar.`,
    },
  },
  {
    id: 'after',
    q: 'What happens after each call?',
    a: same(
      `The transcript and a short summary are in your dashboard the moment the caller hangs up, so reception can see what was booked. Implant and cosmetic enquiries are flagged as leads with their estimated value, ready for a follow-up call. Urgent problems alert the team by e-mail or WhatsApp. Connect your practice's WhatsApp and patients get the time and the dentist seconds after the call, with no clinical details.`,
    ),
  },
  {
    id: 'emergency',
    q: 'What if a patient has an emergency, or asks for a price?',
    a: {
      au: `If a caller describes swelling that affects breathing or swallowing, heavy bleeding or facial trauma, the first thing it says is to call 000, and it alerts the practice straight away. Other urgent problems get your earliest same-day slot, and out of hours they're also pointed to Healthdirect on 1800 022 222. It answers fee questions from the prices you list (consultation fees and “from” prices) and never estimates a treatment cost or gives clinical advice.`,
      uk: `If a caller describes swelling that affects breathing or swallowing, heavy bleeding or facial trauma, the first thing it says is to call 999, and it alerts the practice straight away. Out of hours, other urgent problems are pointed to NHS 111. It answers fee questions from the prices you list (consultation fees and “from” prices) and never estimates a treatment cost or gives clinical advice.`,
      ie: `If a caller describes swelling that affects breathing or swallowing, heavy bleeding or facial trauma, the first thing it says is to call 112 or 999, and it alerts the practice straight away. Out of hours, other urgent problems are also pointed to the local GP out-of-hours service. It answers fee questions from the prices you list (consultation fees and “from” prices) and never estimates a treatment cost or gives clinical advice.`,
    },
  },
  {
    id: 'data',
    q: 'Where is patient data stored, and who can see it?',
    a: {
      au: dataAnswer('It is built to the Privacy Act 1988 and the Australian Privacy Principles, including APP 8 on overseas disclosure.', 'au'),
      uk: dataAnswer('It is built to UK GDPR, with health data treated as special category data under Article 9.', 'uk'),
      ie: dataAnswer('It is built to the GDPR, with health data treated as special category data under Article 9.', 'ie'),
    },
    links: [
      { label: 'Security overview', href: legalHref('security') },
      { label: 'Sub-processors', href: legalHref('subprocessors') },
      { label: 'Data processing agreement', href: LINKS.dpa },
      { label: 'Privacy policy', href: LINKS.privacy },
    ],
  },
  {
    id: 'pilot',
    q: 'How does the pilot work, and what does onboarding include?',
    a: {
      au: `The pilot runs for ${TRIAL.days} days with your first ${TRIAL.minutes} minutes included. A card is required and the monthly plan starts on day ${TRIAL.days + 1}; cancel during the pilot and the monthly fee is never charged. The one-time onboarding fee is charged at sign-up and covers call forwarding, the Cliniko connection, your treatment menu and fees, voice and greeting tuning, and a test-call review. You can start with lunch breaks and evenings only, without touching daytime reception.`,
      uk: PILOT_ANSWER_DIARY,

      ie: PILOT_ANSWER_DIARY,
    },
    links: [
      { label: 'Subscription and billing policy', href: LINKS.subscription },
      { label: 'Terms of service', href: LINKS.terms },
    ],
  },
  {
    id: 'minutes',
    q: 'What happens if we go over our minutes?',
    a: {
      au: `${PLANS.map((p) => `${p.name} includes ${p.includedMinutes.toLocaleString('en-AU')} minutes a month`).join(' and ')}. Extra minutes are ${money('au', OVERAGE_PER_MIN.au, { cents: true })} each. Only the calls ${BRAND} answers use minutes; calls your team picks up don't.`,
      uk: `${PLANS.map((p) => `${p.name} includes ${p.includedMinutes.toLocaleString('en-GB')} minutes a month`).join(' and ')}. Extra minutes are ${money('uk', OVERAGE_PER_MIN.uk, { cents: true })} each. Only the calls ${BRAND} answers use minutes; calls your team picks up don't.`,
      ie: `${PLANS.map((p) => `${p.name} includes ${p.includedMinutes.toLocaleString('en-IE')} minutes a month`).join(' and ')}. Extra minutes are ${money('ie', OVERAGE_PER_MIN.ie, { cents: true })} each. Only the calls ${BRAND} answers use minutes; calls your team picks up don't.`,
    },
  },
];
