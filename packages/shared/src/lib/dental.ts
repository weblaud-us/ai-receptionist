/**
 * Dental practices: the only business LaudLine sells to, in Australia, the UK and Ireland.
 * The practice types mirror PRACTICE_TYPES in AI-receptionist-1/core/prompts/verticals/dental.py and are
 * stored as `dental.practice_type`. `country` limits a type to one country.
 */

export type DentalCountry = 'AU' | 'GB' | 'IE'

export const DENTAL_COUNTRIES: { value: DentalCountry; label: string }[] = [
  { value: 'AU', label: 'Australia' },
  { value: 'GB', label: 'United Kingdom' },
  { value: 'IE', label: 'Ireland' },
]

export const DENTAL_PRACTICE_TYPES: { value: string; label: string; country?: DentalCountry }[] = [
  { value: 'private', label: 'Private general practice' },
  { value: 'mixed_nhs', label: 'Mixed NHS and private', country: 'GB' },
  { value: 'mixed_public', label: 'Mixed private and public (e.g. CDBS)', country: 'AU' },
  { value: 'mixed_ie', label: 'Mixed private, medical card and PRSI', country: 'IE' },
  { value: 'implant_cosmetic', label: 'Implant and cosmetic clinic' },
  { value: 'specialist', label: 'Specialist practice (orthodontics, perio, endo)' },
]

/** The practice types offered for a country (all of them when the country isn't one of ours). */
export function practiceTypesFor(country: string) {
  const c = country.toUpperCase()
  const ours = DENTAL_COUNTRIES.some((k) => k.value === c)
  return DENTAL_PRACTICE_TYPES.filter((t) => !t.country || t.country === c || !ours)
}

/** The settings a practice type implies when it's picked (mirrors practice_type_defaults in dental.py). */
export function practiceTypeDefaults(practiceType: string): Record<string, boolean> {
  if (practiceType === 'mixed_nhs') return { accepts_nhs: true }
  if (practiceType === 'mixed_ie') return { accepts_medical_card: true, accepts_prsi: true }
  return {}
}

const TIMEZONE_FOR: Record<string, string> = { AU: 'Australia/Sydney', GB: 'Europe/London', IE: 'Europe/Dublin' }

/** A sensible timezone for a new practice in that country. */
export function defaultTimezone(country: string): string {
  return TIMEZONE_FOR[country.toUpperCase()] ?? 'Australia/Sydney'
}

const CURRENCY_FOR: Record<string, string> = { AU: 'AUD', GB: 'GBP', IE: 'EUR' }

/** The currency a practice in that country pays in. */
export function currencyFor(country: string): string {
  return CURRENCY_FOR[country.toUpperCase()] ?? 'AUD'
}
