import {
  VITE_API_URL,
  VITE_BOOK_DEMO_URL,
  VITE_CLAIM_ZDR,
  VITE_DASHBOARD_LOGIN_URL,
  VITE_DASHBOARD_SIGNUP_URL,
  VITE_DEMO_CALL_URL,
  VITE_DEMO_PHONE_AU,
  VITE_DEMO_PHONE_IE,
  VITE_DEMO_PHONE_UK,
  VITE_DPA_URL,
  VITE_GOOGLE_CLIENT_ID,
  VITE_PRIVACY_URL,
  VITE_SITE_URL,
  VITE_TERMS_URL,
  VITE_WEB_DEMO,
} from 'astro:env/client';
import type { Region } from './regions';
import { REGION } from './regions';
import type { PlanKey } from './plans';

/** The product name. Change it here; nothing else on the site hard-codes it. */
export const BRAND = 'LaudLine';
export const YEAR = 2026;

/**
 * The legal documents, published at /legal/<key> (pages/legal/[doc].astro). Their text is edited in the
 * platform dashboard (Legal documents) and read from the API; `footer` ones are linked from every page.
 * Security overview and Sub-processors are in the footer because the front page no longer has its own
 * privacy section (FAQ "Where is patient data stored" links to them too).
 */
export const LEGAL_DOCS = [
  { key: 'terms', label: 'Terms of service', footer: true },
  { key: 'privacy', label: 'Privacy policy', footer: true },
  { key: 'subscription', label: 'Subscription and billing policy', footer: true },
  { key: 'cookies', label: 'Cookie policy', footer: true },
  { key: 'dpa', label: 'Data processing agreement', footer: true },
  { key: 'aup', label: 'Acceptable use policy', footer: false },
  { key: 'subprocessors', label: 'Sub-processors', footer: true },
  { key: 'sla', label: 'Service level agreement', footer: false },
  { key: 'security', label: 'Security overview', footer: true },
] as const;
export type LegalKey = (typeof LEGAL_DOCS)[number]['key'];
export const legalHref = (key: LegalKey) => `/legal/${key}`;

export const LINKS = {
  site: VITE_SITE_URL.replace(/\/$/, ''),
  login: VITE_DASHBOARD_LOGIN_URL,
  demoCall: VITE_DEMO_CALL_URL,
  bookDemo: VITE_BOOK_DEMO_URL || VITE_DEMO_CALL_URL,
  demoPhone: { au: VITE_DEMO_PHONE_AU, uk: VITE_DEMO_PHONE_UK, ie: VITE_DEMO_PHONE_IE } as Record<Region, string>,
  // Our own /legal pages unless a build points one somewhere else.
  privacy: VITE_PRIVACY_URL || legalHref('privacy'),
  terms: VITE_TERMS_URL || legalHref('terms'),
  dpa: VITE_DPA_URL || legalHref('dpa'),
  subscription: legalHref('subscription'),
  cookies: legalHref('cookies'),
};

export const CLAIM_ZDR = VITE_CLAIM_ZDR;

/** The API (legal documents, live demo). Empty in a build without one. */
export const API_URL = VITE_API_URL.replace(/\/$/, '');

/**
 * The live "Talk to Ava" demo (LiveDemo.astro, in the hero). On only when switched on AND both the API origin and
 * the Google sign-in client id are set, so a half-configured build never shows a broken button.
 */
export const WEB_DEMO = {
  enabled: VITE_WEB_DEMO && Boolean(VITE_API_URL && VITE_GOOGLE_CLIENT_ID),
  api: VITE_API_URL.replace(/\/$/, ''),
  googleClientId: VITE_GOOGLE_CLIENT_ID,
};

/**
 * Header links. `#talk` is the live demo in the hero (only when it's on); `#how` is How it works. The
 * sample calls (`#calls`) stay one click from the hero and in the footer; when the live demo is off
 * they are the hero's panel, so they keep their header link.
 */
export const NAV: { href: string; label: string }[] = [
  ...(WEB_DEMO.enabled ? [{ href: '#talk', label: 'Talk to Ava' }] : [{ href: '#calls', label: 'Sample calls' }]),
  { href: '#how', label: 'How it works' },
  { href: '#pricing', label: 'Pricing' },
  { href: '#faq', label: 'FAQ' },
];

/** The fictional demo practices (AI-receptionist-1/scripts/seed_web_demo.py), as on the sample calls. */
export const DEMO_PRACTICE = { au: REGION.au.practice.name, uk: REGION.uk.practice.name, ie: REGION.ie.practice.name } as const;

/** Dashboard signup, preselecting the dental vertical, the country and (optionally) a plan. */
export function signupUrl(region: Region, plan: PlanKey = 'dental_essentials'): string {
  const url = new URL(VITE_DASHBOARD_SIGNUP_URL);
  url.searchParams.set('vertical', 'dental');
  url.searchParams.set('country', REGION[region].country);
  url.searchParams.set('plan', plan);
  return url.toString();
}
