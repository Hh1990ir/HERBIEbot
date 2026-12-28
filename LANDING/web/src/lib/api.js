// Small fetch helper for both the landing and the admin panel.

export async function getJSON(path) {
  const res = await fetch(path, { headers: { Accept: 'application/json' } });
  let json = {};
  try { json = await res.json(); } catch { /* ignore */ }
  if (!res.ok || json.ok === false) throw new Error(json.error || `HTTP ${res.status}`);
  return json.data;
}

export async function apiJSON(path, method = 'GET', body) {
  const headers = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (method !== 'GET') headers['x-requested-with'] = 'landing-admin'; // CSRF guard
  const res = await fetch(path, {
    method, headers, credentials: 'same-origin',
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let json = {};
  try { json = await res.json(); } catch { /* ignore */ }
  if (!res.ok || json.ok === false) {
    const err = new Error(json.error || `HTTP ${res.status}`);
    err.status = res.status;
    err.payload = json;
    throw err;
  }
  return json;
}

export const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
export const faNum = (n) => Number(n || 0).toLocaleString('fa-IR');
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
