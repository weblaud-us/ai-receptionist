/**
 * The motion layer, kept calm on purpose: section headings and `[data-reveal]` blocks fade up once as
 * they arrive, and the WebGL orb glows behind the hero and the closing band. Native scrolling (no smooth-
 * scroll library), no preloader, no pinned scenes. Reduced motion → none of it (the footer reveal still
 * applies; it is layout, not motion).
 */
import { gsap } from 'gsap';
import { ScrollTrigger } from 'gsap/ScrollTrigger';
import { initFooterReveal } from './footer';
import { initOrb } from './orb';
import { initReveals } from './reveal';

export function initMotion() {
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  if (reduce) {
    initFooterReveal();
    return;
  }

  gsap.registerPlugin(ScrollTrigger);
  initFooterReveal(() => ScrollTrigger.refresh());
  initReveals();
  document.fonts?.ready.then(() => ScrollTrigger.refresh());

  const orb = () => initOrb();
  if (document.readyState === 'complete') orb();
  else window.addEventListener('load', orb, { once: true });
}
