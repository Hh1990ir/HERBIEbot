import { useEffect } from 'react';

// Reveal-on-scroll for every `.reveal` element currently in the DOM.
// Re-runs when `deps` change (e.g. after content loads).
export function useReveal(deps = []) {
  useEffect(() => {
    const els = document.querySelectorAll('.reveal:not(.in)');
    if (!els.length) return;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      els.forEach((el) => el.classList.add('in'));
      return;
    }
    const io = new IntersectionObserver((entries) => {
      entries.forEach((en) => {
        if (en.isIntersecting) { en.target.classList.add('in'); io.unobserve(en.target); }
      });
    }, { threshold: 0.12 });
    els.forEach((el) => io.observe(el));
    return () => io.disconnect();
  }, deps);
}

// 3D tilt on feature/plan cards (skips reduced-motion).
export function useTilt(deps = []) {
  useEffect(() => {
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const cards = document.querySelectorAll('.feature-card, .plan-card, .tilt');
    const handlers = [];
    cards.forEach((card) => {
      const move = (e) => {
        const r = card.getBoundingClientRect();
        card.style.setProperty('--ry', (((e.clientX - r.left) / r.width - 0.5) * 12).toFixed(2));
        card.style.setProperty('--rx', ((-(e.clientY - r.top) / r.height + 0.5) * 12).toFixed(2));
      };
      const leave = () => { card.style.setProperty('--ry', '0'); card.style.setProperty('--rx', '0'); };
      card.addEventListener('pointermove', move);
      card.addEventListener('pointerleave', leave);
      handlers.push([card, move, leave]);
    });
    return () => handlers.forEach(([c, m, l]) => { c.removeEventListener('pointermove', m); c.removeEventListener('pointerleave', l); });
  }, deps);
}
