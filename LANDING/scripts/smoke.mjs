// ============================================================================
// Smoke test — starts the server on a throwaway port + temp DB, exercises the
// public API and the admin flows, then exits. No external calls.
// Run: npm run smoke
// ============================================================================

import { spawn, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { rmSync, existsSync } from 'node:fs';

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(__dirname, '..');
const PORT = 4399;
const BASE = `http://127.0.0.1:${PORT}`;
const DB = resolve(ROOT, 'data/smoke-test.db');

// The Express server serves the built front-end; build it once if missing.
if (!existsSync(resolve(ROOT, 'dist/index.html'))) {
  console.log('  ▸ dist/ missing — running `vite build` first…');
  const vite = resolve(ROOT, 'node_modules/vite/bin/vite.js');
  const b = spawnSync(process.execPath, [vite, 'build'], { cwd: ROOT, stdio: 'inherit' });
  if (b.status !== 0) { console.error('  ✘ build failed'); process.exit(1); }
}

for (const f of [DB, DB + '-shm', DB + '-wal']) { try { rmSync(f); } catch {} }

const child = spawn(process.execPath, [resolve(ROOT, 'server/index.js')], {
  cwd: ROOT,
  env: { ...process.env, LANDING_PORT: String(PORT), DB_PATH: DB, ADMIN_USER: 'smoke', ADMIN_PASSWORD: 'smoke-pass', TRACK_VISITS: 'true' },
  stdio: ['ignore', 'pipe', 'pipe'],
});
child.stdout.on('data', () => {});
child.stderr.on('data', (d) => process.stderr.write('[server] ' + d));

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let passed = 0, failed = 0;
function check(name, cond) { if (cond) { passed++; console.log(`  ✔ ${name}`); } else { failed++; console.log(`  ✘ ${name}`); } }

async function waitForServer() {
  for (let i = 0; i < 40; i++) {
    try { const r = await fetch(BASE + '/health'.replace('/health', '/api/public/content')); if (r.ok) return true; } catch {}
    await sleep(150);
  }
  return false;
}

try {
  const up = await waitForServer();
  check('server up', up);
  if (!up) throw new Error('server did not start');

  let cookie = '';

  // public content
  const c = await (await fetch(BASE + '/api/public/content')).json();
  check('public content ok', c.ok === true);
  check('has hero title', !!(c.data.content.hero_title));
  check('has roadmap', Array.isArray(c.data.roadmap) && c.data.roadmap.length > 0);
  check('has plans', Array.isArray(c.data.plans) && c.data.plans.length > 0);
  check('has features', Array.isArray(c.data.features) && c.data.features.length > 10);
  check('has commands', Array.isArray(c.data.commands) && c.data.commands.length > 0);

  // static pages
  const home = await fetch(BASE + '/');
  check('landing page 200', home.status === 200 && (await home.text()).includes('هربی'));
  const admin = await fetch(BASE + '/admin');
  check('admin page 200', admin.status === 200);

  // track + contact
  const t = await (await fetch(BASE + '/api/track', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ visitorId: 'smoke-1', path: '/', referrer: 'test' }) })).json();
  check('track ok', t.ok === true);
  const ct = await (await fetch(BASE + '/api/contact', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: 'تست', contact: 'x@y.z', message: 'سلام' }) })).json();
  check('contact ok', ct.ok === true);

  // admin auth required
  const unauth = await fetch(BASE + '/api/admin/data');
  check('admin data blocked without auth', unauth.status === 401);

  // login
  const login = await fetch(BASE + '/api/admin/login', {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'x-requested-with': 'landing-admin' },
    body: JSON.stringify({ user: 'smoke', password: 'smoke-pass' }),
  });
  cookie = (login.headers.get('set-cookie') || '').split(';')[0];
  check('login ok + cookie', login.status === 200 && cookie.includes('herby_landing_sid'));

  const AH = { 'Content-Type': 'application/json', 'x-requested-with': 'landing-admin', Cookie: cookie };

  const data = await (await fetch(BASE + '/api/admin/data', { headers: { Cookie: cookie } })).json();
  check('admin data ok', data.ok === true && data.data.roadmap.length > 0);

  // CSRF guard: mutation without the header must fail
  const noCsrf = await fetch(BASE + '/api/admin/content', { method: 'PUT', headers: { 'Content-Type': 'application/json', Cookie: cookie }, body: JSON.stringify({ content: { hero_note: 'x' } }) });
  check('csrff guard blocks headerless mutation', noCsrf.status === 403);

  // roadmap progress update
  const rmId = data.data.roadmap[0].id;
  const rmUpd = await fetch(BASE + `/api/admin/roadmap/${rmId}`, { method: 'PUT', headers: AH, body: JSON.stringify({ title: 'تست', description: 'd', status: 'in_progress', progress: 42, sort: 1 }) });
  check('roadmap update ok', rmUpd.status === 200);
  const roadmap2 = await (await fetch(BASE + '/api/public/roadmap')).json();
  check('roadmap progress persisted', roadmap2.data.find((r) => r.id === rmId).progress === 42);

  // plan create
  const pc = await fetch(BASE + '/api/admin/plans', { method: 'POST', headers: AH, body: JSON.stringify({ name: 'پلن تست', price: '۱', period: 'ماه', features: ['a', 'b'], active: true, sort: 9 }) });
  check('plan create ok', pc.status === 200);
  const plans = await (await fetch(BASE + '/api/public/plans')).json();
  check('new plan visible on public', plans.data.some((p) => p.name === 'پلن تست'));

  // section toggle
  const secId = data.data.sections.find((s) => s.key === 'plans').id;
  const st = await fetch(BASE + '/api/admin/sections', { method: 'PUT', headers: AH, body: JSON.stringify({ sections: [{ id: secId, enabled: false, sort: 100 }] }) });
  check('section toggle ok', st.status === 200);
  const content3 = await (await fetch(BASE + '/api/public/content')).json();
  check('disabled section hidden', !content3.data.sections.find((s) => s.key === 'plans'));

  // visitors + leads in admin
  const v = await (await fetch(BASE + '/api/admin/visitors', { headers: { Cookie: cookie } })).json();
  check('visitors tracked', v.ok === true && v.data.total >= 1);
  const leads = await (await fetch(BASE + '/api/admin/leads', { headers: { Cookie: cookie } })).json();
  check('lead stored', leads.data.length >= 1);

  // features CRUD + public detail
  const fc = await fetch(BASE + '/api/admin/features', { method: 'POST', headers: AH, body: JSON.stringify({ title: 'ویژگی تست', category: 'تست', icon: '🧪', description: 'توضیح', sort: 5 }) });
  check('feature create ok', fc.status === 200);
  const featId = (await fc.json()).id;
  const fpub = await (await fetch(BASE + '/api/public/feature/' + featId)).json();
  check('feature detail public', fpub.ok === true && fpub.data.title === 'ویژگی تست');

  // faq + commands create
  check('faq create ok', (await fetch(BASE + '/api/admin/faq', { method: 'POST', headers: AH, body: JSON.stringify({ question: 'q', answer: 'a', sort: 1 }) })).status === 200);
  check('command create ok', (await fetch(BASE + '/api/admin/commands', { method: 'POST', headers: AH, body: JSON.stringify({ category: 'c', icon: '⌘', items: [{ cmd: 'x', desc: 'y' }], sort: 1 }) })).status === 200);

  // upload validation (reject bad data-url, entity limit aside)
  const upRes = await fetch(BASE + '/api/admin/upload', { method: 'POST', headers: AH, body: JSON.stringify({ filename: 'x.png', dataUrl: 'not-a-data-url' }) });
  check('upload validates data-url', upRes.status === 400);

  // leads CSV export
  const csv = await fetch(BASE + '/api/admin/leads.csv', { headers: { Cookie: cookie } });
  check('leads csv export', csv.status === 200 && (await csv.text()).includes('contact'));

  // RBAC: admin creates an editor, editor cannot list users but can edit content
  const uc = await fetch(BASE + '/api/admin/users', { method: 'POST', headers: AH, body: JSON.stringify({ username: 'ed', password: 'pw123456', role: 'editor' }) });
  check('user create ok', uc.status === 200);
  const elog = await fetch(BASE + '/api/admin/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'x-requested-with': 'landing-admin' }, body: JSON.stringify({ user: 'ed', password: 'pw123456' }) });
  const eCookie = (elog.headers.get('set-cookie') || '').split(';')[0];
  const EH = { 'Content-Type': 'application/json', 'x-requested-with': 'landing-admin', Cookie: eCookie };
  const eUsers = await fetch(BASE + '/api/admin/users', { headers: { Cookie: eCookie } });
  check('editor blocked from users', eUsers.status === 403);
  const eContent = await fetch(BASE + '/api/admin/content', { method: 'PUT', headers: EH, body: JSON.stringify({ content: { hero_note: 'ویرایش‌گر' } }) });
  check('editor may edit content', eContent.status === 200);

  // logout
  const lo = await fetch(BASE + '/api/admin/logout', { method: 'POST', headers: AH });
  check('logout ok', lo.status === 200);
} catch (e) {
  failed++;
  console.error('  ✘ smoke failed:', e.message);
} finally {
  child.kill();
  await sleep(200);
  for (const f of [DB, DB + '-shm', DB + '-wal']) { try { rmSync(f); } catch {} }
  console.log(`\n  RESULT: ${passed} passed, ${failed} failed\n`);
  process.exit(failed > 0 ? 1 : 0);
}
