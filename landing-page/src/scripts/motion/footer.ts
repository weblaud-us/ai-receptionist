/**
 * Desktop footer reveal: the footer is fixed underneath and the page scrolls off it. Layout rather than
 * motion, so it also runs with reduced motion.
 */
export function initFooterReveal(onChange?: () => void) {
  const footer = document.querySelector<HTMLElement>('.site-footer');
  if (!footer) return;
  const root = document.documentElement;
  const mq = window.matchMedia('(min-width: 768px)');
  let last = '';
  const update = () => {
    const h = footer.offsetHeight;
    const on = mq.matches && h < window.innerHeight * 0.95;
    const key = `${on}:${h}`;
    if (key === last) return;
    last = key;
    root.classList.toggle('footer-fixed', on);
    root.style.setProperty('--footer-h', on ? `${h}px` : '0px');
    onChange?.();
  };
  update();
  new ResizeObserver(update).observe(footer);
  window.addEventListener('resize', update, { passive: true });
}
