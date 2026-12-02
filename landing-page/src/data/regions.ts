/**
 * Everything that differs between the Australian, UK and Irish pages lives here, typed so that every
 * regional value must exist for every region (a missing Irish variant is a compile error, which is
 * what keeps the AU | UK | IE switch free of stale values).
 */

export type Region = 'au' | 'uk' | 'ie';
export const REGIONS: readonly Region[] = ['au', 'uk', 'ie'];
export type Regional<T> = Record<Region, T>;

export interface RegionFacts {
  /** Two-letter country code the dashboard signup expects (`?country=`). */
  country: 'AU' | 'GB' | 'IE';
  label: string;
  short: string;
  currency: 'AUD' | 'GBP' | 'EUR';
  locale: 'en-AU' | 'en-GB' | 'en-IE';
  /** Page path for this region. */
  path: string;
  pms: { primary: string; secondary: string; secondaryNote: string };
  emergency: { number: string; extra: string };
  /** Where the servers are. `short` finishes "Hosted in …" / "Patient data stays in …"; `detail` finishes
   *  "The database, transcripts and servers are in …"; `label` is the footer's region line. */
  hosting: { short: string; detail: string; label: string };
  /** Sample practice used in the console mock-up and demo calls (fictional). */
  practice: { name: string; suburb: string; phone: string; dentist: string };
  /** A typical implant case: the hero headline, the pricing anchor and the sample calls all use
   *  this one number. */
  implantValue: number;
  consultFee: number;
  funds: string;
}

export const REGION: Regional<RegionFacts> = {
  au: {
    country: 'AU',
    label: 'Australia',
    short: 'AU',
    currency: 'AUD',
    locale: 'en-AU',
    path: '/',
    pms: { primary: 'Cliniko', secondary: 'Dentally', secondaryNote: 'early access' },
    emergency: { number: '000', extra: 'Healthdirect on 1800 022 222' },
    hosting: { short: 'Sydney', detail: 'AWS Sydney', label: 'Sydney, ap-southeast-2' },
    // ACMA reserves (02) 5550 xxxx for fictional use.
    practice: { name: 'Harbourline Dental', suburb: 'Mosman', phone: '(02) 5550 4120', dentist: 'Dr Patel' },
    implantValue: 5000,
    consultFee: 95,
    funds: 'HICAPS, Bupa, Medibank and other health funds',
  },
  uk: {
    country: 'GB',
    label: 'United Kingdom',
    short: 'UK',
    currency: 'GBP',
    locale: 'en-GB',
    path: '/uk/',
    pms: { primary: 'Cliniko', secondary: 'Dentally', secondaryNote: 'early access' },
    emergency: { number: '999', extra: 'NHS 111' },
    hosting: { short: 'London', detail: 'AWS London', label: 'London, eu-west-2' },
    // Ofcom reserves 020 7946 0000–0999 for fictional use.
    practice: { name: 'Wimpole Dental Rooms', suburb: 'Marylebone', phone: '020 7946 0418', dentist: 'Dr Okafor' },
    implantValue: 3500,
    consultFee: 75,
    funds: 'Denplan and practice payment plans',
  },
  ie: {
    country: 'IE',
    label: 'Ireland',
    short: 'IE',
    currency: 'EUR',
    locale: 'en-IE',
    path: '/ie/',
    pms: { primary: 'Cliniko', secondary: 'Dentally', secondaryNote: 'early access' },
    // The agent says "112 or 999" (core/prompts/verticals/dental.py, EMERGENCY_LINES["IE"]).
    emergency: { number: '112 or 999', extra: 'your local GP out-of-hours service' },
    // The pilot server is in Germany. ⚠ Confirm the database (Atlas) region is in the EU before
    // publishing this page: `detail` says the database is there too.
    hosting: { short: 'the EU', detail: 'Germany, in the EU', label: 'Germany, EU' },
    // ComReg reserves 020 91x xxxx for drama use.
    practice: { name: 'Ashgrove Dental', suburb: 'Ranelagh', phone: '020 910 4120', dentist: 'Dr Byrne' },
    implantValue: 4000,
    consultFee: 90,
    funds: 'the PRSI Dental Treatment Benefit, health insurance and practice payment plans',
  },
};

/** Whole-unit currency, e.g. "$4,500" (AU), "£3,200" (UK) or "€4,000" (IE). */
export function money(region: Region, amount: number, opts: { cents?: boolean } = {}): string {
  const r = REGION[region];
  return new Intl.NumberFormat(r.locale, {
    style: 'currency',
    currency: r.currency,
    minimumFractionDigits: opts.cents ? 2 : 0,
    maximumFractionDigits: opts.cents ? 2 : 0,
  }).format(amount);
}

/** Build a Regional<string> from a function of the region. */
export function both<T>(fn: (r: Region, facts: RegionFacts) => T): Regional<T> {
  return { au: fn('au', REGION.au), uk: fn('uk', REGION.uk), ie: fn('ie', REGION.ie) };
}

/** The same value in every region. */
export function same<T>(v: T): Regional<T> {
  return { au: v, uk: v, ie: v };
}

/** `v` when it is already regional, else the same value in every region. */
export function asRegional<T extends string | number>(v: T | Regional<T>): Regional<T> {
  return typeof v === 'object' ? v : same(v);
}

/** The region a page is prerendered for: `/uk/…` is UK, `/ie/…` Ireland, everything else AU. */
export function regionFromPath(pathname: string): Region {
  if (/^\/uk(\/|$)/.test(pathname)) return 'uk';
  if (/^\/ie(\/|$)/.test(pathname)) return 'ie';
  return 'au';
}
