// ============================================================================
// Environment loader — reads LANDING/.env, then lets real process env override.
// Shared by the Express server and the API router.
// ============================================================================

import { readFileSync, existsSync } from 'node:fs';
import { join, resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { randomBytes } from 'node:crypto';

const __dirname = dirname(fileURLToPath(import.meta.url));
export const ROOT = resolve(__dirname, '..');

function loadEnv() {
  const envPath = join(ROOT, '.env');
  const cfg = {
    LANDING_PORT: '4321',
    ADMIN_USER: 'admin',
    ADMIN_PASSWORD: 'herbie-admin',
    SESSION_SECRET: randomBytes(24).toString('hex'),
    DB_PATH: './data/landing.db',
    SESSION_COOKIE: 'herby_landing_sid',
    SESSION_TTL_HOURS: '72',
    TRACK_VISITS: 'true',
    UPLOAD_DIR: './data/uploads',
    MAX_UPLOAD_MB: '8',
  };
  if (existsSync(envPath)) {
    const text = readFileSync(envPath, 'utf8');
    for (const line of text.split(/\r?\n/)) {
      const m = line.match(/^\s*([A-Z0-9_]+)\s*=\s*(.*)\s*$/);
      if (!m) continue;
      let v = m[2].trim();
      if ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'"))) {
        v = v.slice(1, -1);
      }
      cfg[m[1]] = v;
    }
  }
  for (const k of Object.keys(cfg)) {
    if (process.env[k] !== undefined) cfg[k] = process.env[k];
  }
  return cfg;
}

export const ENV = loadEnv();
export const PORT = Number(ENV.LANDING_PORT) || 4321;
export const SESSION_TTL_MS = (Number(ENV.SESSION_TTL_HOURS) || 72) * 3600 * 1000;
export const TRACK = String(ENV.TRACK_VISITS).toLowerCase() !== 'false';
export const PUBLIC_DIR = join(ROOT, 'public');
export const DIST_DIR = join(ROOT, 'dist');
export const UPLOAD_DIR = resolve(ROOT, ENV.UPLOAD_DIR || './data/uploads');
export const MAX_UPLOAD_BYTES = (Number(ENV.MAX_UPLOAD_MB) || 8) * 1024 * 1024;
