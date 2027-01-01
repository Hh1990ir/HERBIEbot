"""Bridge heartbeat vs. real send (Section 4.2).

No window is opened and no Eitaa call is made: the bridge module is loaded from
source and only the pure helpers / a fake ``js`` are exercised.
"""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

from app.bot.services import eitaa_bridge as bridge_service


def _load_bridge(name: str):
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "eitaa_bridge.py"
    spec = importlib.util.spec_from_file_location(name, script_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _isolate(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("EITAA_BRIDGE_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("EITAA_BRIDGE_MAP_FILE", str(tmp_path / "map.json"))
    monkeypatch.setenv("EITAA_BRIDGE_CURSORS_FILE", str(tmp_path / "cursors.json"))
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_RESULTS_DIR", str(tmp_path / "results"))


def test_heartbeat_refreshes_page_and_never_sends_dot(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    mod = _load_bridge("herby_bridge_hb_send")
    runner = mod.BridgeRunner(login_mode=False, headed=False)
    group_id = "g-hb"
    peer_id = -123456
    binding = {"peer_id": str(peer_id), "title": "گروه", "type": "group"}
    runner.group_map = {group_id: binding}
    gstate = runner.ensure_group_state(group_id, binding, peer_id)
    bridge_service.enqueue_outbox({"kind": "send", "group_id": group_id, "text": "سلام"})
    calls = []

    async def fake_js(expr, arg=None):
        calls.append((expr, arg))
        return {"ok": True, "deleted": []}

    class _FakePage:
        async def reload(self, **kwargs):
            calls.append(("page.reload", kwargs.get("wait_until")))

    runner.page = _FakePage()
    runner.js = fake_js

    async def ensure():
        calls.append(("ensure_installed", None))

    runner.ensure_installed = ensure

    async def scenario():
        res = await runner.heartbeat_group(group_id, binding, peer_id, gstate)
        assert res.get("ok") is True and res.get("refreshed") is True
        assert gstate["heartbeat_ok"] is True

    asyncio.run(scenario())
    # Heartbeat is a page refresh (F5): no dot message is ever sent.
    assert ("page.reload", "domcontentloaded") in calls
    assert mod.JS_HEARTBEAT not in [c[0] for c in calls]
    sent = [o for o in bridge_service.read_outbox_items() if "send" == o.get("kind")]
    assert len(sent) == 1 and sent[0]["text"] == "سلام"


def test_outbox_pending_for_peer_detects_group_item(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    mod = _load_bridge("herby_bridge_hb_pending")
    runner = mod.BridgeRunner(login_mode=False, headed=False)
    group_id = "g2"
    peer_id = -777001
    runner.group_map = {group_id: {"peer_id": str(peer_id), "title": "g", "type": "group"}}
    assert runner._outbox_pending_for_peer(peer_id) is False
    bridge_service.enqueue_outbox({"kind": "send", "group_id": group_id, "text": "x"})
    assert runner._outbox_pending_for_peer(peer_id) is True
    assert runner._outbox_pending_for_peer(-999999) is False
