/**
 * Sample calls (SampleCalls.astro). Each scenario has an AU, a UK and an Irish version. `at` is seconds from the
 * start, used to reveal lines in step with the (simulated or real) audio. The audio is rendered from
 * these lines by AI-receptionist-1/scripts/render_sample_calls.py: re-render whenever a line changes,
 * or the old recording plays under the new transcript (recordings.ts matches files by line count).
 * The practices and numbers are fictional (ACMA / Ofcom / ComReg reserved ranges).
 *
 * Agent lines follow the live agent: the greeting is TenantConfig.greeting_text (no "I'm an AI"
 * opener, except in Ireland, where the EU AI Act puts "virtual assistant" in it; the transcription notice
 * before the caller speaks) and fees follow the dental fee rule
 * (answer the question first, never estimate a treatment price, offer a callback for an unlisted fee).
 */
import { same, type Regional } from './regions';

export type Speaker = 'patient' | 'assistant' | 'system';

export interface Line {
  at: number;
  who: Speaker;
  text: string;
}

export interface CallScript {
  title: string;
  context: string;
  lines: Line[];
  outcome: string[];
  duration: number;
  /** e.g. "/audio/implant-price-au.mp3". Leave undefined until a real recording exists. */
  audio?: string;
}

export interface Scenario {
  id: string;
  tab: Regional<string>;
  script: Regional<CallScript>;
}

export const SCENARIOS: Scenario[] = [
  {
    id: 'implant-price',
    tab: same('Implant price question'),
    script: {
      au: {
        title: 'Implant price question',
        context: 'Tuesday 6:42 pm, after hours. The caller wants a full-arch price.',
        duration: 30,
        lines: [
          { at: 0, who: 'assistant', text: `Thanks for calling Harbourline Dental. We're closed at the moment, but I can book your appointment or take an urgent message for the team. Just so you know, this call is transcribed for the practice. How can I help?` },
          { at: 10, who: 'patient', text: 'I saw your ad for All-on-4. Roughly what does a full arch cost?' },
          {
            at: 14,
            who: 'assistant',
            text: `I don't have a price for a full arch, because it depends on your scans and the dentist's assessment. You'd get an exact quote at an implant consultation, which is $95, and you leave with a written plan and costs. Or I can have the team call you back about it.`,
          },
          { at: 22, who: 'patient', text: 'Okay. Anything on Thursday morning?' },
          { at: 25, who: 'assistant', text: 'Dr Patel has Thursday at 10:30. Shall I book that in for you?' },
          { at: 28, who: 'patient', text: 'Yes please.' },
        ],
        outcome: ['Booked in Cliniko: implant consultation, Thursday 10:30', 'Qualified as an implant lead, estimated value $5,000', 'Confirmation sent on WhatsApp'],
      },
      uk: {
        title: 'Implant price question',
        context: 'Tuesday 6:42 pm, after hours. The caller wants a full-arch price.',
        duration: 30,
        lines: [
          { at: 0, who: 'assistant', text: `Thanks for calling Wimpole Dental Rooms. We're closed at the moment, but I can book your appointment or take an urgent message for the team. Just so you know, this call is transcribed for the practice. How can I help?` },
          { at: 10, who: 'patient', text: 'I saw your advert for All-on-4. Roughly what does a full arch cost?' },
          {
            at: 14,
            who: 'assistant',
            text: `I don't have a price for a full arch, as it depends on your scans and the dentist's assessment. You'd get an exact quote at an implant consultation, which is £75, and you'll leave with a written plan and costs. Or I can ask the team to call you back about it.`,
          },
          { at: 22, who: 'patient', text: 'All right. Anything on Thursday morning?' },
          { at: 25, who: 'assistant', text: 'Dr Okafor has Thursday at 10:30. Shall I book that for you?' },
          { at: 28, who: 'patient', text: 'Yes, please.' },
        ],
        outcome: ['Booked in Cliniko: implant consultation, Thursday 10:30', 'Qualified as an implant lead, estimated value £3,500', 'Confirmation sent on WhatsApp'],
      },
      ie: {
        title: 'Implant price question',
        context: 'Tuesday 6:42 pm, after hours. The caller wants a full-arch price.',
        duration: 34,
        lines: [
          { at: 0, who: 'assistant', text: `Thanks for calling Ashgrove Dental. This is Ava, Ashgrove Dental's virtual assistant. We're closed at the moment, but I can book your appointment or take an urgent message for the team. Just so you know, this call is transcribed for the practice. How can I help?` },
          { at: 13, who: 'patient', text: 'I saw your ad for All-on-4. Roughly what does a full arch cost?' },
          {
            at: 17,
            who: 'assistant',
            text: `I don't have a price for a full arch, as it depends on your scans and the dentist's assessment. You'd get an exact quote at an implant consultation, which is €90, and you'll leave with a written plan and costs. Or I can ask the team to call you back about it.`,
          },
          { at: 26, who: 'patient', text: 'Grand. Anything on Thursday morning?' },
          { at: 29, who: 'assistant', text: 'Dr Byrne has Thursday at 10:30. Shall I book that for you?' },
          { at: 32, who: 'patient', text: 'Yes, please.' },
        ],
        outcome: ['Booked in Cliniko: implant consultation, Thursday 10:30', 'Qualified as an implant lead, estimated value €4,000', 'Confirmation sent on WhatsApp'],
      },
    },
  },
  {
    id: 'regional',
    tab: { au: 'Health fund question', uk: 'NHS question', ie: 'Medical card question' },
    script: {
      au: {
        title: 'Health fund question',
        context: 'Monday 1:05 pm, lunch break. A new patient asks about claiming.',
        duration: 22,
        lines: [
          { at: 0, who: 'patient', text: "Hi, do you take Bupa? And can I claim on the spot?" },
          {
            at: 4,
            who: 'assistant',
            text: 'Yes. We have HICAPS, so you can claim from Bupa or your other health fund at the end of the visit and pay only the gap. What you get back depends on your level of cover.',
          },
          { at: 13, who: 'patient', text: 'Great. I need a check-up and clean.' },
          { at: 16, who: 'assistant', text: 'Our next new-patient check-up and clean is Wednesday at 3:15. Would that suit?' },
          { at: 20, who: 'patient', text: 'Perfect.' },
        ],
        outcome: ['Booked in Cliniko: new patient exam and clean, Wednesday 3:15', 'Health fund noted on the booking'],
      },
      uk: {
        title: 'NHS question',
        context: 'Monday 1:05 pm, lunch break. The caller wants an NHS dentist.',
        duration: 24,
        lines: [
          { at: 0, who: 'patient', text: 'Hi, are you taking on new NHS patients?' },
          {
            at: 3,
            who: 'assistant',
            text: "We're not taking new NHS patients at the moment, I'm afraid. We do see private patients, and Denplan is available if you'd like to spread the cost. A new-patient examination is £75.",
          },
          { at: 12, who: 'patient', text: "What if I'd rather stay NHS?" },
          { at: 15, who: 'assistant', text: 'NHS 111 or the NHS website can help you find a practice nearby. Or I can book you in privately this week.' },
          { at: 21, who: 'patient', text: "Let's do private, then." },
        ],
        outcome: ['Booked in Cliniko: private new-patient examination, Thursday 9:00', 'Denplan interest noted for the team'],
      },
      ie: {
        title: 'Medical card question',
        context: 'Monday 1:05 pm, lunch break. A new patient asks about the medical card and PRSI.',
        duration: 27,
        lines: [
          { at: 0, who: 'patient', text: 'Hi, do you take the medical card?' },
          {
            at: 3,
            who: 'assistant',
            text: "We don't treat patients under the medical card scheme, I'm afraid. We do offer the PRSI Dental Treatment Benefit, and the team checks your eligibility with you when you come in.",
          },
          { at: 12, who: 'patient', text: "I'm working, so I'd have PRSI. Can I get a check-up?" },
          { at: 16, who: 'assistant', text: 'Of course. Our next new-patient check-up is Wednesday at 3:15. Would that suit?' },
          { at: 23, who: 'patient', text: 'Perfect.' },
        ],
        outcome: ['Booked in Cliniko: new-patient check-up, Wednesday 3:15', 'PRSI eligibility to check, noted for the team'],
      },
    },
  },
  {
    id: 'emergency',
    tab: { au: 'Emergency (000)', uk: 'Emergency (999)', ie: 'Emergency (112)' },
    script: {
      au: {
        title: 'Emergency red flag',
        context: 'Saturday 9:20 pm. The caller describes swelling that affects swallowing.',
        duration: 16,
        lines: [
          { at: 0, who: 'patient', text: "My face has swollen up since this morning and it's getting hard to swallow." },
          {
            at: 4,
            who: 'assistant',
            text: "Please hang up and call 000 now. Swelling that affects swallowing needs emergency care straight away. I'm alerting the practice so they can follow up with you.",
          },
          { at: 12, who: 'patient', text: 'Okay, calling now.' },
        ],
        outcome: ['Told to call 000 in the first sentence', 'Urgent alert sent to the practice owner', 'No booking attempted'],
      },
      uk: {
        title: 'Emergency red flag',
        context: 'Saturday 9:20 pm. The caller describes swelling that affects swallowing.',
        duration: 16,
        lines: [
          { at: 0, who: 'patient', text: "My face has swollen up since this morning and it's getting hard to swallow." },
          {
            at: 4,
            who: 'assistant',
            text: "Please hang up and call 999 now. Swelling that affects swallowing needs emergency care straight away. I'm alerting the practice so they can follow up with you.",
          },
          { at: 12, who: 'patient', text: 'Okay, calling now.' },
        ],
        outcome: ['Told to call 999 in the first sentence', 'Urgent alert sent to the practice owner', 'Other urgent problems out of hours are pointed to NHS 111'],
      },
      ie: {
        title: 'Emergency red flag',
        context: 'Saturday 9:20 pm. The caller describes swelling that affects swallowing.',
        duration: 17,
        lines: [
          { at: 0, who: 'patient', text: "My face has swollen up since this morning and it's getting hard to swallow." },
          {
            at: 4,
            who: 'assistant',
            text: "Please hang up and call 112 or 999 now. Swelling that affects swallowing needs emergency care straight away. I'm alerting the practice so they can follow up with you.",
          },
          { at: 13, who: 'patient', text: 'Okay, calling now.' },
        ],
        outcome: ['Told to call 112 or 999 in the first sentence', 'Urgent alert sent to the practice owner', 'Other urgent problems out of hours are pointed to the GP out-of-hours service'],
      },
    },
  },
];

export const SPEAKER_LABEL: Record<Speaker, string> = {
  patient: 'Caller',
  /** The demo practices' agent, as on the live demo (AI-receptionist-1/scripts/seed_web_demo.py). */
  assistant: 'Ava',
  system: 'System',
};
