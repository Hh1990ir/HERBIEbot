// ============================================================================
// H.E.R.B.I.E Landing — Express server
//   API        : /api/*   (see server/api.js)
//   Landing    : /            -> dist/index.html   (or public/index.html fallback)
//   Admin      : /admin       -> dist/admin.html
//   Static     : built assets from dist/ (css, fonts, js chunks)
//
// Runs inside LANDING only. Default port 4321 (never 8000 = HERBY dashboard).
// ============================================================================

import express from 'express';
import { existsSync } from 'node:fs';
import { join } from 'node:path';
import { openDb, getSettings } from './db.js';
import { ENV, PORT, PUBLIC_DIR, DIST_DIR } from './env.js';
import { createApiRouter } from './api.js';

openDb(ENV.DB_PATH);

const app = express();
app.set('trust proxy', true);
app.disable('x-powered-by');

// ------------------------------------------------------------- security hdrs
app.use((req, res, next) => {
  res.setHeader('X-Content-Type-Options', 'nosniff');
  res.setHeader('X-Frame-Options', 'SAMEORIGIN');
  res.setHeader('Referrer-Policy', 'strict-origin-when-cross-origin');
  res.setHeader('Permissions-Policy', 'geolocation=(), microphone=(), camera=()');
  res.setHeader(
    'Content-Security-Policy',
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; " +
      "img-src 'self' data:; font-src 'self'; connect-src 'self'; " +
      "object-src 'none'; base-uri 'self'; frame-ancestors 'self'",
  );
  next();
});

// ------------------------------------------------------------------ body parse
app.use(express.json({ limit: '8mb' }));

// ------------------------------------------------------------------- API
app.use('/api', createApiRouter());

// --------------------------------------------------------------- static + SPA
const hasDist = existsSync(join(DIST_DIR, 'index.html'));
const staticRoot = hasDist ? DIST_DIR : PUBLIC_DIR;
const landingHtml = hasDist ? join(DIST_DIR, 'index.html') : join(PUBLIC_DIR, 'index.html');
const adminHtml = hasDist ? join(DIST_DIR, 'admin.html') : join(PUBLIC_DIR, 'admin.html');

// hashed build assets + css + fonts (never auto-serve directory index here)
// css/html are NOT content-hashed -> revalidate; hashed js + fonts -> immutable
function staticHeaders(res, filePath) {
  const p = filePath.replace(/\\/g, '/');
  if (/\.(woff2?|ttf|otf)$/i.test(p)) return res.setHeader('Cache-Control', 'public, max-age=31536000, immutable');
  if (/\/assets\//.test(p)) return res.setHeader('Cache-Control', 'public, max-age=31536000, immutable');
  res.setHeader('Cache-Control', 'no-cache');
}
app.use(express.static(staticRoot, { index: false, setHeaders: staticHeaders }));
// fonts/css may live in public/ even when dist exists (identical copies)
if (staticRoot !== PUBLIC_DIR) app.use(express.static(PUBLIC_DIR, { index: false, setHeaders: staticHeaders }));

// browsers probe /favicon.ico automatically — answer 204 so it never 404s
app.get('/favicon.ico', (req, res) => res.status(204).end());

app.get(['/admin', '/admin/'], (req, res, next) => {
  if (existsSync(adminHtml)) { res.setHeader('Cache-Control', 'no-store'); return res.sendFile(adminHtml); }
  next();
});

// SPA fallback for the landing app (feature detail routes, etc.)
app.use((req, res, next) => {
  if (req.method !== 'GET' || req.path.startsWith('/api/')) return next();
  if (req.path.includes('.')) return next(); // asset-like -> let it 404
  if (existsSync(landingHtml)) { res.setHeader('Cache-Control', 'no-store'); return res.sendFile(landingHtml); }
  res.status(404).send('Not built. Run: npm run build');
});

// 404 for unmatched API
app.use('/api', (req, res) => res.status(404).json({ ok: false, error: 'not_found' }));

// ---------------------------------------------------------------- error guard
app.use((err, req, res, next) => {
  const status = err.status || (err.type === 'entity.too.large' ? 413 : 400);
  if (res.headersSent) return next(err);
  res.status(status).json({ ok: false, error: err.message || 'error' });
});

const server = app.listen(PORT, () => {
  const s = getSettings();
  console.log('');
  console.log('  ╭──────────────────────────────────────────────╮');
  console.log('  │   H.E.R.B.I.E  Landing + Admin (Express)      │');
  console.log('  ╰──────────────────────────────────────────────╯');
  console.log(`   ▸ Landing  :  http://localhost:${PORT}`);
  console.log(`   ▸ Admin    :  http://localhost:${PORT}/admin`);
  console.log(`   ▸ Serving  :  ${hasDist ? 'dist (built)' : 'public (dev fallback — run npm run build)'}`);
  console.log(`   ▸ Database :  ${ENV.DB_PATH}`);
  console.log(`   ▸ Seeded   :  ${s.seeded_at || s.seeded || 'no'}`);
  console.log(`   ▸ Admin user: ${ENV.ADMIN_USER}  (password from .env)`);
  console.log('');
});

export { app, server };
