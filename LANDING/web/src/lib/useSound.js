import { useSyncExternalStore } from 'react';
import { setEnabled, powerOn } from './sound.js';

// Small module-level store so any component can read/toggle the sound state.
let enabled = false;
let inited = false;
const listeners = new Set();
const emit = () => listeners.forEach((l) => l());

export function useSoundEnabled() {
  return useSyncExternalStore(
    (cb) => { listeners.add(cb); return () => listeners.delete(cb); },
    () => enabled,
    () => false,
  );
}

export function setSoundEnabled(v) {
  enabled = !!v;
  try { localStorage.setItem('herbie_sound', enabled ? '1' : '0'); } catch {}
  setEnabled(enabled);
  emit();
}

// Call once on app mount. If sound was left on, the first real gesture plays
// the power-on chime (browsers block autoplay before a gesture).
export function initSound() {
  if (inited) return;
  inited = true;
  try { enabled = localStorage.getItem('herbie_sound') === '1'; } catch { enabled = false; }
  setEnabled(enabled);
  emit();
  if (enabled) {
    const onFirst = () => powerOn();
    window.addEventListener('pointerdown', onFirst, { once: true });
    window.addEventListener('keydown', onFirst, { once: true });
  }
}
