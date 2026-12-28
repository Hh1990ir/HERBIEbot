// ============================================================================
// H.E.R.B.I.E Landing — Express API router
//   Public : /api/public/*, /api/track, /api/contact, /api/media/:file
//   Admin  : /api/admin/*  (cookie session + x-requested-with CSRF guard)
//
// Same JSON contract as before; adds features/faq/commands CRUD, user/role
// management, media upload and CSV lead export.
// ============================================================================

import { Router } from 'express';
import { existsSync, mkdirSync, writeFileSync, createReadStream, statSync } from 'node:fs';
import { join, extname, normalize, basename } from 'node:path';
import { randomBytes } from 'node:crypto';
import { getDb, getContent, getSettings, setSetting, setContent, seedIfEmpty } from './db.js';
import { ENV, SESSION_TTL_MS, TRACK, UPLOAD_DIR, MAX_UPLOAD_BYTES } from './env.js';
import { hashPassword, verifyPassword, safeEqual, atLeast, ROLES } from './auth.js';

const ALLOWED_UPLOAD = { 'image/png': '.png', 'image/jpeg': '.jpg', 'image/webp': '.webp', 'image/svg+xml': '.svg' };

const nowIso = () => new Date().toISOString();
const clampInt = (v, min, max) => {
  let n = Number.parseInt(v, 10);
  if (!Number.isFinite(n)) n = 0;
  return Math.max(min, Math.min(max, n));
};

export function createApiRouter() {
  const router = Router();
  const db = () => getDb();

  // -------------------------------------------------------------- helpers
  function parseCookies(req) {
    const out = {};
    const header = req.headers.cookie || '';
    for (const part of header.split(';')) {
      const idx = part.indexOf('=');
      if (idx === -1) continue;
      out[part.slice(0, idx).trim()] = decodeURIComponent(part.slice(idx + 1).trim());
    }
    return out;
  }

  function createSession(role, username) {
    const token = randomBytes(32).toString('hex');
    const expires = new Date(Date.now() + SESSION_TTL_MS).toISOString();
    db().prepare('INSERT INTO sessions(token, created_at, expires_at, role, username) VALUES(?, ?, ?, ?, ?)')
      .run(token, nowIso(), expires, role || 'admin', username || '');
    return token;
  }

  function getSession(req) {
    const token = parseCookies(req)[ENV.SESSION_COOKIE];
    if (!token) return null;
    const row = db().prepare('SELECT * FROM sessions WHERE token = ?').get(token);
    if (!row) return null;
    if (new Date(row.expires_at).getTime() < Date.now()) {
      db().prepare('DELETE FROM sessions WHERE token = ?').run(token);
      return null;
    }
    return row;
  }

  function logAdmin(action, detail = '') {
    db().prepare('INSERT INTO admin_log(action, detail, created_at) VALUES(?, ?, ?)')
      .run(action, String(detail).slice(0, 500), nowIso());
  }

  // returns session or null (already wrote a response)
  function requireAdmin(req, res, minRole = 'viewer') {
    const session = getSession(req);
    if (!session) { res.status(401).json({ ok: false, error: 'unauthorized' }); return null; }
    if (req.method.toUpperCase() !== 'GET' && req.headers['x-requested-with'] !== 'landing-admin') {
      res.status(403).json({ ok: false, error: 'csrf' }); return null;
    }
    if (!atLeast(session.role, minRole)) {
      res.status(403).json({ ok: false, error: 'forbidden', need: minRole }); return null;
    }
    return session;
  }

  const jsonFeature = (f) => ({ ...f });
  const jsonPlans = (rows) => rows.map((p) => ({ ...p, features: safeJson(p.features, []) }));
  const jsonCommands = (rows) => rows.map((c) => ({ ...c, items: safeJson(c.items, []) }));
  function safeJson(v, fb) { try { const x = JSON.parse(v || ''); return Array.isArray(x) ? x : fb; } catch { return fb; } }

  function publicContent() {
    const d = db();
    const sections = d.prepare('SELECT key, title, enabled, sort FROM sections ORDER BY sort, id').all();
    const roadmap = d.prepare('SELECT id, title, description, status, progress, sort FROM roadmap ORDER BY sort, id').all();
    const plans = jsonPlans(d.prepare('SELECT id, name, price, period, features, highlighted, accent, image, active, sort FROM plans WHERE active = 1 ORDER BY sort, id').all());
    const features = d.prepare('SELECT id, category, icon, title, description, image, sort FROM features ORDER BY category, sort, id').all().map(jsonFeature);
    const changelog = d.prepare('SELECT date, title, description, sort FROM changelog ORDER BY sort, id').all();
    const faq = d.prepare('SELECT question, answer, sort FROM faq ORDER BY sort, id').all();
    const commands = jsonCommands(d.prepare('SELECT category, icon, items, sort FROM commands ORDER BY sort, id').all());
    const content = getContent();
    return {
      content,
      sections: sections.filter((s) => s.enabled).map((s) => ({ key: s.key, title: s.title })),
      roadmap, plans, features, changelog, faq, commands,
    };
  }

  // ============================================================ public
  router.get('/public/content', (req, res) => res.json({ ok: true, data: publicContent() }));
  router.get('/public/roadmap', (req, res) => {
    const rows = db().prepare('SELECT id, title, description, status, progress, sort FROM roadmap ORDER BY sort, id').all();
    res.json({ ok: true, data: rows });
  });
  router.get('/public/plans', (req, res) => {
    const rows = jsonPlans(db().prepare('SELECT id, name, price, period, features, highlighted, accent, image, active, sort FROM plans WHERE active = 1 ORDER BY sort, id').all());
    res.json({ ok: true, data: rows });
  });
  router.get('/public/features', (req, res) => {
    const features = db().prepare('SELECT id, category, icon, title, description, image, sort FROM features ORDER BY category, sort, id').all();
    res.json({ ok: true, data: features });
  });
  router.get('/public/feature/:id', (req, res) => {
    const row = db().prepare('SELECT id, category, icon, title, description, image, sort FROM features WHERE id = ?').get(Number(req.params.id));
    if (!row) return res.status(404).json({ ok: false, error: 'not_found' });
    res.json({ ok: true, data: row });
  });

  router.post('/track', (req, res) => {
    if (!TRACK) return res.json({ ok: true, tracked: false });
    const b = req.body || {};
    db().prepare('INSERT INTO visitors(visitor_id, path, referrer, ua, created_at) VALUES(?, ?, ?, ?, ?)')
      .run(String(b.visitorId || '').slice(0, 64), String(b.path || '/').slice(0, 256),
        String(b.referrer || '').slice(0, 256), String(req.headers['user-agent'] || '').slice(0, 256), nowIso());
    res.json({ ok: true, tracked: true });
  });

  router.post('/contact', (req, res) => {
    const b = req.body || {};
    const name = String(b.name || '').trim().slice(0, 120);
    const contact = String(b.contact || '').trim().slice(0, 200);
    const message = String(b.message || '').trim().slice(0, 2000);
    if (!name || !contact) return res.status(400).json({ ok: false, error: 'required' });
    db().prepare('INSERT INTO leads(name, contact, message, created_at) VALUES(?, ?, ?, ?)').run(name, contact, message, nowIso());
    res.json({ ok: true });
  });

  // media file serving (uploads)
  router.get('/media/:name', (req, res) => {
    const name = basename(decodeURIComponent(req.params.name));
    const full = join(UPLOAD_DIR, name);
    if (!normalize(full).startsWith(UPLOAD_DIR) || !existsSync(full) || !statSync(full).isFile()) {
      return res.status(404).json({ ok: false, error: 'not_found' });
    }
    const ext = extname(full).toLowerCase();
    const mime = { '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.svg': 'image/svg+xml' }[ext] || 'application/octet-stream';
    res.setHeader('Content-Type', mime);
    res.setHeader('Cache-Control', 'public, max-age=86400');
    createReadStream(full).pipe(res);
  });

  // ============================================================ admin auth
  router.post('/admin/login', (req, res) => {
    const body = req.body || {};
    const user = String(body.user || '');
    const pass = String(body.password || '');

    // 1) DB user (RBAC)
    const dbUser = db().prepare('SELECT * FROM admin_users WHERE username = ? AND active = 1').get(user);
    let role = null;
    if (dbUser && verifyPassword(pass, dbUser.password_hash)) {
      role = dbUser.role;
    } else if (safeEqual(user, ENV.ADMIN_USER) && safeEqual(pass, ENV.ADMIN_PASSWORD)) {
      role = 'admin'; // env super-admin fallback
    }
    if (!role) {
      logAdmin('login_failed', `user=${user}`);
      return res.status(401).json({ ok: false, error: 'invalid_credentials' });
    }
    const token = createSession(role, user);
    logAdmin('login', `user=${user} role=${role}`);
    res.setHeader('Set-Cookie', `${ENV.SESSION_COOKIE}=${token}; HttpOnly; Path=/; SameSite=Lax; Max-Age=${Math.floor(SESSION_TTL_MS / 1000)}`);
    res.json({ ok: true, user, role });
  });

  router.post('/admin/logout', (req, res) => {
    const session = getSession(req);
    if (session) db().prepare('DELETE FROM sessions WHERE token = ?').run(session.token);
    res.setHeader('Set-Cookie', `${ENV.SESSION_COOKIE}=; HttpOnly; Path=/; SameSite=Lax; Max-Age=0`);
    res.json({ ok: true });
  });

  // ------------------------------------------------ everything below = authed
  router.get('/admin/me', (req, res) => {
    const s = requireAdmin(req, res);
    if (!s) return;
    res.json({ ok: true, user: s.username || ENV.ADMIN_USER, role: s.role || 'admin', roles: ROLES });
  });

  router.get('/admin/data', (req, res) => {
    const s = requireAdmin(req, res);
    if (!s) return;
    const d = db();
    const sections = d.prepare('SELECT id, key, title, enabled, sort FROM sections ORDER BY sort, id').all();
    const roadmap = d.prepare('SELECT id, title, description, status, progress, sort FROM roadmap ORDER BY sort, id').all();
    const plans = jsonPlans(d.prepare('SELECT id, name, price, period, features, highlighted, accent, image, active, sort FROM plans ORDER BY sort, id').all());
    const features = d.prepare('SELECT id, category, icon, title, description, image, sort FROM features ORDER BY category, sort, id').all();
    const changelog = d.prepare('SELECT id, date, title, description, sort FROM changelog ORDER BY sort, id').all();
    const faq = d.prepare('SELECT id, question, answer, sort FROM faq ORDER BY sort, id').all();
    const commands = jsonCommands(d.prepare('SELECT id, category, icon, items, sort FROM commands ORDER BY sort, id').all());
    const content = getContent();
    const leads = d.prepare('SELECT id, name, contact, message, created_at FROM leads ORDER BY id DESC LIMIT 200').all();
    res.json({ ok: true, data: { sections, roadmap, plans, features, changelog, faq, commands, content, leads, settings: getSettings() } });
  });

  // ---- sections
  router.get('/admin/sections', (req, res) => {
    if (!requireAdmin(req, res)) return;
    res.json({ ok: true, data: db().prepare('SELECT id, key, title, enabled, sort FROM sections ORDER BY sort, id').all() });
  });
  router.put('/admin/sections', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    const items = Array.isArray(req.body?.sections) ? req.body.sections : [];
    for (const s of items) db().prepare('UPDATE sections SET enabled = ?, sort = ? WHERE id = ?').run(s.enabled ? 1 : 0, Number(s.sort) || 0, Number(s.id));
    logAdmin('sections_update', `${items.length} items`);
    res.json({ ok: true });
  });

  // ---- roadmap
  router.get('/admin/roadmap', (req, res) => {
    if (!requireAdmin(req, res)) return;
    res.json({ ok: true, data: db().prepare('SELECT id, title, description, status, progress, sort FROM roadmap ORDER BY sort, id').all() });
  });
  router.post('/admin/roadmap', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    const b = req.body || {};
    const info = db().prepare('INSERT INTO roadmap(title, description, status, progress, sort) VALUES(?, ?, ?, ?, ?)')
      .run(String(b.title || 'مرحلهٔ جدید').slice(0, 200), String(b.description || '').slice(0, 2000),
        ['done', 'in_progress', 'planned'].includes(b.status) ? b.status : 'planned', clampInt(b.progress, 0, 100), Number(b.sort) || 999);
    logAdmin('roadmap_create', `id=${info.lastInsertRowid}`);
    res.json({ ok: true, id: Number(info.lastInsertRowid) });
  });
  router.put('/admin/roadmap/:id', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    const b = req.body || {};
    db().prepare('UPDATE roadmap SET title = ?, description = ?, status = ?, progress = ?, sort = ? WHERE id = ?')
      .run(String(b.title || '').slice(0, 200), String(b.description || '').slice(0, 2000),
        ['done', 'in_progress', 'planned'].includes(b.status) ? b.status : 'planned', clampInt(b.progress, 0, 100), Number(b.sort) || 0, Number(req.params.id));
    logAdmin('roadmap_update', `id=${req.params.id} progress=${clampInt(b.progress, 0, 100)}`);
    res.json({ ok: true });
  });
  router.delete('/admin/roadmap/:id', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    db().prepare('DELETE FROM roadmap WHERE id = ?').run(Number(req.params.id));
    logAdmin('roadmap_delete', `id=${req.params.id}`);
    res.json({ ok: true });
  });

  // ---- plans
  const planCols = 'id, name, price, period, features, highlighted, accent, image, active, sort';
  router.get('/admin/plans', (req, res) => {
    if (!requireAdmin(req, res)) return;
    res.json({ ok: true, data: jsonPlans(db().prepare(`SELECT ${planCols} FROM plans ORDER BY sort, id`).all()) });
  });
  router.post('/admin/plans', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    const b = req.body || {};
    const info = db().prepare('INSERT INTO plans(name, price, period, features, highlighted, accent, image, active, sort) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)')
      .run(String(b.name || 'پلن جدید').slice(0, 120), String(b.price || '').slice(0, 60), String(b.period || '').slice(0, 60),
        JSON.stringify(Array.isArray(b.features) ? b.features : []), b.highlighted ? 1 : 0, String(b.accent || 'blue').slice(0, 20),
        String(b.image || '').slice(0, 500), b.active === false ? 0 : 1, Number(b.sort) || 999);
    logAdmin('plan_create', `id=${info.lastInsertRowid}`);
    res.json({ ok: true, id: Number(info.lastInsertRowid) });
  });
  router.put('/admin/plans/:id', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    const b = req.body || {};
    db().prepare('UPDATE plans SET name = ?, price = ?, period = ?, features = ?, highlighted = ?, accent = ?, image = ?, active = ?, sort = ? WHERE id = ?')
      .run(String(b.name || '').slice(0, 120), String(b.price || '').slice(0, 60), String(b.period || '').slice(0, 60),
        JSON.stringify(Array.isArray(b.features) ? b.features : []), b.highlighted ? 1 : 0, String(b.accent || 'blue').slice(0, 20),
        String(b.image || '').slice(0, 500), b.active ? 1 : 0, Number(b.sort) || 0, Number(req.params.id));
    logAdmin('plan_update', `id=${req.params.id}`);
    res.json({ ok: true });
  });
  router.delete('/admin/plans/:id', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    db().prepare('DELETE FROM plans WHERE id = ?').run(Number(req.params.id));
    logAdmin('plan_delete', `id=${req.params.id}`);
    res.json({ ok: true });
  });

  // ---- features (CRUD)
  const featCols = 'id, category, icon, title, description, image, sort';
  router.get('/admin/features', (req, res) => {
    if (!requireAdmin(req, res)) return;
    res.json({ ok: true, data: db().prepare(`SELECT ${featCols} FROM features ORDER BY category, sort, id`).all() });
  });
  router.post('/admin/features', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    const b = req.body || {};
    const info = db().prepare('INSERT INTO features(category, icon, title, description, image, sort) VALUES(?, ?, ?, ?, ?, ?)')
      .run(String(b.category || 'عمومی').slice(0, 80), String(b.icon || '✨').slice(0, 16),
        String(b.title || 'ویژگی جدید').slice(0, 160), String(b.description || '').slice(0, 2000),
        String(b.image || '').slice(0, 500), Number(b.sort) || 999);
    logAdmin('feature_create', `id=${info.lastInsertRowid}`);
    res.json({ ok: true, id: Number(info.lastInsertRowid) });
  });
  router.put('/admin/features/:id', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    const b = req.body || {};
    db().prepare('UPDATE features SET category = ?, icon = ?, title = ?, description = ?, image = ?, sort = ? WHERE id = ?')
      .run(String(b.category || '').slice(0, 80), String(b.icon || '').slice(0, 16), String(b.title || '').slice(0, 160),
        String(b.description || '').slice(0, 2000), String(b.image || '').slice(0, 500), Number(b.sort) || 0, Number(req.params.id));
    logAdmin('feature_update', `id=${req.params.id}`);
    res.json({ ok: true });
  });
  router.delete('/admin/features/:id', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    db().prepare('DELETE FROM features WHERE id = ?').run(Number(req.params.id));
    logAdmin('feature_delete', `id=${req.params.id}`);
    res.json({ ok: true });
  });

  // ---- faq (CRUD)
  router.get('/admin/faq', (req, res) => {
    if (!requireAdmin(req, res)) return;
    res.json({ ok: true, data: db().prepare('SELECT id, question, answer, sort FROM faq ORDER BY sort, id').all() });
  });
  router.post('/admin/faq', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    const b = req.body || {};
    const info = db().prepare('INSERT INTO faq(question, answer, sort) VALUES(?, ?, ?)')
      .run(String(b.question || 'پرسش جدید').slice(0, 300), String(b.answer || '').slice(0, 3000), Number(b.sort) || 999);
    logAdmin('faq_create', `id=${info.lastInsertRowid}`);
    res.json({ ok: true, id: Number(info.lastInsertRowid) });
  });
  router.put('/admin/faq/:id', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    const b = req.body || {};
    db().prepare('UPDATE faq SET question = ?, answer = ?, sort = ? WHERE id = ?')
      .run(String(b.question || '').slice(0, 300), String(b.answer || '').slice(0, 3000), Number(b.sort) || 0, Number(req.params.id));
    logAdmin('faq_update', `id=${req.params.id}`);
    res.json({ ok: true });
  });
  router.delete('/admin/faq/:id', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    db().prepare('DELETE FROM faq WHERE id = ?').run(Number(req.params.id));
    logAdmin('faq_delete', `id=${req.params.id}`);
    res.json({ ok: true });
  });

  // ---- commands (CRUD)
  router.get('/admin/commands', (req, res) => {
    if (!requireAdmin(req, res)) return;
    res.json({ ok: true, data: jsonCommands(db().prepare('SELECT id, category, icon, items, sort FROM commands ORDER BY sort, id').all()) });
  });
  router.post('/admin/commands', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    const b = req.body || {};
    const info = db().prepare('INSERT INTO commands(category, icon, items, sort) VALUES(?, ?, ?, ?)')
      .run(String(b.category || 'دستهٔ جدید').slice(0, 80), String(b.icon || '⌘').slice(0, 16),
        JSON.stringify(Array.isArray(b.items) ? b.items : []), Number(b.sort) || 999);
    logAdmin('command_create', `id=${info.lastInsertRowid}`);
    res.json({ ok: true, id: Number(info.lastInsertRowid) });
  });
  router.put('/admin/commands/:id', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    const b = req.body || {};
    db().prepare('UPDATE commands SET category = ?, icon = ?, items = ?, sort = ? WHERE id = ?')
      .run(String(b.category || '').slice(0, 80), String(b.icon || '').slice(0, 16),
        JSON.stringify(Array.isArray(b.items) ? b.items : []), Number(b.sort) || 0, Number(req.params.id));
    logAdmin('command_update', `id=${req.params.id}`);
    res.json({ ok: true });
  });
  router.delete('/admin/commands/:id', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    db().prepare('DELETE FROM commands WHERE id = ?').run(Number(req.params.id));
    logAdmin('command_delete', `id=${req.params.id}`);
    res.json({ ok: true });
  });

  // ---- content
  router.get('/admin/content', (req, res) => {
    if (!requireAdmin(req, res)) return;
    res.json({ ok: true, data: getContent() });
  });
  router.put('/admin/content', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    const entries = req.body?.content && typeof req.body.content === 'object' ? req.body.content : {};
    for (const [k, v] of Object.entries(entries)) setContent(k, String(v).slice(0, 5000));
    logAdmin('content_update', `${Object.keys(entries).length} keys`);
    res.json({ ok: true });
  });

  // ---- media upload (base64 JSON, no external dep)
  router.post('/admin/upload', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    const { filename = 'upload', dataUrl = '' } = req.body || {};
    const m = String(dataUrl).match(/^data:([\w.+-]+\/[\w.+-]+);base64,(.+)$/);
    if (!m) return res.status(400).json({ ok: false, error: 'invalid_data_url' });
    const mime = m[1];
    const ext = ALLOWED_UPLOAD[mime];
    if (!ext) return res.status(400).json({ ok: false, error: 'unsupported_type', mime });
    const buf = Buffer.from(m[2], 'base64');
    if (buf.length > MAX_UPLOAD_BYTES) return res.status(413).json({ ok: false, error: 'too_large', max: MAX_UPLOAD_BYTES });
    mkdirSync(UPLOAD_DIR, { recursive: true });
    const safe = `${Date.now()}-${randomBytes(4).toString('hex')}${ext}`;
    writeFileSync(join(UPLOAD_DIR, safe), buf);
    db().prepare('INSERT INTO media(filename, original, mime, size, created_at) VALUES(?, ?, ?, ?, ?)')
      .run(safe, String(filename).slice(0, 200), mime, buf.length, nowIso());
    logAdmin('media_upload', `${safe} ${buf.length}b`);
    res.json({ ok: true, url: `/api/media/${safe}`, filename: safe, size: buf.length, mime });
  });

  router.get('/admin/media', (req, res) => {
    if (!requireAdmin(req, res)) return;
    res.json({ ok: true, data: db().prepare('SELECT id, filename, original, mime, size, created_at FROM media ORDER BY id DESC LIMIT 200').all() });
  });

  // ---- visitors analytics
  router.get('/admin/visitors', (req, res) => {
    if (!requireAdmin(req, res)) return;
    const d = db();
    const total = d.prepare('SELECT COUNT(*) c FROM visitors').get().c;
    const unique = d.prepare('SELECT COUNT(DISTINCT visitor_id) c FROM visitors').get().c;
    const today = d.prepare('SELECT COUNT(*) c FROM visitors WHERE substr(created_at,1,10) = ?').get(new Date().toISOString().slice(0, 10)).c;
    const daily = d.prepare(`SELECT substr(created_at,1,10) d, COUNT(*) c FROM visitors GROUP BY d ORDER BY d DESC LIMIT 30`).all().reverse();
    const referrers = d.prepare(`SELECT CASE WHEN referrer = '' OR referrer IS NULL THEN 'direct' ELSE referrer END r, COUNT(*) c FROM visitors GROUP BY r ORDER BY c DESC LIMIT 10`).all();
    const ua = d.prepare(`SELECT CASE WHEN ua LIKE '%Mobile%' OR ua LIKE '%Android%' OR ua LIKE '%iPhone%' THEN 'mobile' ELSE 'desktop' END k, COUNT(*) c FROM visitors GROUP BY k`).all();
    const recent = d.prepare('SELECT path, referrer, created_at FROM visitors ORDER BY id DESC LIMIT 50').all();
    res.json({ ok: true, data: { total, unique, today, daily, referrers, ua, recent } });
  });

  // ---- leads (+ CSV export)
  router.get('/admin/leads', (req, res) => {
    if (!requireAdmin(req, res)) return;
    res.json({ ok: true, data: db().prepare('SELECT id, name, contact, message, created_at FROM leads ORDER BY id DESC LIMIT 200').all() });
  });
  router.get('/admin/leads.csv', (req, res) => {
    if (!requireAdmin(req, res)) return;
    const rows = db().prepare('SELECT id, name, contact, message, created_at FROM leads ORDER BY id DESC').all();
    const cell = (v) => `"${String(v ?? '').replace(/"/g, '""')}"`;
    const csv = ['id,name,contact,message,created_at', ...rows.map((r) => [r.id, r.name, r.contact, r.message, r.created_at].map(cell).join(','))].join('\r\n');
    res.setHeader('Content-Type', 'text/csv; charset=utf-8');
    res.setHeader('Content-Disposition', 'attachment; filename="leads.csv"');
    res.send('\uFEFF' + csv); // BOM for Excel/Persian
  });

  // ---- settings
  router.get('/admin/settings', (req, res) => {
    if (!requireAdmin(req, res)) return;
    res.json({ ok: true, data: getSettings() });
  });
  router.put('/admin/settings', (req, res) => {
    if (!requireAdmin(req, res, 'editor')) return;
    const entries = req.body?.settings && typeof req.body.settings === 'object' ? req.body.settings : {};
    for (const [k, v] of Object.entries(entries)) {
      if (k === 'seeded') continue;
      if (k === 'seeded_at' && req.session?.role !== 'admin') continue;
      setSetting(k, String(v).slice(0, 2000));
    }
    logAdmin('settings_update', `${Object.keys(entries).length} keys`);
    res.json({ ok: true });
  });

  // ---- admin log
  router.get('/admin/log', (req, res) => {
    if (!requireAdmin(req, res)) return;
    res.json({ ok: true, data: db().prepare('SELECT action, detail, created_at FROM admin_log ORDER BY id DESC LIMIT 100').all() });
  });

  // ---- users / roles (admin only)
  router.get('/admin/users', (req, res) => {
    if (!requireAdmin(req, res, 'admin')) return;
    res.json({ ok: true, data: db().prepare('SELECT id, username, role, active, created_at FROM admin_users ORDER BY id').all() });
  });
  router.post('/admin/users', (req, res) => {
    if (!requireAdmin(req, res, 'admin')) return;
    const b = req.body || {};
    const username = String(b.username || '').trim().slice(0, 60);
    if (!username || !b.password) return res.status(400).json({ ok: false, error: 'required' });
    if (!Object.keys(ROLES).includes(b.role)) return res.status(400).json({ ok: false, error: 'bad_role' });
    try {
      const info = db().prepare('INSERT INTO admin_users(username, password_hash, role, active, created_at) VALUES(?, ?, ?, ?, ?)')
        .run(username, hashPassword(String(b.password)), b.role, b.active === false ? 0 : 1, nowIso());
      logAdmin('user_create', `id=${info.lastInsertRowid} role=${b.role}`);
      res.json({ ok: true, id: Number(info.lastInsertRowid) });
    } catch (e) {
      res.status(409).json({ ok: false, error: 'exists' });
    }
  });
  router.put('/admin/users/:id', (req, res) => {
    if (!requireAdmin(req, res, 'admin')) return;
    const b = req.body || {};
    const id = Number(req.params.id);
    const cur = db().prepare('SELECT * FROM admin_users WHERE id = ?').get(id);
    if (!cur) return res.status(404).json({ ok: false, error: 'not_found' });
    const role = Object.keys(ROLES).includes(b.role) ? b.role : cur.role;
    const active = b.active === undefined ? cur.active : (b.active ? 1 : 0);
    if (b.password) {
      db().prepare('UPDATE admin_users SET role = ?, active = ?, password_hash = ? WHERE id = ?').run(role, active, hashPassword(String(b.password)), id);
    } else {
      db().prepare('UPDATE admin_users SET role = ?, active = ? WHERE id = ?').run(role, active, id);
    }
    logAdmin('user_update', `id=${id} role=${role}`);
    res.json({ ok: true });
  });
  router.delete('/admin/users/:id', (req, res) => {
    if (!requireAdmin(req, res, 'admin')) return;
    db().prepare('DELETE FROM admin_users WHERE id = ?').run(Number(req.params.id));
    logAdmin('user_delete', `id=${req.params.id}`);
    res.json({ ok: true });
  });

  // ---- reseed
  router.post('/admin/reseed', (req, res) => {
    if (!requireAdmin(req, res, 'admin')) return;
    seedIfEmpty(true);
    logAdmin('reseed', 'content reset to seed');
    res.json({ ok: true });
  });

  return router;
}
