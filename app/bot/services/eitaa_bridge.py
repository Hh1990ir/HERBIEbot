"""Local Eitaa Web bridge: shared helpers and pure conversion logic.

EitaaYar's public API is send-only, so real in-group replies need a reader.
The bridge (``scripts/eitaa_bridge.py``) drives Eitaa Web (``web.eitaa.com``,
a Telegram Web K fork) in a dedicated Chrome profile that the user signs in to
once, reads mapped groups through the web app's MTProto managers, and forwards
events to Herby's inbound webhook (``/api/v1/webhook/eitaa/{group_id}``).

This module contains everything that does not need a browser so it can be unit
tested and reused by the dashboard endpoints:

* paths and JSON state/mapping files (``data/eitaa_bridge_*.json``, ``logs/``),
* the persistent per-group message cursor and message mapping JSON,
* :class:`SentTracker` (reads ``logs/eitaa_sent.jsonl`` written by
  :mod:`app.bot.services.sent_log`) to recognise echoes of Herby's own messages,
* :func:`convert_web_message` – turns a shaped Eitaa Web message (normal message,
  reply, service action such as join/leave) into one or more webhook payloads,
* process management (:func:`spawn_bridge`, :func:`stop_bridge`, :func:`pid_alive`)
  and :func:`bridge_status_for_group` used by the dashboard.
"""

from __future__ import annotations

import itertools
import json
import os
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque, Dict, Iterable, List, Optional, Tuple

from app.bot.services.sent_log import normalize_text, project_root, sent_log_path

# ---------------------------------------------------------------------------
# Paths (env-overridable for tests / custom deployments)
# ---------------------------------------------------------------------------


def _env_path(name: str, default: Path) -> Path:
    raw = (os.getenv(name) or "").strip()
    return Path(raw) if raw else default


def bridge_state_path() -> Path:
    return _env_path(
        "EITAA_BRIDGE_STATE_FILE",
        project_root() / "logs" / "eitaa_bridge_state.json",
    )


def bridge_map_path() -> Path:
    return _env_path(
        "EITAA_BRIDGE_MAP_FILE",
        project_root() / "data" / "eitaa_bridge_map.json",
    )


def bridge_cursors_path() -> Path:
    return _env_path(
        "EITAA_BRIDGE_CURSORS_FILE",
        project_root() / "data" / "eitaa_bridge_cursors.json",
    )


def bridge_profile_dir() -> Path:
    return _env_path(
        "EITAA_BRIDGE_PROFILE_DIR",
        project_root() / "data" / "eitaa_bridge_profile",
    )


def bridge_outbox_dir() -> Path:
    """Directory where Herby queues outgoing messages/actions for the bridge."""

    return _env_path(
        "EITAA_BRIDGE_OUTBOX_DIR",
        project_root() / "data" / "eitaa_bridge_outbox",
    )


def bridge_outbox_results_dir() -> Path:
    """Directory where the bridge writes results of processed outbox items."""

    return _env_path(
        "EITAA_BRIDGE_OUTBOX_RESULTS_DIR",
        project_root() / "data" / "eitaa_bridge_outbox_results",
    )


def bridge_pv_config_path() -> Path:
    """Local file the bridge reads to know which PV users to poll.

    Written by the dashboard/private-chat service whenever the allowlist or
    master switch changes; the bridge only ever polls explicitly allowlisted
    positive user/peer ids while PV is enabled.
    """

    return _env_path(
        "EITAA_BRIDGE_PV_FILE",
        project_root() / "data" / "eitaa_bridge_pv.json",
    )


def read_bridge_pv_config() -> Dict[str, Any]:
    raw = read_json(bridge_pv_config_path(), {})
    if not isinstance(raw, dict):
        return {"enabled": False, "open_access": False, "users": []}
    users = []
    blocked = []
    for item in raw.get("users") or []:
        if not isinstance(item, dict):
            continue
        uid = str(item.get("user_id") or item.get("peer_id") or "").strip()
        if uid.isdigit() and int(uid) > 0:
            users.append({**item, "user_id": uid, "peer_id": uid})
    for item in raw.get("blocked") or []:
        uid = str(item or "").strip()
        if uid.isdigit() and int(uid) > 0:
            blocked.append(uid)
    return {
        "enabled": bool(raw.get("enabled")),
        "open_access": bool(raw.get("open_access")),
        "users": users,
        "blocked": blocked,
        "updated_at": raw.get("updated_at"),
    }


def bridge_script_path() -> Path:
    return project_root() / "scripts" / "eitaa_bridge.py"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Status labels (dashboard)
# ---------------------------------------------------------------------------

STATUS_LABELS: Dict[str, Tuple[str, str]] = {
    "starting": ("⏳", "در حال راه‌اندازی پل"),
    "loading": ("⏳", "در حال بارگذاری ایتا وب"),
    "browser_open": ("🌐", "پنجره ورود ایتا وب باز است"),
    "waiting_for_phone": ("📱", "ورود شماره تلفن در پنجره کروم"),
    "waiting_for_code": ("🔢", "انتظار برای کد تأیید در پنجره کروم"),
    "waiting_for_password": ("🔑", "انتظار برای رمز دومرحله‌ای در پنجره کروم"),
    "signed_in": ("✅", "ورود موفق به ایتا وب"),
    "running": ("🟢", "فعال — در حال دریافت پیام‌های گروه"),
    "not_logged_in": ("🔑", "وارد ایتا وب نشده‌اید؛ ابتدا ورود را انجام دهید"),
    "login_timeout": ("⌛", "زمان ورود به پایان رسید؛ دوباره تلاش کنید"),
    "logged_out": ("🚪", "نشست ایتا وب خارج شده؛ دوباره وارد شوید"),
    "stopped": ("⏹", "پل متوقف است"),
    "error": ("❌", "خطا در پل"),
}

# Statuses written by the bridge itself right before it exits on purpose.
_FINAL_STATUSES = {"stopped", "error", "not_logged_in", "login_timeout", "logged_out"}


# ---------------------------------------------------------------------------
# JSON helpers / atomic writes
# ---------------------------------------------------------------------------


def read_json(path: Path, default: Any = None) -> Any:
    try:
        if not path.exists():
            return default
        raw = path.read_text(encoding="utf-8")
        if not raw.strip():
            return default
        return json.loads(raw)
    except Exception:
        return default


def write_json(path: Path, data: Any) -> bool:
    """Atomically write JSON (tmp file + replace). Never raises."""

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        for attempt in range(4):
            try:
                os.replace(tmp, path)
                return True
            except PermissionError:
                # On Windows a reader may briefly hold the target file open.
                time.sleep(0.05 * (attempt + 1))
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False
    except Exception:
        return False


def read_bridge_state() -> Dict[str, Any]:
    data = read_json(bridge_state_path(), {})
    return data if isinstance(data, dict) else {}


def write_bridge_state(state: Dict[str, Any]) -> bool:
    return write_json(bridge_state_path(), state)


# ---------------------------------------------------------------------------
# Mapping (Herby group -> Eitaa Web dialog) and cursors
# ---------------------------------------------------------------------------


def read_bridge_map() -> Dict[str, Dict[str, Any]]:
    raw = read_json(bridge_map_path(), {})
    groups = raw.get("groups") if isinstance(raw, dict) else None
    if not isinstance(groups, dict):
        return {}
    return {
        str(k): v for k, v in groups.items() if isinstance(v, dict) and v.get("peer_id")
    }


def _write_bridge_map(groups: Dict[str, Dict[str, Any]]) -> None:
    write_json(bridge_map_path(), {"groups": groups})


def read_cursors() -> Dict[str, str]:
    raw = read_json(bridge_cursors_path(), {})
    if not isinstance(raw, dict):
        return {}
    cursors = raw.get("cursors") if isinstance(raw.get("cursors"), dict) else raw
    return {str(k): str(v) for k, v in cursors.items() if v is not None}


def write_cursors(cursors: Dict[str, str]) -> None:
    write_json(bridge_cursors_path(), {"cursors": {str(k): str(v) for k, v in cursors.items()}})


def remove_group_cursors(group_id: str) -> None:
    cursors = read_cursors()
    prefix = f"{group_id}:"
    kept = {k: v for k, v in cursors.items() if not k.startswith(prefix)}
    if len(kept) != len(cursors):
        write_cursors(kept)


def bind_group(group_id: str, dialog: Dict[str, Any]) -> Dict[str, Any]:
    """Persist ``group_id -> dialog``. Resets cursors when the dialog changes."""

    groups = read_bridge_map()
    old = groups.get(group_id)
    peer_id = str(dialog.get("peer_id") or "").strip()
    if old and str(old.get("peer_id")) != peer_id:
        remove_group_cursors(group_id)
    binding = {
        "peer_id": peer_id,
        "title": dialog.get("title") or (old.get("title") if old else None),
        "username": dialog.get("username"),
        "type": dialog.get("type") or "group",
        "bound_at": _now_iso(),
    }
    groups[group_id] = binding
    _write_bridge_map(groups)
    return binding


def unbind_group(group_id: str) -> bool:
    groups = read_bridge_map()
    existed = group_id in groups
    if existed:
        groups.pop(group_id, None)
        _write_bridge_map(groups)
    remove_group_cursors(group_id)
    return existed


# ---------------------------------------------------------------------------
# Outbox (Herby -> bridge) for proactive sends and account admin actions.
#
# Every item is its own small JSON file so the web server and the detached
# bridge process never have to overwrite a shared file at the same time.
# ---------------------------------------------------------------------------


def _safe_outbox_id(value: Any) -> str:
    raw = "".join(ch for ch in str(value or "") if ch.isalnum() or ch in "-_")
    return raw[:80]


# Monotonic per-process sequence so outbox file names sort in creation order.
# ``read_outbox_items`` sorts by file name, and the bridge drains items in that
# order, so without this two items queued in the same millisecond (e.g. the
# parts of a split long post) could be sent out of order.
_OUTBOX_SEQ = itertools.count(1)


def enqueue_outbox(item: Dict[str, Any]) -> Dict[str, Any]:
    """Queue one send/action item for the Eitaa Web bridge. Never raises."""

    import uuid

    item_id = _safe_outbox_id(item.get("id")) or (
        f"{int(time.time() * 1000):013d}-{next(_OUTBOX_SEQ):08d}-{uuid.uuid4().hex[:6]}"
    )
    payload = dict(item)
    payload["id"] = item_id
    payload.setdefault("created_at", _now_iso())
    directory = bridge_outbox_dir()
    ok = write_json(directory / f"{item_id}.json", payload)
    payload["queued"] = ok
    if not ok:
        payload["error"] = "نوشتن صف ارسال پل ناموفق بود."
    return payload


def enqueue_send(
    group_id: Optional[str],
    text: str,
    *,
    chat_id: Optional[str] = None,
    reply_to_mid: Optional[int] = None,
    kind: str = "send",
) -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "kind": kind,
        "group_id": str(group_id) if group_id else None,
        "chat_id": str(chat_id) if chat_id else None,
        "text": str(text or ""),
    }
    if reply_to_mid is not None:
        item["reply_to_mid"] = int(reply_to_mid)
    return enqueue_outbox(item)


def enqueue_action(
    group_id: Optional[str],
    action: Dict[str, Any],
    *,
    chat_id: Optional[str] = None,
) -> Dict[str, Any]:
    return enqueue_outbox(
        {
            "kind": "action",
            "group_id": str(group_id) if group_id else None,
            "chat_id": str(chat_id) if chat_id else None,
            "action": action,
        }
    )


def enqueue_photo(
    group_id: Optional[str],
    image_b64: str,
    *,
    caption: str = "",
    mime: str = "image/jpeg",
    filename: str = "",
    chat_id: Optional[str] = None,
    reply_to_mid: Optional[int] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> Dict[str, Any]:
    """Queue a generated photo (base64) for the signed-in Eitaa account."""

    item: Dict[str, Any] = {
        "kind": "photo",
        "group_id": str(group_id) if group_id else None,
        "chat_id": str(chat_id) if chat_id else None,
        "caption": str(caption or ""),
        "text": str(caption or ""),
        "image_b64": str(image_b64 or ""),
        "mime": str(mime or "image/jpeg"),
        "filename": str(filename or ""),
    }
    if reply_to_mid is not None:
        item["reply_to_mid"] = int(reply_to_mid)
    if width:
        item["width"] = int(width)
    if height:
        item["height"] = int(height)
    return enqueue_outbox(item)


def enqueue_private_text(
    peer_id: int,
    text: str,
    *,
    reply_to_mid: Optional[int] = None,
) -> Dict[str, Any]:
    """Queue a PV text send to a positive Eitaa user peer id."""

    item: Dict[str, Any] = {
        "kind": "send",
        "pv_user_id": str(int(peer_id)),
        "peer_id": str(int(peer_id)),
        "text": str(text or ""),
    }
    if reply_to_mid is not None:
        item["reply_to_mid"] = int(reply_to_mid)
    return enqueue_outbox(item)


def enqueue_private_photo(
    user_id: str,
    peer_id: str,
    image_b64: str,
    *,
    caption: str = "",
    mime: str = "image/jpeg",
    filename: str = "",
    width: Optional[int] = None,
    height: Optional[int] = None,
    reply_to_mid: Optional[int] = None,
) -> Dict[str, Any]:
    """Queue a generated photo for delivery inside a private chat (PV).

    The item is tagged ``pv:<user_id>`` via ``pv_user_id`` so the bridge routes
    it to the positive user peer (never a group) and scopes its outbox/recent
    entries to the PV dashboard panel.  Delivery is pending until a real bridge
    result file confirms the upload.
    """

    item: Dict[str, Any] = {
        "kind": "photo",
        "group_id": f"pv:{int(peer_id)}",
        "pv_user_id": str(int(peer_id)),
        "peer_id": str(int(peer_id)),
        "caption": str(caption or ""),
        "text": str(caption or ""),
        "image_b64": str(image_b64 or ""),
        "mime": str(mime or "image/jpeg"),
        "filename": str(filename or ""),
    }
    if width:
        item["width"] = int(width)
    if height:
        item["height"] = int(height)
    if reply_to_mid is not None:
        try:
            item["reply_to_mid"] = int(reply_to_mid)
        except (TypeError, ValueError):
            pass
    return enqueue_outbox(item)


def enqueue_private_file(
    user_id: str,
    peer_id: str,
    *,
    media_path: str,
    caption: str = "",
    filename: str = "",
    mime: str = "",
    download_item_id: Optional[str] = None,
    reply_to_mid: Optional[int] = None,
) -> Dict[str, Any]:
    """Queue upload of a downloaded local file to a positive Eitaa user peer.

    ``media_path`` is an absolute path inside ``MEDIA_DIR`` that the bridge
    reads directly (so large videos never travel through the small JSON
    outbox file).  Until a real result file confirms the send the caller must
    report the item as queued/pending only.
    """

    item: Dict[str, Any] = {
        "kind": "file",
        "pv_user_id": str(user_id),
        "peer_id": str(peer_id),
        "media_path": str(media_path or ""),
        "caption": str(caption or ""),
        "text": str(caption or ""),
        "filename": str(filename or "herby-file.bin"),
        "mime": str(mime or "application/octet-stream"),
        "download_item_id": str(download_item_id) if download_item_id else None,
    }
    if reply_to_mid is not None:
        item["reply_to_mid"] = int(reply_to_mid)
    return enqueue_outbox(item)


def enqueue_target_send(
    target_peer_id: int,
    text: str,
    *,
    reply_to_mid: Optional[int] = None,
) -> Dict[str, Any]:
    """Queue a text send to an explicit (usually negative) group/channel peer.

    Used by the PV downloader's destination feature: the user adds the bot to a
    group/channel, the web server resolves its peer id from the live dialog
    list, and the file/header is delivered there.  A negative peer id that is
    not actually a member chat makes the bridge fail honestly.
    """

    item: Dict[str, Any] = {
        "kind": "send",
        "target_peer_id": str(int(target_peer_id)),
        "text": str(text or ""),
    }
    if reply_to_mid is not None:
        item["reply_to_mid"] = int(reply_to_mid)
    return enqueue_outbox(item)


def enqueue_target_file(
    *,
    target_peer_id: int,
    media_path: str,
    caption: str = "",
    filename: str = "",
    mime: str = "",
    download_item_id: Optional[str] = None,
    reply_to_mid: Optional[int] = None,
) -> Dict[str, Any]:
    """Queue upload of a downloaded local file to an explicit group/channel peer."""

    item: Dict[str, Any] = {
        "kind": "file",
        "target_peer_id": str(int(target_peer_id)),
        "media_path": str(media_path or ""),
        "caption": str(caption or ""),
        "text": str(caption or ""),
        "filename": str(filename or "herby-file.bin"),
        "mime": str(mime or "application/octet-stream"),
        "download_item_id": str(download_item_id) if download_item_id else None,
    }
    if reply_to_mid is not None:
        item["reply_to_mid"] = int(reply_to_mid)
    return enqueue_outbox(item)


def read_outbox_items() -> List[Dict[str, Any]]:
    directory = bridge_outbox_dir()
    if not directory.exists():
        return []
    items: List[Dict[str, Any]] = []
    try:
        files = sorted(directory.glob("*.json"), key=lambda p: p.name)
    except Exception:
        return []
    for path in files:
        data = read_json(path, None)
        if not isinstance(data, dict):
            continue
        if not data.get("id"):
            data["id"] = path.stem
        data["_file"] = path.name
        items.append(data)
    return items


def remove_outbox_item(item: Dict[str, Any]) -> None:
    path = bridge_outbox_dir() / str(item.get("_file") or f"{item.get('id')}.json")
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass


def write_outbox_result(result: Dict[str, Any]) -> bool:
    item_id = _safe_outbox_id(result.get("id"))
    if not item_id:
        return False
    payload = dict(result)
    payload["id"] = item_id
    payload.setdefault("finished_at", _now_iso())
    return write_json(bridge_outbox_results_dir() / f"{item_id}.json", payload)


def read_outbox_result(item_id: str) -> Optional[Dict[str, Any]]:
    safe = _safe_outbox_id(item_id)
    if not safe:
        return None
    data = read_json(bridge_outbox_results_dir() / f"{safe}.json", None)
    return data if isinstance(data, dict) else None


def outbox_counts() -> Dict[str, int]:
    pending = len(list(bridge_outbox_dir().glob("*.json"))) if bridge_outbox_dir().exists() else 0
    return {"pending": pending}


# ---------------------------------------------------------------------------
# Process helpers
# ---------------------------------------------------------------------------


def pid_alive(pid: Any) -> bool:
    """Return True when ``pid`` is a live process."""

    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid_int
            )
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return int(code.value) == STILL_ACTIVE
                return False
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid_int, 0)
        return True
    except OSError:
        return False


def spawn_bridge(*, login: bool = False, headed: bool = False) -> Dict[str, Any]:
    """Start the bridge as a detached background process (single instance)."""

    state = read_bridge_state()
    pid = state.get("pid")
    if pid and pid_alive(pid):
        return {"started": False, "already_running": True, "pid": int(pid)}

    script = bridge_script_path()
    if not script.exists():
        raise FileNotFoundError(f"Bridge script not found: {script}")

    root = project_root()
    log_file = root / "logs" / "eitaa_bridge_stderr.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)

    cmd = [sys.executable, "-X", "utf8", str(script)]
    if login:
        cmd.append("--login")
    elif headed:
        cmd.append("--headed")
    else:
        cmd.append("--headless")

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    kwargs: Dict[str, Any] = {
        "cwd": str(root),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    else:
        kwargs["start_new_session"] = True

    with log_file.open("ab") as fh:
        kwargs["stdout"] = fh
        kwargs["stderr"] = fh
        proc = subprocess.Popen(cmd, **kwargs)
    return {"started": True, "already_running": False, "pid": int(proc.pid)}


def stop_bridge(pid: Optional[int] = None, timeout: float = 8.0) -> Dict[str, Any]:
    """Stop the bridge process tree (Python + Chrome) and mark state stopped."""

    state = read_bridge_state()
    target = pid or state.get("pid")
    if not target or not pid_alive(target):
        if state and state.get("pid"):
            state.update(
                {
                    "pid": None,
                    "status": "stopped",
                    "message": "⏹ پل اجرا نیست.",
                    "updated_at": _now_iso(),
                }
            )
            write_bridge_state(state)
        return {"stopped": True, "was_running": False, "alive": False}

    target_int = int(target)
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(target_int), "/T", "/F"],
                capture_output=True,
                timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            pass
    else:
        import signal

        try:
            os.killpg(os.getpgid(target_int), signal.SIGTERM)
        except Exception:
            try:
                os.kill(target_int, signal.SIGTERM)
            except Exception:
                pass

    deadline = time.time() + timeout
    while time.time() < deadline and pid_alive(target_int):
        time.sleep(0.15)
    alive = pid_alive(target_int)
    if not alive:
        latest = read_bridge_state()
        if latest.get("pid") in (None, target_int, str(target_int)):
            latest.update(
                {
                    "pid": None,
                    "status": "stopped",
                    "message": "⏹ پل به دستور شما متوقف شد.",
                    "updated_at": _now_iso(),
                }
            )
            write_bridge_state(latest)
    return {"stopped": not alive, "was_running": True, "alive": alive}


def restart_bridge(*, login: bool = True, headed: bool = True) -> Dict[str, Any]:
    """Stop any running bridge and start a fresh one.

    A bridge already running in headless mode refuses a second instance, so
    "open Eitaa Web / recreate the bridge" from the dashboard must stop the
    old process tree first. Returns honest stop/start details; spawning is
    reported as started only when the real process was created (the browser
    window itself is confirmed later through the bridge state file).
    """

    state = read_bridge_state()
    pid = state.get("pid")
    was_running = bool(pid and pid_alive(pid))
    stop_info = stop_bridge(pid=int(pid) if was_running else None)
    if was_running:
        # Give Chrome a moment to release the persistent profile lock and let
        # the old process tree finish exiting before spawning the new one.
        deadline = time.time() + 4.0
        while time.time() < deadline and pid_alive(pid):
            time.sleep(0.1)
        time.sleep(0.5)
    started = spawn_bridge(login=login, headed=headed)
    return {
        "was_running": was_running,
        "stopped": bool(stop_info.get("stopped", True)),
        "started": bool(started.get("started")),
        "already_running": bool(started.get("already_running")),
        "pid": started.get("pid"),
        "login": bool(login),
        "headed": bool(headed),
        "spawn": started,
        "stop": stop_info,
    }


# ---------------------------------------------------------------------------
# Sent-message tracker (echo / reply-to-bot detection)
# ---------------------------------------------------------------------------


_CHANNEL_MID_OFFSET = 4294967296


def _id_variants(value: Any) -> set[str]:
    """Return comparable id spellings for a web mid / per-channel server id.

    Eitaa Web channel messages use ``4294967296 + server_id`` as their mid,
    while the MTProto API (and the bridge's sent-log) use the plain server id
    (and temporary pending mids look like ``<base>.0001``).
    """

    if value is None:
        return set()
    raw = str(value).strip()
    if not raw:
        return set()
    variants = {raw}
    try:
        num = int(raw)
    except (TypeError, ValueError):
        try:
            num = int(float(raw))
        except (TypeError, ValueError):
            return variants
    if num >= _CHANNEL_MID_OFFSET:
        variants.add(str(num - _CHANNEL_MID_OFFSET))
    else:
        variants.add(str(num + _CHANNEL_MID_OFFSET))
    return variants


def _to_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value == value and abs(value) != float("inf") else None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def to_int(value: Any) -> Optional[int]:
    """Public alias used by the bridge script."""

    return _to_int(value)


@dataclass
class SentEntry:
    at: float
    norm: str
    prefix: str
    message_id: Optional[str] = None
    text_preview: str = ""
    chat_id: str = ""


class SentTracker:
    """Incrementally follows ``logs/eitaa_sent.jsonl``.

    A message is considered a Herby echo when its web message id / server id
    matches a logged Eitaayar message id, or when its normalised text matches a
    recently sent message (exactly, or by a >= 12 char prefix for long texts
    truncated by Eitaa).
    """

    def __init__(
        self,
        path: Optional[Path] = None,
        *,
        ttl: float = 1200.0,
        maxlen: int = 400,
    ) -> None:
        self.path = Path(path) if path is not None else sent_log_path()
        self.ttl = float(ttl)
        self._entries: Deque[SentEntry] = deque(maxlen=maxlen)
        self._offset = 0

    def refresh(self) -> None:
        try:
            if not self.path.exists():
                return
            size = self.path.stat().st_size
            if size < self._offset:
                self._offset = 0
                self._entries.clear()
            if size == self._offset:
                return
            with self.path.open("rb") as fh:
                fh.seek(self._offset)
                chunk = fh.read()
                self._offset = fh.tell()
            for line in chunk.decode("utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                norm = str(obj.get("norm") or "")
                if not norm:
                    continue
                self._entries.append(
                    SentEntry(
                        at=float(obj.get("at") or 0),
                        norm=norm,
                        prefix=str(obj.get("prefix") or norm[:100]),
                        message_id=(
                            str(obj["message_id"])
                            if obj.get("message_id") is not None
                            else None
                        ),
                        text_preview=str(obj.get("text_preview") or ""),
                        chat_id=str(obj.get("chat_id") or ""),
                    )
                )
        except Exception:
            return

    def is_tracked(
        self,
        *,
        mid: Any = None,
        server_id: Any = None,
        text: Any = "",
        now: Optional[float] = None,
    ) -> Optional[SentEntry]:
        cutoff = (now if now is not None else time.time()) - self.ttl
        recent = [e for e in self._entries if e.at >= cutoff]
        if not recent:
            return None

        mid_s = str(mid).strip() if mid not in (None, "") else None
        sid_s = str(server_id).strip() if server_id not in (None, "") else None
        wanted: set[str] = set()
        if mid_s:
            wanted |= _id_variants(mid_s)
        if sid_s:
            wanted |= _id_variants(sid_s)
        if wanted:
            for entry in recent:
                if entry.message_id and wanted & _id_variants(entry.message_id):
                    return entry

        norm = normalize_text(text)
        # Very short texts ("." heartbeats, "سلام") are too ambiguous for
        # text-only echo matching; those are matched by message id instead.
        if len(norm) < 3:
            return None
        for entry in recent:
            if norm == entry.norm and len(entry.norm) >= 3:
                return entry
            if (
                len(norm) >= 12
                and len(entry.prefix) >= 12
                and (norm.startswith(entry.prefix) or entry.norm.startswith(norm))
            ):
                return entry
        return None


# ---------------------------------------------------------------------------
# Eitaa Web message -> Herby webhook payload conversion
# ---------------------------------------------------------------------------

_JOIN_ACTIONS = {
    "messageActionChatAddUser",
    "messageActionChatAddUsers",
    "messageActionChatJoinedByLink",
    "messageActionChatJoined",
    "messageActionChatReturn",
}
_LEAVE_ACTIONS = {
    "messageActionChatDeleteUser",
    "messageActionChatLeave",
    "messageActionChatLeaveYou",
}


@dataclass
class BridgeEvent:
    payloads: List[Dict[str, Any]] = field(default_factory=list)
    kind: str = "message"  # message | member_join | member_leave | bot_echo | skip | service_ignored
    note: str = ""


def _iso_from_unix(value: Any) -> Optional[str]:
    ts = _to_int(value)
    if ts is None or ts <= 0:
        return None
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _clip(value: Any, limit: int) -> str:
    return str(value or "")[:limit]


def _user_fields(
    uid: str, users: Dict[str, Dict[str, Any]], admins: Iterable[str]
) -> Dict[str, Any]:
    info = users.get(str(uid)) or {}
    username = (str(info.get("username") or "").strip().lstrip("@")) or None
    return {
        "user_id": str(uid),
        "first_name": _clip(info.get("first_name"), 120) or None,
        "last_name": _clip(info.get("last_name"), 120) or None,
        "username": _clip(username, 120) if username else None,
        "is_admin": str(uid) in admins,
        "is_eitaa_bot": bool(info.get("is_bot")),
    }


def _display_from_fields(fields: Dict[str, Any]) -> str:
    name = " ".join(
        part for part in (fields.get("first_name"), fields.get("last_name")) if part
    ).strip()
    return name or (f"@{fields['username']}" if fields.get("username") else "") or str(fields.get("user_id") or "عضو")


def convert_web_message(
    raw: Dict[str, Any],
    *,
    self_id: Any,
    users: Optional[Dict[str, Dict[str, Any]]] = None,
    admin_ids: Optional[Iterable[Any]] = None,
    tracker: Optional[SentTracker] = None,
) -> BridgeEvent:
    """Convert one shaped Eitaa Web message into webhook payload(s).

    ``raw`` shape (produced by the bridge's page script)::

        {
          "mid": "…", "id": 123, "date": 1700000000,
          "from_id": "…" | null, "outgoing": false,
          "text": "…", "media": "photo" | null,
          "reply_to_msg_id": "…" | null,
          "reply": {"mid", "id", "from_id", "outgoing", "text", "date"} | null,
          "action": {"_": "messageAction…", "users": [...], "user_id": "…"} | null
        }
    """

    users = users or {}
    admins = {str(item) for item in (admin_ids or [])}
    self_s = str(self_id or "").strip()

    mid = str(raw.get("mid") or raw.get("message_id") or "").strip()
    server_id = raw.get("id")
    date_iso = _iso_from_unix(raw.get("date"))

    from_id_raw = raw.get("from_id")
    outgoing = bool(raw.get("outgoing"))
    if from_id_raw in (None, "") and outgoing and self_s:
        from_id_raw = self_s
    from_id = str(from_id_raw).strip() if from_id_raw not in (None, "") else ""

    text = _clip(raw.get("text"), 4000)
    media_type = str(raw.get("media") or "").strip() or None
    action = raw.get("action") if isinstance(raw.get("action"), dict) else None

    # ---- service actions: join / leave --------------------------------
    if action and action.get("_"):
        act = str(action.get("_"))
        message_id_int = _to_int(mid)

        if act in _JOIN_ACTIONS:
            if act in {"messageActionChatAddUser", "messageActionChatAddUsers"}:
                targets = [
                    str(u).strip()
                    for u in (action.get("users") or [])
                    if str(u).strip()
                ]
            else:
                targets = [from_id] if from_id else []
            targets = [t for t in targets if t and t != self_s]
            if not targets:
                return BridgeEvent(
                    kind="service_ignored",
                    note=f"{act}: عضو قابل اعلام نبود (یا خود حساب پل بود).",
                )
            payloads: List[Dict[str, Any]] = []
            for uid in targets:
                fields = _user_fields(uid, users, admins)
                payload: Dict[str, Any] = {
                    "event": "member_join",
                    "user_id": fields["user_id"],
                    "first_name": fields["first_name"],
                    "last_name": fields["last_name"],
                    "username": fields["username"],
                    "is_admin": fields["is_admin"],
                    "message_id": message_id_int,
                    "send_to_group": False,
                    "bridge": True,
                    "save_stats": False,
                    "is_bot": False,
                }
                if date_iso:
                    payload["date"] = date_iso
                payloads.append(payload)
            return BridgeEvent(payloads=payloads, kind="member_join", note=act)

        if act in _LEAVE_ACTIONS:
            if act == "messageActionChatDeleteUser":
                uid_raw = action.get("user_id") or action.get("userId")
                targets = [str(uid_raw).strip()] if uid_raw not in (None, "") else []
            elif act == "messageActionChatLeaveYou":
                targets = [self_s] if self_s else ([] if not from_id else [from_id])
            else:
                targets = [from_id] if from_id else []
            targets = [t for t in targets if t and t != self_s]
            if not targets:
                return BridgeEvent(
                    kind="service_ignored",
                    note=f"{act}: عضو قابل اعلام نبود (یا خود حساب پل بود).",
                )
            payloads = []
            for uid in targets:
                fields = _user_fields(uid, users, admins)
                payload = {
                    "event": "member_leave",
                    "user_id": fields["user_id"],
                    "first_name": fields["first_name"],
                    "last_name": fields["last_name"],
                    "username": fields["username"],
                    "is_admin": fields["is_admin"],
                    "message_id": message_id_int,
                    "send_to_group": False,
                    "bridge": True,
                    "save_stats": False,
                    "is_bot": False,
                }
                if date_iso:
                    payload["date"] = date_iso
                payloads.append(payload)
            return BridgeEvent(payloads=payloads, kind="member_leave", note=act)

        return BridgeEvent(kind="service_ignored", note=f"action:{act}")

    # ---- echo of Herby's own message ----------------------------------
    # The bridge runs inside the signed-in account, so every message sent by
    # that account (replies, heartbeats, outbox sends) is outgoing.  These must
    # never trigger another reply, otherwise Herby would answer itself forever.
    if outgoing or (self_s and from_id == self_s):
        return BridgeEvent(
            kind="bot_echo",
            note=f"mid={mid} ارسالِ خود حساب پل بود (outgoing).",
        )

    if tracker is not None:
        echo = tracker.is_tracked(mid=mid, server_id=server_id, text=text)
        if echo is not None:
            return BridgeEvent(
                kind="bot_echo",
                note=f"mid={mid} echo_of={echo.text_preview[:60]!r}",
            )

    if not text.strip() and not media_type:
        return BridgeEvent(kind="skip", note="پیام بدون متن و بدون رسانه (خالی)")

    if not from_id:
        return BridgeEvent(kind="skip", note="فرستنده پیام مشخص نیست")

    fields = _user_fields(from_id, users, admins)

    # ---- quoted message (reply) ---------------------------------------
    reply_to: Optional[Dict[str, Any]] = None
    quoted = raw.get("reply") if isinstance(raw.get("reply"), dict) else None
    if quoted:
        q_from_raw = quoted.get("from_id")
        if q_from_raw in (None, "") and quoted.get("outgoing") and self_s:
            q_from_raw = self_s
        q_from = str(q_from_raw).strip() if q_from_raw not in (None, "") else None
        q_mid = quoted.get("mid")
        q_sid = quoted.get("id")
        q_text = _clip(quoted.get("text"), 4000)
        q_tracked = (
            tracker.is_tracked(mid=q_mid, server_id=q_sid, text=q_text)
            if tracker is not None
            else None
        )
        # Replies to a message sent by the bridge account itself (even a
        # heartbeat that was already deleted) are replies to Herby.
        q_is_bot = (
            q_tracked is not None
            or bool(quoted.get("outgoing"))
            or bool(self_s and q_from == self_s)
        )
        q_message_id = _to_int(q_mid)
        if q_message_id is None:
            q_message_id = _to_int(q_sid)
        reply_to = {
            "message_id": q_message_id,
            "text": q_text or None,
            "from_bot": q_is_bot,
            "is_bot": q_is_bot,
            "user_id": None if q_is_bot else q_from,
        }
    else:
        reply_id = _to_int(raw.get("reply_to_msg_id"))
        if reply_id is not None:
            # The quoted message itself may be unavailable (cold cache, deleted
            # heartbeat dot, ...).  The sent-log still knows every message Herby
            # sent, so a reply targeting one of those ids is a reply to Herby.
            rid_tracked = (
                tracker.is_tracked(mid=reply_id, server_id=reply_id)
                if tracker is not None
                else None
            )
            reply_to = {
                "message_id": reply_id,
                "from_bot": rid_tracked is not None,
                "is_bot": rid_tracked is not None,
            }

    media_meta: Dict[str, Any] = {}
    raw_media = raw.get("media_meta") if isinstance(raw.get("media_meta"), dict) else {}
    for key in (
        "kind", "mime", "mime_type", "filename", "file_name", "size", "width",
        "height", "duration", "doc_id", "media_key",
    ):
        if raw_media.get(key) is not None:
            media_meta[key] = raw_media.get(key)
    if not media_meta and media_type:
        media_meta = {"kind": media_type}
    payload = {
        "event": "message",
        "text": text,
        "message_id": _to_int(mid),
        "message_type": media_type or "text",
        "user_id": fields["user_id"],
        "first_name": fields["first_name"],
        "last_name": fields["last_name"],
        "username": fields["username"],
        "is_admin": fields["is_admin"],
        "is_bot": bool(fields["is_eitaa_bot"]),
        "send_to_group": False,
        "bridge": True,
        "save_stats": True,
    }
    if media_meta:
        payload["media"] = media_meta
        payload["media_meta"] = media_meta
    if reply_to is not None:
        payload["reply_to"] = {k: v for k, v in reply_to.items() if v is not None}
        # from_bot/is_bot must stay explicit booleans for the engine.
        payload["reply_to"]["from_bot"] = bool(reply_to.get("from_bot"))
        payload["reply_to"]["is_bot"] = bool(reply_to.get("is_bot"))
    if date_iso:
        payload["date"] = date_iso
    return BridgeEvent(payloads=[payload], kind="message", note="")


def convert_private_message(
    raw: Dict[str, Any],
    *,
    self_id: Any,
    peer_id: Any,
    contact: Optional[Dict[str, Any]] = None,
    users: Optional[Dict[str, Dict[str, Any]]] = None,
) -> BridgeEvent:
    """Convert one shaped positive-peer PV message into a webhook payload.

    Unlike group conversion, captionless media is kept (the PV service returns
    an honest unsupported/analysis response) and outgoing messages are always
    treated as echoes so Herby can never answer itself in a private chat.
    """

    users = users or {}
    contact = contact or {}
    self_s = str(self_id or "").strip()
    peer_s = str(peer_id or raw.get("peer_id") or "").strip()
    if not peer_s.isdigit() or int(peer_s) <= 0:
        return BridgeEvent(kind="skip", note="شناسه پیوی نامعتبر است.")
    mid = str(raw.get("mid") or raw.get("message_id") or "").strip()
    server_id = _to_int(raw.get("id"))
    date_iso = _iso_from_unix(raw.get("date"))
    from_id_raw = raw.get("from_id")
    outgoing = bool(raw.get("outgoing"))
    if from_id_raw in (None, "") and outgoing and self_s:
        from_id_raw = self_s
    from_id = str(from_id_raw).strip() if from_id_raw not in (None, "") else ""
    if outgoing or (self_s and from_id == self_s):
        return BridgeEvent(kind="bot_echo", note=f"mid={mid} پیام ارسالی خود حساب پل در پیوی بود.")
    if action := (raw.get("action") if isinstance(raw.get("action"), dict) else None):
        if action.get("_"):
            return BridgeEvent(kind="service_ignored", note=f"action:{action.get('_')}")
    if not from_id:
        return BridgeEvent(kind="skip", note="فرستنده پیام پیوی مشخص نیست")
    if from_id != peer_s:
        return BridgeEvent(
            kind="skip",
            note=f"فرستنده {from_id} با کاربر مجاز پیوی {peer_s} یکسان نیست.",
        )
    text = _clip(raw.get("text"), 4000)
    media_type = str(raw.get("media") or "").strip() or None
    if not text.strip() and not media_type:
        return BridgeEvent(kind="skip", note="پیام پیوی خالی بود")
    fields = _user_fields(from_id, users, {"__none__"})
    # Contact metadata saved in the dashboard allowlist can fill gaps.
    if not fields.get("first_name") and not fields.get("last_name"):
        fields["first_name"] = contact.get("first_name") or None
        fields["last_name"] = contact.get("last_name") or None
    if not fields.get("username"):
        fields["username"] = contact.get("username") or None
    media_meta: Dict[str, Any] = {}
    raw_media = raw.get("media_meta") if isinstance(raw.get("media_meta"), dict) else {}
    for key in (
        "kind", "mime", "mime_type", "filename", "file_name", "size", "width",
        "height", "duration", "doc_id", "media_key",
    ):
        if raw_media.get(key) is not None:
            media_meta[key] = raw_media.get(key)
    if not media_meta and media_type:
        media_meta = {"kind": media_type}
    payload: Dict[str, Any] = {
        "event": "message",
        "private_chat": True,
        "peer_id": peer_s,
        "bridge_mid": mid or None,
        "text": text,
        "message_id": server_id if server_id is not None else (_to_int(mid) or None),
        "message_type": media_type or "text",
        "user_id": fields["user_id"],
        "first_name": fields["first_name"],
        "last_name": fields["last_name"],
        "username": fields["username"],
        "is_admin": False,
        "is_bot": False,
        "send_to_group": False,
        "save_stats": False,
        "bridge": True,
        "media": media_meta,
    }
    reply_raw = raw.get("reply") if isinstance(raw.get("reply"), dict) else None
    q_text = _clip(reply_raw.get("text"), 4000) if reply_raw else ""
    if reply_raw:
        payload["reply_to"] = {
            "message_id": _to_int(reply_raw.get("mid") or reply_raw.get("id")),
            "text": q_text or None,
            "from_bot": bool(reply_raw.get("outgoing")),
            "is_bot": bool(reply_raw.get("outgoing")),
        }
    if date_iso:
        payload["date"] = date_iso
    return BridgeEvent(payloads=[payload], kind="message", note="")


def describe_payload(payload: Dict[str, Any]) -> str:
    """Short Persian text for the bridge's recent-events list."""

    event = payload.get("event")
    name = " ".join(
        part
        for part in (payload.get("first_name"), payload.get("last_name"))
        if part
    ).strip()
    if payload.get("username"):
        name = f"{name} (@{payload.get('username')})".strip()
    name = name or str(payload.get("user_id") or "عضو")
    if event == "member_join":
        return f"ورود عضو: {name}"
    if event == "member_leave":
        return f"خروج عضو: {name}"
    text = str(payload.get("text") or "").replace("\n", " ").strip()
    return f"{name}: {text[:160]}"


# ---------------------------------------------------------------------------
# Dashboard status summary
# ---------------------------------------------------------------------------


def bridge_status_for_private_chat() -> Dict[str, Any]:
    """Bridge status/details relevant to the PV dashboard panel.

    ``running``/``status`` reflect the real bridge state file + live PID;
    ``pv_dialogs`` are only discovered private dialogs from the signed-in
    session; ``pv`` contains last poll info per allowlisted user.  Nothing here
    claims a PV message was delivered unless the bridge reports it.
    """

    state = read_bridge_state()
    pid = state.get("pid")
    alive = bool(pid) and pid_alive(pid)
    raw_status = str(state.get("status") or ("running" if alive else "stopped"))
    status = raw_status if alive or raw_status in _FINAL_STATUSES else "stopped"
    emoji, label = STATUS_LABELS.get(status, ("❔", status))
    return {
        "running": alive,
        "pid": int(pid) if alive and pid else None,
        "status": status,
        "status_emoji": emoji,
        "status_label": label,
        "message": str(state.get("message") or ""),
        "updated_at": state.get("updated_at"),
        "self": state.get("self") if isinstance(state.get("self"), dict) else None,
        "logged_in": bool(isinstance(state.get("self"), dict) and state["self"].get("id")),
        "pv_enabled_in_bridge": bool(state.get("pv_enabled")),
        "pv": state.get("pv") if isinstance(state.get("pv"), dict) else {},
        "pv_dialogs": [
            d for d in (state.get("pv_dialogs") or []) if isinstance(d, dict)
        ][:200],
        "pv_dialogs_updated_at": state.get("pv_dialogs_updated_at"),
        "outbox": outbox_counts(),
        "recent": [
            item
            for item in (state.get("recent") or [])
            if isinstance(item, dict) and str(item.get("group_id") or "").startswith("pv:")
        ][:25],
        "errors": (state.get("errors") or [])[:10],
    }


def bridge_status_for_group(group_id: Any) -> Dict[str, Any]:
    """Summarise bridge state for the dashboard bridge card of one group."""

    gid = str(group_id)
    state = read_bridge_state()
    pid = state.get("pid")
    alive = bool(pid) and pid_alive(pid)

    raw_status = str(state.get("status") or ("running" if alive else "stopped"))
    status = raw_status
    if not alive and status not in _FINAL_STATUSES:
        status = "stopped"
    emoji, label = STATUS_LABELS.get(status, ("❔", status))
    message = str(state.get("message") or "")
    if not alive and status == "stopped" and (
        not message or raw_status not in _FINAL_STATUSES
    ):
        message = "⏹ پل اجرا نیست. برای شروع روی «🔑 باز کردن پنجره ورود ایتا وب» یا «▶️ شروع دریافت در پس‌زمینه» بزنید."

    mapping = read_bridge_map().get(gid)
    dialogs = [d for d in (state.get("dialogs") or []) if isinstance(d, dict)]
    groups_state = state.get("groups") if isinstance(state.get("groups"), dict) else {}
    group_state = groups_state.get(gid) if isinstance(groups_state.get(gid), dict) else {}

    bound_dialog = None
    if mapping:
        for dialog in dialogs:
            if str(dialog.get("peer_id")) == str(mapping.get("peer_id")):
                bound_dialog = dialog
                break

    recent = [
        item
        for item in (state.get("recent") or [])
        if isinstance(item, dict) and item.get("group_id") in (None, gid)
    ][:25]

    self_info = state.get("self") if isinstance(state.get("self"), dict) else None

    return {
        "running": alive,
        "pid": int(pid) if alive and pid else None,
        "mode": state.get("mode"),
        "headless": bool(state.get("headless", True)),
        "status": status,
        "status_emoji": emoji,
        "status_label": label,
        "message": message,
        "updated_at": state.get("updated_at"),
        "started_at": state.get("started_at"),
        "self": self_info,
        "logged_in": bool(self_info and self_info.get("id")),
        "dialogs": dialogs,
        "dialogs_updated_at": state.get("dialogs_updated_at"),
        "binding": mapping,
        "bound_dialog": bound_dialog,
        "group": group_state,
        "heartbeat_interval": state.get("heartbeat_interval"),
        "outbox": outbox_counts(),
        "recent": recent,
        "errors": (state.get("errors") or [])[:10],
    }
