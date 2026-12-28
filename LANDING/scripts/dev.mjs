// ============================================================================
// Dev runner — starts the Express API (4321) and the Vite dev server (5173)
// together. Vite proxies /api to the API server, so open the Vite URL.
//   npm run dev
// ============================================================================

import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';

const __dirname = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(__dirname, '..');

const procs = [];
function run(label, cmd, args) {
  const p = spawn(cmd, args, { cwd: ROOT, stdio: 'inherit', shell: process.platform === 'win32' });
  p.on('exit', (code) => {
    console.log(`\n[dev] ${label} exited (code ${code}). Shutting down…`);
    shutdown();
  });
  procs.push(p);
  return p;
}

function shutdown() {
  for (const p of procs) { if (!p.killed) { try { p.kill(); } catch {} } }
  process.exit(0);
}
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);

console.log('  ▸ API  : http://localhost:4321');
console.log('  ▸ Web  : http://localhost:5173  (open this)');
console.log('  ▸ Admin: http://localhost:5173/admin\n');

run('api', process.execPath, [resolve(ROOT, 'server/index.js')]);
run('web', 'npm', ['exec', '--', 'vite']);
