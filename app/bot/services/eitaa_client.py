"""Outbox-backed messaging client replacing the retired Eitaayar HTTP API.

Herby no longer talks to ``eitaayar.ir``.  All outgoing group/channel messages
(proactive notifications, broadcasts, dashboard tests, welcome tests and
chatbot replies for non-bridge callers) are written to the file-based outbox
of the local Eitaa Web bridge (``data/eitaa_bridge_outbox``).  The bridge sends
them through the user's normal signed-in Eitaa Web account.

The class name and method signatures are kept so existing callers and tests
continue to work.  ``_prepare_text`` still produces the bold HTML used by the
dashboard/legacy formatting tests.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import select

from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services.formatting import strip_markdown, to_eitaa_html
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.group import Group

logger = logging.getLogger("herby.eitaa")

_QUEUED_DESCRIPTION = "پیام در صف ارسال پل ایتا وب قرار گرفت."


class EitaaClient:
    """Queue messages for the signed-in Eitaa Web account (no HTTP API)."""

    def __init__(self) -> None:
        # Kept for backwards compatibility with callers that log the target.
        self.base_url = ""
        self.token = ""
        self._client = None

    async def _resolve_group_id(self, chat_id: str) -> Optional[str]:
        """Find Herby's group id for a ``telegram_id``/username/group id."""

        ref = str(chat_id or "").strip()
        if not ref:
            return None
        try:
            async with AsyncSessionLocal() as session:
                for candidate in (ref, ref.lstrip("@")):
                    if not candidate:
                        continue
                    result = await session.execute(
                        select(Group).where(Group.telegram_id == candidate)
                    )
                    group = result.scalars().first()
                    if group is not None:
                        return str(group.id)
                try:
                    group = await session.get(Group, ref)
                except Exception:
                    group = None
                if group is not None:
                    return str(group.id)
        except Exception as exc:  # pragma: no cover - DB guard
            logger.debug("Group lookup for outbox failed (%s): %s", chat_id, exc)
        return None

    async def get_me(self) -> Dict[str, Any]:
        """Report the signed-in Eitaa Web account from the bridge state."""

        state = bridge_service.read_bridge_state()
        self_info = state.get("self") if isinstance(state.get("self"), dict) else None
        if self_info:
            return {"ok": True, "via": "eitaa_web_bridge", "result": self_info}
        return {
            "ok": False,
            "via": "eitaa_web_bridge",
            "description": "حساب ایتا وب هنوز در پل وارد نشده است.",
        }

    @staticmethod
    def _prepare_text(
        text: str, bold: Optional[bool] = None
    ) -> tuple[str, Optional[str]]:
        """Return ``(text, parse_mode)`` with bold HTML formatting applied."""

        mode = (settings.EITAA_PARSE_MODE or "").strip()
        use_bold = settings.EITAA_BOLD if bold is None else bold
        if mode.lower() == "html":
            return to_eitaa_html(text, bold=use_bold), "html"
        return text, (mode or None)

    async def send_message(
        self,
        chat_id: str,
        text: str,
        *,
        title: Optional[str] = None,
        pin: bool = False,
        disable_notification: bool = False,
        reply_to_message_id: Optional[int] = None,
        bold: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Queue a text message for the Eitaa Web bridge."""

        plain = strip_markdown(str(text or ""))
        if not plain.strip():
            plain = str(text or "")
        group_id = await self._resolve_group_id(chat_id)
        item = bridge_service.enqueue_send(
            group_id,
            plain,
            chat_id=str(chat_id or ""),
            reply_to_mid=reply_to_message_id,
        )
        queued = bool(item.get("queued"))
        result: Dict[str, Any] = {
            "ok": queued,
            "queued": queued,
            "outbox_id": item.get("id"),
            "via": "eitaa_web_bridge",
            "chat_id": str(chat_id or ""),
            "group_id": group_id,
        }
        if queued:
            result["description"] = _QUEUED_DESCRIPTION
        else:
            result["description"] = (
                item.get("error") or "نوشتن پیام در صف ارسال پل ناموفق بود."
            )
        return result

    async def send_file(
        self,
        chat_id: str,
        file_path: str,
        caption: Optional[str] = None,
        *,
        title: Optional[str] = None,
        bold: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """File uploads are not part of the retired Eitaayar API path."""

        logger.info("send_file called for %s but file sending uses no HTTP API", chat_id)
        return {
            "ok": False,
            "via": "eitaa_web_bridge",
            "description": (
                "ارسال فایل از طریق پل ایتا وب هنوز پشتیبانی نمی‌شود؛ "
                "فایل را مستقیم در ایتا بفرستید."
            ),
        }

    async def broadcast_to_groups(
        self, group_ids: List[str], text: str
    ) -> Dict[str, Any]:
        """Queue a message to multiple groups. Returns a summary dict."""

        results: Dict[str, Any] = {"sent": [], "failed": []}
        for gid in group_ids:
            try:
                res = await self.send_message(gid, text)
                if res.get("ok"):
                    results["sent"].append(gid)
                else:
                    results["failed"].append(
                        {
                            "id": gid,
                            "description": res.get("description")
                            or res.get("error")
                            or "unknown error",
                        }
                    )
            except Exception as exc:  # pragma: no cover - filesystem guard
                results["failed"].append({"id": gid, "description": str(exc)})
            if settings.BROADCAST_DELAY_SECONDS:
                await asyncio.sleep(settings.BROADCAST_DELAY_SECONDS)
        return results

    async def close(self) -> None:
        return None
