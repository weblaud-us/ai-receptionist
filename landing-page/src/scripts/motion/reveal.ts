/**
 * Section headings and `[data-reveal]` blocks fade up once, the first time they come into view. The hero
 * has no entrance: its headline paints at once and stays the LCP element.
 */
import { gsap } from 'gsap';

export function initReveals() {
  gsap.utils.toArray<HTMLElement>('main .h2, main .display:not(.hero-title), [data-reveal]').forEach((el) => {
    gsap.from(el, {
      y: 18,
      autoAlpha: 0,
      duration: 0.7,
      ease: 'power2.out',
      scrollTrigger: { trigger: el, start: 'top 92%', once: true },
    });
  });
}
