"""Agentic tool planner for Herby's single local Ollama + Gemma 4 engine.

The deterministic command parser handles short standalone commands.  Longer
addressed natural-language requests reach :func:`run_agent`, which lets the
local tool-capable Ollama model plan and execute real Eitaa management actions
(renaming the group/channel, writing and saving rules, locking/opening the
group, remembering notes or requesting an image).  Context/memory building and
the tool registry live in :mod:`app.bot.services.ai`; conversation turns are
persisted in ``ai_conversations``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

# Re-exported shared context/memory/tool helpers for existing imports/tests.
from app.bot.services.ai.context import (  # noqa: F401
    build_agent_system_prompt,
    build_messages,
    load_history,
    memory_notes,
    save_history,
)
from app.bot.services.ai.engine import safe_chat
from app.bot.services.ai.identity import IDENTITY_PROMPT
from app.bot.services.ai.style import (
    ANTI_REFUSAL_PROMPT,
    SEARCH_RETRY_NUDGE,
    looks_like_knowledge_refusal,
)
from app.bot.services.ai.tools import (  # noqa: F401
    TOOL_DEFINITIONS,
    _MANAGEMENT_TOOLS,
    _execute_tool,
    execute_tool,
)
from app.core.config import settings
from app.models.group import Group, GroupConfig

logger = logging.getLogger("herby.agent")


@dataclass
class AgentResult:
    reply: str
    applied: bool = False
    actions: List[Dict[str, Any]] = field(default_factory=list)
    detail: Dict[str, Any] = field(default_factory=dict)


async def run_agent(
    db: AsyncSession,
    group: Optional[Group],
    config: Optional[GroupConfig],
    gateway: Any,
    text: str,
    *,
    history: Optional[List[Dict[str, str]]] = None,
    reply_to: Optional[str] = None,
    actor: Optional[Dict[str, Any]] = None,
    context: Optional[Dict[str, Any]] = None,
) -> AgentResult:
    """Plan and execute a natural-language request with tools + memory."""

    allow_management = True
    if isinstance(context, dict) and "is_admin" in context:
        allow_management = bool(context.get("is_admin"))

    if group is None:
        system = (
            "تو «هربی» هستی؛ دستیار فارسی‌زبان، خوش‌اخلاق و دقیق. "
            "همیشه فارسی روان و کوتاه جواب بده.\n"
            + IDENTITY_PROMPT
            + ANTI_REFUSAL_PROMPT
        )
    else:
        system = build_agent_system_prompt(group, config)

    messages = build_messages(system, history, text, reply_to)

    async def _plain_fallback(reason: str = "tools_unavailable") -> AgentResult:
        if hasattr(gateway, "chat"):
            # ``safe_chat`` masks any engine failure so a raw Ollama error is
            # never sent into the group.
            reply = await safe_chat(gateway, messages)
        else:  # pragma: no cover - defensive
            reply = "هوش مصنوعی در دسترس نیست."
        return AgentResult(
            reply=str(reply or "").strip(),
            applied=False,
            actions=[],
            detail={
                "agent": False,
                "fallback_reason": reason,
                "reply_to_used": bool(reply_to and reply_to.strip()),
                "provider": getattr(gateway, "last_provider", None),
                "model": getattr(gateway, "last_model", None),
            },
        )

    can_tools = (
        group is not None
        and config is not None
        and bool(getattr(settings, "AI_AGENT_ENABLED", True))
        and callable(getattr(gateway, "chat_with_tools", None))
        and bool(getattr(gateway, "has_providers", True))
    )
    if not can_tools:
        return await _plain_fallback()

    collected_actions: List[Dict[str, Any]] = []
    seen_actions: set[str] = set()
    executed_tools: Dict[str, Dict[str, Any]] = {}
    tool_trace: List[Dict[str, Any]] = []
    applied = False
    final_resp: Any = None
    deterministic_lines: List[str] = []
    provider: Optional[str] = None
    model: Optional[str] = None
    max_rounds = max(1, int(settings.AI_AGENT_MAX_TOOL_ROUNDS or 3))

    for round_index in range(max_rounds):
        try:
            resp = await gateway.chat_with_tools(
                messages,
                TOOL_DEFINITIONS,
                temperature=0.1,
            )
        except Exception as exc:
            logger.warning("Agent planning failed (%s): %s", round_index, exc)
            if round_index == 0:
                return AgentResult(
                    reply=(
                        "متأسفانه در حال حاضر ارتباط با سرویس هوش مصنوعی برقرار نشد. "
                        "لطفاً چند لحظه بعد دوباره تلاش کن. 🙏"
                    ),
                    applied=False,
                    actions=[],
                    detail={
                        "agent": True,
                        "error": str(exc)[:300],
                        "reply_to_used": bool(reply_to and reply_to.strip()),
                        "provider": None,
                    },
                )
            break
        provider = resp.provider or provider
        model = resp.model or model
        if not resp.tool_calls:
            final_resp = resp
            break

        # Persist the assistant's tool-call turn, then append tool results.
        assistant_msg: Dict[str, Any] = {
            "role": "assistant",
            "content": resp.text or "",
            "tool_calls": [
                {
                    "id": call["id"],
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": json.dumps(
                            call.get("arguments") or {}, ensure_ascii=False
                        ),
                    },
                }
                for call in resp.tool_calls
            ],
        }
        messages.append(assistant_msg)
        for call in resp.tool_calls:
            tool_name = call.get("name") or ""
            tool_args = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
            call_key = tool_name + ":" + json.dumps(
                tool_args, sort_keys=True, ensure_ascii=False, default=str
            )
            cached = executed_tools.get(call_key)
            was_cached = bool(cached and cached.get("ok"))
            if was_cached:
                # Some models occasionally repeat the exact same tool call in
                # the next round; never execute a real Eitaa action twice.
                outcome = {
                    "ok": True,
                    "message": "این ابزار قبلاً با همین ورودی با موفقیت اجرا شده است.",
                    "detail": cached.get("detail") or {"duplicate_skipped": True},
                    "actions": [],
                }
            else:
                try:
                    outcome = await execute_tool(
                        db,
                        group,
                        config,
                        tool_name,
                        tool_args,
                        allow_management=allow_management,
                    )
                except Exception as exc:
                    logger.exception("Tool %s failed", tool_name)
                    try:
                        await db.rollback()
                    except Exception:
                        pass
                    outcome = {
                        "ok": False,
                        "message": f"اجرای ابزار ناموفق بود: {exc}",
                        "detail": {"error": str(exc)[:200]},
                        "actions": [],
                    }
                if outcome.get("ok"):
                    executed_tools[call_key] = outcome
            if outcome.get("ok") and not was_cached:
                applied = True
                for action in outcome.get("actions") or []:
                    marker = json.dumps(action, sort_keys=True, ensure_ascii=False, default=str)
                    if marker not in seen_actions:
                        seen_actions.add(marker)
                        collected_actions.append(action)
                deterministic_lines.append(str(outcome.get("message") or ""))
            tool_trace.append(
                {
                    "name": tool_name,
                    "arguments": tool_args,
                    "ok": bool(outcome.get("ok")),
                    "message": outcome.get("message"),
                    "duplicate_skipped": was_cached,
                }
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id") or "",
                    "name": tool_name,
                    "content": json.dumps(
                        {
                            "ok": bool(outcome.get("ok")),
                            "message": outcome.get("message") or "",
                            "detail": outcome.get("detail") or {},
                        },
                        ensure_ascii=False,
                    ),
                }
            )
        if round_index == max_rounds - 1:
            # No rounds left for another tool call: produce the final text.
            final_resp = None
            break

    reply = ""
    if final_resp is not None and getattr(final_resp, "text", None):
        reply = str(final_resp.text).strip()
    elif deterministic_lines:
        reply = "\n".join(line for line in deterministic_lines if line).strip()
    if not reply:
        if tool_trace:
            reply = "درخواست اجرا شد. ✅"
        else:
            reply = "متأسفانه پاسخی دریافت نشد. لطفاً دوباره تلاش کن. 🙏"

    # Anti-refusal: a dead-end *knowledge* reply (never a real management
    # denial) gets one extra round that forces a web_search + analysis attempt.
    if not applied and looks_like_knowledge_refusal(reply):
        try:
            retry_messages = list(messages) + [
                {"role": "user", "content": SEARCH_RETRY_NUDGE}
            ]
            retry_resp = await gateway.chat_with_tools(
                retry_messages,
                TOOL_DEFINITIONS,
                temperature=0.15,
            )
            retry_calls = getattr(retry_resp, "tool_calls", None) or []
            retry_text = str(getattr(retry_resp, "text", "") or "").strip()
            if retry_calls:
                retry_messages.append(
                    {
                        "role": "assistant",
                        "content": getattr(retry_resp, "text", "") or "",
                        "tool_calls": [
                            {
                                "id": call.get("id") or f"rt_{i + 1}",
                                "type": "function",
                                "function": {
                                    "name": call.get("name") or "",
                                    "arguments": json.dumps(
                                        call.get("arguments") or {}, ensure_ascii=False
                                    ),
                                },
                            }
                            for i, call in enumerate(retry_calls)
                        ],
                    }
                )
                for call in retry_calls:
                    tool_name = call.get("name") or ""
                    tool_args = (
                        call.get("arguments")
                        if isinstance(call.get("arguments"), dict)
                        else {}
                    )
                    try:
                        outcome = await execute_tool(
                            db,
                            group,
                            config,
                            tool_name,
                            tool_args,
                            allow_management=allow_management,
                        )
                    except Exception as exc:  # pragma: no cover - defensive
                        logger.warning("anti-refusal tool %s failed: %s", tool_name, exc)
                        outcome = {"ok": False, "message": "", "detail": {}, "actions": []}
                    retry_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id") or "",
                            "name": tool_name,
                            "content": json.dumps(
                                {
                                    "ok": bool(outcome.get("ok")),
                                    "message": outcome.get("message") or "",
                                    "detail": outcome.get("detail") or {},
                                },
                                ensure_ascii=False,
                            ),
                        }
                    )
                    if outcome.get("ok"):
                        applied = True
                        for action in outcome.get("actions") or []:
                            marker = json.dumps(
                                action, sort_keys=True, ensure_ascii=False, default=str
                            )
                            if marker not in seen_actions:
                                seen_actions.add(marker)
                                collected_actions.append(action)
                follow = await gateway.chat_with_tools(
                    retry_messages, TOOL_DEFINITIONS, temperature=0.15
                )
                retry_text = str(getattr(follow, "text", "") or "").strip() or retry_text
            if retry_text and not looks_like_knowledge_refusal(retry_text):
                reply = retry_text
        except Exception as exc:  # pragma: no cover - retry must never break replies
            logger.warning("anti-refusal retry failed: %s", exc)

    return AgentResult(
        reply=reply,
        applied=applied,
        actions=collected_actions,
        detail={
            "agent": True,
            "provider": provider,
            "model": model,
            "tool_calls": [item["name"] for item in tool_trace],
            "tool_results": tool_trace,
            "reply_to_used": bool(reply_to and reply_to.strip()),
        },
    )
