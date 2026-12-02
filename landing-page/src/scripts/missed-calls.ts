/**
 * Missed-call estimate (MissedCalls.astro). computeMissed is shared with the component, so the figure
 * printed in the HTML and the one shown after a slider moves always agree. initMissedCalls keeps the
 * slider values, the working, the phone strip and the comparison current, and announces the result to
 * screen readers once the visitor stops dragging (not on every step).
 */
export interface MissedInputs {
  calls: number;
  share: number;
  goAhead: number;
  value: number;
}

const WEEKS_PER_MONTH = 52 / 12;

export function computeMissed(i: MissedInputs, planMonthly: number) {
  const monthly = i.calls * WEEKS_PER_MONTH;
  const enquiries = monthly * (i.share / 100);
  const cases = enquiries * (i.goAhead / 100);
  const worth = Math.round((cases * i.value) / 100) * 100;
  return { monthly, enquiries, cases, worth, multiple: planMonthly > 0 ? worth / planMonthly : 0 };
}

export function initMissedCalls() {
  document.querySelectorAll<HTMLFormElement>('form[data-missed-calls]').forEach((form) => {
    const { locale = 'en-AU', currency = 'AUD' } = form.dataset;
    const plan = Number(form.dataset.plan) || 0;
    const example = JSON.parse(form.dataset.example ?? '{}') as MissedInputs;
    const money = new Intl.NumberFormat(locale, { style: 'currency', currency, maximumFractionDigits: 0 });
    const one = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 });
    const whole = new Intl.NumberFormat(locale, { maximumFractionDigits: 0 });
    const ranges = Array.from(form.querySelectorAll<HTMLInputElement>('input[type="range"]'));
    const $ = (sel: string) => form.querySelector<HTMLElement>(sel);
    const planName = form.dataset.planName ?? 'plan';
    const announce = $('[data-mc-announce]');
    let announceTimer = 0;

    const label = (el: HTMLInputElement) => {
      const v = Number(el.value);
      return el.dataset.unit === 'money' ? money.format(v) : el.dataset.unit === '%' ? `${v}%` : `${v} ${el.dataset.unit}`;
    };

    const read = (): MissedInputs => {
      const get = (name: keyof MissedInputs) => Number((form.elements.namedItem(name) as HTMLInputElement | null)?.value ?? 0) || 0;
      return { calls: get('calls'), share: get('share'), goAhead: get('goAhead'), value: get('value') };
    };

    const update = ({ speak }: { speak: boolean }) => {
      ranges.forEach((el) => {
        const min = Number(el.min);
        const max = Number(el.max);
        el.style.setProperty('--p', `${((Number(el.value) - min) / (max - min)) * 100}%`);
        el.setAttribute('aria-valuetext', label(el));
        const out = $(`[data-mc-value="${el.name}"]`);
        if (out) out.textContent = label(el);
      });

      const r = computeMissed(read(), plan);
      const worth = money.format(r.worth);
      const set = (sel: string, text: string) => {
        const el = $(sel);
        if (el) el.textContent = text;
      };
      set('[data-mc-worth]', worth);
      set('[data-mc-peek]', worth);
      set('[data-mc-monthly]', whole.format(r.monthly));
      set('[data-mc-enquiries]', one.format(r.enquiries));
      set('[data-mc-cases]', one.format(r.cases));
      set(
        '[data-mc-compare]',
        r.multiple >= 1
          ? `About ${whole.format(r.multiple)}× the ${planName} price of ${money.format(plan)} a month.`
          : `Below the ${planName} price of ${money.format(plan)} a month at these numbers.`,
      );

      if (speak && announce) {
        window.clearTimeout(announceTimer);
        announceTimer = window.setTimeout(() => {
          announce.textContent = `Estimated ${worth} a month in treatment reaching voicemail.`;
        }, 700);
      }
    };

    form.addEventListener('input', () => update({ speak: true }));
    form.addEventListener('submit', (e) => e.preventDefault());
    $('[data-mc-reset]')?.addEventListener('click', () => {
      ranges.forEach((el) => {
        const v = example[el.name as keyof MissedInputs];
        if (v !== undefined) el.value = String(v);
      });
      update({ speak: true });
    });
    update({ speak: false });

    // Phones: hide the total strip while the full result card is in view.
    const bar = $('[data-mc-peek-bar]');
    const result = $('[data-mc-result]');
    if (bar && result && 'IntersectionObserver' in window) {
      new IntersectionObserver(([entry]) => (bar.dataset.off = String(entry.isIntersecting)), { threshold: 0.25 }).observe(result);
    }
  });
}
