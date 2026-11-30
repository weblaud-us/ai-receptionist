/**
 * Header behaviour.
 * - Mobile menu: disclosure with Esc to close, focus kept inside while open, focus returned on close.
 *   The page behind it doesn't scroll while it's open (CSS: html:has(#mobile-menu:not([hidden]))).
 * - Tone: the header matches the band under it (`data-tone` on each <section>), and gains its glass
 *   background once the page has scrolled.
 * - Phones: the bottom "Start 14-day pilot" bar (MobileCta.astro) appears once the hero is out of view
 *   and hides over the closing band and the footer, which have their own buttons.
 */
const DESKTOP_NAV = '(min-width: 1024px)';

function initTone(header: HTMLElement) {
  const bands = Array.from(document.querySelectorAll<HTMLElement>('[data-tone]')).filter((el) => el !== header);
  let queued = false;
  const update = () => {
    queued = false;
    const probe = header.offsetHeight / 2;
    const band = [...bands].reverse().find((b) => {
      const r = b.getBoundingClientRect();
      return r.top <= probe && r.bottom > probe;
    });
    header.dataset.tone = band?.dataset.tone ?? 'dark';
    header.dataset.scrolled = String(window.scrollY > 8);
  };
  const onScroll = () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(update);
  };
  window.addEventListener('scroll', onScroll, { passive: true });
  window.addEventListener('resize', onScroll, { passive: true });
  update();
}

function initMobileCta() {
  const bar = document.querySelector<HTMLElement>('[data-mobile-cta]');
  const hero = document.getElementById('top');
  if (!bar || !hero) return;
  const covering = new Set<Element>(); // the hero, the closing band or the footer, while on screen
  const update = () => (bar.hidden = covering.size > 0);
  const io = new IntersectionObserver((entries) => {
    entries.forEach((e) => (e.isIntersecting ? covering.add(e.target) : covering.delete(e.target)));
    update();
  });
  [hero, document.querySelector('[data-final-cta]'), document.querySelector('.site-footer')].forEach((el) => el && io.observe(el));
}

export function initNav() {
  const header = document.getElementById('site-header');
  if (header) initTone(header);
  initMobileCta();

  const button = document.getElementById('menu-button');
  const menu = document.getElementById('mobile-menu');
  if (!button || !menu) return;

  const focusables = () =>
    Array.from(menu.querySelectorAll<HTMLElement>('a[href], button:not([disabled])')).filter((el) => el.offsetParent !== null);

  const open = () => {
    menu.hidden = false;
    button.setAttribute('aria-expanded', 'true');
    document.addEventListener('keydown', onKey);
    focusables()[0]?.focus();
  };
  const close = (returnFocus = true) => {
    menu.hidden = true;
    button.setAttribute('aria-expanded', 'false');
    document.removeEventListener('keydown', onKey);
    if (returnFocus) button.focus();
  };
  function onKey(e: KeyboardEvent) {
    if (e.key === 'Escape') {
      close();
      return;
    }
    if (e.key !== 'Tab') return;
    const items = [button as HTMLElement, ...focusables()];
    const first = items[0];
    const last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  }

  button.addEventListener('click', () => (menu.hidden ? open() : close()));
  menu.querySelectorAll('[data-menu-link]').forEach((a) => a.addEventListener('click', () => close(false)));
  window.matchMedia(DESKTOP_NAV).addEventListener('change', (e) => {
    if (e.matches && !menu.hidden) close(false);
  });
}
