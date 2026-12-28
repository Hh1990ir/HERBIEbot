// ============================================================================
// Tiny WebAudio sound kit — no files, no dependencies.
// The AudioContext is created lazily on a real user gesture so we always
// respect the browser autoplay policy. All sounds are gated by `enabled`
// (toggled from the nav speaker button).
// ============================================================================

let ctx = null;
let enabled = false;

export function setEnabled(v) { enabled = !!v; }
export function isEnabled() { return enabled; }

function ac() {
  if (ctx) return ctx;
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return null;
  try { ctx = new AC(); } catch { ctx = null; }
  return ctx;
}

export function soundSupported() {
  return !!(window.AudioContext || window.webkitAudioContext);
}

// one shaped oscillator voice
function voice(c, { type = 'sine', freq = 440, to = null, start = 0, dur = 0.3, gain = 0.06 }) {
  const t0 = c.currentTime + start;
  const osc = c.createOscillator();
  const g = c.createGain();
  osc.type = type;
  osc.frequency.setValueAtTime(freq, t0);
  if (to) osc.frequency.exponentialRampToValueAtTime(Math.max(20, to), t0 + dur);
  g.gain.setValueAtTime(0.0001, t0);
  g.gain.exponentialRampToValueAtTime(gain, t0 + 0.035);
  g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
  osc.connect(g).connect(c.destination);
  osc.start(t0);
  osc.stop(t0 + dur + 0.05);
}

function ready() {
  if (!enabled) return null;
  const c = ac();
  if (!c) return null;
  if (c.state === 'suspended') c.resume().catch(() => {});
  return c;
}

// rising synth sweep + two shimmer notes + soft sub = a friendly robot wake-up
export function powerOn() {
  const c = ready();
  if (!c) return;
  voice(c, { type: 'sawtooth', freq: 120, to: 700, start: 0, dur: 0.55, gain: 0.045 });
  voice(c, { type: 'triangle', freq: 110, start: 0, dur: 0.7, gain: 0.04 });
  voice(c, { type: 'sine', freq: 330, start: 0.3, dur: 0.5, gain: 0.05 });
  voice(c, { type: 'sine', freq: 494, start: 0.4, dur: 0.5, gain: 0.045 });
  voice(c, { type: 'sine', freq: 659, start: 0.5, dur: 0.45, gain: 0.035 });
}

// short UI blip for toggles
export function blip(up = true) {
  const c = ready();
  if (!c) return;
  voice(c, { type: 'sine', freq: up ? 660 : 440, to: up ? 880 : 300, start: 0, dur: 0.14, gain: 0.04 });
}

// very soft hover tick (throttled by the caller via `hover()`)
let lastHover = 0;
export function hover() {
  const now = (typeof performance !== 'undefined' ? performance.now() : Date.now());
  if (now - lastHover < 70) return;
  lastHover = now;
  const c = ready();
  if (!c) return;
  voice(c, { type: 'sine', freq: 1400, to: 1900, start: 0, dur: 0.06, gain: 0.02 });
}

// soft click / tap
export function click() {
  const c = ready();
  if (!c) return;
  voice(c, { type: 'triangle', freq: 520, to: 300, start: 0, dur: 0.09, gain: 0.035 });
}
