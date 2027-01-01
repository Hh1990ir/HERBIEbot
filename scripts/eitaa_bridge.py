"""Herby Eitaa Web bridge (local, Playwright + installed Chrome/Edge).

Herby works through the user's normal signed-in Eitaa Web account: this bridge
signs in to Eitaa Web (``web.eitaa.com``) once in a dedicated browser profile,
reads the groups bound to Herby groups (see ``data/eitaa_bridge_map.json``)
through the web app's own MTProto managers, and forwards new messages, replies,
mentions, commands and member join/leave events to Herby's inbound webhook.
Herby's answers and account-level admin actions are then sent back to the group
through the same signed-in account (real replies to the asker's message, native
ban/mute/kick/pin/delete/lock actions).  Every ``EITAA_BRIDGE_HEARTBEAT_INTERVAL``
seconds (default 60) the bridge sends a ``.`` into each bound group and deletes
it again to force Eitaa Web to refresh the dialog state, so incoming messages
are picked up promptly.  Proactive sends/actions from the web server arrive via
a file-based outbox (``data/eitaa_bridge_outbox``).

Usage (normally started from the dashboard bridge card):
    python scripts/eitaa_bridge.py --login     # visible Chrome window for login
    python scripts/eitaa_bridge.py --headless  # background poller (needs a saved session)
    python scripts/eitaa_bridge.py --headed    # background poller with visible window
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except Exception:  # pragma: no cover
    pass

from app.bot.services.eitaa_bridge import (  # noqa: E402
    SentTracker,
    bridge_profile_dir,
    convert_private_message,
    convert_web_message,
    describe_payload,
    pid_alive,
    read_bridge_map,
    read_bridge_pv_config,
    read_bridge_state,
    read_cursors,
    read_outbox_items,
    remove_outbox_item,
    to_int,
    write_bridge_state,
    write_cursors,
    write_outbox_result,
)

from app.bot.services.formatting import (  # noqa: E402
    MAX_EITAA_LENGTH,
    fa_digits,
    strip_markdown,
)
from app.bot.services.sent_log import record_sent  # noqa: E402
from app.core.config import settings  # noqa: E402

LOG_DIR = ROOT / "logs"
LOG_FILE = Path(os.getenv("EITAA_BRIDGE_LOG_FILE") or (LOG_DIR / "eitaa_bridge.log"))
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)

logger = logging.getLogger("herby.bridge")
logger.setLevel(logging.INFO)
if not logger.handlers:
    _fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    _fh = RotatingFileHandler(
        LOG_FILE, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
    )
    _fh.setFormatter(_fmt)
    _sh = logging.StreamHandler(sys.stdout)
    _sh.setFormatter(_fmt)
    logger.addHandler(_fh)
    logger.addHandler(_sh)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name) or default)
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.getenv(name) or default))
    except (TypeError, ValueError):
        return default


def _env_flag(name: str, default: bool) -> bool:
    raw = (os.getenv(name) or "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return default


WEB_URL = (os.getenv("EITAA_BRIDGE_WEB_URL") or "https://web.eitaa.com/").strip()
POLL_INTERVAL = max(0.8, _env_float("EITAA_BRIDGE_POLL_INTERVAL", 2.0))
# Private-chat (PV) responsiveness: PV dialogs are reloaded and polled on their
# own fast cadence (default once per second) so user DMs are answered promptly,
# independently of the slower group polling interval.
PV_POLL_INTERVAL = max(0.3, _env_float("EITAA_BRIDGE_PV_POLL_INTERVAL", 1.0))
PV_RELOAD_INTERVAL = max(0.3, _env_float("EITAA_BRIDGE_PV_RELOAD_INTERVAL", 1.0))
# Fine-grained scheduler tick: the loop wakes this often and runs each lane when
# its own interval is due, so a 1s PV pulse is not tied to the 2s group poll.
TICK_INTERVAL = max(0.1, _env_float("EITAA_BRIDGE_TICK_INTERVAL", 0.2))
HISTORY_LIMIT = max(5, _env_int("EITAA_BRIDGE_HISTORY_LIMIT", 30))
ADMINS_REFRESH = max(20.0, _env_float("EITAA_BRIDGE_ADMINS_REFRESH", 120.0))
# When Herby's own account is a group admin, re-read the platform ban/restricted
# lists at most this often (the first read happens on becoming admin).
MODERATION_RESYNC = max(60.0, _env_float("EITAA_BRIDGE_MODERATION_RESYNC", 900.0))
DIALOGS_REFRESH = max(15.0, _env_float("EITAA_BRIDGE_DIALOGS_REFRESH", 60.0))
LOGIN_TIMEOUT = max(60.0, _env_float("EITAA_BRIDGE_LOGIN_TIMEOUT", 900.0))
SESSION_CHECK_INTERVAL = 30.0
HTTP_TIMEOUT = _env_float("EITAA_BRIDGE_HTTP_TIMEOUT", 180.0)
HEARTBEAT_INTERVAL = max(10.0, _env_float("EITAA_BRIDGE_HEARTBEAT_INTERVAL", 60.0))
# Keep the bridge alive: if the browser window closes, the session drops or the
# page crashes, relaunch and reconnect instead of exiting (unless disabled).
KEEPALIVE = _env_flag("EITAA_BRIDGE_KEEPALIVE", True)
KEEPALIVE_BACKOFF = max(1.0, _env_float("EITAA_BRIDGE_KEEPALIVE_BACKOFF", 5.0))
KEEPALIVE_MAX_BACKOFF = max(
    KEEPALIVE_BACKOFF, _env_float("EITAA_BRIDGE_KEEPALIVE_MAX_BACKOFF", 300.0)
)
MAX_PAGES = 5
# A single failing private chat (e.g. an unresolvable peer that always raises
# ``Page.evaluate: Object`` or a webhook that keeps erroring) must not be retried
# on every 1-second pulse: it is skipped with a capped, growing backoff so one
# broken chat can never starve the others.
PV_ERROR_BACKOFF = max(5.0, _env_float("EITAA_BRIDGE_PV_ERROR_BACKOFF", 30.0))
PV_ERROR_MAX_BACKOFF = max(
    PV_ERROR_BACKOFF, _env_float("EITAA_BRIDGE_PV_ERROR_MAX_BACKOFF", 600.0)
)
# Multi-task group lane: each bound group is polled/answered in its own
# background task so a slow AI/web-search reply for one group can never delay
# another group's reply (the browser still serialises page.evaluate).  A bounded
# semaphore keeps the number of concurrent group polls sane.
GROUP_CONCURRENCY = max(1, _env_int("EITAA_BRIDGE_GROUP_CONCURRENCY", 6))


def _pv_skip_active(st: Dict[str, Any]) -> bool:
    """True while a repeatedly failing private chat is in its backoff window."""

    until = st.get("skip_until")
    try:
        return until is not None and time.time() < float(until)
    except (TypeError, ValueError):
        return False


def _pv_mark_failure(st: Dict[str, Any]) -> None:
    """Record a failure and set a capped, growing skip window for the chat."""

    try:
        count = int(st.get("fail_count") or 0)
    except (TypeError, ValueError):
        count = 0
    count += 1
    st["fail_count"] = count
    delay = min(PV_ERROR_BACKOFF * (2 ** (count - 1)), PV_ERROR_MAX_BACKOFF)
    st["skip_until"] = time.time() + delay


def _pv_mark_success(st: Dict[str, Any]) -> None:
    st["fail_count"] = 0
    st["skip_until"] = None


# ---------------------------------------------------------------------------
# In-page JavaScript (Eitaa Web is a Telegram Web K fork exposing managers)
# ---------------------------------------------------------------------------

JS_INSTALL = r"""
() => {
  const bridge = (window.__herbyBridge = window.__herbyBridge || {
    cache: new Map(), users: new Map(), chats: new Map()
  });
  const mgr = () => window.rootScope && window.rootScope.managers;
  const CHANNEL_MID_OFFSET = 4294967296;

  // Persian/Arabic normalisation matching the server-side filter engine.
  bridge.normPersian = (value) => String(value || '')
    .replace(/[ك]/g, 'ک').replace(/[يئ]/g, 'ی').replace(/[ؤ]/g, 'و').replace(/[ة]/g, 'ه')
    .replace(/\s+/g, ' ').trim();
  bridge.matchCurseText = (text, filters) => {
    if (!text || !Array.isArray(filters) || !filters.length) return null;
    const normalized = bridge.normPersian(text);
    const lowered = normalized.toLowerCase();
    const isWordChar = (ch) => Boolean(ch) && /[\w\u0600-\u06FF]/.test(ch);
    const hasWord = (hay, pat) => {
      let idx = hay.indexOf(pat);
      while (idx !== -1) {
        const before = idx > 0 ? hay[idx - 1] : '';
        const after = idx + pat.length < hay.length ? hay[idx + pat.length] : '';
        if (!isWordChar(before) && !isWordChar(after)) return true;
        idx = hay.indexOf(pat, idx + 1);
      }
      return false;
    };
    for (const flt of filters) {
      if (!flt || typeof flt !== 'object') continue;
      const ptype = String(flt.pattern_type || 'word').toLowerCase();
      const caseIns = flt.case_insensitive !== false;
      const candidates = [flt.pattern].concat(Array.isArray(flt.phrases) ? flt.phrases : [])
        .filter((c) => c !== null && c !== undefined && String(c).trim() !== '');
      for (const candidate of candidates) {
        const needle = flt.persian_normalized === false
          ? String(candidate)
          : bridge.normPersian(candidate);
        if (!needle) continue;
        const hay = caseIns ? lowered : normalized;
        const pat = caseIns ? needle.toLowerCase() : needle;
        let hit = false;
        try {
          if (ptype === 'regex') {
            hit = new RegExp(pat, caseIns ? 'i' : '').test(hay);
          } else if (ptype === 'phrase') {
            hit = hay.indexOf(pat) !== -1;
          } else {
            hit = hasWord(hay, pat);
          }
        } catch (e) { hit = false; }
        if (hit) return { pattern: String(flt.pattern || ''), matched: String(candidate) };
      }
    }
    return null;
  };
  // Eitaa Web stores channel messages as ``4294967296 + server_id`` (and
  // temporary pending messages as ``<base>.<seq>``).  The MTProto API
  // (messages.sendMessage, channels.deleteMessages, ...) expects the plain
  // per-channel server id instead.
  bridge.toServerMsgId = (value) => {
    const n = Number(value);
    if (!Number.isFinite(n) || !Number.isInteger(n) || n <= 0) return null;
    return n >= CHANNEL_MID_OFFSET ? n - CHANNEL_MID_OFFSET : n;
  };
  bridge.toMid = (serverId, isChannel) => {
    const n = Number(serverId);
    if (!Number.isFinite(n) || n <= 0) return null;
    return String(isChannel ? n + CHANNEL_MID_OFFSET : n);
  };
  bridge.getUserInput = async (peerId) => {
    const m = mgr();
    const uid = Number(peerId);
    if (!Number.isFinite(uid) || uid <= 0) return null;
    // The web app's canonical resolver returns a real inputPeerUser with the
    // correct access_hash.  The chats manager must NOT be asked first: for a
    // user id it returns a bogus inputPeerChat, which makes messages.sendMessage
    // fail with PEER_ID_INVALID (that was the PV reply-send bug).
    try {
      const pm = m.appPeersManager;
      if (pm && typeof pm.getInputPeerById === 'function') {
        const input = await pm.getInputPeerById(uid);
        if (
          input && input._ === 'inputPeerUser'
          && input.access_hash !== undefined && input.access_hash !== null
          && String(input.access_hash) !== '0'
        ) {
          return input;
        }
      }
    } catch (e) {}
    // Build the input peer from the user object's access_hash.
    let user = null;
    try { user = await m.appUsersManager.getUser(uid); } catch (e) {}
    const candidates = [user, user && user.rawUser, user && user.user, user && user.peer];
    for (const cand of candidates) {
      if (!cand || typeof cand !== 'object') continue;
      const hash = cand.access_hash !== undefined ? cand.access_hash : cand.accessHash;
      if (hash !== undefined && hash !== null && String(hash) !== '0') {
        return { _: 'inputPeerUser', user_id: uid, access_hash: hash };
      }
    }
    return null;
  };

  bridge.getPeerInput = async (peerId) => {
    const m = mgr();
    const numericPeer = Number(peerId);
    const chatId = Math.abs(numericPeer);
    if (!Number.isFinite(chatId)) return null;
    if (numericPeer > 0) {
      // Canonical user resolver first (avoids the bogus inputPeerChat).
      try {
        const pm = m.appPeersManager;
        if (pm && typeof pm.getInputPeerById === 'function') {
          const input = await pm.getInputPeerById(numericPeer);
          if (input && input._ && input._ !== 'inputPeerEmpty') return input;
        }
      } catch (e) {}
      const userInput = await bridge.getUserInput(numericPeer);
      if (userInput) return userInput;
    }
    try {
      const input = await m.appChatsManager.getInputPeer(chatId);
      if (input && input._ && input._ !== 'inputPeerEmpty') return input;
    } catch (e) {}
    try {
      const chat = await bridge.ensureChat(peerId);
      if (chat && chat.id !== undefined && chat.id !== null) {
        const isChannel = chat._ === 'channel' || chat._ === 'channelForbidden'
          || Boolean(chat.pFlags && (chat.pFlags.megagroup || chat.pFlags.broadcast || chat.pFlags.gigagroup));
        if (isChannel && chat.access_hash !== undefined && chat.access_hash !== null) {
          return { _: 'inputPeerChannel', channel_id: Number(chat.id), access_hash: chat.access_hash };
        }
        return { _: 'inputPeerChat', chat_id: Number(chat.id) };
      }
    } catch (e) {}
    return null;
  };
  bridge.isChannelInput = (input) => Boolean(
    input && (input._ === 'inputPeerChannel' || input._ === 'inputPeerChannelFromMessage')
  );

  bridge.loginState = async () => {
    const m = mgr();
    if (m && m.appUsersManager) {
      try {
        const self = await Promise.race([
          m.appUsersManager.getSelf(),
          new Promise(resolve => setTimeout(() => resolve(null), 4000)),
        ]);
        if (self && self.id) {
          return {
            signedIn: true,
            userId: String(self.id),
            name: [self.first_name, self.last_name].filter(Boolean).join(' '),
            username: self.username || null,
          };
        }
      } catch (e) { /* not signed in yet */ }
    }
    const text = (document.body && document.body.innerText) || '';
    const step = /کد تأیید|کد\s*تایید|کد\n/.test(text) ? 'waiting_for_code'
      : /رمز عبور|Password/i.test(text) ? 'waiting_for_password'
      : /شماره تلفن|Phone|ورود به ایتا/i.test(text) ? 'waiting_for_phone' : 'loading';
    return { signedIn: false, step };
  };

  bridge.shapeAction = (a) => {
    if (!a || !a._) return null;
    const out = { _: String(a._) };
    if (Array.isArray(a.users)) {
      out.users = a.users
        .map(u => String(u && typeof u === 'object' ? (u.user_id ?? u.id ?? '') : u))
        .filter(s => /^\d+$/.test(s));
    }
    const uid = a.userId ?? a.user_id ?? null;
    if (uid !== null && uid !== undefined) out.user_id = String(uid);
    const inviter = a.inviterId ?? a.inviter_id ?? null;
    if (inviter !== null && inviter !== undefined) out.inviter_id = String(inviter);
    if (typeof a.title === 'string') out.title = a.title;
    return out;
  };

  bridge.shape = (msg) => {
    const media = msg.media || null;
    let mediaType = null;
    if (media && media._) {
      const raw = String(media._).replace(/^messageMedia/, '').toLowerCase();
      if (raw === 'photo' || raw === 'photoempty') mediaType = 'photo';
      else if (raw === 'document' || raw === 'documentempty' || raw === 'round') {
        const doc = media.document || null;
        const mime = (doc && doc.mime_type) || '';
        const attrs = ((doc && doc.attributes) || []);
        const attrNames = attrs.map(a => (a && a._) || '');
        const fname = ((attrs.find(a => a && a._ === 'documentAttributeFilename') || {}).file_name)
          || (doc && doc.file_name) || '';
        const audioAttr = attrs.find(a => a && a._ === 'documentAttributeAudio');
        const videoAttr = attrs.find(a => a && a._ === 'documentAttributeVideo');
        if (attrNames.includes('documentAttributeSticker')) mediaType = 'sticker';
        else if (videoAttr) {
          const round = Boolean(videoAttr.pFlags && videoAttr.pFlags.round_message);
          mediaType = round ? 'video_note'
            : (/\.gif$/i.test(fname) || mime === 'image/gif' ? 'gif' : 'video');
        }
        else if (audioAttr) mediaType = (audioAttr.pFlags && audioAttr.pFlags.voice) ? 'voice' : 'audio';
        else if (/^image\//.test(mime)) mediaType = 'photo';
        else mediaType = 'document';
      }
      else if (raw.indexOf('webpage') !== -1) mediaType = null;
      else mediaType = 'other';
    }
    // Replies can be stored either as the raw TL header (``reply_to`` +
    // ``reply_to_mid``) or as the UI-side ``replyTo`` alias; support both.
    const replyHeader = msg.replyTo || msg.reply_to || null;
    let replyToMsgId = null;
    if (replyHeader) {
      replyToMsgId = replyHeader.replyToMsgId ?? replyHeader.replyToMid
        ?? replyHeader.reply_to_msg_id ?? replyHeader.reply_to_mid ?? null;
    }
    if ((replyToMsgId === null || replyToMsgId === undefined) && msg.reply_to_mid !== null && msg.reply_to_mid !== undefined) {
      replyToMsgId = msg.reply_to_mid;
    }
    if ((replyToMsgId === null || replyToMsgId === undefined) && msg.replyToMsgId !== null && msg.replyToMsgId !== undefined) {
      replyToMsgId = msg.replyToMsgId;
    }
    let mediaMeta = null;
    if (mediaType && typeof bridge.pvMediaMeta === 'function') {
      try { mediaMeta = bridge.pvMediaMeta(msg); } catch (e) { mediaMeta = null; }
    }
    return {
      mid: String(msg.mid),
      id: Number.isFinite(Number(msg.id)) ? Number(msg.id) : null,
      peer_id: msg.peerId !== null && msg.peerId !== undefined ? String(msg.peerId) : null,
      date: msg.date ? Number(msg.date) : null,
      from_id: msg.fromId !== null && msg.fromId !== undefined ? String(msg.fromId) : null,
      outgoing: Boolean((msg.pFlags && (msg.pFlags.out || msg.pFlags.outgoing || msg.pFlags.is_outgoing))),
      text: typeof msg.message === 'string' ? msg.message : '',
      media: mediaType,
      media_meta: mediaMeta,
      reply_to_msg_id: replyToMsgId,
      action: bridge.shapeAction(msg.action),
    };
  };

  bridge.getUser = async (uid) => {
    const key = String(uid);
    if (bridge.users.has(key)) return bridge.users.get(key);
    let user = null;
    try {
      const m = mgr();
      const u = await m.appUsersManager.getUser(Number(uid));
      if (u) {
        user = {
          id: key,
          first_name: u.first_name || null,
          last_name: u.last_name || null,
          username: u.username || null,
          is_bot: Boolean(u.pFlags && u.pFlags.bot),
        };
      }
    } catch (e) {}
    if (user) bridge.users.set(key, user);
    return user;
  };

  bridge.getChat = async (peerId) => {
    const key = String(peerId);
    const cached = bridge.chats.get(key);
    if (cached && Date.now() - cached.at < 30000) return cached.data;
    const m = mgr();
    let data = null;
    if (peerId < 0) {
      try {
        const chat = await m.appChatsManager.getChat(-peerId);
        if (chat) {
          let count = chat.participants_count ?? null;
          try {
            const full = await m.appProfileManager.getChatFull(-peerId);
            if (full && full.participants_count !== null && full.participants_count !== undefined) {
              count = full.participants_count;
            }
          } catch (e) {}
          const broadcast = Boolean(chat.pFlags && chat.pFlags.broadcast);
          data = {
            peer_id: key,
            title: chat.title || null,
            username: chat.username || null,
            type: (broadcast || chat._ === 'channel' || chat._ === 'channelForbidden') ? 'channel' : 'group',
            is_broadcast: broadcast,
            member_count: count !== null && count !== undefined ? Number(count) : null,
            role: (chat.pFlags && chat.pFlags.creator) ? 'creator'
              : (chat.admin_rights ? 'admin'
                : ((chat.pFlags && (chat.pFlags.left || chat.pFlags.kicked)) ? 'left' : 'member')),
          };
        }
      } catch (e) {}
    }
    bridge.chats.set(key, { at: Date.now(), data });
    return data;
  };

  bridge.getAdmins = async (peerId) => {
    const m = mgr();
    const chatId = -peerId;
    const ids = new Set();
    const roles = {};
    const consider = (p) => {
      if (!p || typeof p !== 'object') return;
      const t = String(p._ || '');
      const uid = p.user_id ?? (p.peer && p.peer.user_id) ?? p.userId ?? null;
      const pf = p.pFlags || {};
      const isCreator = /Creator$/.test(t) || Boolean(pf.creator) || Boolean(p.is_creator);
      const isAdmin = /Admin$/.test(t) || Boolean(pf.admin) || Boolean(p.admin_rights)
        || Boolean(p.is_admin) || p.flags === 1 || p.flags === 2;
      if (uid !== null && uid !== undefined && (isCreator || isAdmin)) {
        ids.add(String(uid));
        roles[String(uid)] = isCreator ? 'creator' : 'admin';
      }
    };
    const tryGet = async (filter, limit) => {
      try {
        const res = await m.appProfileManager.getParticipants({ id: chatId, filter, limit });
        const list = (res && res.participants) || [];
        list.forEach(consider);
        return list;
      } catch (e) { return []; }
    };
    await tryGet({ _: 'channelParticipantsAdmins' }, 200);
    try {
      const full = await m.appProfileManager.getChatFull(chatId);
      const pp = (full && full.participants && full.participants.participants) || [];
      pp.forEach(consider);
    } catch (e) {}
    try {
      const chat = await m.appChatsManager.getChat(chatId);
      if (chat) {
        if ((chat.pFlags && chat.pFlags.creator) || chat.admin_rights) {
          try {
            const self = await m.appUsersManager.getSelf();
            if (self && self.id) {
              ids.add(String(self.id));
              roles[String(self.id)] = (chat.pFlags && chat.pFlags.creator) ? 'creator' : 'admin';
            }
          } catch (e) {}
        }
        const cp = (chat.participants && chat.participants.participants) || [];
        cp.forEach(consider);
      }
    } catch (e) {}
    if (!ids.size) {
      const recent = await tryGet({ _: 'channelParticipantsRecent' }, 100);
      if (recent.length) recent.forEach(consider);
    }
    return { ids: Array.from(ids), roles };
  };

  // Read the platform's banned (kicked) and restricted (limited) participant
  // lists so Herby can match its own ban/restriction lists to the group's.
  // Best-effort: a filter the fork does not support simply returns an empty list.
  bridge.getModerationLists = async (peerId) => {
    const m = mgr();
    const chatId = -peerId;
    const collect = async (filter) => {
      const users = {};
      try {
        const res = await Promise.race([
          m.appProfileManager.getParticipants({ id: chatId, filter, limit: 200 }),
          new Promise(resolve => setTimeout(() => resolve(null), 8000)),
        ]);
        for (const p of ((res && res.participants) || [])) {
          const uid = p && (p.user_id != null ? p.user_id : (p.id != null ? p.id : p.userId));
          if (uid === null || uid === undefined) continue;
          users[String(uid)] = {
            id: String(uid),
            username: p.username || null,
            name: [p.first_name, p.last_name].filter(Boolean).join(' ') || null,
          };
        }
        return { ok: true, users: Object.values(users) };
      } catch (e) {
        return { ok: false, users: [], error: String((e && e.message) || e) };
      }
    };
    const banned = await collect({ _: 'channelParticipantsKicked' });
    const restricted = await collect({ _: 'channelParticipantsBanned' });
    return {
      ok: banned.ok || restricted.ok,
      banned: banned.users,
      restricted: restricted.users,
      error: banned.error || restricted.error || null,
    };
  };

  bridge.getMsg = async (peerId, rawMid) => {
    if (rawMid === null || rawMid === undefined || rawMid === '') return null;
    const m = mgr();
    const attempts = [];
    const num = Number(rawMid);
    if (Number.isFinite(num)) attempts.push(num);
    if (!attempts.length || String(attempts[0]) !== String(rawMid)) attempts.push(String(rawMid));
    for (const value of attempts) {
      try {
        const msg = await Promise.race([
          m.appMessagesManager.getMessageByPeer(peerId, value),
          new Promise(resolve => setTimeout(() => resolve(null), 4000)),
        ]);
        if (msg && msg._ !== 'messageEmpty') return msg;
      } catch (e) {}
    }
    return null;
  };

  bridge.isTransientError = (e) => {
    const t = String((e && (e.type || e.message)) || e || '').toUpperCase();
    return t.indexOf('NETWORK_BAD_REQUEST') !== -1
      || t.indexOf('NETWORK_BAD_RESPONSE') !== -1
      || t.indexOf('NETWORK') !== -1
      || t.indexOf('TIMEOUT') !== -1
      || t.indexOf('INTERNAL_SERVER_ERROR') !== -1
      || t.indexOf('INTERNAL') !== -1
      || t.indexOf('DISCONNECT') !== -1
      || t.indexOf('CONNECTION') !== -1
      || t.indexOf('FETCH') !== -1;
  };

  bridge.isOutgoing = (msg) => Boolean(
    msg && msg.pFlags && (msg.pFlags.out || msg.pFlags.outgoing || msg.pFlags.is_outgoing)
  );

  bridge.historyMids = async (peerId, limit, offsetId) => {
    const m = mgr();
    const opts = { peerId, limit: limit || 15 };
    if (offsetId !== null && offsetId !== undefined) opts.offsetId = offsetId;
    const res = await m.appMessagesManager.getHistory(opts);
    return ((res && res.history) || []).map(String);
  };

  // Paginate history pages until either the whole chat is scanned or
  // ``maxCount`` unique messages are collected.  ``upToMid`` optionally caps
  // results to messages at or below a replied-to message id.
  bridge.allHistoryMids = async (peerId, opts) => {
    const options = opts || {};
    const limit = Math.max(1, Math.min(100, Number(options.limit) || 100));
    const maxCount = Math.max(0, Number(options.maxCount) || 0);
    const capRaw = options.upToMid;
    const cap = (capRaw !== null && capRaw !== undefined && Number.isFinite(Number(capRaw)))
      ? Number(capRaw) : null;
    const seen = new Set();
    const out = [];
    let offset = null;
    let pages = 0;
    for (let pageNo = 0; pageNo < 100000; pageNo++) {
      const page = await bridge.historyMids(peerId, limit, offset);
      pages = pageNo + 1;
      if (!page || !page.length) return { mids: out, complete: true, pages };
      let added = 0;
      for (const raw of page) {
        const n = Number(raw);
        if (!Number.isFinite(n)) continue;
        if (cap !== null && n > cap) continue;
        const key = String(raw);
        if (seen.has(key)) continue;
        seen.add(key);
        out.push(raw);
        added++;
        if (maxCount > 0 && out.length >= maxCount) {
          return { mids: out, complete: false, pages };
        }
      }
      const oldest = Number(page[page.length - 1]);
      if (!Number.isFinite(oldest)) return { mids: out, complete: true, pages };
      if (offset !== null && oldest >= Number(offset)) return { mids: out, complete: true, pages };
      if (added === 0) return { mids: out, complete: true, pages };
      offset = oldest;
      if (page.length < limit) return { mids: out, complete: true, pages };
    }
    return { mids: out, complete: false, pages };
  };

  bridge.waitNewOutgoing = async (peerId, before, timeoutMs) => {
    const known = new Set((before || []).map(String));
    const floor = Math.max(0, ...(before || []).map(v => Number(v)).filter(Number.isFinite));
    const deadline = Date.now() + (timeoutMs || 15000);
    let pendingMid = null;
    while (Date.now() < deadline) {
      await new Promise(r => setTimeout(r, 350));
      let hist = [];
      try { hist = await bridge.historyMids(peerId, Math.max(15, (before || []).length + 5)); } catch (e) { continue; }
      for (const raw of hist) {
        if (known.has(String(raw))) continue;
        const n = Number(raw);
        if (Number.isFinite(n) && floor && n <= floor) continue;
        if (!pendingMid) pendingMid = String(raw);
        const msg = await bridge.getMsg(peerId, raw);
        if (msg && bridge.isOutgoing(msg)) {
          return {
            mid: String(msg.mid !== undefined ? msg.mid : raw),
            id: Number.isFinite(Number(msg.id)) ? Number(msg.id) : null,
            text: typeof msg.message === 'string' ? msg.message : '',
            unverified: false,
          };
        }
      }
      if (pendingMid) {
        // Resolved outgoing messages are preferred; a brand new mid that is
        // not cached yet is still better than waiting the whole timeout.
        let msg = null;
        try { msg = await bridge.getMsg(peerId, pendingMid); } catch (e) {}
        if (msg && bridge.isOutgoing(msg)) {
          return {
            mid: String(msg.mid !== undefined ? msg.mid : pendingMid),
            id: Number.isFinite(Number(msg.id)) ? Number(msg.id) : null,
            text: typeof msg.message === 'string' ? msg.message : '',
            unverified: false,
          };
        }
      }
    }
    if (pendingMid) return { mid: pendingMid, id: null, text: '', unverified: true };
    return null;
  };

  bridge.sendText = async (arg) => {
    const m = mgr();
    const peerId = Number(arg.peerId);
    const text = String(arg.text === null || arg.text === undefined ? '' : arg.text);
    if (!Number.isFinite(peerId) || peerId === 0) return { ok: false, error: 'شناسه گفتگو نامعتبر است.' };
    if (!text.trim()) return { ok: false, error: 'متن پیام خالی است.' };
    const input = await bridge.getPeerInput(peerId);
    if (!input) return { ok: false, error: 'گفتگو در حافظه ایتا وب پیدا نشد؛ چند لحظه بعد دوباره تلاش کنید.' };
    const isChannel = bridge.isChannelInput(input);
    let replyServerId = null;
    if (arg.replyToMid !== null && arg.replyToMid !== undefined && arg.replyToMid !== '') {
      replyServerId = bridge.toServerMsgId(arg.replyToMid);
    }
    // Every message Herby sends goes out bold via a native Eitaa entity.
    // Markdown markers are stripped on the Python side first.  JS string
    // length is UTF-16 code units, which is exactly what Eitaa entities use.
    const entities = arg.bold === false ? [] : [{ _: 'messageEntityBold', offset: 0, length: text.length }];
    const attempts = 3;
    let lastError = 'ارسال پیام ناموفق بود';
    for (let attempt = 0; attempt < attempts; attempt++) {
      if (attempt > 0) await new Promise(r => setTimeout(r, 700 * attempt));
      const randomId = Math.floor(Math.random() * 4000000000000) + 1000000000;
      const payload = {
        peer: input,
        message: text,
        random_id: randomId,
        entities,
        clear_draft: true,
      };
      if (arg.silent) payload.silent = true;
      if (replyServerId !== null && replyServerId > 0) payload.reply_to_msg_id = replyServerId;
      let res = null;
      try {
        res = await Promise.race([
          m.apiManager.invokeApi('messages.sendMessage', payload),
          new Promise((_, reject) => setTimeout(() => reject(new Error('TIMEOUT messages.sendMessage')), 30000)),
        ]);
      } catch (e) {
        lastError = String((e && (e.type || e.message)) || e);
        if (!bridge.isTransientError(e) || attempt === attempts - 1) {
          return { ok: false, error: lastError, attempts: attempt + 1 };
        }
        continue;
      }
      let serverId = null;
      if (res && res._ === 'updateShortSentMessage' && res.id !== undefined && res.id !== null) {
        serverId = Number(res.id);
      } else if (res && Array.isArray(res.updates)) {
        for (const u of res.updates) {
          if (!u || typeof u !== 'object') continue;
          if (u._ === 'updateMessageID'
              && (u.random_id === undefined || u.random_id === null || String(u.random_id) === String(randomId))) {
            if (u.id !== undefined && u.id !== null) serverId = Number(u.id);
          }
          const msg = u.message && typeof u.message === 'object' ? u.message : null;
          if (msg && msg._ === 'message' && msg.id !== undefined && msg.id !== null) {
            if (serverId === null) serverId = Number(msg.id);
          }
        }
      }
      if (res && res._ === 'updates') {
        try {
          m.apiUpdatesManager.processUpdateMessage(res, { ignoreSyncLoading: true });
        } catch (e) {}
      }
      const mid = serverId !== null ? bridge.toMid(serverId, isChannel) : null;
      return {
        ok: true,
        mid,
        id: serverId,
        server_id: serverId,
        unverified: serverId === null,
        warning: serverId === null ? 'پیام ارسال شد ولی شناسه سرور از پاسخ دریافت نشد.' : null,
        replyToMid: replyServerId,
        bold: entities.length > 0,
        attempts: attempt + 1,
      };
    }
    return { ok: false, error: lastError };
  };

  bridge.sendFileBytes = async (arg, bytes, mimeOverride, nameOverride) => {
    const m = mgr();
    const peerId = Number(arg.peerId);
    if (!Number.isFinite(peerId) || peerId === 0) return { ok: false, error: 'شناسه گفتگو نامعتبر است.' };
    if (!bytes || !bytes.length) return { ok: false, error: 'داده فایل برای ارسال خالی است.' };
    const mime = String(mimeOverride || arg.mime || 'image/jpeg');
    const isVideo = mime.indexOf('video/') === 0;
    const name = String(nameOverride || arg.name || arg.filename || (mime === 'image/png' ? 'herby.png' : (isVideo ? 'herby-video.mp4' : 'herby.jpg')));
    const caption = String(arg.caption === null || arg.caption === undefined ? '' : arg.caption);
    const width = Math.max(1, Math.min(8000, Number(arg.width) || 1024));
    const height = Math.max(1, Math.min(8000, Number(arg.height) || 1024));
    const file = new File([bytes], name, { type: mime });
    const input = await bridge.getPeerInput(peerId);
    if (!input) return { ok: false, error: 'گفتگو در حافظه ایتا وب پیدا نشد؛ چند لحظه بعد دوباره تلاش کنید.' };
    let before = [];
    try {
      const h = await Promise.race([
        m.appMessagesManager.getHistory({ peerId, limit: 8 }),
        new Promise(resolve => setTimeout(() => resolve(null), 8000)),
      ]);
      before = ((h && h.history) || []).map(String);
    } catch (e) {}
    const known = new Set(before);
    const opts = {
      file,
      peerId,
      isMedia: true,
      caption,
      entities: (arg.bold === false || !caption)
        ? []
        : [{ _: 'messageEntityBold', offset: 0, length: caption.length }],
      width,
      height,
    };
    let replyServerId = null;
    if (arg.replyToMid !== null && arg.replyToMid !== undefined && arg.replyToMid !== '') {
      replyServerId = bridge.toServerMsgId(arg.replyToMid);
      if (replyServerId !== null && replyServerId > 0) opts.replyToMsgId = replyServerId;
    }
    let sendError = null;
    let sendResult = null;
    try {
      sendResult = await Promise.race([
        Promise.resolve(m.appMessagesManager.sendFile(opts)),
        new Promise((_, reject) => setTimeout(() => reject(new Error('TIMEOUT sendFile')), isVideo ? 180000 : 20000)),
      ]);
    } catch (e) {
      sendError = String((e && (e.type || e.message)) || e);
    }
    if (!sendError && sendResult && sendResult.promise && typeof sendResult.promise.then === 'function') {
      try {
        await Promise.race([
          Promise.resolve(sendResult.promise),
          new Promise((_, reject) => setTimeout(() => reject(new Error('TIMEOUT upload')), isVideo ? 240000 : 60000)),
        ]);
      } catch (e) {
        sendError = String((e && (e.type || e.message)) || e);
      }
    }
    // The pending message uses a fractional mid (e.g. 4295005347.0001) and is
    // replaced by the real server mid once the upload/send settles, so poll
    // history briefly to learn the real id (needed for later delete/reply).
    let pendingMid = null;
    const sentMsg = sendResult && (sendResult.message || sendResult);
    if (sentMsg && typeof sentMsg === 'object' && sentMsg.mid !== undefined && sentMsg.mid !== null) {
      pendingMid = String(sentMsg.mid);
    }
    const isPendingMid = (value) => {
      const s = String(value || '');
      if (!s || s.indexOf('.') !== -1) return true;
      const n = Number(s);
      return !Number.isFinite(n) || !Number.isInteger(n);
    };
    let found = null;
    const deadline = Date.now() + (isVideo ? 30000 : 15000);
    while (Date.now() < deadline) {
      let hist = [];
      try {
        const h = await m.appMessagesManager.getHistory({ peerId, limit: 12 });
        hist = ((h && h.history) || []).map(String);
      } catch (e) { hist = []; }
      let candidate = null;
      for (const mid of hist) {
        if (known.has(mid)) continue;
        candidate = mid;
        break;
      }
      if (!candidate && pendingMid && !known.has(pendingMid)) candidate = pendingMid;
      if (!candidate) {
        await new Promise(r => setTimeout(r, 450));
        continue;
      }
      if (isPendingMid(candidate)) {
        pendingMid = candidate;
        await new Promise(r => setTimeout(r, 450));
        continue;
      }
      let msg = null;
      try { msg = await bridge.getMsg(peerId, candidate); } catch (e) {}
      if (msg && bridge.isOutgoing(msg)) {
        const realId = Number.isFinite(Number(msg.id)) ? Number(msg.id) : null;
        let meta = null;
        try { meta = bridge.pvMediaMeta ? bridge.pvMediaMeta(msg) : null; } catch (e) { meta = null; }
        found = {
          mid: String(msg.mid !== undefined && msg.mid !== null ? msg.mid : candidate),
          id: realId,
          server_id: realId,
          text: typeof msg.message === 'string' ? msg.message : caption,
          media: Boolean(msg.media),
          media_kind: meta ? meta.kind : null,
        };
        break;
      }
      pendingMid = candidate;
      await new Promise(r => setTimeout(r, 450));
    }
    if (!found && pendingMid && !isPendingMid(pendingMid)) {
      let msg = null;
      try { msg = await bridge.getMsg(peerId, pendingMid); } catch (e) {}
      if (msg && bridge.isOutgoing(msg)) {
        const realId = Number.isFinite(Number(msg.id)) ? Number(msg.id) : null;
        let meta = null;
        try { meta = bridge.pvMediaMeta ? bridge.pvMediaMeta(msg) : null; } catch (e) { meta = null; }
        found = {
          mid: String(msg.mid !== undefined && msg.mid !== null ? msg.mid : pendingMid),
          id: realId,
          server_id: realId,
          text: typeof msg.message === 'string' ? msg.message : caption,
          media: Boolean(msg.media),
          media_kind: meta ? meta.kind : null,
        };
      }
    }
    if (found) {
      if (isVideo && !found.media) {
        return { ok: false, error: 'پیام در تاریخچه پیدا شد ولی ویدیو بودن آن تأیید نشد؛ ارسال کامل انجام نشده است.' };
      }
      return {
        ok: true,
        mid: found.mid,
        id: found.id,
        server_id: found.server_id,
        unverified: found.id === null,
        media: found.media,
        media_kind: found.media_kind,
        caption,
        bold: caption.length > 0,
        replyToMid: replyServerId,
        warning: found.id === null
          ? (isVideo ? 'ویدیو ارسال شد ولی شناسه سرور از پاسخ دریافت نشد.' : 'تصویر ارسال شد ولی شناسه سرور از پاسخ دریافت نشد.')
          : null,
      };
    }
    if (sendError) {
      return { ok: false, error: sendError, caption, bold: caption.length > 0 };
    }
    return {
      ok: false,
      error: isVideo
        ? 'نتیجه ارسال ویدیو از ایتا وب دریافت نشد؛ چند لحظه بعد دوباره تلاش کنید.'
        : 'نتیجه ارسال تصویر از ایتا وب دریافت نشد؛ چند لحظه بعد دوباره تلاش کنید.',
    };
  };

  bridge.sendPhoto = async (arg) => {
    const b64 = String((arg.image_b64 || arg.b64 || '')).replace(/\s+/g, '');
    if (!b64) return { ok: false, error: 'داده تصویر برای ارسال خالی است.' };
    let bytes;
    try {
      const bin = atob(b64);
      bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    } catch (e) {
      return { ok: false, error: 'داده تصویر نامعتبر است.' };
    }
    if (!bytes.length) return { ok: false, error: 'داده تصویر خالی است.' };
    const mime = String(arg.mime || 'image/jpeg');
    const name = String(arg.name || arg.filename || (mime === 'image/png' ? 'herby.png' : 'herby.jpg'));
    return await bridge.sendFileBytes(arg, bytes, mime, name);
  };

  bridge.sendFile = async (arg) => {
    const b64 = String((arg.b64 || arg.file_b64 || arg.image_b64 || '')).replace(/\s+/g, '');
    if (!b64) return { ok: false, error: 'داده فایل برای ارسال خالی است.' };
    let bytes;
    try {
      const bin = atob(b64);
      bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    } catch (e) {
      return { ok: false, error: 'داده فایل نامعتبر است.' };
    }
    if (!bytes.length) return { ok: false, error: 'داده فایل خالی است.' };
    const mime = String(arg.mime || 'application/octet-stream');
    const name = String(arg.name || arg.filename || 'herby-file.bin');
    return await bridge.sendFileBytes(arg, bytes, mime, name);
  };

  bridge.deleteMessages = async (peerId, mids, revoke) => {
    const m = mgr();
    const rawList = (mids || []).filter(v => v !== null && v !== undefined && v !== '');
    const pairs = [];
    const seen = new Set();
    for (const raw of rawList) {
      const serverId = bridge.toServerMsgId(raw);
      if (serverId === null || serverId <= 0 || seen.has(serverId)) continue;
      seen.add(serverId);
      pairs.push({ raw: String(raw), serverId });
    }
    if (!pairs.length) {
      return { ok: true, deleted: [], note: 'شناسه قابل حذفی پیدا نشد (پیام موقت/محلی بود).' };
    }
    const peerIdNum = Number(peerId);
    const chatId = Math.abs(peerIdNum);
    const input = await bridge.getPeerInput(peerIdNum);
    if (!input) return { ok: false, error: 'گفتگو در حافظه ایتا وب پیدا نشد.' };
    const isChannel = bridge.isChannelInput(input);
    const ids = pairs.map(p => p.serverId);
    const attempts = 3;
    let lastError = 'حذف پیام ناموفق بود';
    for (let attempt = 0; attempt < attempts; attempt++) {
      if (attempt > 0) await new Promise(r => setTimeout(r, 700 * attempt));
      try {
        let res = null;
        if (isChannel) {
          // ``appChatsManager`` methods are worker-proxied and may return a
          // Promise; the channel input MUST be awaited before it is passed to
          // invokeApi, otherwise TL serialization of the Promise hangs until
          // the request times out.
          let channelInput = null;
          try {
            const chat = await bridge.ensureChat(peerIdNum);
            if (chat && chat.access_hash !== undefined && chat.access_hash !== null) {
              channelInput = { _: 'inputChannel', channel_id: chatId, access_hash: chat.access_hash };
            }
          } catch (e) {}
          if (!channelInput) {
            try {
              const raw = await m.appChatsManager.getChannelInput(chatId);
              if (raw && raw._ === 'inputChannel' && raw.access_hash !== undefined && String(raw.access_hash) !== '0') {
                channelInput = raw;
              }
            } catch (e) {}
          }
          if (!channelInput) return { ok: false, error: 'ورودی کانال برای حذف پیدا نشد.' };
          res = await Promise.race([
            m.apiManager.invokeApi('channels.deleteMessages', { channel: channelInput, id: ids }),
            new Promise((_, reject) => setTimeout(() => reject(new Error('TIMEOUT channels.deleteMessages')), 20000)),
          ]);
          if (res && res.pts !== undefined && res.pts !== null) {
            try {
              m.apiUpdatesManager.processLocalUpdate({
                _: 'updateDeleteChannelMessages', channel_id: chatId,
                messages: ids, pts: res.pts, pts_count: res.pts_count || 0,
              });
            } catch (e) {}
          }
        } else {
          res = await Promise.race([
            m.apiManager.invokeApi('messages.deleteMessages', { revoke: revoke !== false, id: ids }),
            new Promise((_, reject) => setTimeout(() => reject(new Error('TIMEOUT messages.deleteMessages')), 20000)),
          ]);
          if (res && res.pts !== undefined && res.pts !== null) {
            try {
              m.apiUpdatesManager.processLocalUpdate({
                _: 'updateDeleteMessages', messages: ids, pts: res.pts, pts_count: res.pts_count || 0,
              });
            } catch (e) {}
          }
        }
        return { ok: true, deleted: pairs.map(p => p.raw), server_ids: ids, attempts: attempt + 1 };
      } catch (e) {
        lastError = String((e && (e.type || e.message)) || e);
        if (!bridge.isTransientError(e) || attempt === attempts - 1) break;
      }
    }
    return { ok: false, error: lastError };
  };

  // Heartbeat never writes anything into groups anymore (no '.' dots).  The
  // Python side keeps the page alive by refreshing it (F5) on the heartbeat
  // cadence; this in-page call is only a harmless fallback.
  bridge.heartbeat = async () => {
    return { ok: true, refreshed: true, mode: 'page-refresh' };
  };

  bridge.resolveUser = async (peerId, ref) => {
    const m = mgr();
    const raw = String(ref === null || ref === undefined ? '' : ref).trim();
    if (!raw) return null;
    if (/^\d+$/.test(raw)) {
      const uid = Number(raw);
      let u = null;
      try { u = await m.appUsersManager.getUser(uid); } catch (e) {}
      return {
        id: uid,
        name: u ? ([u.first_name, u.last_name].filter(Boolean).join(' ') || null) : null,
        username: (u && u.username) || null,
      };
    }
    const wantsUsername = raw.startsWith('@');
    const query = wantsUsername ? raw.slice(1) : raw;
    if (wantsUsername) {
      try {
        const u = await Promise.race([
          m.appUsersManager.resolveUsername(query),
          new Promise(resolve => setTimeout(() => resolve(null), 8000)),
        ]);
        if (u) {
          const uid = Number(u.id !== undefined ? u.id : (u.user_id !== undefined ? u.user_id : u.userId));
          if (Number.isFinite(uid)) {
            return {
              id: uid,
              name: [u.first_name, u.last_name].filter(Boolean).join(' ') || null,
              username: u.username || query,
            };
          }
        }
      } catch (e) {}
    }
    const chatId = Math.abs(Number(peerId));
    const candidates = [];
    const collect = async (filter, limit) => {
      try {
        const res = await Promise.race([
          m.appProfileManager.getParticipants({ id: chatId, filter, limit }),
          new Promise(resolve => setTimeout(() => resolve(null), 8000)),
        ]);
        for (const p of ((res && res.participants) || [])) candidates.push(p);
      } catch (e) {}
    };
    await collect({ _: 'channelParticipantsSearch', q: query }, 30);
    if (!candidates.length) await collect({ _: 'channelParticipantsRecent' }, 200);
    const wanted = query.toLowerCase();
    for (const p of candidates) {
      const uid = Number(p.user_id !== undefined ? p.user_id : (p.peer && p.peer.user_id !== undefined ? p.peer.user_id : p.userId));
      if (!Number.isFinite(uid)) continue;
      let u = null;
      try { u = await m.appUsersManager.getUser(uid); } catch (e) {}
      const uname = String((u && u.username) || '').toLowerCase();
      const full = [u && u.first_name, u && u.last_name].filter(Boolean).join(' ').toLowerCase();
      if (wantsUsername && uname === wanted) return { id: uid, name: full || null, username: uname };
      if (!wantsUsername && (full === wanted || String((u && u.first_name) || '').toLowerCase() === wanted)) {
        return { id: uid, name: full || null, username: uname || null };
      }
    }
    return null;
  };

  // Eitaa Web uses signed peer ids (negative for groups/channels) but its
  // chat managers are keyed by the positive chat id, so every lookup below
  // must take the absolute value of the peer id.
  bridge.ensureChat = async (peerId) => {
    const m = mgr();
    const chatId = Math.abs(Number(peerId));
    if (!Number.isFinite(chatId)) return null;
    let chat = null;
    try { chat = await m.appChatsManager.getChat(chatId); } catch (e) {}
    if (!chat) {
      // A cold cache (e.g. after a web update) can be warmed via getChatFull.
      try {
        await Promise.race([
          m.appProfileManager.getChatFull(chatId),
          new Promise((_, reject) => setTimeout(() => reject(new Error('TIMEOUT getChatFull')), 10000)),
        ]);
      } catch (e) {}
      try { chat = await m.appChatsManager.getChat(chatId); } catch (e) {}
    }
    return chat || null;
  };

  // ---- Private chat (PV) media helpers ------------------------------------
  // Frames for visual analysis are extracted in the browser (<video> + canvas)
  // because no ffmpeg/ffprobe is installed.  Downloaded bytes for an allowed
  // PV video are kept in page memory so the confirmed re-upload sends the
  // ORIGINAL video with the approved caption (a new upload, not a native
  // forward) back to the same user's PV.
  bridge.pvMediaKey = (peerId, mid) => String(peerId) + ':' + String(mid);

  bridge.pvMediaMeta = (msg) => {
    const media = msg && msg.media ? msg.media : null;
    if (!media || !media._) return null;
    const raw = String(media._).replace(/^messageMedia/, '').toLowerCase();
    const out = { kind: null };
    if (raw === 'document' || raw === 'round') {
      const doc = media.document || {};
      const attrs = Array.isArray(doc.attributes) ? doc.attributes : [];
      const videoAttr = attrs.find(a => a && a._ === 'documentAttributeVideo');
      const audioAttr = attrs.find(a => a && a._ === 'documentAttributeAudio');
      const stickerAttr = attrs.find(a => a && a._ === 'documentAttributeSticker');
      const fileAttr = attrs.find(a => a && a._ === 'documentAttributeFilename');
      const fname = (fileAttr && fileAttr.file_name) || doc.file_name || null;
      const mime = doc.mime_type || null;
      if (stickerAttr) out.kind = 'sticker';
      else if (videoAttr) {
        const round = Boolean(videoAttr.pFlags && videoAttr.pFlags.round_message);
        out.kind = round ? 'video_note'
          : ((/\.gif$/i.test(String(fname || '')) || String(mime || '') === 'image/gif') ? 'gif' : 'video');
      }
      else if (audioAttr) out.kind = (audioAttr.pFlags && audioAttr.pFlags.voice) ? 'voice' : 'audio';
      else if (/^image\//.test(String(mime || ''))) out.kind = 'photo';
      else out.kind = 'document';
      out.mime = mime;
      out.filename = fname;
      out.size = doc.size !== undefined && doc.size !== null ? Number(doc.size) : null;
      out.doc_id = doc.id !== undefined && doc.id !== null ? String(doc.id) : null;
      if (videoAttr) {
        out.width = videoAttr.w !== undefined && videoAttr.w !== null ? Number(videoAttr.w) : null;
        out.height = videoAttr.h !== undefined && videoAttr.h !== null ? Number(videoAttr.h) : null;
        out.duration = videoAttr.duration !== undefined && videoAttr.duration !== null ? Number(videoAttr.duration) : null;
      }
      if (audioAttr && out.duration === undefined) {
        out.duration = audioAttr.duration !== undefined && audioAttr.duration !== null ? Number(audioAttr.duration) : null;
      }
    } else if (raw === 'photo' || raw === 'photoempty') {
      out.kind = 'photo';
      const sizes = Array.isArray(media.sizes) ? media.sizes : [];
      let best = null;
      for (const s of sizes) {
        if (!s) continue;
        const w = Number(s.w || s.width || 0);
        if (w && (!best || w > Number(best.w || best.width || 0))) best = s;
      }
      if (best) {
        out.width = best.w || best.width || null;
        out.height = best.h || best.height || null;
      }
    } else {
      out.kind = raw || 'other';
    }
    return out;
  };

  bridge.pvToBytes = async (value) => {
    if (!value) return null;
    if (value instanceof Uint8Array) return value;
    if (value instanceof ArrayBuffer) return new Uint8Array(value);
    if (Array.isArray(value)) {
      try { return new Uint8Array(value); } catch (e) { return null; }
    }
    if (typeof Blob !== 'undefined' && value instanceof Blob) {
      try { return new Uint8Array(await value.arrayBuffer()); } catch (e) { return null; }
    }
    if (typeof value === 'object') {
      if (value.bytes) {
        const inner = await bridge.pvToBytes(value.bytes);
        if (inner) return inner;
      }
      if (value.buffer && value.byteLength !== undefined) {
        try { return new Uint8Array(value.buffer); } catch (e) {}
      }
    }
    return null;
  };

  // Best-effort media byte fetch for the explicit-request PV analysis feature.
  // Tries every plausible web-app media download surface; never fabricates
  // bytes — reports an honest error when none of them can return the file.
  bridge.fetchPrivateMedia = async (peerId, mid, maxBytes) => {
    const m = mgr();
    const limit = Number(maxBytes) > 0 ? Number(maxBytes) : 8 * 1024 * 1024;
    if (!m || !m.appMessagesManager) return { ok: false, error: 'media_manager_missing' };
    let msg = null;
    try {
      msg = await m.appMessagesManager.getMessageByPeer(Number(peerId), Number(mid));
    } catch (e) { msg = null; }
    if (!msg || !msg.media) return { ok: false, error: 'media_not_found' };
    const attempts = [];
    const dm = m.appDownloadManager;
    if (dm && typeof dm.downloadMedia === 'function') {
      attempts.push(async () => dm.downloadMedia({ media: msg.media, peerId: Number(peerId), mid: Number(mid) }));
    }
    const am = m.appMediaManager;
    if (am && typeof am.downloadMedia === 'function') {
      attempts.push(async () => am.downloadMedia(msg.media));
    }
    if (typeof m.appMessagesManager.getMediaBuffer === 'function') {
      attempts.push(async () => m.appMessagesManager.getMediaBuffer(msg));
    }
    for (const fn of attempts) {
      try {
        const raw = await fn();
        const bytes = await bridge.pvToBytes(raw);
        if (!bytes || !bytes.length) continue;
        if (bytes.length > limit) return { ok: false, error: 'media_too_large', size: bytes.length };
        let bin = '';
        const step = 0x8000;
        for (let i = 0; i < bytes.length; i += step) {
          bin += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
        }
        return { ok: true, size: bytes.length, b64: btoa(bin) };
      } catch (e) { /* try next surface */ }
    }
    return { ok: false, error: 'media_fetch_unavailable' };
  };

  bridge.pvConcat = (chunks) => {
    let total = 0;
    for (const c of chunks) total += c.length;
    const out = new Uint8Array(total);
    let pos = 0;
    for (const c of chunks) { out.set(c, pos); pos += c.length; }
    return out;
  };

  bridge.listPrivateDialogs = async (limit) => {
    const m = mgr();
    const res = await m.dialogsStorage.getDialogs({ filterId: 0, limit: limit || 200 });
    const dialogs = (res && res.dialogs) || [];
    const rows = [];
    const seen = new Set();
    for (const d of dialogs) {
      const peerId = d.peerId ?? d.peer_id;
      if (peerId === null || peerId === undefined || Number(peerId) <= 0) continue;
      const uid = String(peerId);
      if (seen.has(uid)) continue;
      seen.add(uid);
      let user = null;
      try { user = await m.appUsersManager.getUser(Number(peerId)); } catch (e) {}
      let chat = null;
      try { chat = await m.appChatsManager.getChat(Math.abs(Number(peerId))); } catch (e) {}
      const src = user || chat || {};
      const first = src.first_name || d.first_name || null;
      const last = src.last_name || d.last_name || null;
      const username = src.username || d.username || null;
      const title = [first, last].filter(Boolean).join(' ') || (username ? '@' + username : null);
      if (!title) continue;
      const topRaw = (d.topMessage !== null && d.topMessage !== undefined)
        ? d.topMessage
        : (d.top_message !== null && d.top_message !== undefined ? d.top_message : null);
      // topMessage can be an object (the top Message) rather than a bare id;
      // unwrap the numeric message id so the pulse can skip idle PVs.
      const topMid = (v) => {
        if (v === null || v === undefined) return null;
        if (typeof v === 'object') {
          const cand = v.id ?? v.mid ?? v.messageId ?? v.message_id ??
            (v.message && (v.message.id ?? v.message.mid ?? v.message.message_id));
          return cand === null || cand === undefined ? null : String(cand);
        }
        return String(v);
      };
      const unreadRaw = (d.unreadCount !== null && d.unreadCount !== undefined)
        ? d.unreadCount
        : (d.unread_count !== null && d.unread_count !== undefined ? d.unread_count : 0);
      rows.push({
        user_id: uid,
        peer_id: uid,
        title,
        first_name: first,
        last_name: last,
        username,
        type: 'user',
        // Newest message id and unread counter let the bridge skip a full
        // history fetch for PVs that have no new activity (fast 1s pulse).
        top_message: topMid(topRaw),
        unread_count: Number(unreadRaw) || 0,
      });
    }
    return rows;
  };

  bridge.getRights = async (peerId) => {
    const chat = await bridge.ensureChat(peerId);
    const rights = (chat && chat.default_banned_rights) || {};
    return {
      pFlags: Object.assign({}, rights.pFlags || {}),
      until_date: rights.until_date || 0,
      title: (chat && chat.title) || null,
      admin_rights: (chat && chat.admin_rights && chat.admin_rights.pFlags) || null,
      creator: Boolean(chat && chat.pFlags && chat.pFlags.creator),
      broadcast: Boolean(chat && chat.pFlags && chat.pFlags.broadcast),
      megagroup: Boolean(chat && chat.pFlags && chat.pFlags.megagroup),
    };
  };

  bridge.syncLocks = async (peerId, flags) => {
    const m = mgr();
    const chatId = Math.abs(Number(peerId));
    const chat = await bridge.ensureChat(peerId);
    if (!chat) return { ok: false, error: 'گفتگو در حافظه ایتا وب پیدا نشد؛ چند لحظه بعد دوباره تلاش کنید.' };
    const clean = {};
    for (const key of Object.keys(flags || {})) if (flags[key]) clean[key] = true;
    try {
      await Promise.race([
        m.appChatsManager.editChatDefaultBannedRights(chatId, {
          _: 'chatBannedRights', until_date: 0, pFlags: clean,
        }),
        new Promise((_, reject) => setTimeout(() => reject(new Error('TIMEOUT editChatDefaultBannedRights')), 15000)),
      ]);
    } catch (e) {
      return { ok: false, error: String((e && (e.type || e.message)) || e) };
    }
    await new Promise(r => setTimeout(r, 400));
    return { ok: true, pFlags: clean };
  };

  bridge.executeAction = async (peerId, action) => {
    const m = mgr();
    const pid = Number(peerId);
    const chatId = Math.abs(pid);
    const a = action || {};
    const name = String(a.action || '');
    const fail = (msg) => ({ ok: false, action: name, error: String(msg) });
    const errText = (e) => String((e && (e.type || e.message)) || e);
    const run = (promise, ms, label) => Promise.race([
      Promise.resolve(promise),
      new Promise((_, reject) => setTimeout(() => reject(new Error('TIMEOUT ' + label)), ms || 15000)),
    ]);
    const needUser = async () => {
      const ref = a.user_id !== null && a.user_id !== undefined && String(a.user_id).trim()
        ? a.user_id
        : (a.user_ref || a.target_user || '');
      const user = await bridge.resolveUser(pid, ref);
      if (!user || !Number.isFinite(Number(user.id))) throw new Error('کاربر «' + String(ref || '؟') + '» در گروه پیدا نشد.');
      return user;
    };
    const rightsEmpty = () => ({ _: 'chatBannedRights', until_date: 0, pFlags: {} });
    try {
      if (name === 'send_message') {
        const sent = await bridge.sendText({ peerId: pid, text: a.text, replyToMid: a.reply_to_mid });
        return sent;
      }
      if (name === 'send_photo') {
        return await bridge.sendPhoto({
          peerId: pid,
          b64: a.image_b64 || a.b64 || '',
          caption: a.caption || a.text || '',
          mime: a.mime,
          name: a.filename,
          width: a.width,
          height: a.height,
          replyToMid: a.reply_to_mid,
          bold: a.bold !== false,
        });
      }
      if (name === 'delete_message') {
        const mids = Array.isArray(a.message_ids) ? a.message_ids : (a.message_id !== undefined && a.message_id !== null ? [a.message_id] : []);
        return await bridge.deleteMessages(pid, mids, true);
      }
      if (name !== 'send_message') await bridge.ensureChat(pid);
      if (name === 'ban_user') {
        const user = await needUser();
        const until = Number(a.until_date || 0) || 0;
        await run(m.appChatsManager.editBanned(chatId, user.id, {
          _: 'chatBannedRights', until_date: until, pFlags: { view_messages: true },
        }), 15000, 'editBanned ban');
        return { ok: true, action: name, user_id: String(user.id) };
      }
      if (name === 'unban_user') {
        const user = await needUser();
        await run(m.appChatsManager.editBanned(chatId, user.id, rightsEmpty()), 15000, 'editBanned unban');
        return { ok: true, action: name, user_id: String(user.id) };
      }
      if (name === 'mute_user') {
        const user = await needUser();
        const until = Number(a.until_date || 0) || (Math.floor(Date.now() / 1000) + Math.max(1, Number(a.minutes || 60)) * 60);
        await run(m.appChatsManager.editBanned(chatId, user.id, {
          _: 'chatBannedRights', until_date: until,
          pFlags: {
            send_messages: true, send_media: true, send_stickers: true, send_gifs: true,
            send_games: true, send_inline: true, send_polls: true, send_forwarded_messages: true,
          },
        }), 15000, 'editBanned mute');
        return { ok: true, action: name, user_id: String(user.id), until_date: until };
      }
      if (name === 'unmute_user') {
        const user = await needUser();
        await run(m.appChatsManager.editBanned(chatId, user.id, rightsEmpty()), 15000, 'editBanned unmute');
        return { ok: true, action: name, user_id: String(user.id) };
      }
      if (name === 'kick_user') {
        const user = await needUser();
        await run(m.appChatsManager.editBanned(chatId, user.id, {
          _: 'chatBannedRights', until_date: 0, pFlags: { view_messages: true },
        }), 15000, 'kick step1');
        await new Promise(r => setTimeout(r, 200));
        await run(m.appChatsManager.editBanned(chatId, user.id, rightsEmpty()), 15000, 'kick step2');
        return { ok: true, action: name, user_id: String(user.id) };
      }
      if (name === 'pin_message' || name === 'unpin_message') {
        const mid = Number(a.message_id);
        const serverId = bridge.toServerMsgId(a.message_id);
        if (!Number.isFinite(mid) || serverId === null || serverId <= 0) return fail('شناسه پیام برای پین مشخص نیست.');
        const can = await m.appPeersManager.canPinMessage(pid);
        if (!can) return fail('حساب پل اجازه پین کردن در این گروه را ندارد.');
        const peerInput = await bridge.getPeerInput(pid);
        if (!peerInput) return fail('گفتگو در حافظه ایتا وب پیدا نشد؛ چند لحظه بعد دوباره تلاش کنید.');
        const pinRes = await run(m.apiManager.invokeApi('messages.updatePinnedMessage', {
          peer: peerInput, id: serverId, unpin: name === 'unpin_message', silent: false,
        }), 15000, name);
        try {
          if (pinRes) m.apiUpdatesManager.processUpdateMessage(pinRes, { ignoreSyncLoading: true });
        } catch (e) {}
        return { ok: true, action: name, message_id: mid, server_id: serverId };
      }
      if (name === 'sync_locks') {
        return await bridge.syncLocks(pid, a.flags || {});
      }
      if (name === 'set_admin' || name === 'remove_admin') {
        const user = await needUser();
        const pFlags = name === 'remove_admin' ? {} : Object.assign({
          change_info: true, delete_messages: true, ban_users: true,
          invite_users: true, pin_messages: true, manage_call: true,
        }, a.rights || {});
        await run(m.appChatsManager.editAdmin(chatId, user.id, {
          _: 'chatAdminRights', pFlags,
        }, a.rank || ''), 15000, name);
        return { ok: true, action: name, user_id: String(user.id) };
      }
      if (name === 'purge_messages') {
        const rawAmount = Number(a.amount || 0);
        const amount = Number.isFinite(rawAmount) ? Math.floor(rawAmount) : 0;
        if (amount < 1) return fail('تعداد پیام برای حذف معتبر نیست.');
        const scan = await bridge.allHistoryMids(pid, { limit: 100, maxCount: amount });
        const mids = scan.mids.slice(0, amount);
        if (mids.length < amount) {
          return {
            ok: false, action: name, requested: amount, deleted_count: 0,
            available: mids.length,
            error: 'در تاریخچه گروه تنها ' + mids.length + ' پیام پیدا شد؛ برای حذف دقیق ' + amount + ' پیام کافی نیست.',
          };
        }
        const deleted = [];
        for (let i = 0; i < mids.length; i += 100) {
          const chunk = mids.slice(i, i + 100);
          const res = await bridge.deleteMessages(pid, chunk, true);
          if (!res || !res.ok) {
            return {
              ok: false, action: name, requested: amount,
              deleted_count: deleted.length, failed_count: chunk.length,
              error: (res && res.error) || 'حذف پیام ناموفق بود.',
            };
          }
          deleted.push(...(Array.isArray(res.deleted) ? res.deleted : chunk));
        }
        if (deleted.length < amount) {
          return {
            ok: false, action: name, requested: amount,
            deleted_count: deleted.length,
            error: 'حذف دقیق ' + amount + ' پیام تأیید نشد؛ تعداد تأییدشده: ' + deleted.length,
          };
        }
        return { ok: true, action: name, requested: amount, deleted_count: deleted.length, deleted };
      }
      if (name === 'cleanup_curse_words') {
        let filters = Array.isArray(a.filters) ? a.filters.filter(f => f && typeof f === 'object') : [];
        if (!filters.length && Array.isArray(a.words)) {
          filters = a.words
            .map(w => String(w === null || w === undefined ? '' : w).trim())
            .filter(Boolean)
            .map(w => ({
              pattern: w,
              pattern_type: /\s/.test(w) ? 'phrase' : 'word',
              case_insensitive: true,
              persian_normalized: true,
            }));
        }
        if (!filters.length) return fail('لیست کلمات زشت خالی است.');
        const scan = await bridge.allHistoryMids(pid, { limit: 100, maxCount: 0 });
        const mids = scan.mids || [];
        const matched = [];
        for (let i = 0; i < mids.length; i++) {
          let msg = null;
          try { msg = await bridge.getMsg(pid, mids[i]); } catch (e) { msg = null; }
          if (!msg || msg._ === 'messageEmpty' || msg.deleted) continue;
          const text = typeof msg.message === 'string' ? msg.message : '';
          if (!text) continue;
          if (bridge.matchCurseText(text, filters)) matched.push(mids[i]);
        }
        let deleted = 0;
        let failed = 0;
        let lastError = null;
        for (let i = 0; i < matched.length; i += 100) {
          const chunk = matched.slice(i, i + 100);
          try {
            const res = await bridge.deleteMessages(pid, chunk, true);
            if (res && res.ok) {
              const got = Array.isArray(res.deleted) ? res.deleted.length : chunk.length;
              deleted += got;
              if (got < chunk.length) {
                failed += chunk.length - got;
                lastError = 'حذف ' + (chunk.length - got) + ' پیام تأیید نشد.';
              }
            } else {
              failed += chunk.length;
              lastError = (res && res.error) || 'حذف پیام ناموفق بود.';
            }
          } catch (e) {
            failed += chunk.length;
            lastError = errText(e);
          }
        }
        const out = {
          ok: failed === 0, action: name,
          scanned: mids.length, matched_count: matched.length,
          deleted_count: deleted, failed_count: failed,
          complete: scan.complete !== false, pages: scan.pages,
        };
        if (lastError) out.error = 'حذف ' + failed + ' پیام ناموفق بود: ' + lastError;
        return out;
      }
      if (name === 'purge_spam') {
        const hist = await bridge.historyMids(pid, 60);
        const cap = Number(a.up_to_mid);
        const candidates = [];
        const textCounts = new Map();
        const spamMids = [];
        for (const raw of hist) {
          const n = Number(raw);
          if (!Number.isFinite(n)) continue;
          if (Number.isFinite(cap) && cap > 0 && n > cap) continue;
          const msg = await bridge.getMsg(pid, n);
          if (!msg || bridge.isOutgoing(msg) || msg._ === 'messageService' || msg.action) continue;
          const txt = String(msg.message || '');
          const norm = txt.replace(/\s+/g, ' ').trim().toLowerCase();
          if (norm) {
            const cnt = (textCounts.get(norm) || 0) + 1;
            textCounts.set(norm, cnt);
            if (cnt >= 3) spamMids.push(n);
          }
          const fwd = Boolean((msg.pFlags && (msg.pFlags.forwarded || msg.pFlags.is_forwarded)) || msg.fwdFrom || msg.fwd_from);
          const link = /(https?:\/\/|t\.me\/|eitaa\.com\/|joinchat|@[A-Za-z0-9_]{4,})/i.test(txt);
          if (fwd || link) spamMids.push(n);
        }
        const unique = Array.from(new Set(spamMids)).slice(0, 50);
        if (!unique.length) return { ok: true, action: name, deleted: [], note: 'پیام اسپمی پیدا نشد.' };
        return await bridge.deleteMessages(pid, unique, true);
      }
      if (name === 'get_invite_link') {
        let link = null;
        try {
          link = await run(m.appProfileManager.getChatInviteLink(pid, true), 12000, 'inviteLink');
        } catch (e) {}
        if (!link) {
          try {
            const full = await m.appProfileManager.getChatFull(chatId);
            const inv = full && full.exported_invite;
            if (inv && inv.link) link = inv.link;
          } catch (e) {}
        }
        return link ? { ok: true, action: name, link: String(link) } : fail('لینک دعوت از ایتا دریافت نشد.');
      }
      if (name === 'leave_chat') {
        await run(m.appChatsManager.leave(chatId), 15000, 'leave');
        return { ok: true, action: name };
      }
      if (name === 'edit_title') {
        await run(m.appChatsManager.editTitle(chatId, String(a.title || '')), 15000, 'editTitle');
        return { ok: true, action: name };
      }
      if (name === 'edit_about') {
        await run(m.appChatsManager.editAbout(chatId, String(a.about || '')), 15000, 'editAbout');
        return { ok: true, action: name };
      }
      return fail('اقدام ناشناخته: ' + name);
    } catch (e) {
      return fail(errText(e));
    }
  };

  bridge.listDialogs = async (limit) => {
    const m = mgr();
    const res = await m.dialogsStorage.getDialogs({ filterId: 0, limit: limit || 150 });
    const dialogs = (res && res.dialogs) || [];
    const rows = [];
    for (const d of dialogs) {
      const peerId = d.peerId ?? d.peer_id;
      if (peerId === null || peerId === undefined || peerId >= 0) continue;
      let title = null, username = null, type = 'group', count = null;
      try {
        const chat = await m.appChatsManager.getChat(-peerId);
        if (chat) {
          title = chat.title || null;
          username = chat.username || null;
          const broadcast = Boolean(chat.pFlags && chat.pFlags.broadcast);
          type = (broadcast || chat._ === 'channel' || chat._ === 'channelForbidden') ? 'channel' : 'group';
          count = chat.participants_count ?? null;
        }
      } catch (e) {}
      if (!title) continue;
      rows.push({
        peer_id: String(peerId), title, username, type,
        member_count: count !== null && count !== undefined ? Number(count) : null,
      });
    }
    rows.sort((a, b) => String(a.title || '').localeCompare(String(b.title || ''), 'fa'));
    return rows;
  };

  bridge.pollPeer = async (arg) => {
    const m = mgr();
    const peerId = arg.peerId;
    const limit = arg.limit || 30;
    const opts = { peerId, limit };
    if (arg.before !== null && arg.before !== undefined) opts.offsetId = arg.before;
    const history = await m.appMessagesManager.getHistory(opts);
    const mids = (history && history.history) || [];
    const byKey = new Map();
    const shaped = [];
    for (const rawMid of mids) {
      const cacheKey = peerId + ':' + String(rawMid);
      let shape = bridge.cache.get(cacheKey);
      if (!shape) {
        let msg = null;
        try { msg = await bridge.getMsg(peerId, rawMid); } catch (e) {}
        if (!msg || msg._ === 'messageEmpty' || msg.deleted) continue;
        shape = bridge.shape(msg);
        if (shape.media_meta && typeof bridge.pvMediaKey === 'function') {
          shape.media_meta.media_key = bridge.pvMediaKey(peerId, shape.mid);
        }
        if (bridge.cache.size > 600) {
          const firstKey = bridge.cache.keys().next().value;
          bridge.cache.delete(firstKey);
        }
        bridge.cache.set(cacheKey, shape);
      }
      shaped.push(shape);
      byKey.set('m:' + String(shape.mid), shape);
      if (shape.id !== null && shape.id !== undefined) byKey.set('i:' + String(shape.id), shape);
    }
    const out = [];
    for (const shape of shaped) {
      let reply = null;
      const rid = shape.reply_to_msg_id;
      if (rid !== null && rid !== undefined) {
        // replyToMsgId is normally the quoted message's mid, but some Eitaa
        // builds put the server id there; try both and also scan the cache
        // (including messages fetched by earlier polls).
        let quoted = byKey.get('m:' + String(rid)) || byKey.get('i:' + String(rid)) || null;
        if (!quoted) {
          for (const cached of bridge.cache.values()) {
            if (cached.peer_id !== String(peerId)) continue;
            if (String(cached.mid) === String(rid) || (cached.id !== null && cached.id !== undefined && String(cached.id) === String(rid))) {
              quoted = cached;
              break;
            }
          }
        }
        if (!quoted) {
          // Reply headers may carry the per-channel server id while the web
          // cache is keyed by the ``2^32 + id`` mid (or vice versa); try both.
          const lookup = [rid];
          const ridNum = Number(rid);
          if (Number.isFinite(ridNum)) {
            lookup.push(ridNum >= CHANNEL_MID_OFFSET ? ridNum - CHANNEL_MID_OFFSET : ridNum + CHANNEL_MID_OFFSET);
          }
          for (const candidate of lookup) {
            try {
              const qm = await bridge.getMsg(peerId, candidate);
              if (qm && qm._ !== 'messageEmpty' && !qm.deleted) {
                quoted = bridge.shape(qm);
                break;
              }
            } catch (e) {}
          }
        }
        if (quoted) {
          reply = {
            mid: quoted.mid, id: quoted.id, from_id: quoted.from_id,
            outgoing: quoted.outgoing, text: quoted.text, date: quoted.date,
          };
        }
      }
      out.push(Object.assign({}, shape, { reply }));
    }
    const uids = new Set();
    for (const s of out) {
      if (s.from_id) uids.add(s.from_id);
      if (s.reply && s.reply.from_id) uids.add(s.reply.from_id);
      if (s.action && Array.isArray(s.action.users)) s.action.users.forEach(u => uids.add(u));
      if (s.action && s.action.user_id) uids.add(s.action.user_id);
    }
    const users = {};
    for (const uid of uids) {
      if (!/^\d+$/.test(String(uid))) continue;
      const u = await bridge.getUser(uid);
      if (u) users[String(uid)] = u;
    }
    return { mids: mids.map(String), messages: out, users };
  };

  return true;
}
"""

JS_LOGIN = "() => window.__herbyBridge.loginState()"
JS_DIALOGS = "(limit) => window.__herbyBridge.listDialogs(limit)"
JS_CHAT = "(peerId) => window.__herbyBridge.getChat(peerId)"
JS_ADMINS = "(peerId) => window.__herbyBridge.getAdmins(peerId)"
JS_MODERATION_LISTS = "(peerId) => window.__herbyBridge.getModerationLists(peerId)"
JS_POLL = "(arg) => window.__herbyBridge.pollPeer(arg)"
JS_SEND = "(arg) => window.__herbyBridge.sendText(arg)"
JS_PHOTO = "(arg) => window.__herbyBridge.sendPhoto(arg)"
JS_FILE_SEND = "(arg) => window.__herbyBridge.sendFile(arg)"
JS_PV_DIALOGS = "(limit) => window.__herbyBridge.listPrivateDialogs(limit)"
JS_HEARTBEAT = "(peerId) => window.__herbyBridge.heartbeat(peerId)"
JS_DELETE = "(arg) => window.__herbyBridge.deleteMessages(arg.peerId, arg.mids, true)"
JS_EXEC = "(arg) => window.__herbyBridge.executeAction(arg.peerId, arg.action)"
JS_FETCH_MEDIA = "(arg) => window.__herbyBridge.fetchPrivateMedia(arg.peerId, arg.mid, arg.maxBytes)"
JS_RIGHTS = "(peerId) => window.__herbyBridge.getRights(peerId)"


# ---------------------------------------------------------------------------
# Browser helpers
# ---------------------------------------------------------------------------


def find_browser() -> Optional[str]:
    env = (os.getenv("EITAA_BRIDGE_BROWSER_PATH") or "").strip()
    candidates: List[str] = [env] if env else []
    if os.name == "nt":
        bases = [
            os.getenv("PROGRAMFILES") or r"C:\Program Files",
            os.getenv("PROGRAMFILES(X86)") or r"C:\Program Files (x86)",
            os.getenv("LOCALAPPDATA") or "",
        ]
        for base in bases:
            if not base:
                continue
            candidates.append(os.path.join(base, r"Google\Chrome\Application\chrome.exe"))
            candidates.append(os.path.join(base, r"Microsoft\Edge\Application\msedge.exe"))
    elif sys.platform == "darwin":
        candidates += [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
    else:
        candidates += [
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/microsoft-edge",
        ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _preview(value: Any, limit: int = 160) -> str:
    return " ".join(str(value or "").split())[:limit]


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


class BridgeRunner:
    def __init__(self, *, login_mode: bool, headed: bool, once: bool = False) -> None:
        self.login_mode = login_mode
        self.headed = headed
        self.once = once
        self.started_at = _now_iso()
        self.state: Dict[str, Any] = {
            "pid": os.getpid(),
            "mode": "login" if login_mode else ("headed" if headed else "headless"),
            "headless": not headed,
            "status": "starting",
            "message": "⏳ در حال راه‌اندازی پل ایتا وب…",
            "started_at": self.started_at,
            "updated_at": self.started_at,
            "self": None,
            "dialogs": [],
            "dialogs_updated_at": None,
            "heartbeat_interval": round(HEARTBEAT_INTERVAL, 1),
            "outbox": {"pending": 0, "last_at": None, "last_ok": None},
            "groups": {},
            "pv_enabled": False,
            "pv": {},
            "pv_dialogs": [],
            "pv_dialogs_updated_at": None,
            "recent": [],
            "errors": [],
        }
        self.tracker = SentTracker()
        self.cursors: Dict[str, str] = {}
        self.group_map: Dict[str, Dict[str, Any]] = {}
        self.pv_config: Dict[str, Any] = {"enabled": False, "users": []}
        self.admins: Dict[str, Dict[str, Any]] = {}
        self.self_id = ""
        self.page: Any = None
        self.http: Any = None
        self._last_dialogs_refresh = 0.0
        self._last_pv_dialogs_refresh = 0.0
        self._last_written_signature: Optional[tuple] = None
        self._logged_out_streak = 0
        self._last_heartbeat: Dict[str, float] = {}
        # Heartbeat dots whose delete failed after retries; retried until gone.
        self._pending_heartbeat_deletes: Dict[str, List[str]] = {}
        self._pending_delete_attempt_at: Dict[str, float] = {}
        # Replies that failed after all transient send retries; retried until
        # delivered or dropped after too many attempts.
        self._pending_replies: Dict[str, List[Dict[str, Any]]] = {}
        self._pending_reply_attempt_at: Dict[str, float] = {}
        # Per-user private-chat workers so slow replies run concurrently and
        # never block the outbox, group lane or other users.
        self._pv_tasks: Dict[str, "asyncio.Task[Any]"] = {}
        # Single background outbox worker (large uploads must not block).
        self._outbox_task: Optional["asyncio.Task[Any]"] = None
        # Single background group lane (refresh_dialogs + per-group poll). It is
        # isolated from the tick so the slow group work can never delay the
        # 1-second PV pulse and starve DMs. Inside the lane each bound group runs
        # in its own task (multi-task) so a slow reply for one group cannot delay
        # the others.
        self._group_lane_task: Optional["asyncio.Task[Any]"] = None
        # Per-group workers: one task per bound group, guarded so a group is
        # never polled twice at once. Bounded by GROUP_CONCURRENCY.
        self._group_tasks: Dict[str, "asyncio.Task[Any]"] = {}
        self._group_sem: Optional["asyncio.Semaphore"] = None

        api_host = "127.0.0.1"
        api_port = os.getenv("API_PORT", "8000")
        self.api_base = (
            os.getenv("EITAA_BRIDGE_API_BASE") or f"http://{api_host}:{api_port}"
        ).rstrip("/")
        self.secret = (
            os.getenv("EITAA_WEBHOOK_SECRET") or os.getenv("DASHBOARD_SECRET") or ""
        ).strip()

    # ---- state ---------------------------------------------------------

    def write_state(
        self,
        *,
        force: bool = False,
        cleared: bool = False,
        **updates: Any,
    ) -> None:
        self.state.update(updates)
        self.state["pid"] = None if cleared else os.getpid()
        self.state["updated_at"] = _now_iso()
        groups_sig = tuple(
            sorted(
                (
                    str(key),
                    str(value.get("last_mid")),
                    str(value.get("last_poll_at")),
                    str(value.get("forwarded")),
                    str(value.get("last_error")),
                    str(value.get("last_heartbeat_at")),
                    str(value.get("heartbeat_ok")),
                    str(value.get("heartbeat_error")),
                    str(value.get("self_is_admin")),
                    str(value.get("moderation_lists_at")),
                )
                for key, value in (self.state.get("groups") or {}).items()
                if isinstance(value, dict)
            )
        )
        outbox_state = self.state.get("outbox")
        outbox_sig = (
            tuple(sorted((str(k), str(v)) for k, v in outbox_state.items()))
            if isinstance(outbox_state, dict)
            else str(outbox_state)
        )
        pv_state = self.state.get("pv")
        pv_sig = (
            tuple(
                sorted(
                    (
                        str(key),
                        str(value.get("last_mid")),
                        str(value.get("last_poll_at")),
                        str(value.get("forwarded")),
                        str(value.get("last_error")),
                    )
                    for key, value in pv_state.items()
                    if isinstance(value, dict)
                )
            )
            if isinstance(pv_state, dict)
            else str(pv_state)
        )
        signature = (
            self.state.get("status"),
            self.state.get("message"),
            len(self.state.get("dialogs") or []),
            self.state.get("dialogs_updated_at"),
            len(self.state.get("pv_dialogs") or []),
            self.state.get("pv_dialogs_updated_at"),
            self.state.get("pv_enabled"),
            pv_sig,
            len(self.state.get("recent") or []),
            self.state.get("recent", [{}])[0].get("at") if self.state.get("recent") else None,
            len(self.state.get("errors") or []),
            self.state.get("errors", [{}])[0].get("at") if self.state.get("errors") else None,
            self.state.get("self", {}).get("id") if isinstance(self.state.get("self"), dict) else None,
            self.state.get("pid"),
            self.state.get("heartbeat_interval"),
            outbox_sig,
            groups_sig,
        )
        if not force and signature == self._last_written_signature:
            return
        self._last_written_signature = signature
        write_bridge_state(self.state)

    def add_recent(self, entry: Dict[str, Any]) -> None:
        record = {"at": _now_iso(), **entry}
        recent = self.state.setdefault("recent", [])
        recent.insert(0, record)
        del recent[30:]

    def add_error(self, message: str) -> None:
        text = _preview(message, 400)
        errors = self.state.setdefault("errors", [])
        errors.insert(0, {"at": _now_iso(), "message": text})
        del errors[10:]
        logger.warning("Bridge error: %s", text)

    def finish(self, status: str, message: str, code: int) -> int:
        self.write_state(force=True, cleared=True, status=status, message=message)
        logger.info("Bridge finished: status=%s code=%s message=%s", status, code, message)
        return code

    # ---- page helpers --------------------------------------------------

    async def js(self, expression: str, arg: Any = None) -> Any:
        if arg is None:
            return await self.page.evaluate(expression)
        return await self.page.evaluate(expression, arg)

    async def ensure_installed(self) -> None:
        """Re-install in-page helpers if the web app reloaded or navigated."""

        try:
            installed = await self.page.evaluate(
                "() => Boolean(window.__herbyBridge && window.__herbyBridge.pollPeer "
                "&& window.__herbyBridge.sendFile && window.__herbyBridge.sendText "
                "&& window.__herbyBridge.getPeerInput)"
            )
            if not installed:
                await self.page.evaluate(JS_INSTALL)
                logger.info("In-page bridge helpers (re)installed")
        except Exception as exc:
            logger.debug("ensure_installed failed: %s", exc)

    async def login_state(self) -> Dict[str, Any]:
        for _attempt in range(2):
            try:
                result = await self.js(JS_LOGIN)
                if isinstance(result, dict):
                    return result
            except Exception as exc:
                logger.debug("loginState failed: %s", exc)
            await self.ensure_installed()
        return {"signedIn": False, "step": "loading"}

    LOGIN_MESSAGES = {
        "waiting_for_phone": "📱 در پنجره کروم شماره تلفن خود را وارد کنید و «ادامه» را بزنید.",
        "waiting_for_code": "🔢 کد تأییدی که به ایتای شما ارسال شد را در پنجره کروم وارد کنید.",
        "waiting_for_password": "🔑 رمز عبور دومرحله‌ای را در پنجره کروم وارد کنید.",
        "loading": "⏳ در حال بارگذاری ایتا وب در پنجره کروم…",
    }

    async def refresh_dialogs(self, *, force: bool = False) -> None:
        if not force and time.time() - self._last_dialogs_refresh < DIALOGS_REFRESH:
            return
        self._last_dialogs_refresh = time.time()
        await self.ensure_installed()
        try:
            rows = await self.js(JS_DIALOGS, 150)
        except Exception as exc:
            logger.warning("listDialogs failed: %s", exc)
            return
        dialogs = [
            d
            for d in (rows or [])
            if isinstance(d, dict) and d.get("peer_id") and d.get("title")
        ]
        self.state["dialogs"] = dialogs
        self.state["dialogs_updated_at"] = _now_iso()
        if self.pv_config.get("enabled"):
            try:
                pv_rows = await self.js(JS_PV_DIALOGS, 200)
            except Exception as exc:
                logger.warning("listPrivateDialogs failed: %s", exc)
                pv_rows = self.state.get("pv_dialogs") or []
            self._store_pv_dialogs(pv_rows)
        self.write_state(force=True)
        logger.info("Dialogs refreshed: %d groups/channels", len(dialogs))

    def _store_pv_dialogs(self, rows: Any) -> List[Dict[str, Any]]:
        pv_dialogs = [
            d
            for d in (rows or [])
            if isinstance(d, dict)
            and str(d.get("user_id") or d.get("peer_id") or "").isdigit()
            and str(d.get("user_id") or d.get("peer_id")) != "0"
        ]
        self.state["pv_dialogs"] = pv_dialogs
        self.state["pv_dialogs_updated_at"] = _now_iso()
        return pv_dialogs

    async def refresh_pv_dialogs(self, *, force: bool = False) -> None:
        """Reload the private-chat dialog list on the fast PV cadence.

        This is the 1-second "reload" half of the PV pulse: it re-reads the
        dialog list (a single cheap Web call) so newly arrived private messages
        update ``top_message`` and can be picked up by :meth:`poll_private`
        immediately, without waiting for the slower group polling interval.
        """

        if not self.pv_config.get("enabled"):
            return
        if not force and time.time() - self._last_pv_dialogs_refresh < PV_RELOAD_INTERVAL:
            return
        self._last_pv_dialogs_refresh = time.time()
        await self.ensure_installed()
        try:
            pv_rows = await self.js(JS_PV_DIALOGS, 200)
        except Exception as exc:
            logger.warning("listPrivateDialogs failed: %s", exc)
            return
        self._store_pv_dialogs(pv_rows)
        self.write_state(force=True)


    def reload_files(self) -> None:
        self.group_map = read_bridge_map()
        self.cursors = read_cursors()
        pv_config = read_bridge_pv_config()
        self.pv_config = pv_config
        self.state["pv_enabled"] = bool(pv_config.get("enabled"))
        if not isinstance(self.state.get("pv"), dict):
            self.state["pv"] = {}

    # ---- outgoing sends / account actions ------------------------------

    @staticmethod
    def _norm_js_result(res: Any, default_error: str = "پاسخ نامعتبر از صفحه ایتا وب") -> Dict[str, Any]:
        if isinstance(res, dict):
            return res
        return {"ok": False, "error": default_error}

    async def _send_text(
        self,
        peer_id: int,
        text: str,
        *,
        reply_to_mid: Optional[int] = None,
        timeout_ms: int = 15000,
    ) -> Dict[str, Any]:
        # Eitaa Web's markdown markers are stripped first; the actual bold
        # formatting is added as a native ``messageEntityBold`` entity in the
        # page script so every Herby message renders bold in Eitaa clients.
        raw_text = str(text or "")
        plain = strip_markdown(raw_text)
        clean_text = plain if plain.strip() else raw_text.strip()
        if len(clean_text) > MAX_EITAA_LENGTH:
            clean_text = clean_text[: MAX_EITAA_LENGTH - 1].rstrip() + "…"
        arg: Dict[str, Any] = {
            "peerId": int(peer_id),
            "text": clean_text,
            "timeoutMs": int(timeout_ms),
            "bold": True,
        }
        if reply_to_mid is not None:
            arg["replyToMid"] = int(reply_to_mid)
        try:
            await self.ensure_installed()
            res = await self.js(JS_SEND, arg)
        except Exception as exc:
            return {"ok": False, "error": _preview(exc, 300)}
        out = self._norm_js_result(res)
        if out.get("ok"):
            try:
                record_sent(
                    str(peer_id),
                    clean_text,
                    {
                        "message_id": (
                            out.get("id")
                            if out.get("id") is not None
                            else out.get("mid")
                        )
                    },
                )
            except Exception as exc:  # pragma: no cover - logging guard
                logger.debug("record_sent failed: %s", exc)
        return out

    async def _send_photo(
        self,
        peer_id: int,
        image_b64: str,
        *,
        caption: str = "",
        mime: str = "image/jpeg",
        filename: str = "",
        width: Optional[int] = None,
        height: Optional[int] = None,
        reply_to_mid: Optional[int] = None,
        timeout_ms: int = 115000,
    ) -> Dict[str, Any]:
        """Upload a generated image through the signed-in Eitaa Web account.

        The caption is stripped of markdown and sent bold via a native
        ``messageEntityBold`` entity.  Returns the real ``mid``/``id`` once
        Eitaa Web swaps the temporary pending message for the server message.
        """

        raw_caption = str(caption or "")
        plain = strip_markdown(raw_caption)
        clean_caption = plain if plain.strip() else raw_caption.strip()
        if len(clean_caption) > MAX_EITAA_LENGTH:
            clean_caption = clean_caption[: MAX_EITAA_LENGTH - 1].rstrip() + "…"
        b64 = "".join(str(image_b64 or "").split())
        if not b64:
            return {"ok": False, "error": "داده تصویر برای ارسال خالی است."}
        mime = str(mime or "image/jpeg").strip() or "image/jpeg"
        if not filename:
            filename = "herby-image.png" if mime == "image/png" else "herby-image.jpg"
        arg: Dict[str, Any] = {
            "peerId": int(peer_id),
            "b64": b64,
            "mime": mime,
            "name": filename,
            "caption": clean_caption,
            "bold": True,
            "width": int(width) if width else 1024,
            "height": int(height) if height else 1024,
        }
        if reply_to_mid is not None:
            arg["replyToMid"] = int(reply_to_mid)
        try:
            await self.ensure_installed()
            res = await self.js(JS_PHOTO, arg)
        except Exception as exc:
            return {"ok": False, "error": _preview(exc, 300)}
        out = self._norm_js_result(res)
        if out.get("ok"):
            try:
                record_sent(
                    str(peer_id),
                    clean_caption or "🎨 تصویر هربی",
                    {
                        "message_id": (
                            out.get("id")
                            if out.get("id") is not None
                            else out.get("mid")
                        )
                    },
                )
            except Exception as exc:  # pragma: no cover - logging guard
                logger.debug("record_sent failed: %s", exc)
        return out

    async def _send_file(
        self,
        peer_id: int,
        data: bytes,
        *,
        caption: str = "",
        filename: str = "",
        mime: str = "application/octet-stream",
        reply_to_mid: Optional[int] = None,
        timeout_ms: int = 240000,
    ) -> Dict[str, Any]:
        """Upload an arbitrary downloaded local file to a PV user.

        Used by the PV chatbot media downloader; delivery is confirmed only by
        the returned ``mid``/``id`` (never by queueing alone).
        """

        import base64

        if not data:
            return {"ok": False, "error": "داده فایل برای ارسال خالی است.", "kind": "file"}
        raw_caption = str(caption or "")
        plain = strip_markdown(raw_caption)
        clean_caption = plain if plain.strip() else raw_caption.strip()
        if len(clean_caption) > MAX_EITAA_LENGTH:
            clean_caption = clean_caption[: MAX_EITAA_LENGTH - 1].rstrip() + "…"
        mime = str(mime or "application/octet-stream") or "application/octet-stream"
        if not filename:
            filename = "herby-file.bin"
        arg: Dict[str, Any] = {
            "peerId": int(peer_id),
            "b64": base64.b64encode(data).decode("ascii"),
            "mime": mime,
            "name": filename,
            "caption": clean_caption,
            "bold": True,
            "timeoutMs": int(timeout_ms),
        }
        if reply_to_mid is not None:
            arg["replyToMid"] = int(reply_to_mid)
        try:
            await self.ensure_installed()
            res = await self.js(JS_FILE_SEND, arg)
        except Exception as exc:
            return {"ok": False, "error": _preview(exc, 300), "kind": "file"}
        out = self._norm_js_result(res)
        out.setdefault("kind", "file")
        if out.get("ok"):
            try:
                record_sent(
                    str(peer_id),
                    clean_caption or filename,
                    {
                        "message_id": (
                            out.get("id") if out.get("id") is not None else out.get("mid")
                        )
                    },
                )
            except Exception as exc:  # pragma: no cover - logging guard
                logger.debug("record_sent failed: %s", exc)
        return out

    async def _run_action(self, peer_id: int, action: Dict[str, Any]) -> Dict[str, Any]:
        act = dict(action or {})
        name = str(act.get("action") or "").strip()
        if not name:
            return {"ok": False, "error": "نام اقدام مشخص نیست."}
        if name == "fetch_pv_media":
            mid = to_int(act.get("mid"))
            if mid is None:
                return {"ok": False, "action": name, "error": "شناسهٔ پیام مشخص نیست."}
            try:
                res = await self.js(
                    JS_FETCH_MEDIA,
                    {
                        "peerId": int(peer_id),
                        "mid": int(mid),
                        "maxBytes": to_int(act.get("max_bytes")) or 8 * 1024 * 1024,
                    },
                )
                out = self._norm_js_result(res) if isinstance(res, dict) else {"ok": False}
                out.setdefault("action", name)
                return out
            except Exception as exc:
                return {
                    "ok": False,
                    "action": name,
                    "error": _preview(exc, 200),
                }
        if name == "refresh_dialogs":
            # Requested by the PV downloader each time the user picks "send to a
            # specific repository": re-read the real signed-in account's groups
            # and channels right now so the picker list is fresh.
            try:
                await self.refresh_dialogs(force=True)
                rows = [d for d in (self.state.get("dialogs") or []) if isinstance(d, dict)]
                return {
                    "ok": True,
                    "action": name,
                    "dialogs": rows,
                    "updated_at": self.state.get("dialogs_updated_at"),
                }
            except Exception as exc:
                return {"ok": False, "action": name, "error": _preview(exc, 200)}
        if name == "send_photo":
            res = await self._send_photo(
                peer_id,
                str(act.get("image_b64") or act.get("b64") or ""),
                caption=str(act.get("caption") or act.get("text") or ""),
                mime=str(act.get("mime") or "image/jpeg"),
                filename=str(act.get("filename") or ""),
                width=to_int(act.get("width")),
                height=to_int(act.get("height")),
                reply_to_mid=to_int(act.get("reply_to_mid")),
            )
            out = self._norm_js_result(res)
            out.setdefault("action", name)
            if out.get("ok"):
                logger.info(
                    "Action ok peer=%s action=%s mid=%s", peer_id, name, out.get("mid")
                )
            else:
                logger.warning(
                    "Action failed peer=%s action=%s error=%s",
                    peer_id, name, out.get("error"),
                )
            return out
        try:
            if name == "sync_locks":
                profile = str(act.get("profile") or "").strip().lower()
                baseline: Dict[str, Any] = {}
                if profile in ("locked", "open") or "flags" not in act:
                    try:
                        rights = await self.js(JS_RIGHTS, peer_id)
                        if isinstance(rights, dict) and isinstance(rights.get("pFlags"), dict):
                            baseline = rights["pFlags"]
                    except Exception as exc:
                        logger.debug("getRights(%s) failed before sync_locks: %s", peer_id, exc)
                if profile in ("locked", "open"):
                    try:
                        from app.bot.services.locks import group_permission_flags
                    except Exception as exc:  # pragma: no cover - import guard
                        return {"ok": False, "action": name, "error": f"نقشه مجوزهای گروه بارگذاری نشد: {exc}"}
                    act["flags"] = group_permission_flags(profile, baseline)
                elif "flags" not in act:
                    try:
                        from app.bot.services.locks import locks_to_rights
                    except Exception as exc:  # pragma: no cover - import guard
                        return {"ok": False, "action": name, "error": f"نقشه قفل‌ها بارگذاری نشد: {exc}"}
                    locks = act.get("locks") if isinstance(act.get("locks"), dict) else {}
                    act["flags"] = locks_to_rights(locks, baseline)
            res = await self.js(JS_EXEC, {"peerId": int(peer_id), "action": act})
        except Exception as exc:
            return {"ok": False, "action": name, "error": _preview(exc, 300)}
        out = self._norm_js_result(res)
        out.setdefault("action", name)
        if out.get("ok"):
            logger.info("Action ok peer=%s action=%s", peer_id, name)
            if name == "edit_title":
                new_title = str(act.get("title") or "").strip()
                if new_title:
                    changed = False
                    for binding in self.group_map.values():
                        if isinstance(binding, dict) and str(binding.get("peer_id")) == str(peer_id):
                            binding["title"] = new_title
                            changed = True
                    if changed:
                        try:
                            from app.bot.services.eitaa_bridge import _write_bridge_map

                            _write_bridge_map(self.group_map)
                        except Exception as exc:
                            logger.debug("write bridge map after edit_title failed: %s", exc)
                    cache = self.admins.get(str(peer_id))
                    if isinstance(cache, dict) and isinstance(cache.get("chat"), dict):
                        cache["chat"]["title"] = new_title
                    for gid, binding in self.group_map.items():
                        if isinstance(binding, dict) and str(binding.get("peer_id")) == str(peer_id):
                            group_state = (self.state.get("groups") or {}).get(str(gid))
                            if isinstance(group_state, dict):
                                group_state["chat_title"] = new_title
                                group_state["title"] = new_title
        else:
            logger.warning(
                "Action failed peer=%s action=%s error=%s",
                peer_id, name, out.get("error"),
            )
        return out

    @staticmethod
    def _read_outbox_media(media_path: str) -> Optional[bytes]:
        """Read a downloaded media file queued as an outbox ``file`` item.

        The path must resolve inside ``MEDIA_DIR``/``PV_DOWNLOAD_DIR`` so a
        crafted outbox item can never read arbitrary files.
        """

        raw = str(media_path or "").strip()
        if not raw:
            return None
        try:
            target = Path(raw).expanduser().resolve()
        except Exception:
            return None
        roots = []
        for value in (settings.MEDIA_DIR, settings.PV_DOWNLOAD_DIR):
            if value:
                try:
                    roots.append(Path(str(value)).expanduser().resolve())
                except Exception:
                    continue
        if not any(root == target or root in target.parents for root in roots):
            logger.warning("Refusing outbox media outside MEDIA_DIR: %s", raw)
            return None
        try:
            return target.read_bytes()
        except OSError as exc:
            logger.warning("Reading outbox media failed: %s", exc)
            return None

    def _resolve_outbox_target(
        self, item: Dict[str, Any]
    ) -> tuple[Optional[str], Optional[Dict[str, Any]], Optional[int]]:
        # Private-chat items carry a positive Eitaa user peer id and are not
        # tied to any group binding.  The ``pv:<user_id>`` tag keeps their
        # recent/outbox entries scoped to the PV dashboard panel.
        pv_user_id = to_int(item.get("pv_user_id"))
        if pv_user_id is not None and pv_user_id > 0:
            return f"pv:{pv_user_id}", None, pv_user_id
        # Explicit destination group/channel peer (PV downloader "send to a
        # group/channel" feature).  Usually negative; resolved by the bridge's
        # own peer input (so a non-member chat fails honestly).
        target_peer_id = to_int(item.get("target_peer_id"))
        if target_peer_id is not None and target_peer_id != 0:
            return f"dest:{target_peer_id}", None, target_peer_id
        group_id = str(item.get("group_id") or "").strip()
        binding = self.group_map.get(group_id) if group_id else None
        if binding is None and group_id:
            # Raw sqlite readers (e.g. run_herby.py) see UUID primary keys
            # without hyphens; match bridge map keys in canonical form too.
            compact = group_id.replace("-", "").casefold()
            for gid, candidate in self.group_map.items():
                if (
                    isinstance(candidate, dict)
                    and str(gid).replace("-", "").casefold() == compact
                ):
                    group_id, binding = gid, candidate
                    break
        if binding is None:
            chat_id = str(item.get("chat_id") or "").strip()
            if chat_id:
                for gid, candidate in self.group_map.items():
                    if not isinstance(candidate, dict):
                        continue
                    uname = str(candidate.get("username") or "").strip().lstrip("@")
                    if chat_id in {
                        str(candidate.get("peer_id") or "").strip(),
                        uname,
                        f"@{uname}" if uname else "",
                    }:
                        group_id, binding = gid, candidate
                        break
        if binding is None:
            return group_id or None, None, None
        peer_id = to_int(binding.get("peer_id"))
        if peer_id is None or peer_id >= 0:
            return group_id or None, None, None
        return group_id, binding, peer_id

    async def process_outbox(self) -> None:
        items = read_outbox_items()
        if not items:
            outbox = self.state.get("outbox")
            if not isinstance(outbox, dict):
                outbox = {}
            outbox["pending"] = 0
            self.state["outbox"] = outbox
            return
        last_ok: Optional[bool] = None
        for item in items:
            item_id = str(item.get("id") or "")
            kind = str(item.get("kind") or "send")
            group_id, _binding, peer_id = self._resolve_outbox_target(item)
            result: Dict[str, Any] = {
                "id": item_id,
                "kind": kind,
                "group_id": group_id,
                "ok": False,
            }
            # At the real send moment, clear any leftover heartbeat dot for the
            # target group so the dot never appears beside Herby's message.
            if (
                peer_id is not None
                and group_id
                and not str(group_id).startswith(("pv:", "dest:"))
            ):
                await self._flush_heartbeat_deletes(str(group_id), peer_id)
            _action_obj = item.get("action") if isinstance(item.get("action"), dict) else {}
            _global_action = (
                kind == "action"
                and str(_action_obj.get("action") or "").strip() == "refresh_dialogs"
            )
            if peer_id is None and not _global_action:
                result["error"] = (
                    "گروه به هیچ گفتگوی ایتا وب متصل نیست؛ ابتدا در کارت پل گفتگو را وصل کنید."
                )
            elif kind == "send":
                text = str(item.get("text") or "")
                reply_to = to_int(item.get("reply_to_mid"))
                res = await self._send_text(peer_id, text, reply_to_mid=reply_to)
                result.update(res)
                # The page result carries the message's local ``id``; keep the
                # outbox item id so results can be looked up by the queued id.
                local_id = res.get("id")
                if local_id is not None:
                    result["message_id"] = local_id
                result["id"] = item_id
                result["ok"] = bool(res.get("ok"))
                if not result["ok"] and not result.get("error"):
                    result["error"] = "ارسال پیام ناموفق بود."
            elif kind == "photo":
                caption = str(item.get("caption") or item.get("text") or "")
                res = await self._send_photo(
                    peer_id,
                    str(item.get("image_b64") or ""),
                    caption=caption,
                    mime=str(item.get("mime") or "image/jpeg"),
                    filename=str(item.get("filename") or ""),
                    width=to_int(item.get("width")),
                    height=to_int(item.get("height")),
                    reply_to_mid=to_int(item.get("reply_to_mid")),
                )
                result.update(res)
                local_id = res.get("id")
                if local_id is not None:
                    result["message_id"] = local_id
                result["id"] = item_id
                result["ok"] = bool(res.get("ok"))
                if not result["ok"] and not result.get("error"):
                    result["error"] = "ارسال تصویر ناموفق بود."
            elif kind == "file":
                caption = str(item.get("caption") or item.get("text") or "")
                data = self._read_outbox_media(str(item.get("media_path") or ""))
                if data is None:
                    res = {"ok": False, "error": "فایل دانلودشده برای ارسال پیدا نشد."}
                else:
                    res = await self._send_file(
                        peer_id,
                        data,
                        caption=caption,
                        filename=str(item.get("filename") or ""),
                        mime=str(item.get("mime") or "application/octet-stream"),
                        reply_to_mid=to_int(item.get("reply_to_mid")),
                    )
                result.update(res)
                local_id = res.get("id")
                if local_id is not None:
                    result["message_id"] = local_id
                result["id"] = item_id
                result["kind"] = "file"
                result["ok"] = bool(res.get("ok"))
                if not result["ok"] and not result.get("error"):
                    result["error"] = "ارسال فایل ناموفق بود."
            elif kind == "action":
                action = item.get("action") if isinstance(item.get("action"), dict) else {}
                res = await self._run_action(peer_id, action)
                result.update(res)
                result["id"] = item_id
                result["ok"] = bool(res.get("ok"))
                result["action"] = res.get("action") or action.get("action")
                if not result["ok"] and not result.get("error"):
                    result["error"] = "اجرای اقدام ناموفق بود."
            else:
                result["error"] = f"نوع آیتم صف ناشناخته است: {kind}"
            result["finished_at"] = _now_iso()
            write_outbox_result(result)
            remove_outbox_item(item)
            last_ok = bool(result["ok"])
            if result["ok"]:
                if kind == "send":
                    summary = f"پیام از صف پل ارسال شد (mid={result.get('mid')})."
                elif kind == "photo":
                    summary = f"تصویر از صف پل ارسال شد (mid={result.get('mid')})."
                elif kind == "file":
                    summary = f"فایل دانلودشده از صف پل ارسال شد (mid={result.get('mid')})."
                else:
                    summary = f"اقدام «{result.get('action') or kind}» از صف پل اجرا شد."
            else:
                summary = str(result.get("error") or "خطای نامشخص")
            self.add_recent(
                {
                    "group_id": group_id,
                    "kind": "outbox" if result["ok"] else "outbox_error",
                    "note": _preview(summary, 240),
                    "text": (
                        _preview(item.get("caption") or item.get("text"), 160)
                        if kind in ("send", "photo", "file")
                        else None
                    ),
                    "intent": f"outbox:{kind}" if kind != "action" else f"outbox:{result.get('action') or 'action'}",
                    "sent": bool(result["ok"]) if kind in ("send", "photo", "file") else False,
                    "reply": (
                        _preview(item.get("caption") or item.get("text"), 200)
                        if kind in ("send", "photo", "file")
                        else None
                    ),
                    "error": None if result["ok"] else _preview(result.get("error"), 200),
                }
            )
            if not result["ok"]:
                self.add_error(f"صف پل ({group_id or '؟'}): {result.get('error')}")
            logger.info(
                "Outbox processed kind=%s id=%s group=%s ok=%s %s",
                kind, item_id, group_id, result["ok"], _preview(summary, 140),
            )
        self.state["outbox"] = {
            "pending": 0,
            "last_at": _now_iso(),
            "last_ok": last_ok,
        }

    async def _run_process_outbox(self) -> None:
        """Background wrapper so outbox uploads never block the main loop."""

        try:
            await self.process_outbox()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("process_outbox failed")
            self.add_error(f"صف ارسال پل: {exc}")

    # ---- heartbeat (force Eitaa Web to refresh the dialog) -------------

    def ensure_group_state(
        self, group_id: str, binding: Dict[str, Any], peer_id: int
    ) -> Dict[str, Any]:
        groups_state = self.state.setdefault("groups", {})
        gstate = groups_state.setdefault(
            group_id,
            {
                "title": binding.get("title"),
                "peer_id": str(peer_id),
                "last_mid": None,
                "last_poll_at": None,
                "forwarded": 0,
                "last_error": None,
                "admin_count": 0,
                "chat_title": None,
                "last_heartbeat_at": None,
                "heartbeat_ok": None,
                "heartbeat_error": None,
            },
        )
        for key in ("last_heartbeat_at", "heartbeat_ok", "heartbeat_error"):
            gstate.setdefault(key, None)
        return gstate

    def _heartbeat_due(self, group_id: str) -> bool:
        last = self._last_heartbeat.get(group_id)
        if last is None:
            gstate = (self.state.get("groups") or {}).get(group_id) or {}
            stamp = gstate.get("last_heartbeat_at")
            if isinstance(stamp, str) and stamp:
                try:
                    last = datetime.fromisoformat(stamp).timestamp()
                except Exception:
                    last = None
        if last is None:
            return True
        return (time.time() - float(last)) >= HEARTBEAT_INTERVAL

    def _outbox_pending_for_peer(self, peer_id: int) -> bool:
        """True when the outbox holds an item for this peer (a real send)."""

        try:
            items = read_outbox_items()
        except Exception:
            return False
        for item in items:
            try:
                _gid, _binding, item_peer = self._resolve_outbox_target(item)
            except Exception:
                continue
            if item_peer is not None and int(item_peer) == int(peer_id):
                return True
        return False

    async def _flush_heartbeat_deletes(self, group_id: str, peer_id: int) -> None:
        """Delete any heartbeat dot still pending for a group, right now."""

        mids = self._pending_heartbeat_deletes.pop(group_id, None)
        if not mids:
            return
        try:
            res = await self.js(JS_DELETE, {"peerId": peer_id, "mids": list(mids)})
        except Exception as exc:
            res = {"ok": False, "error": _preview(exc, 200)}
        res = self._norm_js_result(res)
        if res.get("ok"):
            self._pending_delete_attempt_at.pop(group_id, None)
            gstate = (self.state.get("groups") or {}).get(group_id)
            if isinstance(gstate, dict):
                gstate["heartbeat_error"] = None
            logger.info(
                "Heartbeat dot(s) flushed before send group=%s mids=%s",
                group_id, mids,
            )
        else:
            # Re-queue so the periodic retry still removes them.
            self._pending_heartbeat_deletes.setdefault(group_id, []).extend(mids)
            logger.warning(
                "Heartbeat dot flush before send failed group=%s: %s",
                group_id, res.get("error"),
            )

    async def _refresh_page_heartbeat(self) -> Dict[str, Any]:
        """Keep the Eitaa Web session fresh by refreshing the page (F5).

        Never sends a message into any group.  Throttled globally so several
        groups due at once cause only one refresh; the in-page helpers are
        re-installed right after.
        """

        now = time.time()
        if now - float(getattr(self, "_last_page_refresh", 0.0) or 0.0) < HEARTBEAT_INTERVAL:
            return {"ok": True, "refreshed": False, "throttled": True}
        lock = getattr(self, "_page_refresh_lock", None)
        if lock is None:
            lock = self._page_refresh_lock = asyncio.Lock()
        async with lock:
            now = time.time()
            if now - float(getattr(self, "_last_page_refresh", 0.0) or 0.0) < HEARTBEAT_INTERVAL:
                return {"ok": True, "refreshed": False, "throttled": True}
            self._last_page_refresh = now
            try:
                await self.page.reload(wait_until="domcontentloaded", timeout=60000)
                await self.ensure_installed()
                return {"ok": True, "refreshed": True}
            except Exception as exc:
                logger.warning("Page refresh heartbeat failed: %s", exc)
                try:
                    res = self._norm_js_result(await self.js(JS_HEARTBEAT))
                except Exception as exc2:
                    res = {"ok": False, "error": _preview(exc2, 200)}
                return res

    async def heartbeat_group(
        self, group_id: str, binding: Dict[str, Any], peer_id: int, gstate: Dict[str, Any]
    ) -> Dict[str, Any]:
        self._last_heartbeat[group_id] = time.time()
        res = await self._refresh_page_heartbeat()
        res = self._norm_js_result(res)
        ok = bool(res.get("ok"))
        gstate["last_heartbeat_at"] = _now_iso()
        gstate["heartbeat_ok"] = ok
        gstate["heartbeat_error"] = None if ok else _preview(res.get("error"), 200)
        if ok:
            logger.info(
                "Heartbeat refresh ok group=%s refreshed=%s",
                group_id, res.get("refreshed"),
            )
        else:
            self._last_heartbeat[group_id] = (
                time.time() - HEARTBEAT_INTERVAL + 15.0
            )
            self.add_error(f"ضربان گروه {group_id}: {res.get('error')}")
        return res

    async def retry_pending_heartbeat_deletes(self) -> None:
        """Remove any heartbeat dot whose immediate delete failed."""

        if not self._pending_heartbeat_deletes:
            return
        now = time.time()
        for group_id, mids in list(self._pending_heartbeat_deletes.items()):
            if not mids:
                self._pending_heartbeat_deletes.pop(group_id, None)
                continue
            if now - float(self._pending_delete_attempt_at.get(group_id) or 0) < 5.0:
                continue
            binding = self.group_map.get(group_id)
            peer_id = to_int((binding or {}).get("peer_id"))
            if peer_id is None or peer_id >= 0:
                continue
            self._pending_delete_attempt_at[group_id] = now
            try:
                res = await self.js(
                    JS_DELETE, {"peerId": peer_id, "mids": list(mids)}
                )
            except Exception as exc:
                res = {"ok": False, "error": _preview(exc, 200)}
            res = self._norm_js_result(res)
            if res.get("ok"):
                self._pending_heartbeat_deletes.pop(group_id, None)
                self._pending_delete_attempt_at.pop(group_id, None)
                gstate = (self.state.get("groups") or {}).get(group_id)
                if isinstance(gstate, dict):
                    gstate["heartbeat_error"] = None
                logger.info(
                    "Pending heartbeat dot(s) deleted group=%s mids=%s",
                    group_id, mids,
                )
            else:
                logger.warning(
                    "Pending heartbeat dot delete failed group=%s mids=%s: %s",
                    group_id, mids, res.get("error"),
                )

    async def retry_pending_replies(self) -> None:
        """Re-deliver bridge replies whose immediate send failed."""

        if not self._pending_replies:
            return
        now = time.time()
        limit = 5
        for group_id, items in list(self._pending_replies.items()):
            if not items:
                self._pending_replies.pop(group_id, None)
                continue
            if now - float(self._pending_reply_attempt_at.get(group_id) or 0) < 8.0:
                continue
            self._pending_reply_attempt_at[group_id] = now
            remaining: List[Dict[str, Any]] = []
            for item in items[:limit]:
                res = await self._send_text(
                    int(item.get("peer_id")),
                    str(item.get("text") or ""),
                    reply_to_mid=item.get("reply_to_mid"),
                )
                if res.get("ok"):
                    logger.info(
                        "Pending reply delivered group=%s reply_to=%s mid=%s source_mid=%s",
                        group_id,
                        item.get("reply_to_mid"),
                        res.get("mid"),
                        item.get("source_mid"),
                    )
                    self.add_recent(
                        {
                            "group_id": group_id,
                            "kind": "reply_retry",
                            "text": _preview(item.get("text"), 200),
                            "intent": "reply_retry",
                            "sent": True,
                            "reply": _preview(item.get("text"), 200),
                            "reply_mid": (
                                str(item.get("reply_to_mid"))
                                if item.get("reply_to_mid") is not None
                                else None
                            ),
                            "attempts": item.get("attempts"),
                        }
                    )
                else:
                    item["attempts"] = int(item.get("attempts") or 0) + 1
                    item["last_error"] = _preview(res.get("error"), 200)
                    if item["attempts"] <= 12:
                        remaining.append(item)
                    else:
                        logger.warning(
                            "Pending reply dropped after %s attempts group=%s "
                            "source_mid=%s: %s",
                            item["attempts"],
                            group_id,
                            item.get("source_mid"),
                            item.get("last_error"),
                        )
                        self.add_error(
                            f"پاسخ ناموفق گروه {group_id}: {item.get('last_error')}"
                        )
            remaining.extend(items[limit:])
            if remaining:
                self._pending_replies[group_id] = remaining
            else:
                self._pending_replies.pop(group_id, None)
                self._pending_reply_attempt_at.pop(group_id, None)

    # ---- login phase ---------------------------------------------------

    async def wait_for_signed_in(self, *, allow_wait: bool) -> Optional[Dict[str, Any]]:
        deadline = time.time() + LOGIN_TIMEOUT
        started = time.time()
        last_step: Optional[str] = None
        while True:
            state = await self.login_state()
            if state.get("signedIn"):
                return state
            step = str(state.get("step") or "loading")

            if allow_wait:
                if step != last_step:
                    logger.info("Login step: %s", step)
                    last_step = step
                status = step if step in self.LOGIN_MESSAGES and step != "loading" else "browser_open"
                message = self.LOGIN_MESSAGES.get(step, self.LOGIN_MESSAGES["loading"])
                self.write_state(status=status, message=message)
                if time.time() > deadline:
                    return None
            else:
                elapsed = time.time() - started
                waiting = step in {"waiting_for_phone", "waiting_for_code", "waiting_for_password"}
                if (waiting and elapsed >= 6.0) or elapsed >= 18.0:
                    return {"signedIn": False, "step": step, "timedOut": True}
                self.write_state(
                    status="loading",
                    message="⏳ در حال بررسی نشست ایتا وب…",
                )
            await self.page.wait_for_timeout(2000)

    # ---- webhook forwarding -------------------------------------------

    async def post_webhook(
        self, group_id: str, payload: Dict[str, Any]
    ) -> tuple[int, Dict[str, Any], Optional[str]]:
        if not self.secret:
            return (
                0,
                {},
                "کلید وب‌هوک (EITAA_WEBHOOK_SECRET / DASHBOARD_SECRET) تنظیم نشده است.",
            )
        url = f"{self.api_base}/api/v1/webhook/eitaa/{group_id}"
        try:
            resp = await self.http.post(
                url, json=payload, headers={"X-Herby-Secret": self.secret}
            )
        except Exception as exc:
            return 0, {}, f"ارتباط با هربی برقرار نشد: {exc}"
        try:
            data = resp.json()
        except Exception:
            data = {"ok": False, "raw": resp.text[:300]}
        if not isinstance(data, dict):
            data = {"ok": False, "raw": str(data)[:300]}
        code = int(resp.status_code)
        if code >= 500:
            return code, data, f"خطای سرور هربی (HTTP {code}): {_preview(data, 200)}"
        if code in (401, 403):
            return code, data, "کلید وب‌هوک نادرست است (X-Herby-Secret)."
        if code >= 400:
            detail = (
                data.get("detail")
                or data.get("description")
                or data.get("error")
                or data.get("raw")
                or data
            )
            if code == 404:
                return (
                    code,
                    data,
                    "این گروه در هربی پیدا نشد (شاید حذف شده باشد)؛ اتصال گفتگو را قطع یا دوباره وصل کنید.",
                )
            return code, data, f"پاسخ وب‌هوک هربی (HTTP {code}): {_preview(detail, 200)}"
        return code, data, None

    async def post_private_webhook(
        self, peer_id: int, payload: Dict[str, Any]
    ) -> tuple[int, Dict[str, Any], Optional[str]]:
        """POST one private-chat payload to the PV webhook endpoint."""

        if not self.secret:
            return (
                0,
                {},
                "کلید وب‌هوک (EITAA_WEBHOOK_SECRET / DASHBOARD_SECRET) تنظیم نشده است.",
            )
        url = f"{self.api_base}/api/v1/webhook/eitaa/pv/{int(peer_id)}"
        # A fresh httpx POST can rarely fail on a stale keep-alive connection
        # (the server closed the idle socket) or a transient read error before
        # the app answers.  Retry once with a fresh connection; the app's
        # in-flight/duplicate guards make a retry safe and idempotent.
        resp = None
        last_exc: Optional[Exception] = None
        for attempt in range(2):
            try:
                resp = await self.http.post(
                    url, json=payload, headers={"X-Herby-Secret": self.secret}
                )
                break
            except Exception as exc:
                last_exc = exc
                # Never retry a real read timeout (the app had 180 s to answer
                # and the deferred/outbox path already owns delivery); only
                # retry immediate connection-level failures.
                if attempt == 0 and "Timeout" not in type(exc).__name__:
                    await asyncio.sleep(0.5)
                    continue
                break
        if resp is None:
            return 0, {}, f"ارتباط با هربی برقرار نشد: {last_exc!r}"
        try:
            data = resp.json()
        except Exception:
            data = {"ok": False, "raw": resp.text[:300]}
        if not isinstance(data, dict):
            data = {"ok": False, "raw": str(data)[:300]}
        code = int(resp.status_code)
        if code >= 500:
            return code, data, f"خطای سرور هربی (HTTP {code}): {_preview(data, 200)}"
        if code in (401, 403):
            return code, data, "کلید وب‌هوک نادرست است (X-Herby-Secret)."
        if code >= 400:
            detail = (
                data.get("detail")
                or data.get("description")
                or data.get("error")
                or data.get("raw")
                or data
            )
            return code, data, f"پاسخ وب‌هوک پیوی هربی (HTTP {code}): {_preview(detail, 200)}"
        return code, data, None

    # ---- polling one mapped group -------------------------------------

    async def poll_group(self, group_id: str, binding: Dict[str, Any]) -> None:
        peer_id = to_int(binding.get("peer_id"))
        if peer_id is None or peer_id >= 0:
            return
        gstate = self.ensure_group_state(group_id, binding, peer_id)
        gstate["title"] = binding.get("title") or gstate.get("title")
        gstate["peer_id"] = str(peer_id)

        now = time.time()
        cache = self.admins.get(str(peer_id))
        if not cache or now - float(cache.get("at") or 0) > ADMINS_REFRESH:
            try:
                chat = await self.js(JS_CHAT, peer_id)
            except Exception as exc:
                logger.warning("getChat(%s) failed: %s", peer_id, exc)
                chat = None
            admin_ids: set[str] = set()
            admin_payload: Dict[str, Any] = {"ok": False, "ids": [], "roles": {}}
            try:
                admins = await self.js(JS_ADMINS, peer_id)
                if isinstance(admins, dict):
                    admin_id_list = [str(x) for x in (admins.get("ids") or [])]
                    admin_ids = set(admin_id_list)
                    admin_payload = {
                        "ok": True,
                        "ids": admin_id_list,
                        "roles": admins.get("roles") or {},
                    }
            except Exception as exc:
                logger.warning("getAdmins(%s) failed: %s", peer_id, exc)
            cache = {
                "at": now,
                "chat": chat if isinstance(chat, dict) else {},
                "admin_ids": admin_ids,
                "admins": admin_payload,
            }
            self.admins[str(peer_id)] = cache
            logger.info(
                "Group %s (peer %s): chat=%s admins=%d",
                group_id,
                peer_id,
                (cache["chat"] or {}).get("title"),
                len(admin_ids),
            )
        chat = cache.get("chat") or {}
        admin_ids = cache.get("admin_ids") or set()
        gstate["chat_title"] = chat.get("title") or gstate.get("chat_title")
        gstate["admin_count"] = len(admin_ids)
        # Persist the platform admin list so the backend can keep Herby's own
        # admin list in sync with the group's real administrators.
        gstate["admins"] = cache.get("admins") or {"ok": False, "ids": [], "roles": {}}
        gstate["last_poll_at"] = _now_iso()

        # Whenever Herby's own account is an admin of this group, read the
        # platform's banned/restricted lists so the backend can match its own
        # ban/restriction lists to the group's (first read on becoming admin,
        # then refreshed at most every MODERATION_RESYNC seconds).
        self_id = str(self.self_id or "")
        was_admin = bool(gstate.get("self_is_admin"))
        self_is_admin = bool(self_id) and self_id in admin_ids
        gstate["self_is_admin"] = self_is_admin
        if self_is_admin:
            synced_at = gstate.get("moderation_lists_at")
            stale = True
            if isinstance(synced_at, str) and synced_at:
                try:
                    stale = (time.time() - datetime.fromisoformat(synced_at).timestamp()) >= MODERATION_RESYNC
                except Exception:
                    stale = True
            if (not was_admin) or stale:
                try:
                    res = await self.js(JS_MODERATION_LISTS, peer_id)
                except Exception as exc:
                    res = {"ok": False, "error": str(exc)}
                res = self._norm_js_result(res)
                if isinstance(res, dict):
                    gstate["moderation_lists"] = {
                        "ok": bool(res.get("ok")),
                        "banned": res.get("banned") or [],
                        "restricted": res.get("restricted") or [],
                        "error": res.get("error"),
                    }
                    gstate["moderation_lists_at"] = _now_iso()
                    logger.info(
                        "Moderation lists group=%s peer=%s banned=%d restricted=%d",
                        group_id,
                        peer_id,
                        len(gstate["moderation_lists"]["banned"]),
                        len(gstate["moderation_lists"]["restricted"]),
                    )

        cursor_key = f"{group_id}:{peer_id}"
        cursor = to_int(self.cursors.get(cursor_key))

        # Fetch history pages from newest until we reach the cursor.
        all_msgs: List[Dict[str, Any]] = []
        seen_mids: set[int] = set()
        all_users: Dict[str, Dict[str, Any]] = {}
        newest_mid: Optional[int] = None
        offset: Optional[int] = None
        for page_no in range(MAX_PAGES):
            try:
                res = await self.js(
                    JS_POLL,
                    {"peerId": peer_id, "limit": HISTORY_LIMIT, "before": offset},
                )
            except Exception as exc:
                raise RuntimeError(f"pollPeer ناموفق بود: {exc}") from exc
            if not isinstance(res, dict):
                break
            mids = res.get("mids") or []
            msgs = [m for m in (res.get("messages") or []) if isinstance(m, dict)]
            users = res.get("users") or {}
            if isinstance(users, dict):
                all_users.update(users)
            if page_no == 0 and mids:
                newest_mid = to_int(mids[0])
            unseen: List[Dict[str, Any]] = []
            for msg in msgs:
                m_mid = to_int(msg.get("mid"))
                if m_mid is not None and m_mid in seen_mids:
                    continue
                if m_mid is not None:
                    seen_mids.add(m_mid)
                if cursor is None or (m_mid is not None and m_mid > cursor):
                    unseen.append(msg)
            if unseen:
                all_msgs = unseen + all_msgs
            else:
                break
            if len(mids) < HISTORY_LIMIT:
                break
            oldest = to_int(mids[-1])
            if oldest is None or cursor is None or oldest <= cursor:
                break
            # getHistory's offsetId is inclusive, so the page overlaps by one
            # message; seen_mids removes the duplicate above.
            offset = oldest

        # First time this dialog is seen: start from the newest message so old
        # history is not replayed (and Herby does not answer old commands).
        if cursor is None:
            if newest_mid is not None:
                self.cursors[cursor_key] = str(newest_mid)
                write_cursors(self.cursors)
                gstate["last_mid"] = str(newest_mid)
                gstate["last_error"] = None
                self.add_recent(
                    {
                        "group_id": group_id,
                        "kind": "bound",
                        "note": (
                            "اتصال به گفتگو برقرار شد؛ پردازش از جدیدترین پیام‌ها شروع می‌شود: "
                            f"«{binding.get('title') or chat.get('title') or peer_id}»"
                        ),
                    }
                )
            else:
                gstate["last_error"] = "گفتگو در دسترس نیست یا هنوز پیامی ندارد."
            return

        all_msgs.sort(key=lambda m: to_int(m.get("mid")) or 0)

        for raw in all_msgs:
            m_mid = str(raw.get("mid") or "").strip()
            m_mid_int = to_int(m_mid)
            self.tracker.refresh()
            decision = convert_web_message(
                raw,
                self_id=self.self_id,
                users=all_users,
                admin_ids=admin_ids,
                tracker=self.tracker,
            )

            if decision.kind == "bot_echo":
                self.add_recent(
                    {
                        "group_id": group_id,
                        "kind": "bot_echo",
                        "note": "پیام ارسالی خود هربی نادیده گرفته شد (جلوگیری از حلقه).",
                        "text": _preview(raw.get("text")),
                    }
                )
                logger.info("Echo skipped: mid=%s %s", m_mid, decision.note)
            elif decision.kind in {"skip", "service_ignored"}:
                if "خود حساب پل" in decision.note or "قابل اعلام" in decision.note:
                    logger.info("Service ignored: mid=%s %s", m_mid, decision.note)
                else:
                    logger.debug("Skip mid=%s: %s", m_mid, decision.note)
            else:
                failed = False
                for payload in decision.payloads:
                    status_code, data, error = await self.post_webhook(
                        group_id, payload
                    )
                    if error:
                        gstate["last_error"] = _preview(error, 300)
                        self.add_error(f"گروه {group_id}: {error}")
                        failed = True
                        break
                    intent = data.get("intent")
                    reply_text = data.get("reply")
                    detail = data.get("detail") if isinstance(data.get("detail"), dict) else {}
                    raw_actions = (
                        data.get("actions") if isinstance(data.get("actions"), list) else []
                    )
                    is_message = str(payload.get("event") or "message") == "message"
                    bridge_mode = bool(payload.get("bridge")) or bool(data.get("bridge"))
                    sent_ok = bool(data.get("sent_to_group"))
                    reply_mid: Optional[int] = None
                    reply_error: Optional[str] = None
                    action_results: List[Dict[str, Any]] = []
                    trigger_server_id: Optional[int] = None
                    if is_message:
                        # The raw TL API expects the plain per-channel server id,
                        # not Eitaa Web's ``4294967296 + id`` mid.
                        raw_sid = to_int(raw.get("id"))
                        if raw_sid is not None:
                            trigger_server_id = raw_sid
                        elif m_mid_int is not None:
                            trigger_server_id = (
                                m_mid_int - 4294967296
                                if m_mid_int >= 4294967296
                                else m_mid_int
                            )
                    photo_caption_sent = False
                    # Execute real account actions before replying so the reply
                    # can mention a real failure instead of claiming success.
                    if bridge_mode and raw_actions:
                        for act in raw_actions:
                            if not isinstance(act, dict) or not act.get("action"):
                                continue
                            if (
                                str(act.get("action")) == "send_photo"
                                and trigger_server_id is not None
                                and not act.get("reply_to_mid")
                            ):
                                act = dict(act)
                                act["reply_to_mid"] = trigger_server_id
                            ares = await self._run_action(peer_id, act)
                            action_ok = bool(ares.get("ok"))
                            entry: Dict[str, Any] = {
                                "action": ares.get("action") or act.get("action"),
                                "ok": action_ok,
                                "error": (
                                    _preview(ares.get("error"), 200)
                                    if not action_ok
                                    else None
                                ),
                                "mid": (
                                    str(ares.get("mid"))
                                    if ares.get("mid") is not None
                                    else None
                                ),
                            }
                            for count_key in (
                                "requested",
                                "deleted_count",
                                "failed_count",
                                "scanned",
                                "matched_count",
                                "available",
                                "pages",
                            ):
                                if ares.get(count_key) is not None:
                                    entry[count_key] = ares.get(count_key)
                            if "complete" in ares:
                                entry["complete"] = bool(ares.get("complete"))
                            action_results.append(entry)
                            if (
                                action_ok
                                and (ares.get("action") or act.get("action")) == "send_photo"
                                and act.get("caption_from_reply")
                            ):
                                photo_caption_sent = True
                                sent_ok = True
                                photo_server_id = to_int(
                                    ares.get("id")
                                    if ares.get("id") is not None
                                    else ares.get("mid")
                                )
                                if photo_server_id is not None:
                                    reply_mid = photo_server_id
                        logger.info(
                            "Actions group=%s results=%s",
                            group_id,
                            ", ".join(
                                f"{a['action']}={'ok' if a['ok'] else 'fail'}"
                                for a in action_results
                            ),
                        )
                    failed_actions = [a for a in action_results if not a["ok"]]
                    # Synchronous bridge actions (exact purge / full-chat curse
                    # cleanup) announce their confirmed counts only after the
                    # real deletion calls returned their results.
                    sync_count_reply = False
                    if (
                        bridge_mode
                        and action_results
                        and isinstance(reply_text, str)
                        and not reply_text.strip()
                    ):
                        count_lines: List[str] = []
                        for a in action_results:
                            aname = str(a.get("action") or "")
                            if aname == "purge_messages":
                                if a["ok"]:
                                    count_lines.append(
                                        "🧹 **" + fa_digits(a.get("deleted_count") or 0)
                                        + " پیام با موفقیت از گروه حذف شد.**"
                                    )
                                else:
                                    partial = a.get("deleted_count")
                                    detail_txt = (
                                        " (تعداد حذف‌شدهٔ تأییدشده: "
                                        + fa_digits(partial) + ")"
                                        if partial
                                        else ""
                                    )
                                    count_lines.append(
                                        "⚠️ **حذف پیام‌ها ناموفق بود:** "
                                        + str(a.get("error") or "خطای نامشخص")
                                        + detail_txt
                                    )
                            elif aname == "cleanup_curse_words":
                                if a["ok"]:
                                    line = (
                                        "🧹 **پاک‌سازی کلمه انجام شد.**\n"
                                        "تعداد پیام‌های حذف‌شده: **"
                                        + fa_digits(a.get("deleted_count") or 0)
                                        + "**\n"
                                        "پیام‌های بررسی‌شده در کل تاریخچه: "
                                        + fa_digits(a.get("scanned") or 0)
                                        + " | پیام‌های حاوی کلمات زشت: "
                                        + fa_digits(a.get("matched_count") or 0)
                                    )
                                    if a.get("complete") is False:
                                        line += "\n⚠️ دریافت کامل تاریخچه تأیید نشد؛ ممکن است پیام‌های قدیمی‌تری باقی مانده باشد."
                                    count_lines.append(line)
                                else:
                                    count_lines.append(
                                        "⚠️ **پاک‌سازی کلمه با خطا مواجه شد.**\n"
                                        "تعداد حذف‌شدهٔ تأییدشده: "
                                        + fa_digits(a.get("deleted_count") or 0)
                                        + " | ناموفق: "
                                        + fa_digits(a.get("failed_count") or 0)
                                        + "\nخطا: " + str(a.get("error") or "خطای نامشخص")
                                    )
                        if count_lines:
                            reply_text = "\n".join(count_lines)
                            sync_count_reply = True
                    extra_failed = [
                        a
                        for a in failed_actions
                        if not (
                            sync_count_reply
                            and a.get("action") in {"purge_messages", "cleanup_curse_words"}
                        )
                    ]
                    if (
                        bridge_mode
                        and extra_failed
                        and isinstance(reply_text, str)
                        and reply_text.strip()
                    ):
                        failed_text = "؛ ".join(
                            f"{a['action']}: {a.get('error') or 'خطا'}"
                            for a in extra_failed
                        )
                        reply_text = (
                            reply_text.rstrip()
                            + f"\n⚠️ اجرای واقعی در ایتا ناموفق بود: {failed_text}"
                        )
                    if (
                        bridge_mode
                        and isinstance(reply_text, str)
                        and reply_text.strip()
                        and not photo_caption_sent
                    ):
                        if is_message:
                            # Always reply to the asker's own message (the
                            # triggering message), never to an older message
                            # they may have quoted.
                            reply_mid = trigger_server_id
                        sent_res = await self._send_text(
                            peer_id, reply_text, reply_to_mid=reply_mid
                        )
                        sent_ok = bool(sent_res.get("ok"))
                        if not sent_ok:
                            reply_error = str(
                                sent_res.get("error")
                                or sent_res.get("warning")
                                or "ارسال پاسخ ناموفق بود."
                            )
                            pending = self._pending_replies.setdefault(group_id, [])
                            if len(pending) < 20:
                                pending.append(
                                    {
                                        "peer_id": peer_id,
                                        "text": reply_text,
                                        "reply_to_mid": reply_mid,
                                        "source_mid": m_mid,
                                        "attempts": 1,
                                        "last_error": _preview(reply_error, 200),
                                        "created_at": _now_iso(),
                                    }
                                )
                        logger.info(
                            "Reply group=%s reply_to=%s ok=%s mid=%s err=%s",
                            group_id, reply_mid, sent_ok, sent_res.get("mid"), reply_error,
                        )
                    send_error = reply_error or detail.get("send_error")
                    if not send_error and action_results and failed_actions:
                        send_error = "; ".join(
                            f"{a['action']}: {a.get('error') or 'خطا'}"
                            for a in failed_actions
                        )
                    self.add_recent(
                        {
                            "group_id": group_id,
                            "kind": decision.kind,
                            "text": _preview(describe_payload(payload), 200),
                            "intent": intent,
                            "sent": sent_ok,
                            "reply": _preview(reply_text, 200),
                            "reply_mid": str(reply_mid) if reply_mid is not None else None,
                            "actions": action_results,
                            "error": _preview(send_error, 200) if send_error else None,
                            "http": status_code,
                        }
                    )
                    gstate["forwarded"] = int(gstate.get("forwarded") or 0) + 1
                    logger.info(
                        "Forwarded group=%s kind=%s intent=%s sent=%s http=%s text=%r",
                        group_id,
                        decision.kind,
                        intent,
                        sent_ok,
                        status_code,
                        _preview(describe_payload(payload), 100),
                    )
                    if send_error:
                        gstate["last_error"] = _preview(send_error, 300)
                        self.add_error(f"گروه {group_id}: {send_error}")
                    self.tracker.refresh()
                if failed:
                    # Keep the cursor on the failed message so the next poll retries.
                    break

            if m_mid_int is not None and (cursor is None or m_mid_int > cursor):
                cursor = m_mid_int
                self.cursors[cursor_key] = str(cursor)
                write_cursors(self.cursors)
                gstate["last_mid"] = str(cursor)
            gstate["last_error"] = None

    # ---- polling private chats (PV) ------------------------------------

    async def poll_private(self) -> None:
        """Poll private chats and forward messages to the webhook.

        In ``open_access`` mode every discovered private dialog is polled so
        any user who messages the account is treated as a chatbot user; when
        open access is off only allowlisted users are polled.  Blocked users
        are always skipped.
        """

        if not self.pv_config.get("enabled"):
            return
        open_access = bool(self.pv_config.get("open_access"))
        blocked = {str(u) for u in (self.pv_config.get("blocked") or [])}
        users_by_id: Dict[str, Dict[str, Any]] = {}
        for u in self.pv_config.get("users") or []:
            if not isinstance(u, dict):
                continue
            uid = str(u.get("user_id") or "").strip()
            if uid.isdigit() and int(uid) > 0 and u.get("enabled") is not False:
                users_by_id[uid] = u
        if open_access:
            for dialog in self.state.get("pv_dialogs") or []:
                if not isinstance(dialog, dict):
                    continue
                uid = str(dialog.get("user_id") or dialog.get("peer_id") or "").strip()
                if not uid.isdigit() or int(uid) <= 0 or uid in users_by_id:
                    continue
                users_by_id[uid] = {
                    "user_id": uid,
                    "peer_id": uid,
                    "first_name": dialog.get("first_name"),
                    "last_name": dialog.get("last_name"),
                    "username": dialog.get("username"),
                    "enabled": True,
                    # Auto-discovered open-access dialog: its first poll should
                    # answer the newest message instead of skipping the backlog.
                    "discovered": True,
                }
        users = [
            u for u in users_by_id.values() if str(u.get("user_id")) not in blocked
        ]
        if not users:
            return
        # Latest known message id per PV, taken from the fast dialog reload.
        # When a dialog's top message is not newer than our cursor there is
        # nothing to fetch, so idle private chats are skipped cheaply on every
        # pulse and only active chats pay the cost of a full history fetch.
        dialog_top: Dict[str, int] = {}
        for dialog in self.state.get("pv_dialogs") or []:
            if not isinstance(dialog, dict):
                continue
            uid = str(dialog.get("user_id") or dialog.get("peer_id") or "").strip()
            top = to_int(dialog.get("top_message"))
            if uid.isdigit() and int(uid) > 0 and top is not None:
                dialog_top[uid] = top
        pv_state = self.state.setdefault("pv", {})
        for user in users:
            user_id = str(user.get("user_id") or "").strip()
            if not user_id.isdigit() or int(user_id) <= 0:
                continue
            if user.get("enabled") is False:
                continue
            # Concurrency: never start a second worker for a user that is still
            # being processed.  Each user gets its own background task so a slow
            # AI/web-search reply for one PV cannot delay another PV, the outbox
            # or the group lane.
            running = self._pv_tasks.get(user_id)
            if running is not None and not running.done():
                continue
            st = pv_state.setdefault(
                user_id,
                {
                    "user_id": user_id,
                    "title": user.get("first_name")
                    or user.get("username")
                    or user_id,
                    "last_mid": None,
                    "last_poll_at": None,
                    "forwarded": 0,
                    "last_error": None,
                },
            )
            st["last_poll_at"] = _now_iso()
            if _pv_skip_active(st):
                # A previous poll for this chat failed hard; wait out the
                # backoff so one broken chat cannot retry on every pulse.
                continue

            cursor_key = f"pv:{user_id}"
            cursor = to_int(self.cursors.get(cursor_key))
            top = dialog_top.get(user_id)
            if cursor is not None and top is not None and top <= cursor:
                # No new activity since the last poll; skip the history fetch.
                continue
            task = asyncio.create_task(
                self._process_private_user(
                    user, user_id, int(user_id), cursor, cursor_key, st, open_access
                )
            )
            self._pv_tasks[user_id] = task
            task.add_done_callback(
                lambda finished, uid=user_id: self._on_pv_task_done(uid, finished)
            )

    def _on_pv_task_done(self, user_id: str, task: "asyncio.Task[Any]") -> None:
        if self._pv_tasks.get(user_id) is task:
            self._pv_tasks.pop(user_id, None)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.warning("PV worker for user=%s failed: %s", user_id, exc)
            pv_state = self.state.get("pv")
            if isinstance(pv_state, dict):
                st = pv_state.get(user_id)
                if isinstance(st, dict):
                    st["last_error"] = _preview(str(exc), 300)
            self.add_error(f"پیوی {user_id}: {exc}")

    async def _process_private_user(
        self,
        user: Dict[str, Any],
        user_id: str,
        peer_id: int,
        cursor: Optional[int],
        cursor_key: str,
        st: Dict[str, Any],
        open_access: bool,
    ) -> None:
        """Fetch and answer one user's new private messages.

        Runs as an independent task so a slow reply never blocks other users
        or the group/outbox lanes.
        """

        all_msgs: List[Dict[str, Any]] = []
        seen_mids: set[int] = set()
        all_users: Dict[str, Dict[str, Any]] = {}
        newest_mid: Optional[int] = None
        offset: Optional[int] = None
        for page_no in range(MAX_PAGES):
            try:
                res = await self.js(
                    JS_POLL,
                    {"peerId": peer_id, "limit": HISTORY_LIMIT, "before": offset},
                )
            except Exception as exc:
                # Isolate a single failing PV (e.g. an unresolvable peer)
                # so it cannot abort the whole pulse or block other users.
                st["last_error"] = _preview(f"pollPeer ناموفق بود: {exc}", 300)
                logger.warning("PV poll fetch failed user=%s: %s", user_id, exc)
                self.add_error(f"پیوی {user_id}: {exc}")
                _pv_mark_failure(st)
                return
            if not isinstance(res, dict):
                break
            mids = res.get("mids") or []
            msgs = [m for m in (res.get("messages") or []) if isinstance(m, dict)]
            us = res.get("users") or {}
            if isinstance(us, dict):
                all_users.update(us)
            if page_no == 0 and mids:
                newest_mid = to_int(mids[0])
            unseen: List[Dict[str, Any]] = []
            for msg in msgs:
                m_mid = to_int(msg.get("mid"))
                if m_mid is not None and m_mid in seen_mids:
                    continue
                if m_mid is not None:
                    seen_mids.add(m_mid)
                if cursor is None or (m_mid is not None and m_mid > cursor):
                    unseen.append(msg)
            if unseen:
                all_msgs = unseen + all_msgs
            else:
                break
            if len(mids) < HISTORY_LIMIT:
                break
            oldest = to_int(mids[-1])
            if oldest is None or cursor is None or oldest <= cursor:
                break
            offset = oldest

        # First time this PV is seen: start from the newest message so old
        # history is not replayed (and Herby does not answer old messages).
        # For a brand-new auto-discovered open-access dialog we instead
        # answer the newest message (the one that just arrived) so the very
        # first private message is not silently skipped.
        if cursor is None and newest_mid is not None and open_access and bool(user.get("discovered")):
            cursor = newest_mid - 1
            self.cursors[cursor_key] = str(cursor)
            write_cursors(self.cursors)
            st["last_mid"] = str(cursor)
            st["last_error"] = None
            all_msgs = [m for m in all_msgs if (to_int(m.get("mid")) or 0) > cursor]
        elif cursor is None:
            if newest_mid is not None:
                self.cursors[cursor_key] = str(newest_mid)
                write_cursors(self.cursors)
                st["last_mid"] = str(newest_mid)
                st["last_error"] = None
                self.add_recent(
                    {
                        "group_id": f"pv:{user_id}",
                        "kind": "pv_bound",
                        "note": (
                            f"پیوی «{st['title']}» فعال شد؛ پردازش از جدیدترین "
                            "پیام‌ها شروع می‌شود."
                        ),
                    }
                )
            return

        all_msgs.sort(key=lambda m: to_int(m.get("mid")) or 0)
        hard_failed = False
        for raw in all_msgs:
            m_mid = str(raw.get("mid") or "").strip()
            m_mid_int = to_int(m_mid)
            self.tracker.refresh()
            decision = convert_private_message(
                raw,
                self_id=self.self_id,
                peer_id=peer_id,
                contact=user,
                users=all_users,
            )
            if decision.kind == "bot_echo":
                logger.info("PV echo skipped: user=%s mid=%s", user_id, m_mid)
            elif decision.kind in {"skip", "service_ignored"}:
                logger.debug("PV skip user=%s mid=%s: %s", user_id, m_mid, decision.note)
            else:
                failed = False
                for payload in decision.payloads:
                    status_code, data, error = await self.post_private_webhook(
                        peer_id, payload
                    )
                    if error:
                        st["last_error"] = _preview(error, 300)
                        self.add_error(f"پیوی {user_id}: {error}")
                        failed = True
                        hard_failed = True
                        _pv_mark_failure(st)
                        break
                    reply_text = data.get("reply")
                    intent = data.get("intent")
                    reply_error: Optional[str] = None
                    if isinstance(reply_text, str) and reply_text.strip():
                        raw_sid = to_int(raw.get("id"))
                        sent_res = await self._send_text(
                            peer_id, reply_text, reply_to_mid=raw_sid
                        )
                        if not sent_res.get("ok"):
                            reply_error = _preview(
                                sent_res.get("error")
                                or sent_res.get("warning")
                                or "ارسال پاسخ پیوی ناموفق بود.",
                                200,
                            )
                            st["last_error"] = reply_error
                    st["forwarded"] = int(st.get("forwarded") or 0) + 1
                    self.add_recent(
                        {
                            "group_id": f"pv:{user_id}",
                            "kind": "pv",
                            "note": (
                                f"پیوی «{st['title']}»: {intent or 'message'}"
                                + ("" if not reply_error else f" (خطای ارسال: {reply_error})")
                            ),
                            "text": _preview(payload.get("text"), 160),
                            "intent": intent,
                            "sent": bool(reply_error is None),
                        }
                    )
                    logger.info(
                        "PV user=%s mid=%s intent=%s status=%s sent=%s",
                        user_id, m_mid, intent, status_code, reply_error is None,
                    )
                if failed:
                    break
            if m_mid_int is not None and (cursor is None or m_mid_int > cursor):
                cursor = m_mid_int
                self.cursors[cursor_key] = str(cursor)
                write_cursors(self.cursors)
                st["last_mid"] = str(cursor)
            st["last_error"] = None
        if not hard_failed:
            _pv_mark_success(st)

    # ---- main loop -----------------------------------------------------

    async def _handle_session_lost(self) -> None:
        self._logged_out_streak = 0
        self.admins.clear()
        self.write_state(
            force=True,
            status="logged_out",
            message="🚪 نشست ایتا وب خارج شد؛ لطفاً در پنجره کروم دوباره وارد شوید.",
        )
        logger.warning("Eitaa Web session lost (logged out)")

    async def run(self) -> int:
        """Run the bridge, relaunching the browser session when it drops.

        With :data:`KEEPALIVE` on (default), the bridge never exits on its own:
        if the browser window is closed, the Eitaa Web session is lost or the
        page crashes, the session is torn down and relaunched with a capped
        backoff until the process itself is stopped (dashboard stop / kill).
        """

        existing = read_bridge_state()
        other_pid = existing.get("pid")
        if other_pid and to_int(other_pid) != os.getpid() and pid_alive(other_pid):
            logger.error("Another bridge instance is already running (pid=%s)", other_pid)
            return 2

        if self.once or not KEEPALIVE:
            return await self._run_session()

        attempt = 0
        while True:
            try:
                # Claim the state pid so a concurrent dashboard spawn does not
                # start a duplicate bridge while we are between sessions.
                self.write_state(force=True, cleared=False)
            except Exception:
                pass
            started = time.time()
            code = await self._run_session()
            runtime = time.time() - started
            if runtime >= 300:
                attempt = 0
            attempt += 1
            delay = min(KEEPALIVE_BACKOFF * attempt, KEEPALIVE_MAX_BACKOFF)
            # A lost/again-missing session (4/5) cannot self-heal without a real
            # re-login; back off more slowly so a headless browser is not churned.
            if code in (4, 5):
                delay = min(max(delay, 30.0), KEEPALIVE_MAX_BACKOFF)
            logger.warning(
                "Bridge session ended (code=%s after %.0fs); recovering in %.0fs "
                "(attempt %d)",
                code,
                runtime,
                delay,
                attempt,
            )
            try:
                self.write_state(
                    force=True,
                    cleared=False,
                    status="recovering",
                    message=(
                        "♻️ اتصال پل موقتاً قطع شد؛ در حال وصل شدن مجدد و باز نگه "
                        f"داشتن پل… (تلاش {attempt})"
                    ),
                )
            except Exception:
                pass
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                return 0

    async def _run_session(self) -> int:
        if not self.secret:
            logger.warning("Webhook secret is empty; forwarding will fail.")

        try:
            from playwright.async_api import async_playwright
        except Exception as exc:
            return self.finish(
                "error",
                "❌ کتابخانه Playwright نصب نیست. با دستور «pip install playwright» نصبش کنید.",
                2,
            )

        import httpx

        self.http = httpx.AsyncClient(
            timeout=httpx.Timeout(HTTP_TIMEOUT, connect=10.0)
        )
        profile = bridge_profile_dir()
        profile.mkdir(parents=True, exist_ok=True)
        browser_path = find_browser()

        self.write_state(
            force=True,
            status="starting",
            message="⏳ در حال باز کردن مرورگر و ایتا وب…",
        )
        logger.info(
            "Starting bridge: mode=%s headed=%s profile=%s browser=%s",
            self.state["mode"],
            self.headed,
            profile,
            browser_path or "(playwright chromium)",
        )

        exit_code = 0
        pw_cm = async_playwright()
        pw = await pw_cm.__aenter__()
        context = None
        try:
            launch_kwargs: Dict[str, Any] = {
                "user_data_dir": str(profile),
                "headless": not self.headed,
                "accept_downloads": False,
                "args": [
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-blink-features=AutomationControlled",
                    "--lang=fa-IR",
                ],
            }
            if self.headed:
                launch_kwargs["viewport"] = None
            else:
                launch_kwargs["viewport"] = {"width": 1366, "height": 900}
            if browser_path:
                launch_kwargs["executable_path"] = browser_path
            try:
                context = await pw.chromium.launch_persistent_context(**launch_kwargs)
            except Exception as exc:
                logger.exception("Browser launch failed")
                exit_code = self.finish(
                    "error",
                    f"❌ اجرای مرورگر ناموفق بود: {_preview(exc, 200)}",
                    2,
                )
                return exit_code

            page = context.pages[0] if context.pages else await context.new_page()
            self.page = page
            try:
                await page.goto(WEB_URL, wait_until="domcontentloaded", timeout=90000)
            except Exception as exc:
                logger.warning("goto(%s) warning: %s", WEB_URL, exc)
            await page.wait_for_timeout(4000)
            try:
                await page.evaluate(JS_INSTALL)
            except Exception as exc:
                logger.warning("install helpers warning: %s", exc)

            # ---- login ---------------------------------------------------
            if self.login_mode:
                self.write_state(
                    force=True,
                    status="browser_open",
                    message=(
                        "🌐 پنجره ایتا وب باز شد. لطفاً در همان پنجره با شماره تلفن و کد تأیید "
                        "وارد شوید؛ پس از ورود، پل خودکار فعال می‌شود."
                    ),
                )
            login_result = await self.wait_for_signed_in(allow_wait=self.login_mode)
            if login_result is None:
                return self.finish(
                    "login_timeout",
                    "⌛ زمان ورود (۱۵ دقیقه) تمام شد. دوباره روی «باز کردن پنجره ورود ایتا وب» بزنید.",
                    3,
                )
            if not login_result.get("signedIn"):
                return self.finish(
                    "not_logged_in",
                    "🔑 هنوز در ایتا وب وارد نشده‌اید. روی «باز کردن پنجره ورود ایتا وب» بزنید و "
                    "یک‌بار با شماره تلفن و کد تأیید وارد شوید.",
                    4,
                )

            self.self_id = str(login_result.get("userId") or "")
            self.state["self"] = {
                "id": self.self_id,
                "name": login_result.get("name") or "",
                "username": login_result.get("username"),
            }
            logger.info(
                "Signed in to Eitaa Web as %s (%s)",
                self.state["self"]["name"],
                self.self_id,
            )
            # Re-evaluate helpers (page may have finished loading after login).
            try:
                await page.evaluate(JS_INSTALL)
            except Exception as exc:
                logger.warning("re-install helpers warning: %s", exc)

            await self.refresh_dialogs(force=True)
            if self.once:
                return self.finish(
                    "signed_in",
                    f"✅ ورود موفق با حساب «{self.state['self']['name']}». گفتگوها: {len(self.state.get('dialogs') or [])}",
                    0,
                )

            self.write_state(
                force=True,
                status="running",
                message="🟢 پل فعال است؛ پیام‌های گروه‌های متصل را دریافت و از حساب شما پاسخ می‌دهد.",
            )

            # ---- main polling loop --------------------------------------
            # Fine-grained scheduler: one tick drives independent lanes so the
            # private-chat pulse/reload runs every second while group polling
            # keeps its own (slower) interval and is not blocked by PV traffic.
            last_session_check = time.time()
            last_fast = 0.0
            last_groups = 0.0
            while True:
                now = time.time()
                pv_on = bool(self.pv_config.get("enabled"))
                try:
                    if now - last_session_check >= SESSION_CHECK_INTERVAL:
                        last_session_check = now
                        st = await self.login_state()
                        if st.get("signedIn"):
                            self._logged_out_streak = 0
                        elif st.get("step") in {
                            "waiting_for_phone",
                            "waiting_for_code",
                            "waiting_for_password",
                        }:
                            self._logged_out_streak += 1
                            if self._logged_out_streak >= 2:
                                await self._handle_session_lost()
                                if not self.login_mode:
                                    return self.finish(
                                        "logged_out",
                                        "🚪 نشست ایتا وب خارج شد. روی «باز کردن پنجره ورود ایتا وب» بزنید و دوباره وارد شوید.",
                                        5,
                                    )
                                # Login window is open: wait for the user to sign in again.
                                relogin = await self.wait_for_signed_in(allow_wait=True)
                                if relogin is None or not relogin.get("signedIn"):
                                    return self.finish(
                                        "login_timeout",
                                        "⌛ زمان ورود مجدد تمام شد؛ دوباره تلاش کنید.",
                                        3,
                                    )
                                self.self_id = str(relogin.get("userId") or self.self_id)
                                self.state["self"] = {
                                    "id": self.self_id,
                                    "name": relogin.get("name") or "",
                                    "username": relogin.get("username"),
                                }
                                try:
                                    await page.evaluate(JS_INSTALL)
                                except Exception:
                                    pass
                                self._logged_out_streak = 0
                                last_session_check = time.time()
                                self.write_state(
                                    force=True,
                                    status="running",
                                    message="🟢 پل فعال است؛ پیام‌های گروه‌های متصل را دریافت و از حساب شما پاسخ می‌دهد.",
                                )

                    # --- fast lane: PV reload + outbox (PV_RELOAD_INTERVAL) ---
                    if now - last_fast >= PV_RELOAD_INTERVAL:
                        last_fast = now
                        await self.ensure_installed()
                        self.reload_files()
                        self.tracker.refresh()
                        pv_on = bool(self.pv_config.get("enabled"))
                        if pv_on:
                            # 1-second "reload": refresh the private dialog list
                            # so newly arrived DMs update top_message instantly.
                            try:
                                await self.refresh_pv_dialogs(force=True)
                            except Exception as exc:
                                logger.debug("refresh_pv_dialogs failed: %s", exc)
                        # Outbox runs as a single background task so a large
                        # download upload can never block the group lane or the
                        # PV pulse (it drains at upload speed on its own).
                        if self._outbox_task is None or self._outbox_task.done():
                            self._outbox_task = asyncio.create_task(
                                self._run_process_outbox()
                            )
                        try:
                            await self.retry_pending_heartbeat_deletes()
                        except Exception as exc:
                            logger.debug("retry_pending_heartbeat_deletes failed: %s", exc)
                        try:
                            await self.retry_pending_replies()
                        except Exception as exc:
                            logger.exception("retry_pending_replies failed")
                            self.add_error(f"تلاش دوباره پاسخ پل: {exc}")
                        # 1-second "pulse": answer user DMs promptly.
                        if pv_on:
                            try:
                                await self.poll_private()
                            except Exception as exc:
                                logger.exception("poll_private failed")
                                pv_state = self.state.setdefault("pv", {})
                                if isinstance(pv_state, dict):
                                    pv_state["last_error"] = _preview(str(exc), 300)
                                self.add_error(f"پیوی‌ها: {exc}")

                    # --- slow lane: groups (POLL_INTERVAL) -------------------
                    # Run the whole group body as one background task so this
                    # tick returns immediately: the group lane can never delay
                    # the next 1-second PV pulse and starve DMs.
                    if now - last_groups >= POLL_INTERVAL:
                        last_groups = now
                        if self._group_lane_task is None or self._group_lane_task.done():
                            self._group_lane_task = asyncio.create_task(
                                self._run_group_lane()
                            )

                    status_message = (
                        "🟢 پل فعال است؛ پیام‌های گروه‌های متصل و پیوی‌های مجاز را "
                        "دریافت و از حساب شما پاسخ می‌دهد."
                        if self.pv_config.get("enabled")
                        else "🟢 پل فعال است؛ پیام‌های گروه‌های متصل را دریافت و از حساب شما پاسخ می‌دهد."
                    )
                    self.write_state(
                        status="running",
                        message=status_message,
                    )
                except Exception as exc:
                    text = str(exc)
                    if page.is_closed() or "closed" in text.lower():
                        logger.info("Browser page/context closed: %s", text)
                        return self.finish(
                            "stopped",
                            "⏹ پنجره مرورگر بسته شد و پل متوقف شد.",
                            0,
                        )
                    logger.exception("Bridge loop error")
                    self.add_error(f"خطای حلقه دریافت: {text}")
                    try:
                        self.write_state(force=True)
                    except Exception:
                        pass
                await asyncio.sleep(TICK_INTERVAL)
        except Exception as exc:
            text = str(exc)
            if "closed" in text.lower():
                return self.finish(
                    "stopped",
                    "⏹ پنجره مرورگر بسته شد و پل متوقف شد.",
                    0,
                )
            logger.exception("Bridge crashed")
            return self.finish("error", f"❌ خطای پل: {_preview(text, 250)}", 1)
        finally:
            # Stop any in-flight PV workers before tearing down the page.
            for _task in list(self._pv_tasks.values()):
                if not _task.done():
                    _task.cancel()
            self._pv_tasks.clear()
            if self._outbox_task is not None and not self._outbox_task.done():
                self._outbox_task.cancel()
            self._outbox_task = None
            if self._group_lane_task is not None and not self._group_lane_task.done():
                self._group_lane_task.cancel()
            self._group_lane_task = None
            for _task in list(self._group_tasks.values()):
                if not _task.done():
                    _task.cancel()
            self._group_tasks.clear()
            try:
                if self.http is not None:
                    await self.http.aclose()
            except Exception:
                pass
            try:
                if context is not None:
                    await context.close()
            except Exception:
                pass
            try:
                await pw_cm.__aexit__(None, None, None)
            except Exception:
                pass
            logger.info("Bridge resources closed (exit_code=%s)", exit_code or 0)

    async def _run_group_lane(self) -> None:
        """Refresh dialogs and poll/heartbeat every bound group.

        Runs as a single background task from the tick so the slow group work
        never blocks the 1-second PV pulse lane.  Inside the lane each bound
        group is dispatched to its **own** task (multi-task) so a slow
        AI/web-search reply for one group can never delay another group's reply;
        a bounded semaphore (GROUP_CONCURRENCY) keeps the browser work sane and a
        per-group guard prevents stacking two polls for the same group.
        """
        await self.refresh_dialogs()
        if self._group_sem is None:
            self._group_sem = asyncio.Semaphore(GROUP_CONCURRENCY)
        for group_id, binding in list(self.group_map.items()):
            existing = self._group_tasks.get(group_id)
            if existing is not None and not existing.done():
                # A previous poll for this group is still running (slow reply);
                # do not stack another one — the next lane pass will pick up any
                # new messages via the cursor.
                continue
            task = asyncio.create_task(self._process_group(group_id, binding))
            self._group_tasks[group_id] = task
            task.add_done_callback(
                lambda finished, gid=group_id: self._on_group_task_done(
                    gid, finished
                )
            )

    def _on_group_task_done(self, group_id: str, task: "asyncio.Task[Any]") -> None:
        if self._group_tasks.get(group_id) is task:
            self._group_tasks.pop(group_id, None)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.warning("Group worker for %s failed: %s", group_id, exc)
            gs = self.state.setdefault("groups", {}).setdefault(group_id, {})
            gs["last_error"] = _preview(str(exc), 300)
            self.add_error(f"گروه {group_id}: {exc}")

    async def _process_group(
        self, group_id: str, binding: Dict[str, Any]
    ) -> None:
        """Poll/heartbeat one bound group in its own task (multi-task lane)."""

        sem = self._group_sem
        if sem is None:
            sem = self._group_sem = asyncio.Semaphore(GROUP_CONCURRENCY)
        async with sem:
            try:
                peer_id = to_int(binding.get("peer_id"))
                if peer_id is not None and peer_id < 0:
                    gstate = self.ensure_group_state(group_id, binding, peer_id)
                    if self._heartbeat_due(group_id):
                        await self.heartbeat_group(
                            group_id, binding, peer_id, gstate
                        )
                await self.poll_group(group_id, binding)
            except Exception as exc:
                logger.exception("poll_group(%s) failed", group_id)
                gs = self.state.setdefault("groups", {}).setdefault(
                    group_id, {}
                )
                gs["last_error"] = _preview(str(exc), 300)
                self.add_error(f"گروه {group_id}: {exc}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Herby Eitaa Web bridge")
    parser.add_argument(
        "--login",
        action="store_true",
        help="Open a visible Chrome window so the user can sign in to Eitaa Web, then keep running.",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Run the poller with a visible browser window (requires saved session).",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run the poller without a visible window (default).",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Check the session and list dialogs, then exit.",
    )
    args = parser.parse_args(argv)

    headed = bool(args.login or args.headed)
    runner = BridgeRunner(login_mode=bool(args.login), headed=headed, once=bool(args.once))
    try:
        return asyncio.run(runner.run())
    except KeyboardInterrupt:
        try:
            runner.write_state(
                force=True,
                cleared=True,
                status="stopped",
                message="⏹ پل با Ctrl+C متوقف شد.",
            )
        except Exception:
            pass
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
