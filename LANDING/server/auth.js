// ============================================================================
// Password hashing + role helpers (node:crypto scrypt, no dependencies).
// ============================================================================

import { scryptSync, randomBytes, timingSafeEqual } from 'node:crypto';

export function hashPassword(password) {
  const salt = randomBytes(16).toString('hex');
  const hash = scryptSync(String(password), salt, 64).toString('hex');
  return `scrypt$${salt}$${hash}`;
}

export function verifyPassword(password, stored) {
  if (!stored || typeof stored !== 'string') return false;
  const parts = stored.split('$');
  if (parts.length !== 3 || parts[0] !== 'scrypt') return false;
  const [, salt, hash] = parts;
  const test = scryptSync(String(password), salt, 64);
  const expected = Buffer.from(hash, 'hex');
  if (test.length !== expected.length) return false;
  return timingSafeEqual(test, expected);
}

export function safeEqual(a, b) {
  const ba = Buffer.from(String(a));
  const bb = Buffer.from(String(b));
  if (ba.length !== bb.length) return false;
  return timingSafeEqual(ba, bb);
}

// role hierarchy — higher number = more privileges
export const ROLES = { viewer: 1, editor: 2, admin: 3 };
export const ROLE_LABELS = { viewer: 'بیننده', editor: 'ویرایشگر', admin: 'مدیر' };

export function roleRank(role) {
  return ROLES[role] || 0;
}

export function atLeast(role, min) {
  return roleRank(role) >= roleRank(min);
}
