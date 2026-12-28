// ============================================================================
// Database layer — uses Node's built-in node:sqlite (no npm install needed).
// Creates the schema and seeds real H.E.R.B.I.E content on first run.
// ============================================================================

import { DatabaseSync } from 'node:sqlite';
import { mkdirSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as seed from './seed-data.js';

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(__dirname, '..');

let db;

export function openDb(dbPath) {
  const abs = resolve(ROOT, dbPath || './data/landing.db');
  mkdirSync(dirname(abs), { recursive: true });
  db = new DatabaseSync(abs);
  db.exec('PRAGMA journal_mode = WAL;');
  db.exec('PRAGMA foreign_keys = ON;');
  createSchema();
  seedIfEmpty();
  syncSections();
  return db;
}
export function getDb() {
  if (!db) throw new Error('DB not opened');
  return db;
}

function createSchema() {
  db.exec(`
    CREATE TABLE IF NOT EXISTS settings (
      key   TEXT PRIMARY KEY,
      value TEXT
    );

    CREATE TABLE IF NOT EXISTS sections (
      id      INTEGER PRIMARY KEY AUTOINCREMENT,
      key     TEXT UNIQUE NOT NULL,
      title   TEXT NOT NULL,
      enabled INTEGER NOT NULL DEFAULT 1,
      sort    INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS roadmap (
      id          INTEGER PRIMARY KEY AUTOINCREMENT,
      title       TEXT NOT NULL,
      description TEXT DEFAULT '',
      status      TEXT NOT NULL DEFAULT 'planned', -- done | in_progress | planned
      progress    INTEGER NOT NULL DEFAULT 0,       -- 0..100
      sort        INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS plans (
      id          INTEGER PRIMARY KEY AUTOINCREMENT,
      name        TEXT NOT NULL,
      price       TEXT DEFAULT '',
      period      TEXT DEFAULT '',
      features    TEXT DEFAULT '[]',   -- JSON array of strings
      highlighted INTEGER NOT NULL DEFAULT 0,
      accent      TEXT DEFAULT 'blue',
      active      INTEGER NOT NULL DEFAULT 1,
      sort        INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS content (
      key   TEXT PRIMARY KEY,
      value TEXT DEFAULT ''
    );

    CREATE TABLE IF NOT EXISTS features (
      id          INTEGER PRIMARY KEY AUTOINCREMENT,
      category    TEXT NOT NULL,
      icon        TEXT DEFAULT '',
      title       TEXT NOT NULL,
      description TEXT DEFAULT '',
      sort        INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS changelog (
      id          INTEGER PRIMARY KEY AUTOINCREMENT,
      date        TEXT DEFAULT '',
      title       TEXT NOT NULL,
      description TEXT DEFAULT '',
      sort        INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS faq (
      id          INTEGER PRIMARY KEY AUTOINCREMENT,
      question    TEXT NOT NULL,
      answer      TEXT DEFAULT '',
      sort        INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS commands (
      id       INTEGER PRIMARY KEY AUTOINCREMENT,
      category TEXT NOT NULL,
      icon     TEXT DEFAULT '',
      items    TEXT DEFAULT '[]',  -- JSON array of {cmd, desc}
      sort     INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS visitors (
      id         INTEGER PRIMARY KEY AUTOINCREMENT,
      visitor_id TEXT,
      path       TEXT,
      referrer   TEXT,
      ua         TEXT,
      created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS leads (
      id         INTEGER PRIMARY KEY AUTOINCREMENT,
      name       TEXT,
      contact    TEXT,
      message    TEXT,
      created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS sessions (
      token      TEXT PRIMARY KEY,
      created_at TEXT NOT NULL,
      expires_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS admin_log (
      id         INTEGER PRIMARY KEY AUTOINCREMENT,
      action     TEXT NOT NULL,
      detail     TEXT DEFAULT '',
      created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS admin_users (
      id            INTEGER PRIMARY KEY AUTOINCREMENT,
      username      TEXT UNIQUE NOT NULL,
      password_hash TEXT NOT NULL,
      role          TEXT NOT NULL DEFAULT 'editor',  -- admin | editor | viewer
      active        INTEGER NOT NULL DEFAULT 1,
      created_at    TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS media (
      id         INTEGER PRIMARY KEY AUTOINCREMENT,
      filename   TEXT NOT NULL,
      original   TEXT DEFAULT '',
      mime       TEXT DEFAULT '',
      size       INTEGER DEFAULT 0,
      created_at TEXT NOT NULL
    );

    CREATE INDEX IF NOT EXISTS idx_visitors_created ON visitors(created_at);
    CREATE INDEX IF NOT EXISTS idx_visitors_vid ON visitors(visitor_id);
  `);

  // additive columns (safe to re-run) --------------------------------------
  ensureColumn('features', 'image', 'TEXT DEFAULT \'\'');
  ensureColumn('plans', 'image', "TEXT DEFAULT ''");
  ensureColumn('sessions', 'role', "TEXT DEFAULT 'admin'");
  ensureColumn('sessions', 'username', "TEXT DEFAULT ''");
}

// SQLite has no "ADD COLUMN IF NOT EXISTS"; check pragma first.
function ensureColumn(table, column, ddl) {
  const cols = db.prepare(`PRAGMA table_info(${table})`).all();
  if (cols.some((c) => c.name === column)) return;
  db.exec(`ALTER TABLE ${table} ADD COLUMN ${column} ${ddl}`);
}

function isSeeded() {
  const row = db.prepare('SELECT value FROM settings WHERE key = ?').get('seeded');
  return row && row.value === 'yes';
}

// Keep the sections table in sync with the code-defined list on every startup:
// insert any missing seed sections, and drop rows whose key no longer exists
// (removed sections). Existing rows keep their admin reorder/toggle state.
export function syncSections() {
  const insert = db.prepare(
    'INSERT INTO sections(key, title, enabled, sort) VALUES(?, ?, ?, ?) ON CONFLICT(key) DO NOTHING',
  );
  for (const s of seed.sections) insert.run(s.key, s.title, s.enabled, s.sort);
  const keys = seed.sections.map((s) => s.key);
  const marks = keys.map(() => '?').join(',');
  db.prepare(`DELETE FROM sections WHERE key NOT IN (${marks})`).run(...keys);
  // drop the retired "stats" content row (stats bar section was removed)
  db.prepare("DELETE FROM content WHERE key = 'stats'").run();
}

export function seedIfEmpty(force = false) {
  if (!force && isSeeded()) return false;

  const now = new Date().toISOString();
  const tx = () => {
    // content
    for (const [k, v] of Object.entries(seed.content)) {
      db.prepare('INSERT INTO content(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value')
        .run(k, String(v));
    }
    // sections
    for (const s of seed.sections) {
      db.prepare('INSERT INTO sections(key, title, enabled, sort) VALUES(?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET title = excluded.title')
        .run(s.key, s.title, s.enabled, s.sort);
    }
    // roadmap
    db.prepare('DELETE FROM roadmap').run();
    for (const r of seed.roadmap) {
      db.prepare('INSERT INTO roadmap(title, description, status, progress, sort) VALUES(?, ?, ?, ?, ?)')
        .run(r.title, r.description, r.status, r.progress, r.sort);
    }
    // plans
    db.prepare('DELETE FROM plans').run();
    for (const p of seed.plans) {
      db.prepare('INSERT INTO plans(name, price, period, features, highlighted, accent, active, sort) VALUES(?, ?, ?, ?, ?, ?, ?, ?)')
        .run(p.name, p.price, p.period, p.features, p.highlighted, p.accent, p.active, p.sort);
    }
    // features
    db.prepare('DELETE FROM features').run();
    for (const f of seed.features) {
      db.prepare('INSERT INTO features(category, icon, title, description, sort) VALUES(?, ?, ?, ?, ?)')
        .run(f.category, f.icon, f.title, f.description, f.sort);
    }
    // changelog
    db.prepare('DELETE FROM changelog').run();
    for (const c of seed.changelog) {
      db.prepare('INSERT INTO changelog(date, title, description, sort) VALUES(?, ?, ?, ?)')
        .run(c.date, c.title, c.description, c.sort);
    }
    // faq
    db.prepare('DELETE FROM faq').run();
    for (const q of seed.faq) {
      db.prepare('INSERT INTO faq(question, answer, sort) VALUES(?, ?, ?)')
        .run(q.question, q.answer, q.sort);
    }
    // commands
    db.prepare('DELETE FROM commands').run();
    for (const c of seed.commands) {
      db.prepare('INSERT INTO commands(category, icon, items, sort) VALUES(?, ?, ?, ?)')
        .run(c.category, c.icon, c.items, c.sort || 0);
    }
    db.prepare('INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value')
      .run('seeded', 'yes');
    db.prepare('INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value')
      .run('seeded_at', now);
  };

  db.exec('BEGIN');
  try {
    tx();
    db.exec('COMMIT');
  } catch (e) {
    db.exec('ROLLBACK');
    throw e;
  }
  return true;
}

// ---- Convenience readers ----
export function getContent() {
  const rows = db.prepare('SELECT key, value FROM content').all();
  const out = {};
  for (const r of rows) out[r.key] = r.value;
  return out;
}

export function getSettings() {
  const rows = db.prepare('SELECT key, value FROM settings').all();
  const out = {};
  for (const r of rows) out[r.key] = r.value;
  return out;
}

export function setSetting(key, value) {
  db.prepare('INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value')
    .run(key, String(value));
}

export function setContent(key, value) {
  db.prepare('INSERT INTO content(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value')
    .run(key, String(value));
}
