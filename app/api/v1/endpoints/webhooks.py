"""Webhook endpoints: Telegram (legacy) and Eitaa inbound chatbot bridge."""

from __future__ import annotations

import hmac
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db
from app.bot.instance import bot, dp
from app.bot.services.group_chat import process_group_event
from app.bot.services.private_chat import (
    process_private_event,
    process_private_event_deferred,
)
from app.bot.services.ai import OllamaEngine
from app.core.config import settings
from app.models.group import Group
from app.schemas.chatbot import ChatbotEventRequest

router = APIRouter()


@router.post("/webhook/telegram")
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(None),
):
    if settings.WEBHOOK_SECRET and x_telegram_bot_api_secret_token != settings.WEBHOOK_SECRET:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid secret")
    if dp is None or bot is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Bot not initialized")
    update = await request.json()
    await dp.feed_webhook_update(bot=bot, update=update)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Eitaa inbound chatbot webhook
# ---------------------------------------------------------------------------


def _expected_secret() -> str:
    return settings.EITAA_WEBHOOK_SECRET or settings.DASHBOARD_SECRET


def _check_inbound_secret(provided: Optional[str]) -> None:
    expected = _expected_secret()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Inbound webhook secret is not configured.",
        )
    if not provided or not hmac.compare_digest(str(provided), str(expected)):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook secret.",
        )


async def _resolve_group(db: AsyncSession, ref: Optional[str]) -> Optional[Group]:
    raw = (ref or "").strip()
    if not raw:
        return None

    candidates = [raw]
    compact = raw.replace("-", "")
    if compact != raw:
        candidates.append(compact)

    for candidate in candidates:
        result = await db.execute(select(Group).where(Group.id == candidate))
        group = result.scalar_one_or_none()
        if group is not None:
            return group

    for candidate in candidates + ([raw.lstrip("@")] if raw.startswith("@") else []):
        result = await db.execute(
            select(Group).where(Group.telegram_id == candidate)
        )
        group = result.scalar_one_or_none()
        if group is not None:
            return group
    return None


async def _handle_inbound(
    db: AsyncSession,
    group_ref: Optional[str],
    payload: ChatbotEventRequest,
    *,
    source: str = "webhook",
) -> Dict[str, Any]:
    if payload.private_chat:
        raise HTTPException(
            status_code=400,
            detail="Private-chat payloads must use POST /api/v1/webhook/eitaa/pv.",
        )
    group = await _resolve_group(db, group_ref)
    if group is None:
        raise HTTPException(status_code=404, detail="Group not found")

    # Echoes of the bot's own messages are rejected inside the engine before
    # any validation; letting them through without a user_id avoids pointless
    # bridge retries.
    if not payload.is_bot:
        has_user = bool(payload.user_id) or (
            payload.user is not None
            and bool(payload.user.id or payload.user.user_id)
        )
        if not has_user:
            raise HTTPException(status_code=400, detail="user_id is required")
        if (
            payload.event == "message"
            and not payload.text.strip()
            and (payload.message_type or "text") == "text"
        ):
            raise HTTPException(status_code=400, detail="text is required")

    ollama = OllamaEngine()
    try:
        result = await process_group_event(
            db, group, payload, ollama, source=source
        )
    finally:
        await ollama.close()

    return {
        "ok": True,
        "group_id": group.id,
        "chat_id": group.telegram_id,
        "handled": result.handled,
        "event": result.event,
        "intent": result.intent,
        "reply": result.reply,
        "actions": result.actions or [],
        "sent_to_group": result.sent,
        "send_result": result.send_result or None,
        "detail": result.detail,
    }


@router.get("/webhook/eitaa")
async def eitaa_webhook_info():
    """Small discovery endpoint for the inbound bridge."""

    return {
        "ok": True,
        "platform": "eitaa",
        "inbound": "POST /api/v1/webhook/eitaa/{group_id or chat_id}",
        "private_inbound": "POST /api/v1/webhook/eitaa/pv (private_chat=true, peer_id in payload)",
        "auth": "Header X-Herby-Secret (EITAA_WEBHOOK_SECRET or DASHBOARD_SECRET)",
        "events": ["message", "member_join", "member_leave"],
        "private_events": ["message"],
        "bridge": "Local Eitaa Web bridge (dashboard → group → «پل دریافت واقعی از ایتا وب»): logs in once to web.eitaa.com, reads mapped groups, posts events here, sends Herby's reply as a real reply to the asker's message and executes returned account actions.",
        "private_bridge": (
            "The same local bridge polls allowlisted Eitaa private chats and posts "
            "them to /api/v1/webhook/eitaa/pv; only allowlisted users get replies "
            "(local Ollama AI chat + media downloader), and delivery is "
            "confirmed only by the real bridge outbox result files."
        ),
        "note": (
            "Herby works through the signed-in Eitaa Web account (no Eitaayar API "
            "token). The local Eitaa Web bridge (scripts/eitaa_bridge.py) forwards "
            "group messages here and sends replies/actions back through the same "
            "account; without a bridge, use the dashboard simulator."
        ),
    }


# ---------------------------------------------------------------------------
# Eitaa private chat (PV) inbound webhook
# ---------------------------------------------------------------------------


async def _handle_inbound_private(
    db: AsyncSession,
    payload: ChatbotEventRequest,
    *,
    peer_ref: Optional[str] = None,
) -> Dict[str, Any]:
    """Route one inbound private-chat payload to the allowlist-only PV service."""

    if payload.private_chat is not True:
        raise HTTPException(
            status_code=400,
            detail="private_chat must be true for the private-chat webhook.",
        )
    peer = str(peer_ref or payload.peer_id or payload.user_id or "").strip()
    if not peer:
        raise HTTPException(status_code=400, detail="peer_id is required")
    if not peer.isdigit() or int(peer) <= 0:
        raise HTTPException(status_code=400, detail="peer_id must be a positive numeric id")

    # Answer the bridge quickly even for slow steps (channel-link probes,
    # full channel enumerations, long topic searches, web-search chat): the
    # normal handler runs in an independent task with its own session, returns
    # the same result when it finishes within the wait budget, and otherwise
    # the real reply is delivered through the bridge outbox when ready.  This
    # prevents the bridge's HTTP timeout from dropping a reply that the app
    # already recorded in the dashboard.
    return await process_private_event_deferred(peer, payload)


@router.post("/webhook/eitaa/pv")
async def eitaa_webhook_private_root(
    payload: ChatbotEventRequest,
    x_herby_secret: Optional[str] = Header(None),
    x_dashboard_secret: Optional[str] = Header(None),
    secret: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    _check_inbound_secret(x_herby_secret or x_dashboard_secret or secret)
    return await _handle_inbound_private(db, payload)


@router.post("/webhook/eitaa/pv/{peer_id}")
async def eitaa_webhook_private_peer(
    peer_id: str,
    payload: ChatbotEventRequest,
    x_herby_secret: Optional[str] = Header(None),
    x_dashboard_secret: Optional[str] = Header(None),
    secret: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    _check_inbound_secret(x_herby_secret or x_dashboard_secret or secret)
    return await _handle_inbound_private(db, payload, peer_ref=peer_id)


@router.post("/webhook/eitaa/{group_ref}")
async def eitaa_webhook_group(
    group_ref: str,
    payload: ChatbotEventRequest,
    x_herby_secret: Optional[str] = Header(None),
    x_dashboard_secret: Optional[str] = Header(None),
    secret: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    _check_inbound_secret(x_herby_secret or x_dashboard_secret or secret)
    return await _handle_inbound(db, group_ref, payload)


@router.post("/webhook/eitaa")
async def eitaa_webhook_root(
    payload: ChatbotEventRequest,
    x_herby_secret: Optional[str] = Header(None),
    x_dashboard_secret: Optional[str] = Header(None),
    secret: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    _check_inbound_secret(x_herby_secret or x_dashboard_secret or secret)
    group_ref = payload.group_id or payload.chat_id
    if not group_ref:
        raise HTTPException(
            status_code=400,
            detail="group_id or chat_id is required (in the path or payload).",
        )
    return await _handle_inbound(db, group_ref, payload)
