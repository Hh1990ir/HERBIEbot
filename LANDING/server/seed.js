// Force re-seed the landing content from server/seed-data.js (admin utility).
import { openDb, seedIfEmpty } from './db.js';

const path = process.env.DB_PATH || './data/landing.db';
openDb(path);
const done = seedIfEmpty(true);
console.log(`[seed] content ${done ? 're-seeded' : 'unchanged'} into ${path}`);
