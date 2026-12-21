"""Dashboard HTML pages and JSON API for Herby (Eitaa + Ollama)."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import COOKIE_NAME, get_db, verify_dashboard_secret
from app.bot.handlers.natural import HELP_SECTIONS, HELP_TEXT
from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services.group_chat import (
    CHATBOT_DEFAULTS,
    TRIGGER_LABELS,
    chatbot_config,
    process_group_event,
    recent_events,
)
from app.bot.services.ai_provider import AIGateway
from app.bot.services.herby_agent import load_history, save_history
from app.bot.services.herby_commands import handle_text_command
from app.bot.services.locks import (
    LOCK_DEFINITIONS,
    LOCK_KEYS,
    apply_group_lock_state,
    group_profile_from_locks,
    lock_meta,
)
from app.bot.services.welcome import (
    DEFAULT_GOODBYE_TEMPLATE,
    DEFAULT_WELCOME_TEMPLATE,
    WELCOME_TAGS,
    goodbye_enabled,
    goodbye_template,
    preview_welcome,
    welcome_template,
)
from app.core.config import settings
from app.models.ai import AIConversation
from app.models.command import AutoReply, CustomCommand
from app.models.group import Group, GroupConfig
from app.models.invite import InviteLink
from app.models.member import Member
from app.models.message import DeletedMessage, MessageStat
from app.models.moderation import Ban, ModerationLog, Restriction
from app.models.stats import GroupStat
from app.models.wordfilter import WordFilter
from app.schemas.base import MessageResponse
from app.schemas.chatbot import (
    BridgeBindRequest,
    BridgeStartRequest,
    ChatbotConfigUpdate,
    ChatbotEventRequest,
    ChatbotSimulateRequest,
    InboundReplyTo,
)
from app.schemas.dashboard import (
    BroadcastRequest,
    ChatRequest,
    ChatResponse,
    GroupCreateRequest,
    TestSendRequest,
    WelcomePreviewRequest,
    WelcomeSendRequest,
)
from app.schemas.group import (
    GroupConfigRead,
    GroupConfigUpdate,
    GroupRead,
    GroupUpdate,
    LockToggle,
)
from app.schemas.wordfilter import WordFilterCreate, WordFilterRead

router = APIRouter()
templates = Jinja2Templates(directory="app/templates/dashboard")
COOKIE_MAX_AGE = 60 * 60 * 24 * 30


def _valid_secret(value: Optional[str]) -> bool:
    return bool(value) and bool(settings.DASHBOARD_SECRET) and value == settings.DASHBOARD_SECRET


def _is_authenticated(request: Request) -> bool:
    return _valid_secret(request.cookies.get(COOKIE_NAME))


def _set_auth_cookie(response, secret: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        secret,
        max_age=COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
    )


def _login_page(request: Request, error: Optional[str] = None, status_code: int = 200):
    return templates.TemplateResponse(
        request,
        "login.html",
        {"error": error, "title": "ورود به هربی"},
        status_code=status_code,
    )


_BRIDGE_QUEUED_HINT = (
    "اگر پل ایتا وب فعال نیست، از کارت «پل دریافت واقعی از ایتا وب» در صفحهٔ گروه "
    "آن را شروع کنید و گفتگوی گروه را به هربی متصل کنید تا پیام‌ها از حساب ایتای "
    "شما ارسال شوند."
)


def _queue_group_send(group: Group, text: str) -> Dict[str, Any]:
    """Queue a message for the signed-in Eitaa Web account (outbox)."""

    item = bridge_service.enqueue_send(
        group.id, text, chat_id=group.telegram_id or None
    )
    queued = bool(item.get("queued"))
    result: Dict[str, Any] = {
        "ok": queued,
        "queued": queued,
        "outbox_id": item.get("id"),
        "via": "eitaa_web_bridge",
        "description": (
            "پیام در صف ارسال پل ایتا وب قرار گرفت."
            if queued
            else (item.get("error") or "نوشتن پیام در صف ارسال پل ناموفق بود.")
        ),
    }
    return result


def _queue_group_action(group: Group, action: Dict[str, Any]) -> Dict[str, Any]:
    """Queue a native account action (sync_locks, ban, …) for the bridge."""

    item = bridge_service.enqueue_action(
        group.id, action, chat_id=group.telegram_id or None
    )
    queued = bool(item.get("queued"))
    return {
        "ok": queued,
        "queued": queued,
        "outbox_id": item.get("id"),
        "action": action.get("action"),
        "error": None if queued else (item.get("error") or "صف ارسال پل ناموفق بود."),
    }


# ---------------------------------------------------------------------------
# HTML pages
# ---------------------------------------------------------------------------


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard_home(
    request: Request,
    secret: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    if secret and _valid_secret(secret):
        response = RedirectResponse("/dashboard", status_code=303)
        _set_auth_cookie(response, secret)
        return response

    if not _is_authenticated(request):
        return _login_page(request)

    result = await db.execute(select(Group).order_by(Group.created_at.desc()))
    groups = result.scalars().all()
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "title": "داشبورد هربی",
            "groups": groups,
            "ollama_model": settings.OLLAMA_MODEL,
            "help_sections": HELP_SECTIONS,
        },
    )


@router.post("/dashboard/login")
async def dashboard_login(request: Request, secret: str = Form(...)):
    if _valid_secret(secret):
        response = RedirectResponse("/dashboard", status_code=303)
        _set_auth_cookie(response, secret)
        return response
    return _login_page(request, error="رمز داشبورد اشتباه است.", status_code=401)


@router.get("/dashboard/logout")
async def dashboard_logout():
    response = RedirectResponse("/dashboard", status_code=303)
    response.delete_cookie(COOKIE_NAME)
    return response


@router.get("/dashboard/groups/{group_id}", response_class=HTMLResponse)
async def dashboard_group(
    request: Request,
    group_id: str,
    db: AsyncSession = Depends(get_db),
):
    if not _is_authenticated(request):
        return RedirectResponse("/dashboard", status_code=303)

    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")

    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group_id))
    ).scalar_one_or_none()
    filters = (
        await db.execute(
            select(WordFilter)
            .where(WordFilter.group_id == group_id)
            .order_by(WordFilter.created_at.desc())
        )
    ).scalars().all()

    welcome_cfg = (config.welcome if config and config.welcome else {}) or {}
    welcome_text = (welcome_cfg.get("text") or "").strip() or DEFAULT_WELCOME_TEMPLATE
    goodbye_cfg = (config.goodbye if config and config.goodbye else {}) or {}
    goodbye_text = (goodbye_cfg.get("text") or "").strip() or DEFAULT_GOODBYE_TEMPLATE
    bridge_initial = bridge_service.bridge_status_for_group(group.id)
    lock_definitions = [
        {"key": item["key"], "label": item["label"], "emoji": item["emoji"]}
        for item in LOCK_DEFINITIONS
    ]
    chatbot = chatbot_config(config)
    base_url = str(request.base_url).rstrip("/")
    chatbot_sample_json = json.dumps(
        {
            "event": "message",
            "text": "هربی سلام، امروز چه خبر؟",
            "message_id": 12345,
            "user_id": "1001",
            "first_name": "علی",
            "username": "ali",
            "is_admin": False,
            "reply_to": {
                "text": "سلام! من هربی هستم؛ چطور کمکت کنم؟",
                "from_bot": True,
                "message_id": 12344,
            },
            "send_to_group": True,
            "save_stats": True,
        },
        ensure_ascii=False,
        indent=2,
    )

    webhook_url = f"{base_url}/api/v1/webhook/eitaa/{group_id}"
    secret_var = (
        "EITAA_WEBHOOK_SECRET"
        if settings.EITAA_WEBHOOK_SECRET
        else "DASHBOARD_SECRET"
    )
    curl_payload = json.dumps(
        {
            "event": "message",
            "text": "هربی سلام، امروز چه خبر؟",
            "message_id": 12345,
            "user_id": "1001",
            "first_name": "علی",
            "username": "ali",
            "is_admin": False,
            "reply_to": {
                "text": "سلام! من هربی هستم؛ چطور کمکت کنم؟",
                "from_bot": True,
                "message_id": 12344,
            },
            "send_to_group": True,
            "save_stats": True,
        },
        ensure_ascii=False,
    )
    chatbot_curl_example = (
        f'curl -X POST "{webhook_url}" ^\n'
        '  -H "Content-Type: application/json" ^\n'
        f'  -H "X-Herby-Secret: <مقدار {secret_var}>" ^\n'
        f"  -d '{curl_payload}'"
    )

    return templates.TemplateResponse(
        request,
        "group.html",
        {
            "title": f"مدیریت گروه {group.title}",
            "group": group,
            "config": config,
            "filters": filters,
            "group_id": group_id,
            "ollama_model": settings.OLLAMA_MODEL,
            "lock_definitions": lock_definitions,
            "welcome_text": welcome_text,
            "default_welcome": DEFAULT_WELCOME_TEMPLATE,
            "welcome_enabled_flag": bool(welcome_cfg.get("enabled", True)),
            "goodbye_text": goodbye_text,
            "default_goodbye": DEFAULT_GOODBYE_TEMPLATE,
            "goodbye_enabled_flag": goodbye_enabled(config),
            "welcome_tags": WELCOME_TAGS,
            "bridge_initial": bridge_initial,
            "chatbot": chatbot,
            "chatbot_trigger_labels": TRIGGER_LABELS,
            "chatbot_webhook_url": webhook_url,
            "chatbot_sample_json": chatbot_sample_json,
            "chatbot_curl_example": chatbot_curl_example,
            "chatbot_events": recent_events(group.id),
            "chatbot_secret_var": secret_var,
        },
    )


# ---------------------------------------------------------------------------
# Groups API
# ---------------------------------------------------------------------------


@router.get(
    "/api/groups",
    response_model=List[GroupRead],
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_list_groups(db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Group).order_by(Group.created_at.desc()))
    return list(result.scalars().all())


@router.post(
    "/api/groups",
    response_model=GroupRead,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_create_group(
    payload: GroupCreateRequest,
    db: AsyncSession = Depends(get_db),
):
    chat_id = payload.chat_id.strip()
    if chat_id.startswith("eitaa.com/"):
        chat_id = "https://" + chat_id
    if chat_id.startswith("www.eitaa.com/"):
        chat_id = "https://" + chat_id

    existing = (
        await db.execute(select(Group).where(Group.telegram_id == chat_id))
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=409,
            detail="این گروه قبلاً ثبت شده است.",
        )

    group = Group(
        telegram_id=chat_id,
        title=payload.title.strip(),
        username=(payload.username or "").strip() or None,
        type="supergroup",
        member_count=payload.member_count,
        bot_is_admin=payload.bot_is_admin,
        is_active=True,
    )
    db.add(group)
    await db.flush()

    config = GroupConfig(
        group_id=group.id,
        locks={key: False for key in LOCK_KEYS},
        anti_spam={"enabled": True},
        anti_link={"enabled": True},
        welcome={
            "enabled": True,
            "text": DEFAULT_WELCOME_TEMPLATE,
            "rules": "",
            "invite_link": chat_id if "eitaa.com" in chat_id or chat_id.startswith("@") else "",
        },
        goodbye={},
        ai_config=dict(CHATBOT_DEFAULTS),
        stats_prefs={},
        reputation_enabled=True,
    )
    db.add(config)
    await db.commit()
    await db.refresh(group)
    return group


@router.patch(
    "/api/groups/{group_id}",
    response_model=GroupRead,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_update_group(
    group_id: str,
    payload: GroupUpdate,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")

    data = payload.model_dump(exclude_unset=True)
    if "telegram_id" in data and data["telegram_id"] is not None:
        chat_id = str(data["telegram_id"]).strip()
        if chat_id.startswith("eitaa.com/"):
            chat_id = "https://" + chat_id
        if chat_id.startswith("www.eitaa.com/"):
            chat_id = "https://" + chat_id
        if not chat_id:
            raise HTTPException(status_code=400, detail="شناسه گروه/کانال خالی است.")
        duplicate = (
            await db.execute(
                select(Group).where(
                    Group.telegram_id == chat_id, Group.id != group_id
                )
            )
        ).scalar_one_or_none()
        if duplicate:
            raise HTTPException(
                status_code=409,
                detail="این شناسه قبلاً برای گروه/کانال دیگری ثبت شده است.",
            )
        group.telegram_id = chat_id

    if "title" in data and data["title"] is not None:
        title = str(data["title"]).strip()
        if not title:
            raise HTTPException(status_code=400, detail="نام گروه/کانال خالی است.")
        group.title = title

    if "username" in data:
        group.username = (data["username"] or "").strip() or None

    if "is_active" in data and data["is_active"] is not None:
        group.is_active = bool(data["is_active"])

    await db.commit()
    await db.refresh(group)
    return group


@router.delete(
    "/api/groups/{group_id}",
    response_model=MessageResponse,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_delete_group(group_id: str, db: AsyncSession = Depends(get_db)):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    # Remove every child row explicitly (the models declare FKs to groups.id
    # without ON DELETE CASCADE, and bulk delete bypasses ORM cascades).
    for model in (
        GroupConfig,
        Member,
        ModerationLog,
        Ban,
        Restriction,
        CustomCommand,
        AutoReply,
        WordFilter,
        AIConversation,
        GroupStat,
        InviteLink,
        MessageStat,
        DeletedMessage,
    ):
        await db.execute(delete(model).where(model.group_id == group_id))
    await db.execute(delete(Group).where(Group.id == group_id))
    await db.commit()
    return MessageResponse(message="گروه از هربی حذف شد.")


@router.post(
    "/api/groups/{group_id}/test",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_test_group(
    group_id: str,
    payload: Optional[TestSendRequest] = None,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")

    body = payload or TestSendRequest()
    res = _queue_group_send(group, body.text)

    ok = bool(res.get("ok"))
    if ok:
        group.bot_is_admin = True
        await db.commit()

    description = res.get("description") or res.get("error") or "خطای نامشخص"
    hint = None if ok else _BRIDGE_QUEUED_HINT

    return {
        "ok": ok,
        "queued": bool(res.get("queued")),
        "description": description,
        "hint": hint,
        "response": res,
    }


# ---------------------------------------------------------------------------
# Group configuration API
# ---------------------------------------------------------------------------


@router.get(
    "/api/groups/{group_id}/config",
    response_model=GroupConfigRead,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_get_config(group_id: str, db: AsyncSession = Depends(get_db)):
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group_id))
    ).scalar_one_or_none()
    if not config:
        raise HTTPException(status_code=404, detail="Config not found")
    return config


@router.patch(
    "/api/groups/{group_id}/config",
    response_model=GroupConfigRead,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_update_config(
    group_id: str,
    payload: GroupConfigUpdate,
    db: AsyncSession = Depends(get_db),
):
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group_id))
    ).scalar_one_or_none()
    if not config:
        raise HTTPException(status_code=404, detail="Config not found")

    data = payload.model_dump(exclude_unset=True)
    for key, value in data.items():
        if key in {"locks", "anti_spam", "anti_link", "welcome", "goodbye", "ai_config"} and isinstance(value, dict):
            merged = dict(getattr(config, key) or {})
            merged.update(value)
            setattr(config, key, merged)
        else:
            setattr(config, key, value)
    await db.commit()
    await db.refresh(config)
    return config


@router.post(
    "/api/groups/{group_id}/lock",
    response_model=MessageResponse,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_toggle_lock(
    group_id: str,
    payload: LockToggle,
    db: AsyncSession = Depends(get_db),
):
    if payload.lock not in LOCK_KEYS and payload.lock != "all":
        raise HTTPException(status_code=400, detail="قفل نامعتبر است.")
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group_id))
    ).scalar_one_or_none()
    if not config:
        raise HTTPException(status_code=404, detail="Config not found")
    locks = dict(config.locks or {})
    action: Dict[str, Any] = {"action": "sync_locks", "locks": locks}
    if payload.lock == "all":
        locks = apply_group_lock_state(
            config.locks, list(LOCK_KEYS), payload.enabled, full=True
        )
        profile = group_profile_from_locks(locks)
        action = {"action": "sync_locks", "locks": locks}
        if profile:
            action["profile"] = profile
    else:
        locks = apply_group_lock_state(
            config.locks, [payload.lock], payload.enabled, full=False
        )
        action = {"action": "sync_locks", "locks": locks}
    config.locks = locks
    await db.commit()
    queued = _queue_group_action(group, action)
    state = "قفل" if payload.enabled else "باز"
    emoji = "🔐" if payload.enabled else "🔓"
    detail = {"queued": queued["queued"], "outbox_id": queued.get("outbox_id"), "action": "sync_locks"}
    if payload.lock == "all":
        extra = (
            "هر ۷ مجوز اعضای عادی بسته شد."
            if payload.enabled
            else "حالت باز ایتا با دقیقاً ۴ مجوز باز اعمال شد."
        )
        return MessageResponse(
            message=f"{emoji} همه قفل‌ها روی «{state}» ذخیره شد و برای اعمال در ایتا به پل سپرده شد. {extra}",
            detail=detail,
        )
    meta = lock_meta(payload.lock)
    return MessageResponse(
        message=(
            f"{emoji} قفل «{meta.get('emoji')} {meta.get('label')}» روی «{state}» ذخیره شد "
            "و برای اعمال در ایتا به پل سپرده شد."
        ),
        detail=detail,
    )


# ---------------------------------------------------------------------------
# Welcome preview / test-send API
# ---------------------------------------------------------------------------


def _welcome_send_hint(description: str) -> Optional[str]:
    return _BRIDGE_QUEUED_HINT if description else None


@router.post(
    "/api/groups/{group_id}/welcome/preview",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_welcome_preview(
    group_id: str,
    payload: Optional[WelcomePreviewRequest] = None,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group_id))
    ).scalar_one_or_none()
    body = payload or WelcomePreviewRequest()
    template = (body.template or "").strip() or welcome_template(config)
    preview = preview_welcome(
        group,
        template=template,
        name=body.name,
        username=body.username,
        user_id=body.user_id,
        member_count=group.member_count,
    )
    return {
        "text": preview.text,
        "template": preview.template,
        "context": preview.context,
    }


@router.post(
    "/api/groups/{group_id}/welcome/send",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_welcome_send(
    group_id: str,
    payload: Optional[WelcomeSendRequest] = None,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group_id))
    ).scalar_one_or_none()
    body = payload or WelcomeSendRequest()
    template = (body.template or "").strip() or welcome_template(config)
    preview = preview_welcome(
        group,
        template=template,
        name=body.name,
        username=body.username,
        user_id=body.user_id,
        member_count=group.member_count,
    )
    res = _queue_group_send(group, preview.text)

    ok = bool(res.get("ok"))
    if ok:
        group.bot_is_admin = True
        await db.commit()
    description = res.get("description") or res.get("error") or "خطای نامشخص"
    return {
        "ok": ok,
        "queued": bool(res.get("queued")),
        "description": description,
        "hint": None if ok else _welcome_send_hint(description),
        "text": preview.text,
        "response": res,
    }


# ---------------------------------------------------------------------------
# In-group chatbot config, simulator and recent events API
# ---------------------------------------------------------------------------


@router.patch(
    "/api/groups/{group_id}/chatbot/config",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_update_chatbot_config(
    group_id: str,
    payload: ChatbotConfigUpdate,
    db: AsyncSession = Depends(get_db),
):
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group_id))
    ).scalar_one_or_none()
    if not config:
        raise HTTPException(status_code=404, detail="Config not found")

    data = payload.model_dump(exclude_unset=True, exclude_none=True)
    if "prefix" in data:
        data["prefix"] = (data["prefix"] or "").strip() or "هربی"
    merged = dict(config.ai_config or {})
    merged.update(data)
    config.ai_config = merged
    await db.commit()
    await db.refresh(config)
    return {"ok": True, "chatbot": chatbot_config(config)}


@router.get(
    "/api/groups/{group_id}/chatbot/events",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_chatbot_events(group_id: str, db: AsyncSession = Depends(get_db)):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    return {
        "events": recent_events(group.id),
        "trigger_labels": TRIGGER_LABELS,
    }


@router.post(
    "/api/groups/{group_id}/chatbot/simulate",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_chatbot_simulate(
    group_id: str,
    payload: ChatbotSimulateRequest,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")

    display_name = (payload.name or "").strip() or "علی رضایی"
    parts = display_name.split()
    first_name = parts[0] if parts else display_name
    last_name = " ".join(parts[1:]) if len(parts) > 1 else None

    reply_to = None
    if payload.reply_to_bot or payload.reply_to_text:
        reply_to = InboundReplyTo(
            text=payload.reply_to_text,
            from_bot=payload.reply_to_bot,
            is_bot=payload.reply_to_bot,
        )

    event = ChatbotEventRequest(
        event="message",
        text=payload.text,
        user_id=payload.user_id,
        first_name=first_name,
        last_name=last_name,
        username=payload.username,
        is_admin=payload.is_admin,
        reply_to=reply_to,
        send_to_group=payload.send_to_group,
        save_stats=payload.save_stats,
    )

    ollama = AIGateway()
    try:
        result = await process_group_event(
            db, group, event, ollama, source="simulator"
        )
    finally:
        await ollama.close()

    return {
        "ok": True,
        "handled": result.handled,
        "event": result.event,
        "intent": result.intent,
        "reply": result.reply,
        "actions": result.actions or [],
        "sent_to_group": result.sent,
        "send_result": result.send_result or None,
        "detail": result.detail,
    }


# ---------------------------------------------------------------------------
# Real Eitaa Web bridge API (login window, background runner, dialog binding)
# ---------------------------------------------------------------------------


def _bridge_group_or_404(group: Group) -> str:
    return str(group.id)


@router.get(
    "/api/groups/{group_id}/bridge/status",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_bridge_status(group_id: str, db: AsyncSession = Depends(get_db)):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    return bridge_service.bridge_status_for_group(_bridge_group_or_404(group))


@router.post(
    "/api/groups/{group_id}/bridge/start",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_bridge_start(
    group_id: str,
    payload: Optional[BridgeStartRequest] = None,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    body = payload or BridgeStartRequest()
    try:
        started = bridge_service.spawn_bridge(login=body.login, headed=body.headed)
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"راه‌اندازی پل ناموفق بود: {exc}"
        )
    # Give the process a moment to write its initial state file.
    await asyncio.sleep(0.8)
    status = bridge_service.bridge_status_for_group(_bridge_group_or_404(group))
    status["start"] = started
    return status


@router.post(
    "/api/groups/{group_id}/bridge/stop",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_bridge_stop(group_id: str, db: AsyncSession = Depends(get_db)):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    stopped = bridge_service.stop_bridge()
    status = bridge_service.bridge_status_for_group(_bridge_group_or_404(group))
    status["stop"] = stopped
    return status


@router.post(
    "/api/groups/{group_id}/bridge/bind",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_bridge_bind(
    group_id: str,
    payload: BridgeBindRequest,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    gid = _bridge_group_or_404(group)
    status = bridge_service.bridge_status_for_group(gid)
    wanted = str(payload.peer_id).strip()
    dialog = next(
        (
            d
            for d in (status.get("dialogs") or [])
            if str(d.get("peer_id")) == wanted
        ),
        None,
    )
    if dialog is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "این گفتگو در لیست گفتگوهای ایتا وب پیدا نشد. ابتدا «پنجره ورود ایتا وب» را باز کنید، "
                "وارد شوید و چند لحظه صبر کنید تا لیست گفتگوها بارگذاری شود."
            ),
        )
    if str(dialog.get("type")) == "user":
        raise HTTPException(status_code=400, detail="فقط گروه یا کانال قابل اتصال است.")
    binding = bridge_service.bind_group(gid, dialog)
    out = bridge_service.bridge_status_for_group(gid)
    out["binding_saved"] = binding
    return out


@router.post(
    "/api/groups/{group_id}/bridge/unbind",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_bridge_unbind(group_id: str, db: AsyncSession = Depends(get_db)):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    gid = _bridge_group_or_404(group)
    removed = bridge_service.unbind_group(gid)
    out = bridge_service.bridge_status_for_group(gid)
    out["unbound"] = removed
    return out


# ---------------------------------------------------------------------------
# Word filters API
# ---------------------------------------------------------------------------


@router.get(
    "/api/groups/{group_id}/filters",
    response_model=List[WordFilterRead],
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_list_filters(group_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(WordFilter)
        .where(WordFilter.group_id == group_id)
        .order_by(WordFilter.created_at.desc())
    )
    return list(result.scalars().all())


@router.post(
    "/api/groups/{group_id}/filters",
    response_model=WordFilterRead,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_add_filter(
    group_id: str,
    payload: WordFilterCreate,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    pattern = payload.pattern.strip()
    if not pattern:
        raise HTTPException(status_code=400, detail="الگوی فیلتر خالی است.")
    if payload.pattern_type not in {"word", "phrase", "regex"}:
        raise HTTPException(status_code=400, detail="نوع الگو نامعتبر است.")
    if payload.action not in {"warn", "delete", "mute"}:
        raise HTTPException(status_code=400, detail="نوع اقدام نامعتبر است.")

    flt = WordFilter(
        group_id=group_id,
        pattern=pattern,
        pattern_type=payload.pattern_type,
        action=payload.action,
        case_insensitive=payload.case_insensitive,
        persian_normalized=payload.persian_normalized,
        is_enabled=payload.is_enabled,
    )
    db.add(flt)
    await db.commit()
    await db.refresh(flt)
    return flt


@router.delete(
    "/api/groups/{group_id}/filters/{filter_id}",
    response_model=MessageResponse,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_delete_filter(
    group_id: str, filter_id: str, db: AsyncSession = Depends(get_db)
):
    await db.execute(
        delete(WordFilter).where(
            WordFilter.id == filter_id, WordFilter.group_id == group_id
        )
    )
    await db.commit()
    return MessageResponse(message="فیلتر حذف شد.")


# ---------------------------------------------------------------------------
# Broadcast, chat and Ollama API
# ---------------------------------------------------------------------------


@router.post(
    "/api/broadcast",
    response_model=MessageResponse,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_broadcast(
    payload: BroadcastRequest,
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Group).where(Group.is_active == True)  # noqa: E712
    )
    groups = list(result.scalars().all())
    active = [g for g in groups if (g.telegram_id or "").strip() or g.id]
    if not active:
        return MessageResponse(
            message="هیچ گروه فعالی ثبت نشده است. ابتدا از داشبورد گروه اضافه کنید.",
            detail={"sent": [], "failed": []},
        )

    sent: List[str] = []
    failed: List[Dict[str, str]] = []
    for group in active:
        res = _queue_group_send(group, payload.text)
        if res.get("ok"):
            sent.append(group.telegram_id or str(group.id))
        else:
            failed.append(
                {
                    "id": group.telegram_id or str(group.id),
                    "description": res.get("description") or "خطای نامشخص",
                }
            )

    return MessageResponse(
        message=(
            f"ارسال همگانی: {len(sent)} پیام در صف پل ایتا وب قرار گرفت، "
            f"{len(failed)} ناموفق"
        ),
        detail={"sent": sent, "failed": failed},
    )


@router.post(
    "/api/chat",
    response_model=ChatResponse,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_chat(payload: ChatRequest, db: AsyncSession = Depends(get_db)):
    group: Optional[Group] = None
    if payload.group_id:
        group = await db.get(Group, payload.group_id)
        if not group:
            raise HTTPException(status_code=404, detail="Group not found")

    ollama = AIGateway()
    try:
        memory_user = "dashboard"
        if payload.history:
            history = [m.model_dump() for m in payload.history]
        elif group is not None:
            history = await load_history(db, group.id, memory_user)
        else:
            history = []
        result = await handle_text_command(
            db,
            group,
            payload.message,
            ollama,
            history=history,
            reply_to=payload.reply_to,
        )

        sent_to_group = False
        detail = dict(result.detail or {})
        if group is not None and result.intent == "chat" and detail.get("provider"):
            await save_history(
                db, group.id, memory_user, payload.message, result.reply or ""
            )
        actions = [
            dict(item)
            for item in (result.actions or [])
            if isinstance(item, dict) and item.get("action")
        ]
        from app.bot.services.image_gen import public_action

        public_actions = [public_action(item) for item in actions]
        if actions:
            detail["actions"] = public_actions
        queued_actions: List[Dict[str, Any]] = []
        if group is not None and actions:
            for action in actions:
                qa = _queue_group_action(group, action)
                queued_actions.append(
                    {
                        "action": action.get("action"),
                        "queued": qa["queued"],
                        "outbox_id": qa.get("outbox_id"),
                        "error": qa.get("error"),
                    }
                )
            detail["queued_actions"] = queued_actions
        photo_caption_queued = any(
            action.get("action") == "send_photo"
            and action.get("caption_from_reply")
            and qa.get("queued")
            for action, qa in zip(actions, queued_actions)
        )
        if payload.send_to_group and group is not None:
            if photo_caption_queued:
                sent_to_group = True
                detail["queued_to_group"] = True
                detail["queued_photo_caption"] = True
            else:
                send_res = _queue_group_send(group, result.reply)
                sent_to_group = bool(send_res.get("ok"))
                detail["send_result"] = send_res
                detail["queued_to_group"] = sent_to_group
        elif payload.send_to_group and group is None:
            detail["send_error"] = "برای ارسال به گروه، ابتدا یک گروه انتخاب کنید."

        return ChatResponse(
            reply=result.reply,
            intent=result.intent,
            applied=result.applied,
            sent_to_group=sent_to_group,
            actions=public_actions,
            detail=detail,
        )
    finally:
        await ollama.close()


@router.get(
    "/api/ollama/status",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_ollama_status():
    ollama = AIGateway()
    try:
        return await ollama.health()
    finally:
        await ollama.close()


@router.get(
    "/api/help",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_help():
    return {"help": HELP_TEXT, "sections": HELP_SECTIONS}
