# HERBY — Architecture

> **Newest: PV downloader exact-quality pass — the requested resolution is honoured exactly (2026-12-30, offline-verified; no schema/DB change):** `pv_downloader.requested_height`/`format_selector` build an **exact-first** selector (`bv*[height=H]…/bv*[height<=H]…/b[height<=H]`) with no unbounded catch-all (so 1080→1080, 720→720; the plan `max_height` still clamps) and the `_download_attempts` last-resort progressive fallback keeps the requested height instead of forcing 480p; `_selected_height` reads the real chosen height from the `--write-info-json` output, `download_item` returns it, and `process_download_queue` stores `sent_height`/`requested_height` and sends one honest notice when the delivered height is below the requested one; `pv_custom.pick_progressive_format` honours the requested height (exact else nearest lower, no upscaling). Tests: `tests/test_pv_quality.py` **5 passing** + `tests/test_private_chat.py::test_pv_under_quality_gets_honest_notice`; downloader suites **111 passing**. No migration/DB change; no live call; working-tree only — needs an app-server restart.
>
> **Previous: group reply-to-image + English-prompt/dedication caption + PV image generation (2026-12-30, offline-verified; no schema/DB change):** **(1)** the group image flow replies to the triggering post (`reply_to_text` → `fun_image`; `send_photo` `caption_from_reply=True` → bridge `reply_to_mid=trigger_server_id`). **(2)** `image_gen.build_image_caption` shows the **English** prompt sent to FLUX plus an AI-written Persian **dedication** (`image_gen.write_dedication`, local Ollama/Gemma 4, best-effort); `generate_image_for_command` gained `include_prompt`/`include_dedication`; a new `media` feature section (`image_enabled`/`caption_show_prompt`/`dedication_enabled`/`daily_image_limit`/`max_prompt_chars`, validated by `update_media_settings`) backs a new **🎨 ساخت تصویر** group-page card (`loadImageSettings`/`saveImageSettings` on `PATCH /api/groups/{id}/features/media`). **(3)** PV image generation: `PV_PLANS` feature `image_gen` (free off; bronze/silver/gold on, no migration); `private_chat._image_request` (via `parse_natural`; a bare «عکس بساز» replying to a message uses that text) + `_handle_image_request` (plan + `IMAGE_GENERATION_ENABLED` gated; `media.generate_image(db, None, None, prompt, gateway=engine, …)` → row with `group_id=None`/`user_id`; queues a real photo via new `eitaa_bridge.enqueue_private_photo`, tagged `pv:<user_id>`); delivery stays pending until a real bridge result. Tests: image/games suites **36 passing**; `tests/test_private_chat.py` adds PV image tests. No migration/DB change; no live bridge/provider/NVIDIA/Ollama call; working-tree only — needs an app-server restart (and the template re-served) to load live.
>
> **Previous: PV dashboard UX pass — PV user search + token controls moved to Subscriptions + list-preservation fix + remaining-token notice after download (2026-12-29, offline-verified; no schema/DB change):** four requested items. **(1) PV user search** — `/dashboard/private` gained a search box (`#pvContactSearch` → `pvFilterContacts`/`pvRenderContacts`) that filters contacts by name/@username/numeric id and shows a live «N از M کاربر» count. **(2) Token controls moved to Subscriptions** — the per-user download-limit controls left the PV page and now live in the `/dashboard/subscriptions` PV tab: `_subscriptions_overview` returns `effective_limit`/`download_limit_override`/`token_remaining` (honouring `download_quota_reset_at`), and the table shows «توکن باقی‌مانده», «سقف مصرف» (with a `مخصوص` badge when an override is set) and «ویرایش توکن» (➖ / editable number with ✔ set / ➕ / ↺ reset-to-plan / ۰ reset-usage) calling the existing `POST /api/private/contacts/{id}/limit`. **(3) List-breaking fix** — the reported «list breaks when changing a plan» bug was `fillPlanSelects()` rebuilding the filter `<select>` and dropping its active value on every `subReload`; it now preserves `#subGroupFilter`/`#subPvFilter`, single-row assignment reloads silently (`subReload(true)`) and the filter/search stay put (reproduced and re-verified in a real headless browser: with «فقط رایگان» active, rows went 1→0, not back to 3). **(4) Remaining-token notice** — after every item is really sent, `pv_downloader._remaining_quota_note` (plan/override limit minus reset-aware month usage) appends «🔢 توکن دانلود باقی‌ماندهٔ شما: R از L» (or «♾ نامحدود») to the one-and-only `_maybe_notify_done` «پایان فرایند ارسال». New `tests/test_subscriptions.py::test_subscriptions_overview_reports_tokens` + an extended done-message assertion; full suite **`284 passed, 23 failed`** (the same 23 documented stale failures). No live bridge/provider/download call; no migration/DB change; working-tree only — needs an app-server restart to serve the templates live.
>
> **Previous: PV channel link announces videos + shorts counts, then asks kind (2026-12-29, offline-verified; no schema/DB change):** the requested conversation is implemented end-to-end. **(Root cause fixed)** `pv_downloader.probe` silently truncated **every** result to `PV_DOWNLOAD_MAX_ITEMS` (200) even with `limit=0` ("no cap"), so a 3032-post channel always reported 200 — it now truncates only when `limit > 0`. **(Both counts)** new `pv_downloader.channel_kind_counts(url)` returns `{"ok": True, "long": N, "short": M}`: it reads the header count of each tab (`/videos`, `/shorts`) in the hidden browser first, else enumerates each tab fully with yt-dlp (`limit=0`); a Shorts-only channel honestly reports `long=0`. `_start_download_request` calls it for a YouTube channel link (no kind hint) and stores `long_count`/`short_count`; `_kind_menu_text` announces **both** and then asks the kind. No entry list is fetched at this step (the chosen kind is enumerated once at the range step). Flow: channel link → announce videos + shorts → ask long/short → user picks → range question with that kind's real total → user picks range → the range list is shown and the user picks the video number → download continues. New tests: `tests/test_yt_channel.py` (+4) and `tests/test_private_chat.py::test_pv_channel_link_announces_both_counts`; `tests/test_yt_channel.py` **17 passing**, `tests/test_private_chat.py` **66 passing**; full suite **`283 passed, 23 failed`** (the same 23 documented stale failures). No live call; working-tree only.
>
> **Previous: PV channel-count reporting + missing-tab fallback (2026-12-29, offline-verified; no schema/DB change):** the bot now always tries to tell the user the real post count when they send a YouTube channel link, and never keeps a stale capped list. `pv_downloader.channel_post_count(url)` reads the browser header count first (`yt_channel`) and falls back to a full yt-dlp enumeration (`limit=0`); `probe_kind` now (a) attaches `header_count` (browser header, else the enumerated count) and (b) **falls back to the base channel** when the requested tab does not exist (e.g. a Shorts-only channel asked for «ویدیوی بلند» — previously the probe failed and the form silently showed the stale capped list, which is exactly the SinShinTV report). `_start_download_request` stores `header_count` from the probe; `_kind_menu_text` and `_count_menu_text` show it; `_prepare_range_entries` and the `awaiting_kind` branch fall back to the base channel and always set a real `header_count` (last resort `channel_post_count`). New tests: `tests/test_yt_channel.py` (+3) and `tests/test_private_chat.py::test_pv_range_reports_total_when_kind_tab_missing`; `tests/test_yt_channel.py` **13 passing**, `tests/test_private_chat.py` **65 passing**; full suite **`278 passed, 23 failed`** (the same 23 documented stale failures). No live call; working-tree only.
>
> **Previous: PV topic-search mode — ask shorts/long, then list matching posts (2026-12-29, offline-verified; no schema/DB change):** in search mode (the user sends a *topic*, not a link) the PV downloader now asks **«چه نوع محتوایی می‌خواهی؟»** (شورت/بلند/هردو); `pv_downloader.search(..., kind=)` filters the YouTube results (`filter_entries_by_kind`; extra candidates are fetched when narrowed) and the chosen kind re-runs the search, then lists the matching posts for download. `PV_DOWNLOAD_SEARCH_LIMIT` (default 20, max 60) caps the list; the download intro now states the bot will ask shorts vs. long. New `tests/test_private_chat.py::test_pv_topic_search_asks_kind_then_lists`; `tests/test_private_chat.py` **64 passing**; full suite `274 passed, 23 failed` (the same 23 documented stale failures). No live call; working-tree only.
>
> **Previous: Browser channel reader — real YouTube channel page count + scroll-to-range (2026-12-29, offline-verified; no schema/DB change):** `app/bot/services/yt_channel.py` (Playwright) opens the real channel page, reads the header count (`parse_count_text`) and scrolls the grid; `pv_downloader.probe_kind` prefers it for YouTube (`PV_DOWNLOAD_CHANNEL_BROWSER`, default true) and falls back to yt-dlp. New `tests/test_yt_channel.py` **10 passing** (full suite `273 passed, 23 failed` — the same documented stale failures). No live call; working-tree only.
>
> **Previous: PV tag→caption gap question + warning-ceiling auto-removal + platform ban/restriction sync (2026-12-29, offline-verified; no schema/DB change):** **(1)** `private_chat` adds a `awaiting_tag_gap` form step (`_tag_gap_menu_text`/`_resolve_blank_lines`) so the spacing between caption and tag is always the user's choice; `pv_downloader.compose_caption`/`_part_caption` take a `gap`. **(2)** `herby_commands._warn_settings` + `security.enforce_violation` remove/restrict a user when warnings hit the ceiling (`security.warn_limit`/`warn_action`, dashboard-editable). **(3)** `scripts/eitaa_bridge.py` `bridge.getModerationLists`/`JS_MODERATION_LISTS` read the platform banned/restricted lists into group state when Herby is admin; new `app/bot/services/moderation_sync.py` reconciles them into `bans`/`restrictions` from the scheduler cycle. New `tests/test_tag_gap_warn_moderation.py` **5 passing**; full suite `263 passed, 23 failed` (same documented stale failures). No live call; working-tree only.
>
> **Previous: group ready-message broadcast + creator-only notices + mute-by-username + plan-aware command list (2026-12-29, offline-verified; no schema/DB change):** **(1)** `private_chat.process_due_canned_messages` broadcasts each due `PvCannedMessage` to every active group (`bridge_service.enqueue_send`) in addition to plan-permitted PV contacts (new `_broadcast_group_targets`). **(2)** `app/main.py` `notify_creator(kind)` replaces the group-wide startup/shutdown broadcast: it resolves the creator's PV (`@CREATOR_PV_USERNAME` default `HoseinChaman`, or `CREATOR_PV_USER_ID`) from the signed-in bridge state and queues the notice only there (`enqueue_private_text`). **(3)** `natural._extract_duration` treats a >4-digit bare number in a mute command as minutes (up to 8 digits) and the mute target is never a bare number (use @username/reply). **(4)** `natural.plan_help_text(features)` filters `HELP_SECTIONS` (new `feature` tags) so `herby_commands.handle_text_command` shows each group only the commands its subscription includes. New `tests/test_mute_and_plan_help.py` **5 passing**; full suite **`258 passed, 23 failed`** (same documented stale failures). No live call; working-tree only.
>
> **Previous: PV range-step full-channel enumeration + Herby self-protection + curse-word 500 fix (2026-12-29, offline-verified; no schema/DB change):** **(1)** The PV range step now enumerates the **whole** channel before asking for a window (`private_chat._prepare_range_entries` → `pv_downloader.probe_kind(..., limit=0)`; `probe(url, *, limit=)` `limit=0` = no cap; `_range_menu_text` announces the real total). **(2)** Group chatbot self-protection: `CHATBOT_DEFAULTS`/`chatbot_config` `self_protect` (default **True**), dashboard «🛡 محافظت از هربی» toggle, and `herby_commands.handle_text_command` refuses kick/ban/mute/demote commands aimed at Herby's own account before any action. Honest: a real Eitaa admin can still remove the account at the platform level. **(3)** SQLite concurrency hardening in `app/core/database.py` (`PRAGMA journal_mode=WAL`/`busy_timeout`/`synchronous=NORMAL`; `SQLITE_WAL`/`SQLITE_BUSY_TIMEOUT_MS`), which fixes the dashboard «افزودن کلمه» 500 (`database is locked`); `api_add_curse_words` returns an honest 503 on `SQLAlchemyError`. New `tests/test_self_protect.py` **5 passing**; full suite **`252 passed, 23 failed`** (same documented stale failures). No live call; working-tree only.
>
> **Previous: PV range-first download flow (2026-12-29, offline-verified; no schema/DB change):** the PV download form now asks for the post **range first** (`private_chat.py` + `pv_downloader.py`). A `posting_ranges` plan (silver/gold) goes kind → `awaiting_range` (`_range_menu_text`/`_resolve_window`/`_requested_end`; «500 تا 600»/`A-B`/a bare number/«همه») → `awaiting_selection` (`_window_list_text` lists the window; single «550»/«فقط 550», group/range «500–510»/`1,3-5», or «همه» **inside** the window; a number outside returns `download_selection_out_of_range`) → quality… The window is stored in the existing `pv_download_requests.entries["window"]` JSON (no migration); if it reaches past the first probe (capped at `PV_DOWNLOAD_MAX_ITEMS`), `_handle_download_menu` re-enumerates via `pv_downloader.probe_kind(..., limit=need)` and `probe(url, *, limit=)` now passes `--playlist-end`, so 500–600 is listed, never invented; free/bronze plans keep the count/single path. `_menu_for_status`/`stage_history` cover the new stage. New `tests/test_private_chat.py::test_pv_range_first_then_list_then_select` + `_resolve_window`/`_requested_end` unit checks; `tests/test_private_chat.py` **61 passing**; full suite **`246 passed, 23 failed`** (same documented stale failures). No live call; needs an app-server restart to load live.
>
> **Previous: PV download UX pass — range listing, larger list, undo/back, honest failure/done, quota reminder, rate-limit colour + joined-groups picker (2026-12-29, offline-verified; no schema/DB change):** seven requested PV downloader improvements, all in `private_chat.py`/`pv_downloader.py`/`config.py`/dashboard template. The PV download form now echoes the selected posts before the quality step, defaults `PV_DOWNLOAD_MAX_ITEMS` to **200**, keeps a `stage_history` undo/back stack in the existing `pv_download_requests.entries` JSON (no migration), surfaces a request-level main failure reason and emits `pv_downloader._maybe_notify_done` «پایان فرایند ارسال» only after **every** item has a real bridge `ok=true` result, reminds the user of the plan/remaining quota and stops honestly when the count exceeds it, adds a `rate_limited` flag coloured red on `/dashboard/private`, and shows the complete numbered list of the account's joined groups/channels (`joined_destinations`) as the destination picker (delivery only to `target_peer_id`). `tests/test_private_chat.py` **60 passing**; full suite **`245 passed, 23 failed`** (same documented stale failures). No live call; needs an app-server restart to load live.
>
> Previous: **YouTube login crash fix — process-isolated cookie harvest (2026-12-29, offline-verified; no schema/DB change):** the app closing on YouTube login was root-caused: the cookie harvester ran **inside the app's asyncio/uvicorn loop**, whose synchronous DevTools-readiness polling (`_cdp_ready` — blocking `urllib`/`time.sleep` for up to 30 s) froze the loop ~35 s, killing uvicorn's accept task (`OSError: [WinError 64]` / `Task was destroyed but it is pending! IocpProactor.accept ... accept_coro was never awaited`), so the server stopped accepting and the `run_herby.py` watchdog restarted it. It now runs in a dedicated **worker process** (`app/bot/services/yt_login_worker.py`, spawned by `start_harvest`/`_harvest_supervise` via `subprocess.Popen`), verified live: triggering the harvest left `/health` **100 % responsive (0/30 probes over 60 s)** vs ~35 s frozen + 20 timeouts before. Hardening: the profile dir is **absolutised** (`_harvest_profile_dir`; Chrome silently exits on a relative `--user-data-dir`, which had made the browser never appear), a cached CDP port file (`yt_login_port.txt`) lets a repeat click **reuse the open window** (`_existing_harvest_port`/`_remember_harvest_port`; a handed-off instance returns an honest `browser_busy`), `asyncio.wait_for` (20 s) bounds `connect_over_cdp`, the supervisor **kills** the worker after a hard deadline (`proc.wait(timeout=max(60, timeout+60))`), worker output goes to `logs/harvest_worker.out|.err` (not pipes), and the worker has its own watchdog. `tests/test_downloader_plugins.py` **20 passing**. No live bridge/provider/download call beyond the harvest browser; needs an app-server restart to load live.
>
> Previous: local bgutil PO-token provider server + real-browser YouTube login (2026-12-29, offline-verified; no schema/DB change):** the PV downloader now runs the bgutil **provider server** itself. `app/bot/services/downloader_plugins.py` gained `pot_server_dir()/port()/built()/running()/status()`, `start_pot_server()` (real `node build/main.js --port 4416`), `stop_pot_server()` and `ensure_pot_server()`; the app lifespan autostarts it (`PV_DOWNLOAD_POT_AUTOSTART` default true, `PV_DOWNLOAD_POT_PORT` 4416, `PV_DOWNLOAD_POT_SERVER_DIR`) so the `bgutil:http` plugin (default base_url `http://127.0.0.1:4416`) answers with no extra flag. The server source is cloned and built under `tools/bgutil-pot-provider/server` (git-ignored) by new `scripts/build_pot_provider.cmd` (`npm ci && npx tsc`); it was built and verified (`GET /ping` → `{server_uptime, version:"2.0.2"}`) and yt-dlp lists `bgutil:http-2.0.2 (external)`. The **cookie harvester** now opens the operator's **real system browser** (a normal Chrome/Edge window, not a sandboxed/automation webview Google blocks) and reads cookies back over CDP (`_harvest_real_browser`), falling back to the Playwright context only if no system browser exists. New dashboard routes `POST /api/private/plugins/pot-server/start|stop`; the «🧩 افزونه‌های دانلودر» card gained «روشن/خاموش کردن سرور provider» + server status. Honest: a POT token does not break IP-based login walls — a signed-in cookie is still needed.
>
> Previous: **Latest: downloader plugins + YouTube auth (POT provider + cookie harvester) (2026-12-29, offline-verified; no schema/DB change):** the PV downloader is now plugin-based (`app/bot/services/downloader_plugins.py`, ordered by `PV_DOWNLOAD_PLUGINS`). It adds the bgutil **PO-token provider** plugin (`pot_extractor_args()` → `--extractor-args youtubepot-bgutilhttp:base_url=…` / `youtubepot-bgutilscript:script_path=…`, threaded into every YouTube attempt by `download_command`), a self-contained **Playwright cookie harvester** (`start_harvest`/`harvest_youtube_cookies`) that signs into YouTube once and writes a verified Netscape `cookies.txt`, the `verify_youtube_cookies`/`cookies_to_netscape`/`managed_cookies_verified` helpers, a real `pip install` endpoint for the bgutil plugin, and a `/dashboard/private` «🧩 افزونه‌های دانلودر» card + `/api/private/plugins*` and `/api/private/cookies/harvest` routes. New config `PV_DOWNLOAD_PLUGINS`/`PV_DOWNLOAD_POT_PROVIDER_URL`/`PV_DOWNLOAD_POT_PROVIDER_SCRIPT`. Honest: no plugin bypasses YouTube's server-side bot wall by itself. `tests/test_downloader_plugins.py` **8 passing**; full suite **`229 passed, 23 failed`** (same documented stale failures). No live call; needs an app-server restart.
>
> Previous: **YouTube "Could not copy Chrome cookie database" (yt-dlp issue #7271) fix (2026-12-29, offline-verified; no schema/DB change):** `pv_downloader._cookies_args(*, browser=True)` can drop the live-browser cookie read while still using a `cookies.txt`; `_common_args`/`_run` thread `cookies_from_browser` and a new `_run_with_cookie_fallback` retries an attempt once without `--cookies-from-browser` on the copy error (a plain file copy never hits the browser DB lock), with `probe` using the same fallback. `is_cookie_copy_error`/`_COOKIE_COPY_MARKERS` + `classify_ytdlp_error`=`cookie_copy` yield an honest Persian `explain_download_error`. Honest: no bypass of the lock or the bot wall. `tests/test_private_chat.py` +1; full suite **`221 passed, 23 failed`** (same documented stale failures). No live call; needs an app-server restart.
>
> Previous: **per-user download limit + saved presets/queue + custom YouTube fallback + anti-refusal AI (2026-12-29, offline-verified; migration `0010_pv_limits_presets` APPLIED to the live DB after backup `backups/herby-20261229T003000Z.db`):** four-part pass. **(1)** A per-user **download-limit control** — new nullable `private_chat_contacts.download_limit_override` (NULL = plan limit, `0` = unlimited) + `download_quota_reset_at`; `subscriptions.effective_pv_monthly_limit`/`download_quota_reset_at` + reset-aware `pv_posts_used_this_month(since=)` enforce it at `private_chat._download_preflight`; `POST /api/private/contacts/{id}/limit` («کم/زیاد/ریست/صفرکردن مصرف») + per-row −/+/↺/۰ buttons on `/dashboard/private`. **(2)** A **ready list** — new `pv_download_presets` table + `app/bot/services/pv_presets.py`: named recipes (source+count+quality+lang+tag) run in the chat by name/«دانلود ۱» (`match_preset`) with **no menu** (`_run_preset`), a per-user **default profile** auto-applied to a multi-link message (`_run_link_queue`), and CRUD `GET/POST/PATCH/DELETE /api/private/presets` + a dashboard card. **(3)** A **custom YouTube extractor** — new `app/bot/services/pv_custom.py` (dependency-light progressive-URL downloader) used as a fallback when yt-dlp is unavailable/blocked (`PV_DOWNLOAD_CUSTOM_EXTRACTOR`, default true); cookies can be uploaded from the dashboard (`POST/GET /api/private/cookies` → `<PV_DOWNLOAD_DIR>/pv_cookies.txt`, auto-used by `_cookies_args`). Honest: it cannot bypass YouTube's server-side bot wall. **(4)** **Anti-refusal AI** — new `app/bot/services/ai/style.py` (`ANTI_REFUSAL_PROMPT` + `looks_like_knowledge_refusal` + a one-shot `web_search` retry) appended to every system prompt and wired into the group agent + PV chat so Herby searches/analyses instead of refusing. Migration `0010_pv_limits_presets` applied after backup; DB head **`0010_pv_limits_presets`** (43 tables, integrity ok, fk_check 0; existing rows + the seven-permission lock state preserved). New `tests/test_ai_anti_refusal.py` **6 passed**; `tests/test_private_chat.py` +6; full suite **`213 passed, 23 failed`** (same documented stale failures). No live bridge/provider/download/Ollama call; needs an app-server restart to load live.
>
> Previous: **PV selection + group games/image + dashboard quick-jump + concurrent queues + cookie auto-detect (2026-12-29, offline-verified; no schema/DB change):** **(1)** `private_chat._classify_count_input` (→ `all`/`range`/`single`/`count`/`invalid`) + `_resolve_count(text, entries, *, allow_ranges=True)` add **single-item** selection («فقط 30»/«شماره ۳۰»/«#30» via `_SINGLE_KEYWORDS`; a bare number still = last N) and gate **range/all** selection by the PV plan's `posting_ranges` (silver/gold), with `_handle_download_menu` returning an honest `download_range_locked` and `_count_menu_text` showing plan-aware hints. **(2)** new `app/bot/services/games.py` (`AVAILABLE_GAMES`/`play`/`menu_text`: dice/coin/RPS/random-number/lottery/riddle; pure local `random`) wired into `herby_commands.handle_text_command` after `config` load, gated by `subscriptions.group_feature(config, "games")` (locked intent `fun_game_locked`). **(3)** `natural.parse_natural` now emits `fun_image` (wired `_parse_image_command`) and `herby_commands._dispatch_extended_command` handles it via `media.generate_image` → `send_photo`, gated by `group_feature(config, "image_gen")`; `HELP_TEXT` documents both. **(4)** `GROUP_PLANS` gains `games`/`image_gen` flags (bronze `False`, silver/gold `True`) + catalog entries. **(5)** `app/templates/dashboard/base.html` gains a floating 🧭 quick-jump panel (auto-lists `[data-jump]`, `details.card` summaries and `.card` h2/h3; inline CSS/JS; the PV gate card is tagged `data-jump="🔒 شرط‌ها (شرط دانلود)"`). **(6)** `pv_downloader` gains `PV_DOWNLOAD_CONCURRENCY` (default 3) + `_spawn_download_tasks`/`_download_request_task`/`_INFLIGHT_REQUESTS`/`_WORKER_TASKS`: each request downloads in its own `AsyncSessionLocal` via `process_download_queue(db, request_ids=[…])`, the worker loop returns immediately and `stop_download_worker` cancels children (serial path kept for tests). **(7)** `PV_DOWNLOAD_COOKIES_AUTO_BROWSER` (default true) + `detect_cookie_browser()`/`_cookies_args()` auto-detect Chrome/Edge/Brave/Vivaldi/Opera/Chromium/Firefox and pass `--cookies-from-browser` when nothing is configured; `tool_status` exposes `cookies_browser`/`cookies_auto_browser`. `tests/test_private_chat.py` **47 passed** (3 new); new `tests/test_group_games_image.py` **5 passed**; full suite **`207 passed, 23 failed`** (same documented stale failures; the image-parser test now passes). No live bridge/provider/download/Ollama call; needs an app-server restart to load live.
>
> Previous: **subscription / plan system (2026-12-29, offline-verified; migration `0009_subscriptions` APPLIED to the live DB after backup `backups/herby-20261228T211310Z.db`):** new `app/bot/services/subscriptions.py` is the single source of truth for two plan families — group management (`GROUP_PLANS`: bronze/silver/gold) and downloader & chatbot/PV (`PV_PLANS`: free/bronze/silver/gold) — with resolution (`group_plan_code`/`pv_plan_code`, NULL → `SUBSCRIPTION_DEFAULT_*`, default `gold`), feature/quota/quality helpers (`group_feature`/`pv_feature`/`pv_max_height`/`quality_options_for`/`pv_monthly_limit`/`pv_posts_used_this_month`/`pv_chat_daily_limit`/`pv_chat_used_today`) and `catalog_payload`. Storage is additive nullable `subscription_plan` (`String(20)`) on `group_configs`/`private_chat_contacts`. The dashboard adds `/dashboard/subscriptions` (`app/templates/dashboard/subscriptions.html`, nav «🏆 اشتراک‌ها») + `GET /api/subscriptions` + `POST /api/subscriptions/groups|pv` (manage-global, audited). Enforcement is at real choke points only (group schedule/AI config 403; PV quality/monthly-post/daily-chat quotas + web-search/non-text/canned/part-split/destination/Instagram gating via `_start_download_request`/`_handle_download_menu`/`process_private_event`/`process_due_canned_messages`; `pv_downloader.download_command`/`_download_attempts` thread the plan `max_height`). Honest: enforced locks are the seven real Eitaa permission locks (all group plans include them); "36 content locks" is catalog metadata. `tests/test_subscriptions.py` **9 passed**; full suite **`187 passed, 25 failed`**. No live call; migration not applied live.
>
> **Latest creator-identity pass (2026-12-28, no schema/DB change):** new `app/bot/services/ai/identity.py` centralizes Herby's identity. `CREATOR_NAME_FA`/`CREATOR_NAME_EN` = «حسین چمن»; `IDENTITY_PROMPT` (creator/owner is «حسین چمن», be proud, never tolerate insults at him) is appended to **every** system prompt — `ai/context.py::build_agent_system_prompt`, `herby_commands._AI_RULES`, `herby_agent.run_agent` (no-group branch) and `private_chat._pv_system_prompt` — so the group agent, group chatbot, dashboard chat (`POST /api/chat`), simulator and PV all share it. A deterministic Persian guard `creator_guard_reply`/`is_creator_insult`/`mentions_creator` (NFKC + Persian letter folding, ZWNJ/diacritics stripped, conservative *creator-name + insult* match) returns a firm defence that never echoes the insult; it is called first in `herby_commands.handle_text_command` (intent `creator_guard`), in `group_chat.process_group_event` (a creator insult is answered even when the bot was not tagged) and in `private_chat.process_private_event` (intent `creator_guard`). This is prompt + text only — no management action, no fabricated claims. Offline `tests/test_creator_identity.py` **23 passed**; full suite **`173 passed, 25 failed`** (same 25 documented stale failures). No live Ollama/Eitaa call; needs an app-server restart to load live.
>
> **Latest PV download-gate / scheduled ready-messages / feature-locks / Instagram pass (2026-12-28, migration `0008_pv_gate_canned` applied):** additive migration `0008_pv_gate_canned` (applied to live `herby.db` after backup `backups/herby-20261228T183042Z.db` (+ manifest; `match: true`, integrity ok, fk_check 0)) adds the `pv_canned_messages` table (`title`/`text`/`interval_minutes`/`enabled`/`last_sent_at`/`next_run_at` indexed/`sent_count`/`last_error`/`created_by`) plus additive columns on `private_chat_settings` (`web_search_enabled`/`canned_enabled`/`nontext_reply_enabled` default true, `download_gate_enabled` default false, `download_gate_text` nullable) and `private_chat_contacts` (`download_approved` default false, `download_gate_status` `none|pending|approved|rejected`, `download_gate_note`, `download_gate_requested_at`/`download_gate_decided_at`/`download_gate_decided_by`). Features: (1) a **download gate** — an admin-authored condition shown to a user who attempts a download, queued for **manual dashboard approval** (`register_download_gate_request` → `download_gate_status="pending"`; `decide_download_gate` via `POST /api/private/contacts/{id}/gate`; only `download_approved=true` unlocks, a reject re-locks; feedback is queued to the bridge outbox only); (2) **scheduled ready messages** — dashboard-authored `PvCannedMessage` rows each broadcast on their own `interval_minutes` by `process_due_canned_messages` (from `pv_downloader._worker_loop`) to every enabled non-blocked PV contact via `bridge_service.enqueue_private_text`, advancing `next_run_at` regardless of reachability (never claimed delivered); (3) **five PV feature locks** — `ai_enabled`, `web_search_enabled`, `downloader_enabled` (incl. gate), `canned_enabled`, `nontext_reply_enabled` (off → empty reply, intent `nontext_locked`); (4) **Instagram** handled like YouTube (`pv_downloader.PLATFORM_OPTIONS`/`detect_platform`/`is_instagram_url`; a topic-only Instagram request is answered honestly that a link is required); (5) an always-shown **download intro** (`private_chat._download_intro_text`/`_with_intro`) prepended to the first download menu, offering **either** a topic (YouTube search) **or** a channel/post link with its platform. New endpoints (manage-global only): `GET/POST /api/private/canned`, `PATCH/DELETE /api/private/canned/{id}`, `POST /api/private/contacts/{id}/gate`; `build_overview` returns `canned_messages`/`canned_count` and `gate_pending_contacts`/`gate_pending_count`. **No new config keys** (reuses `PV_*`). Offline `tests/test_private_chat.py` **30 passed**; full suite **`145 passed, 25 failed`** (same stale failures). No live bridge/provider/download/Ollama call; needs an app-server restart (`private_chat`/`pv_downloader`/`dashboard`/`models`/`schemas`) + dashboard re-serve, and the earlier enhancement pass still needs an app-server + bridge (`_resolve_outbox_target`) restart (bridge restart authorized; app-server restart left to the user). No commit/push/deploy.
>
> **Latest PV video-analysis removal + concurrent-PV + outbox-declog pass (2026-12-28, no schema change):** the PV **video-analysis** workflow was removed end-to-end — `app/bot/services/private_chat.py` (approval state machine, `video_job_dict`/`reconcile_video_jobs`, `_vision_complete`, `video_enabled`), `app/models/private_chat.py` (`PrivateVideoJob`) and `app/models/__init__.py`, `app/schemas/chatbot.py` (`frames`/`video_error`/`video_enabled`), `app/core/config.py` (`PRIVATE_CHAT_MAX_VIDEO_MB`/`PRIVATE_CHAT_VIDEO_FRAMES`), `app/bot/services/eitaa_bridge.py` (`enqueue_private_video`), `scripts/eitaa_bridge.py` (`_send_video`/`JS_VIDEO_SEND`/`_pv_extract_frames`/`JS_PV_FRAMES`, the `kind=="video"` outbox branch, `sendVideo`/`pvExtractFrames`/`pvFetchMediaBytes`) and the dashboard video card. Inbound non-text PV media now returns an honest «پشتیبانی نمی‌شود» reply (no frame extraction, no vision caption, no re-upload). The unused `private_video_jobs` table stays in the applied `0006_private_chat` migration (no new migration). A stale `kind="video"` outbox item falls to the bridge `else` branch (error result + removed), so it cannot wedge the queue. **Concurrency:** `poll_private()` dispatches each active PV user to its own `asyncio` task (`_process_private_user`, guard `self._pv_tasks`, done-callback, cancelled on teardown) so a slow AI/web-search reply never blocks other DMs or the group lane. **Outbox declog:** the fast lane launches a single background outbox task (`_run_process_outbox`, `self._outbox_task`) instead of awaiting `process_outbox()` inline, so a large upload cannot stall the main loop. Offline `tests/test_private_chat.py` **21 passed**; full suite **`136 passed, 25 failed`**. No live Eitaa/Ollama/provider call; live server + bridge need a restart.
>
> **Previous PV fast pulse/reload + never-close bridge pass (2026-12-28, no schema change):** the bridge main loop in `scripts/eitaa_bridge.py` is now tick-sliced (`EITAA_BRIDGE_TICK_INTERVAL`, default `0.2s`) into independent lanes: a **1-second PV pulse** (`EITAA_BRIDGE_PV_POLL_INTERVAL`, default `1`) plus a **1-second PV dialog reload** (`EITAA_BRIDGE_PV_RELOAD_INTERVAL`, default `1`) run regardless of the 2s group poll (`EITAA_BRIDGE_POLL_INTERVAL`). `listPrivateDialogs` now returns each dialog's newest message id (`top_message`) and `unread_count`, and `poll_private()` skips PVs whose `top_message` is not newer than the cursor, so only active DMs pay for a history fetch. `EITAA_BRIDGE_KEEPALIVE` (default true) wraps the session body: `BridgeRunner.run()` supervises `_run_session()` and relaunches/reconnects on a closed browser, lost session or page crash with capped backoff (`EITAA_BRIDGE_KEEPALIVE_BACKOFF`/`_MAX_BACKOFF`), exiting only when the process is killed. Dashboard heartbeat clock + index/group bridge-status polls moved 10s → **1s**; `web/js/herbie.js` rebuilt and asset query bumped to `?v=3.3.0`. Group poll/60s group heartbeat unchanged (1s group heartbeats would spam groups). New offline tests in `tests/test_private_chat.py` (idle-PV skip, PV reload `top_message`, pulse/keepalive defaults); no live Eitaa call.
>
> **Latest Eitaa PV guided download-form + reply-send fix (2026-12-28, no schema change):** the PV download menu is now a guided **form** — content **kind** (shorts/long via `probe_kind`/`channel_tab_url` resolving YouTube `/shorts` vs `/videos`; other platforms filtered by `is_short`) → **last-N count** (`5`, `1,3-5`, `همه`) → quality → caption language → **tag** (placed under the caption; `compose_caption`) → background worker sends a bold `kind="file"` message with an emoji caption + tag. Form state lives in the existing `pv_download_requests.entries` JSON (no migration). The PV reply-send bug is fixed: `getPeerInput`/`getUserInput` resolve user ids via `appPeersManager.getInputPeerById()` (was a bogus `inputPeerChat` → `PEER_ID_INVALID`), and `ensure_installed` covers `sendText`; live-verified `ok:true` for `@HoseinChaman`. `tests/test_private_chat.py` **21 passed**; full suite **`136 passed, 25 failed`**.

>
> **Eitaa PV downloader enhancement pass (2026-12-28):** the in-chat download form gained (a) a raised post cap — `PV_DOWNLOAD_MAX_ITEMS` default **50** (max 200), the count menu/list shows up to it and accepts `A تا B`/`A to B`/`A-B` ranges; (b) two genuinely optional steps — **caption language** (skip → `off`) and a yes/no **link/header message** before each file; (c) a **destination** step — the user is told to add HERBIE to the target group/channel, then its link/@username/peer id is resolved from the live bridge `state["dialogs"]` and files/header go only there via a new outbox `target_peer_id` (negative peer; `_resolve_outbox_target` tags `dest:<peer_id>`), otherwise to the user's PV; and (d) bounded **notify-then-retry** for provider `Too Many Requests`/429 and bridge `FLOOD_WAIT` (`PV_DOWNLOAD_RATE_LIMIT_RETRY_SECONDS` default 300, `PV_DOWNLOAD_MAX_RETRIES` default 6; item `status="retrying"`, retry state in `result_detail` JSON; a send-side limit re-queues the on-disk file without re-downloading). **No schema change** (form/destination state lives in the existing `pv_download_requests.entries` JSON). Offline `tests/test_private_chat.py` **25 passed**; full suite **`140 passed, 25 failed`** (same stale failures). No live download/destination/retry call; needs an app-server + bridge restart to load. No commit/push/deploy.
>
> **Eitaa PV open-access chatbot + media-downloader pass (2026-12-28):** migration `0007_pv_downloader` (additive; applied to live `herby.db` after backup) turns PV from allowlist-only into an **open-access chatbot** (`private_chat_settings.open_access` default true — any non-`blocked` sender is auto-registered as an `auto_discovered` `private_chat_contact` and replied to; `private_chat_contacts.blocked` refuses a sender even in open access; `open_access=False` restores allowlist-only) and adds the `pv_download_requests`/`pv_download_items` tables. New `app/bot/services/pv_downloader.py` performs **real** downloads via `yt-dlp` (installed) + a static `ffmpeg` (`tools/ffmpeg/bin/ffmpeg.exe`, or `PV_FFMPEG_PATH`) for YouTube and any yt-dlp-supported site: a URL/channel → `probe` lists posts → the user picks post(s), quality and caption language in-chat → a background asyncio worker (`start_download_worker`/`stop_download_worker` in `app/main.py` lifespan; `process_download_queue`) downloads each item and queues a `kind="file"` outbox item with a Gemma-4 caption. New bridge file path: `enqueue_private_file` carries a `media_path` restricted to `MEDIA_DIR`/`PV_DOWNLOAD_DIR`, sent via new `sendFile`/`JS_FILE_SEND` (`sendFileBytes`) → result file; `reconcile_download_items` marks `sent` only from a real bridge result (`ok=true`). In open-access mode `poll_private()` polls every discovered PV dialog (skips blocked) and answers the newest message of a brand-new dialog instead of skipping its backlog. Dashboard `/dashboard/private` gains open-access/downloader toggles, tool status, block/auto badges and a download archive; new `GET /api/private/downloads`, `POST /api/private/downloads/{request_id}/cancel` (manage-global only). Offline `tests/test_private_chat.py` **19 passed**; full suite **`134 passed, 25 failed`** (same stale failures). No live Eitaa/YouTube/download/Ollama/provider call; live server needs a restart for the new routes/file path; no commit/push/deploy.
>
> **Previous — Eitaa private-chat (PV / DM) pass (2026-12-28):** new migration `0006_private_chat` (additive; applied to live `herby.db` after backup) adds `private_chat_settings`, `private_chat_contacts`, `private_chat_messages`, `private_video_jobs`. Inbound PV frames arrive at `POST /api/v1/webhook/eitaa/pv[/{peer_id}]` (same `X-Herby-Secret` guard) → `app/bot/services/private_chat.py::process_private_event`, which handles PV peers (sender must equal peer; otherwise honest `ignored`), replies via the single local Gemma 4 engine with a PV-scoped prompt and only the non-admin `web_search` tool (no group tools/permissions), and stores per-contact history. *(The video frames / `awaiting_confirm` / re-upload workflow described here was later removed 2026-12-28.)* `scripts/eitaa_bridge.py::poll_private()` runs after group polling, reads only the dashboard-written PV file (`EITAA_BRIDGE_PV_FILE`), paginates each pollable PV (first-sight binds to newest; no backlog replay), forwards to the webhook, sends the returned reply, and tags state/recent as `pv:<user_id>` so PV never leaks into group panels. Dashboard `/dashboard/private` + APIs (`GET /api/private`, `/api/private/bridge/status`, `/api/private/dialogs`, `PATCH /api/private/settings`, `GET/POST /api/private/contacts`, `PATCH/DELETE /api/private/contacts/{id}`, `POST /api/private/reconcile`); `/api/private` is manage-global only. Offline `tests/test_private_chat.py` **13 passed**; full suite **`128 passed, 25 failed`** (same stale failures). Live Eitaa PV receive/send untested; live server needs a restart for the new routes; no commit/push/deploy.

> **Previous dashboard 3.2 pass — bridge recreate + add-group reliability (2026-12-28):** main dashboard now has `#mainBridgeCard` and a hero `data-bridge-restart` button calling new global `POST /api/bridge/restart` (`BridgeRestartRequest(login=True, headed=True)`, manage-global only via `_GLOBAL_ADMIN_MUTATIONS`) and `GET /api/bridge/status` (shared overview). `eitaa_bridge.restart_bridge` stops any running bridge process tree first (headless included, waits for process/profile release), then spawns a fresh `--login` headed bridge and reports honest stop/start/PID details; group-page login sends `restart: true` through `POST /api/groups/{id}/bridge/start` (`BridgeStartRequest.restart`) so a running headless bridge is replaced; non-restart calls still use `spawn_bridge`. Browser opening/login is confirmed only from bridge state-file polling, never spawn alone. Add-group submit is guarded against stale/missing shared JS: `apiFetch` has a default 25s AbortController timeout + Persian errors; index inline handler carries self-contained fetch/alert/JSON fallbacks with timeout + CSRF header + 401 redirect, normalizes `eitaa.com/...` links to `https://`, shows progress/errors and restores the button. Asset query bumped to `?v=3.2.0`. No schema/migration change (`0005_part10_runtime`); offline suite `115 passed, 25 failed` (+2 tests in `tests/test_group_connection.py`, same stale failures); isolated Playwright temp-server check verified mocked restart `{login: true, headed: true}`, manual add-group redirect and blocked-`herbie.js` fallback with no console errors. Live Eitaa bridge restart/browser login untested; live `:8000` needs a restart for new backend routes (user had already restarted it at 13:21:59 restoring `/static/*`); no commit/push/deploy.

> **Previous — dashboard 3.1 + multi-group connection pass (2026-12-28):** dashboard sources moved to `web/` and are built with Node (`package.json` 3.1.0, `scripts/build_dashboard.mjs`, esbuild + three.js) into `app/static/` with self-hosted Vazirmatn/Lalezar woff2 fonts in `app/static/fonts/` (CSP-safe, no CDN; asset URLs were `?v=3.0.0` until the 3.2 bump). `herbie-3d.js` now renders the backdrop with Three.js (reduced-motion/hidden-tab/DPR guards + WebGL fallback). New group onboarding: index `#addGroupForm` creates groups (`POST /api/groups`, honest `bot_is_admin=False`) and optionally binds a chosen Eitaa dialog; `GET /api/bridge/dialogs` (manage-global only, groups/channels only, no private chats) feeds pickers on the index and inside the shared group `#bridgeCard` (start/stop bridge, bind/unbind, dialog list, 10s poll). Group edit uses `PATCH /api/groups/{id}`; `GET /api/system/status` returns `bridge` summary + principal-scoped `groups[]` connection overview. No schema/migration change (`0005_part10_runtime`); offline suite `113 passed, 25 failed` (+2 new tests in `tests/test_group_connection.py`, same stale failures); isolated Playwright visual check on a temp server verified fonts/Three.js/no console errors/bound+unbound pages/mobile width. No live Eitaa/provider calls, no live-server restart, no commit/push/deploy.

> **3D dashboard / rebrand pass (2026-12-28):** shared CSS/JS extracted to `app/static/` served by the `/static` StaticFiles mount (correct MIME, long cache for static hits, `no-store` elsewhere, security headers intact); templates load `?v=3.0.0`; dependency-free canvas starfield, CSS 3D tilt/glare/cube/aurora (later upgraded to Three.js + Vazirmatn/Lalezar in the 3.1 pass above); new `/dashboard/account` page and auth endpoints (`POST /api/auth/change-password`, `GET /api/auth/sessions`, `POST /api/auth/sessions/revoke-all`); remember-me session TTL (`DASHBOARD_SESSION_REMEMBER_TTL_HOURS`, default 720h); English display brand H.E.R.B.I.E with internal identifiers unchanged; app version 3.0.0.

> **Eitaa-only cleanup/dashboard/curse-word pass (2026-12-27):** templates redesigned (glass/gradient visual system, tabs, command-reference tab from `dashboard.py::COMMAND_SECTIONS`, collapsible update panel, animations, branded login, 10-second heartbeat; pre-existing IDs/JS helpers preserved); seven Eitaa permissions remain in `locks.py`; legacy feature modules/commands removed from routing/UI. Curse-word list lives in existing `word_filters` (`category="insult"`, `action="delete"`) and is managed via `/api/groups/{id}/curse-words`; `group_chat.py` stores bounded inbound text in `service_cache` (`namespace="inbound_message_index"`, max 500/group, 7-day TTL) for local auto-enforcement; `security.evaluate_and_enforce` auto-queues bridge `delete_message`. `cleanup_curse_words` (`«پاک‌سازی کلمه»`) and dashboard cleanup use a full-history bridge action whose JS paginates the entire group history, Persian-normalizes and matches curse filters, deletes matched messages in 100-message chunks, and returns confirmed `scanned`/`matched_count`/`deleted_count`/`failed_count`/`complete`; non-bridge paths queue the action and report honest `pending_bridge` (deletion remains unconfirmed until bridge execution results). `purge_messages` (`«پاک‌سازی n»`) paginates unique mids until exactly `n` newest messages, deletes in 100-message chunks, refuses honestly if fewer than `n` exist, and announces confirmed counts only from bridge execution results. No schema/migration change; offline verification `98 passed, 26 failed` (26 stale removed-feature/old-UI tests), `tests/test_curse_words_cleanup.py` 6 passed, bridge JS mock-harness checked; no live Eitaa/provider call performed.

> Code-verified 2026-12-26, updated after the Parts 01–10 implementation pass and the unified local AI architecture pass (2026-12-27). Earlier sections describe the pre-implementation baseline and original design; **§16 records the implemented architecture and current status**, and **§18 records the unified local Ollama + Gemma 4 engine**. Specification requirements live in `HERBY_FEATURE_SPECIFICATION.md`; status in `HERBY_IMPLEMENTATION_STATUS.md`; schema in `HERBY_DATABASE.md`.

## 1. High-Level Overview

```text
Eitaa Web (web.eitaa.com)
        │  Playwright / signed-in browser profile
        ▼
scripts/eitaa_bridge.py  ── HTTP POST events ──►  FastAPI app (app/main.py)
        │                                         ├─ /api/v1/webhook/eitaa/{group_ref}
        │  reads outbox files (data/…)            ├─ /dashboard + /api/... (Jinja2 + JSON)
        ◄─ writes replies/actions via account ────┤   └─ dashboard APIs
                                                  ├─ Unified AI engine (Ollama + Gemma 4)
                                                  ├─ Command/NLU engine
                                                  └─ SQLAlchemy async DB
                                                       (SQLite herby.db default; PostgreSQL supported)
```

- **Application:** FastAPI + Jinja2 dashboard, entry point `app/main.py`, version 2.1.0.
- **Messaging reality:** Eitaa operates through the local signed-in Web bridge (Playwright + Chrome/Edge) and a file-based outbox. Eitaayar public API is retired/not used. Telegram is a legacy stub (webhook returns 503).
- **Persistence:** SQLAlchemy 2.x async ORM, SQLite default (`herby.db`) or PostgreSQL; Alembic migrations. Local `herby.db` is at head `0008_pv_gate_canned` after additive `0002`–`0008` migrations (see `HERBY_DATABASE.md`).
- **AI (current, 2026-12-27):** `app/bot/services/ai/` — one local `OllamaEngine` (default model `gemma4:e4b-it-qat`, native `/api/chat` + `/api/tags`, thinking explicitly off unless `OLLAMA_THINK=true`), shared `context.py` (messages, `ai_conversations` history, agent system prompt) and `tools.py` (schemas + permission-gated execution). Used by group chat, dashboard chat, simulator, agent loop and health checks. There is no cloud chat-LLM provider chain; `herby_agent.py` only holds the tool loop. Image generation is an isolated media service in `image_gen.py` (`ImageGenerator`, NVIDIA NIM FLUX.2 Klein); TTS/translation providers are separate feature services. (The §3 description below of `AIGateway`/cloud providers is historical baseline; see §18 for the current engine.)
- **Preserved invariant:** seven-permission group lock/unlock semantics in `app/bot/services/locks.py` must not be rebuilt or altered.

## 2. Core Request & Event Flow

### 2.1 Inbound Eitaa group event

1. `scripts/eitaa_bridge.py` polls bound groups from the signed-in Eitaa Web session and converts messages/service events. Conversion helpers live in `app/bot/services/eitaa_bridge.py` (`convert_web_message`, `BridgeEvent`, `SentTracker`).
2. Bridge posts an event to `POST /api/v1/webhook/eitaa/{group_id or chat_id}` (or flat `/api/v1/webhook/eitaa`). Auth uses header `X-Herby-Secret` matched against `EITAA_WEBHOOK_SECRET` (fallback `DASHBOARD_SECRET`), constant-time compare. See `app/api/v1/endpoints/webhooks.py`.
3. `_handle_inbound` resolves the group, creates an `OllamaEngine()`, closes it after the request, and calls `process_group_event()` in `app/bot/services/group_chat.py` with `source="webhook"`.
4. `process_group_event`:
   - resolves user/admin context, ignores `is_bot` messages to prevent reply loops;
   - loads/creates `GroupConfig`, merges chatbot config with `CHATBOT_DEFAULTS` via `chatbot_config()`;
   - upserts member and records `message_stats` for save_stats events;
   - handles `member_join`/`member_leave` welcome/goodbye paths when enabled;
   - for `message` events evaluates triggers (`all`, `addressed`, `prefix`, `commands_only`) and whether the message is a command/addressed;
   - loads conversation history via `load_history()` for non-command chat;
   - calls `handle_text_command()` in `app/bot/services/herby_commands.py`;
   - persists history via `save_history()` only when the result intent is `chat` with a real provider;
   - returns reply text + executable account `actions` to the caller;
   - for bridge events, the bridge itself sends a real reply to the triggering message and executes the returned actions through the signed-in account; non-bridge callers queue sends through outbox helpers.
5. `scripts/eitaa_bridge.py` reads outbox items (`data/eitaa_bridge_outbox*`), executes send/action items, and writes results (`data/eitaa_bridge_outbox_results`).

### 2.2 Dashboard event simulation and chat

- `POST /api/groups/{id}/chatbot/simulate` creates a synthetic `ChatbotEventRequest` and runs the same `process_group_event()` path with `source="simulator"`.
- `POST /api/chat` runs `handle_text_command()` directly for dashboard chat; persistent history is loaded/saved under `user_id="dashboard"` when a group is selected.
- `GET /api/ollama/status` calls `OllamaEngine.health()` and returns local engine reachability/model info without API keys.
- `PATCH /api/groups/{id}/chatbot/config` merges allowed chatbot fields into `GroupConfig.ai_config`.

### 2.3 Current command/NLU routing

`app/bot/handlers/natural.py` is a deterministic regex-normalizing parser (Persian + English/Finglish token normalization; includes uncommitted local English token edits that must be preserved). `parse_natural()` returns an intent plus extracted text/amount/target/duration fields.

`handle_text_command()` dispatches known intents to specialized in-process services rather than the LLM:

- fun/utility: weather, joke, fact, Hafez, daily quote, math, currency, bourse, news, image generation;
- stats/group summary;
- locks/unlocks and management commands (rules, welcome/goodbye settings, filters, auto-replies, admins/specials, bans, mutes, warnings, kick, pin, delete, purge, reputation, lists, summary);
- if the intent is unknown (or `allow_commands=False`), falls back to `run_agent()` in `app/bot/services/herby_agent.py` (LLM tool planner + history) or plain `gateway.chat()` when tools are unavailable.

Current limitations: no general intent/topic/confidence extraction, no ambiguity handling, no translation module, and incomplete coverage for every Part 05 example. Entertainment-only gaps (Part 06): existing `fun_joke`, `fun_fact`, `fun_hafez` are narrow parser commands backed by hardcoded local lists; no poetry command/module; no topic/style/poet extraction; several sample fa/en commands parse as `unknown` and fall through to the LLM agent. Image/audio gaps (Part 07): `fun_image` exists for several fa/en forms (colon sample «عکس بساز: ...» not matched), and there is no TTS intent/service at all. Search/news/weather gaps (Part 08): no general web-search/research intent or service; `fun_news` recognizes only narrow Persian news forms and `get_news()` returns 5 Mehr RSS titles; weather handles limited location/prefix forms and several sample fa/en weather requests fall through as `unknown`/generic AI. Calendar/translation/economic gaps (Part 09): only a one-way Gregorian→Jalali helper inside `welcome.py` (fixed Tehran timezone, welcome tags only) — no Hijri, reverse conversion, today commands, occasions/events, countdowns, or calendar intents; no translation service/language detection/reply-based translation or parser intents at all (`google_translate` appears only as an unrelated default on the unapplied `AudioGeneration.provider`); `get_currency()`/`get_bourse()` read hardcoded tgju `ajax.json` with fixed currency/gold/coin keys in toman and a static source label (no silver/other metals, timestamps, official-vs-free-market separation, adapters, cache/usage/history); Part 09 sample commands fall through as `unknown`/generic AI. Planned Part 05/06/07/08/09 additions expand the NLU/routing layer in front of the LLM fallback.

## 3. Historical Baseline: AI Provider Gateway (superseded 2026-12-27)

> **Superseded:** the cloud provider chain described here was removed in the unified local AI refactor. Current engine is documented in §18.

File was `app/bot/services/ai_provider.py` (removed).

### 3.1 Provider endpoints

| Provider | Protocol / calls | Default base URL / model | Credentials / activation |
|----------|------------------|--------------------------|--------------------------|
| NVIDIA NIM | OpenAI-compatible `POST /chat/completions`, tools supported; health `GET /models` | `https://integrate.api.nvidia.com/v1`; primary `qwen/qwen4-35b-a3b`, fallback `nvidia/nemotron-3.5-lightning-30b-a3b` | `NVIDIA_ENABLED=true`, `NVIDIA_API_KEY` |
| OpenCode | OpenAI-compatible `/chat/completions`; health `/models` | `https://opencode.ai/inference/openai/v1`; model from `OPENCODE_MODEL`/fallback env | `OPENCODE_ENABLED=true`, `OPENCODE_API_KEY`, non-empty model |
| OpenAI-compatible | OpenAI-compatible `/chat/completions`; health `/models` | `https://api.openai.com/v1`; `gpt-4o-mini` default | `OPENAI_API_KEY`; `OPENAI_BASE_URL`/`OPENAI_MODEL` configurable |
| Ollama (local) | **Ollama native** `POST /api/chat` with options (`temperature`, `num_predict`, `num_ctx`); health `GET /api/tags` | Current `.env`: `OLLAMA_ENABLED=true`, `OLLAMA_MODEL=qwen2.5:3b`, `OLLAMA_BASE_URL=http://localhost:11434`; code config defaults differ (`herby-persian`, disabled) | No API key sent by code; `OLLAMA_ENABLED` and base URL |

- Provider order: `AI_PROVIDER_ORDER` default/current `.env` order `nvidia,opencode,openai,ollama`. Providers absent/disabled/unconfigured are skipped; configured ones are tried in order, and each provider's model list is tried in sequence.
- **Important discrepancy:** Part 05 user description mentions OpenAI-compatible `http://localhost:11434/v1` with key `ollama`. Current code instead calls Ollama native `http://localhost:11434/api/chat` with no auth header. Preserve the current functioning path; any later protocol/key support must be explicit and env-backed, never hardcoded.
- Tool calling: `chat_with_tools()` passes tool definitions (OpenAI format; Ollama receives `tools` in native payload) and returns `CompletionResult` with `text`, `tool_calls`, `provider`, `model`. Thinking-capable Ollama models optionally receive `think` from `OLLAMA_THINK`.
- Reliability: `_post_json` uses per-endpoint timeouts (cloud ~35s default; Ollama 180s), retries once on 429/5xx/transport with short sleeps, raises on timeout so the next provider/model is tried. `_try_providers` skips empty responses and collects errors; all failures raise `AIUnavailable`, translated to friendly Persian fallback messages in `chat()`/agent.
- Health: `health()` probes each configured provider (`/api/tags` or `/models`, 6s timeout) and returns provider reachability/models/availability plus primary model and base URL; API keys are never returned.
- Errors are currently written to Python logging only (`herby.ai`, `herby.agent`, etc.), not to `ErrorLog`/DB.
- Image generation uses NVIDIA NIM FLUX.2 Klein (`NVIDIA_IMAGE_URL`, prompt max 800 chars, request body only `prompt`), independent of chat provider costs. `AIGateway.generate_image()` and `app/bot/services/image_gen.py` exist; output is queued as a photo action.

### 3.2 Legacy/unused AI paths

- **Historical:** `app/bot/services/ollama_service.py` (`OllamaService`) and `app/bot/services/ai_service.py` (`AIService`) were removed in the 2026-12-27 unified AI refactor; `OllamaEngine` is the single local engine and the compatibility alias `OllamaService = OllamaEngine` lives in `app/bot/services/ai/engine.py`.
- Part 05 consolidation must preserve current behavior while making provider/model/settings explicit and configurable.

## 4. Agent Tools and Management Safety (Current)

`run_agent()` (`herby_agent.py`) builds a system prompt from group info, lock/permission summary, saved rules, and group-level memory notes, loads last 12 history messages into the prompt, optionally adds quoted `reply_to`, and loops up to `AI_AGENT_MAX_TOOL_ROUNDS` (default 3) calling `gateway.chat_with_tools()`.

- Fixed tool allowlist: `rename_group`, `write_group_rules`, `set_group_description`, `lock_group`, `unlock_group`, `remember_note`, `generate_image`.
- `_execute_tool()` validates arguments (e.g., title length/empty checks, rules normalization, about length, prompt/non-empty note, lock profile via locked/open definitions) and returns actions; duplicate exact tool calls in one run are skipped.
- Permission gate: management tools are blocked unless `allow_management`, derived from `context.is_admin` in `run_agent`/`handle_text_command`; group chat passes `is_admin` from member/admin resolution. `group_chat` also checks `_MANAGEMENT_INTENTS` plus admin role when `admin_only_commands` is enabled.
- Lock tools call `apply_group_lock_state`/`apply_group_lock_state(..., full=True)`, preserving the seven-rights semantics and `_group_profile`.
- Deterministic safety fallback: if an explicit "write rules" request arrives and the LLM is down or did not call `write_group_rules`, `herby_commands` writes default Persian rules if permission allows.
- **Current gaps for Part 05:** `_MANAGEMENT_INTENTS` in `group_chat.py` is missing several management intents (e.g., promote/demote/unpin paths); LLM-selected tools execute immediately without a confirmation step for ambiguous/sensitive requests; no generic validation/confirmation workflow; no persistent `ActivityLog` writes (model unapplied); private-chat permissions are undefined because no private chat runtime exists.

Planned Part 05 10-step pipeline (spec P05-9): receive → detect intent → extract target/parameters → resolve reply/user → check executor permission → validate operation → run specialized handler → verify real result → record log/report → send answer. Ambiguous or sensitive operations must stop or ask confirmation; the LLM must never execute arbitrary code or bypass validation.

## 5. Memory & Context Architecture

### 5.1 Current behavior

- **Conversation history** — table `ai_conversations` (applied in `0001_initial`; 27 rows), keyed logically by `(group_id, user_id)` with JSON `messages`, `message_count`, `last_activity`, timestamps. There is no unique DB constraint on `(group_id, user_id)`.
  - `load_history()` returns at most `AI_CONTEXT_MAX_MESSAGES` (default 20) messages if `last_activity` is within `AI_CONTEXT_TTL_HOURS` (default 24); each message content clipped to 2000 chars; only `user`/`assistant` roles.
  - `save_history()` appends the turn, truncates user to 2000 / assistant to 3000 chars, trims JSON list to max 20, and creates/updates the row. It is best-effort (logs warning, rolls back, never breaks replies).
  - Prompt injection uses last 12 history entries (`_plain_messages`, `_ai_reply` also last 12).
  - Callers: `group_chat.process_group_event` for group free chat; dashboard `/api/chat` with `user_id="dashboard"`; tests cover round-trip and cross-user isolation.
- **Group-level memory notes** — `remember_note` agent tool appends strings to `group_configs.ai_config.memory_notes` (max 25 notes, each 500 chars); `memory_notes()` returns them and `build_agent_system_prompt` injects the last 10. This is group-scoped, not per-user; there is no edit/delete/list/clear UI or API.
- **Planned/declared but unused** — `GroupMemory` (`group_memories`) exists only in unapplied `0002_assistant`; no code reads/writes it. No summaries, user profile/preference storage, topic memory, selective retrieval, or token budgeting beyond env max tokens/context length.
- **In-process memory** — `group_chat` holds `_RECENT_EVENTS` (dashboard display, lost on restart), `_RECENT_BOT_MESSAGES`, and `_SENT_TRACKER`; `_RECENT_EVENTS` is intentionally not persistent. Bridge mapping/cursors/outbox are file-persisted under `data/` and `logs/`.

### 5.2 Planned Part 05 memory model (not implemented)

Layered, DB-backed memory scoped to group + user (and explicitly group-scoped where intended):

1. **Conversation window:** short recent turns for continuity; token-budgeted, never the full unbounded history.
2. **Conversation summaries:** compact summaries of older conversations/turns, persisted and refreshed when thresholds are reached; include topic/recency for retrieval.
3. **User preferences/profile facts:** explicit preferences the user asked to keep; user-scoped.
4. **Explicit remembered facts:** "remember this" records with category/source; editable and really deletable in DB.
5. **Topic memory:** related recurring-topic snippets used only when relevant.

Planned requirements: survive restart (DB); strict isolation so one user's memory is never returned to another; selective retrieval based on current intent/topic with token caps; summaries and dedup to avoid context bloat; sensitive-data rejection/permission checks; memory commands/APIs for remember/forget/show/edit/clear with confirmation and real deletion; delete/edit must confirm actual DB outcome. `group_memories` (from `0002`) is a usable foundation; summaries/usage may need additive tables/columns (see `HERBY_DATABASE.md`).

## 6. Personality, Reply Settings & Cost Controls

### 6.1 Current

- `GroupConfig.ai_config` accepted/validated fields (via `ChatbotConfigUpdate` + `chatbot_config`): `enabled`, `commands_enabled`, `ai_enabled`, `trigger` (`all|addressed|prefix|commands_only`), `prefix` (max 30 chars, default `هربی`), `admin_only_commands`. Unknown JSON keys are not strictly rejected/validated.
- System prompts are hardcoded Persian strings in `herby_commands._AI_RULES` and `herby_agent.build_agent_system_prompt`; no configurable tone/formality/length/language/humor/addressing/identity.
- Env cost/resource controls: `AI_MAX_TOKENS=800`, `AI_AGENT_MAX_TOKENS=1600`, `AI_AGENT_MAX_TOOL_ROUNDS=3`, `OLLAMA_NUM_CTX=4096`, `AI_CONTEXT_MAX_MESSAGES=20`, `AI_CONTEXT_TTL_HOURS=24`; no per-group token/request quotas, latency/token/cost accounting, response cache, summarization, or persisted provider error/last-request state.
- Reply delay is not configurable; no private chat runtime exists for Eitaa/Telegram (Telegram webhook stub 503).

### 6.2 Planned Part 05 settings (not implemented)

Extend validated per-group AI config with: reply enable/disable, trigger rules, max answer length, tone, default language, memory context amount, rate limits, response delay; personality traits (formal/friendly, short/detailed, humor, addressing style, group behavior, identity/intro); provider/model/endpoint preference where safe; usage limits. All settings must be editable in dashboard and backed by real DB/API behavior, with secrets only in environment variables.

## 7. Dashboard & Observability (Current)

- Dashboard HTML: `GET /dashboard` (index, AI status card), `GET /dashboard/groups/{id}` (group console, chatbot card, simulator, bridge card, config/locks/etc.), login/logout. Auth cookie/secret via `DASHBOARD_SECRET`; APIs depend on `verify_dashboard_secret`.
- Current chatbot API: `PATCH /api/groups/{id}/chatbot/config`, `GET .../chatbot/events`, `POST .../chatbot/simulate`, `POST /api/chat`, `GET /api/ollama/status`.
- Dashboard shows chatbot on/off, trigger, prefix, commands/AI/admin-only fields, simulator, recent in-memory events, and AI health/model badge from `OLLAMA_MODEL`/health route. No dedicated AI dashboard for provider priority/endpoint editing, personality, memory CRUD, usage/quotas, error history, last-request status, connection test, or test reply. API keys are not exposed.
- Part 05 requires a dedicated AI dashboard section with real backend wiring, connection test + test reply via real provider calls, errors/usage/last-request visibility, and no fake/simulated success responses.
- Part 07: no image-generation/TTS dashboard section or APIs exist (image actions return to `/api/chat`/simulator only, and `sent_to_group` on `/api/chat` means queued to outbox, not verified delivery); see §11 for planned controls/history/errors.
- Part 08: no web-search/news/weather dashboard section or APIs exist; existing fun replies are text-only via command paths, and there are no DB-backed service toggles, provider selection, languages, limits, cache duration, usage, provider status or error/request-history controls; see §12 for planned controls/history/errors.
- Part 09: no calendar, translation or economic-information dashboard section or APIs exist; existing welcome Jalali tags are internal and `fun_currency`/`fun_bourse` are plain text replies, with no DB-backed toggles, calendar-system/timezone selection, translation provider/languages, economic providers/currencies/commodities, update/cache intervals, last-successful-update, usage, provider status or error/request-history controls; see §13 for planned controls/history/errors.

## 8. Persistence, Restart & State

- DB-backed (survives restart): groups/configs, members, message stats, moderation/bans/restrictions, auto-replies, filters, AI conversations, and (once migrated/implemented) memory/settings/logs/scheduled actions.
- File-backed: Eitaa bridge map (`data/eitaa_bridge_map.json`), cursors (`data/eitaa_bridge_cursors.json`), profile (`data/eitaa_bridge_profile`), outbox/result dirs, bridge state/logs under `logs/`.
- In-memory only: `_RECENT_EVENTS` dashboard event feed, bot message ID cache, sent tracker cache; `fun.py` `_LAST_JOKE`/`_LAST_FACT` only track the last item per process (global, lost on restart, no per-group/user history; Hafez uses raw `random.choice`); no search/news/weather cache or usage history and no calendar/occasion/translation/market-data cache, last-success timestamp or update scheduler; scheduler no runtime wired (planned for Parts 02–09).
- Startup/shutdown: `app/main.py` lifespan queues Persian notifications to active groups through bridge outbox if enabled; `AIGateway` is constructed per request/operation and closed; config read from env at startup.
- Migration safety: ORM models from `app/models/features.py` reference tables/columns not present in the current DB until `0002_assistant` is applied; do not query them before backup/migration approval.

## 9. Planned Part 05 Integration Points (not implemented)

- **Provider/settings resolver:** env defaults plus DB-backed non-secret settings (`api_settings`) and validated per-group AI settings; support configurable protocol/endpoint/key references (secret value stays in env); persist errors/usage/last-request.
- **NLU router:** shared intent/entity/topic/confidence layer combining deterministic parser and LLM assistance; route to specialized modules (weather, facts, stats, translation, management, etc.) rather than always invoking the LLM; handle colloquial/mixed Persian-English and ambiguity.
- **Memory service:** user/group-scoped CRUD + summaries + selective retrieval + token budgeting + sensitive-data policy; commands and APIs; real delete confirmation.
- **Management pipeline:** 10-step validation/confirmation/audit flow with completed intent coverage and persistent activity logs.
- **AI dashboard:** dedicated panel/APIs for status, provider/model/URL, settings, personality, memory management, usage/quota, errors, last request, connection/test-reply; secrets never returned.
- **Tests:** Part 05 test matrix (colloquial Persian/English, NLU routing, restart memory, user isolation, edit/delete, management detection/denial, provider disconnect, group/private behavior).

## 10. Part 06 — Entertainment, Random Facts, Jokes, Hafez & Poetry (Current + Planned)

### 10.1 Current implementation

- **Routing:** `natural.py` recognizes narrow intents `fun_joke`, `fun_fact`, `fun_hafez`, `fun_quote`; `herby_commands.handle_text_command()` calls synchronous `app/bot/services/fun.py` functions directly (`get_joke`, `get_fact`, `get_hafez`, `get_daily_quote`). Replies are returned as normal text through the same Eitaa group bridge/webhook or dashboard simulator/chat path.
- **Content (hardcoded local Python constants; no DB/source tables):**
  - Jokes: 16 `JOKES` + 3 `_FALLBACK_JOKES`, one returned per request; only `_LAST_JOKE` excludes immediate repeat (module-global, all groups/users, reset on restart).
  - Facts: 20 `FACTS` + 3 `_FALLBACK_FACTS`, one per request; only `_LAST_FACT` avoids immediate repeat; no topic/category/source/verification metadata.
  - Hafez: 12 `HAFEZ_VERSES` two-line excerpts, `random.choice` each call (no repeat guard), fixed hardcoded interpretation appended under `تعبیر`; no full ghazal/edition metadata.
  - Daily quote: 20 local quotes selected deterministically by date; distinct from poetry; keep existing behavior.
  - Poetry: no module/command/corpus. Poetry requests (e.g., «شعر»، «شعر عاشقانه»، «شعر حافظ») parse as `unknown` and can fall through to generic `run_agent` LLM chat. No attribution or copyright guard; LLM must not attribute generated verse to real poets.
- **Settings/limits/observability:** no entertainment config or dashboard section; `GroupConfig.feature_settings` exists only in unapplied `0002_assistant` and is unused; `RateLimitMiddleware` is a no-op stub; no request history/error persistence for entertainment (errors only Python logging). Unknown/ambiguous entertainment phrases have no confidence stop and rely on generic LLM fallback if enabled.
- **Part 07 note:** see §11 for current image-generation flow/gaps and planned image/TTS/media architecture; no image/TTS dashboard controls exist.
- **Coverage check (read-only parser):** Persian/English working: «فکت»، «یه فکت بگو»، «دانستنی»، `Fact`; «جوک»، «یه جوک بگو»، `Joke`; «فال حافظ»، «حافظ»، «فال». Returning `unknown`: «حقیقت جالب»، `Random fact`, `fact about space`; «بخندونمون»، «طنز»، `Make us laugh`; «یه فال بگیر»; all sampled poetry commands.
- **Platforms:** Eitaa real group delivery requires the local signed-in Web bridge; Telegram runtime is still a stub (503); no private-chat runtime. Dashboard simulator is not real delivery.

### 10.2 Planned Part 06 architecture (not implemented)

1. **Entertainment intent layer:** extend shared NLU/parser (Parts 05/06) to recognize fa/en/colloquial/mixed commands and extract content type, topic/category, style, poet, language, and requested "new" content; handle composite requests and stop/ask on ambiguity instead of guessing wrong type.
2. **Content service layer:** dedicated service/adapters behind command handlers for facts, jokes, Hafez, poetry (may preserve `fun.py` imports/tests). One item per response; authentic-source items separated from AI-generated items, with source/edition/license metadata and attribution rules; AI-generated poem/joke/interpretation clearly labelled and never attributed to a real poet; copyright policy blocks full copyrighted contemporary poems and uses only permitted excerpts/summary/intro or original AI content.
3. **Replaceable content repositories:** DB-backed catalog/sources for local public-domain corpora (facts/jokes/Hafez ghazals/poetry with category/poet/style/language/source/rights flags) and optional external adapters. External API availability/limitations/terms must be reviewed and documented; endpoints/keys env-backed; retrieval errors persisted.
4. **Repetition/rate-limit layer:** persistent per-group (and optionally per-user) recent-content history/rolling window; configurable request limits/cooldowns/anti-spam using DB-backed settings; retention bounds to avoid unbounded storage; minimize (not guarantee absolute) repetition; uses `feature_settings` or additive tables after `0002_assistant`.
5. **Dashboard/API:** independent entertainment settings panel/backend APIs with real DB persistence for toggles (facts/jokes/Hafez/poetry), categories, limits, cooldowns, source/catalog management, errors and request history; no fake controls; preserve existing chatbot card/simulator.
6. **Safety/verification:** validate one-item responses, source metadata, factual review process, group-safe jokes, authentic Hafez full-ghazal/source edition, interpretation labelling, poetry copyright/AI labels, restart persistence, platform honesty (Eitaa bridge vs Telegram stub/private unavailable).

## 11. Part 07 — Image Generation, TTS & Audio (Current + Planned)

### 11.1 Current implementation (static inspection; no live media call)

- **Image intent & routing:** `natural.py` `_parse_image_command()` produces intent `fun_image` with prompt `text_arg`; `herby_commands.handle_text_command()` handles `fun_image` **before** group config/lock/admin logic, returning `IMAGE_USAGE` for empty prompts or calling the image service. `herby_agent.py` also exposes a `generate_image` tool using the same helper. Static samples: «یه عکس از یک ربات فضایی بساز» and "Generate an image of a futuristic city." match; «عکس بساز: یک شهر آینده‌نگر» misses the colon form. No TTS intents exist; TTS samples fall through to generic AI/chat.
- **Image provider path:** `app/bot/services/image_gen.py` `generate_image_for_command()` calls `AIGateway.generate_image()` (`ai_provider.py`), hardcoded to NVIDIA NIM FLUX.2 Klein via `NVIDIA_IMAGE_URL`, `NVIDIA_IMAGE_MODEL`, `NVIDIA_API_KEY` and flags `IMAGE_GENERATION_ENABLED`/`NVIDIA_ENABLED`/`NVIDIA_IMAGE_ENABLED`; body sends only `{prompt}`; prompt clipped (parser 500 / gateway default 800 chars); timeout default 60s; one retry on timeout/transport/429/5xx; validates returned base64 bytes as PNG/JPEG/WebP (magic bytes, min 64 bytes) and dimensions; Persian-friendly errors for auth/filter/422/429/5xx/disabled; no fallback provider/adapter, no dashboard selection, pricing/free-quota and Persian quality unverified live.
- **Action & Eitaa photo delivery:** success returns a `send_photo` action carrying `image_b64`, MIME, filename `herby-image.{ext}`, caption (≤600 chars), prompt/provider/model/dimensions; `public_action()` strips `image_b64` from dashboard/API responses. `scripts/eitaa_bridge.py` JS `bridge.sendPhoto` uploads a real `File` through the signed-in web app's `m.appMessagesManager.sendFile` with reply target and history lookup for real `mid`/`id`/`unverified`; Python `_run_action` dispatches `send_photo`; outbox supports `enqueue_photo`/kind `photo`; `group_chat` suppresses duplicate text caption when a photo action is present. Dashboard `/api/chat` queues non-bridge actions via outbox and marks `sent_to_group=True` when **queued**, not when verified delivered; non-bridge direct webhook returns actions without delivery. Code + mocked tests only; no live upload.
- **TTS, audio & media files — missing:** no TTS service/provider/parser/config/dependencies/dashboard; `AudioGeneration`/`audio_generations` exists only in unapplied `0002_assistant` (default schema provider `google_translate` is a placeholder, unused). No outbound audio/voice/file action: bridge outbox kinds are send/action/photo, `EitaaClient.send_file()` returns unsupported, inbound conversion only reads received audio/voice metadata. No generated image/audio file is written to disk; bytes travel as base64 inside in-memory/action/outbox JSON. No media storage service, safe path/unique name, MIME/size/checksum metadata, retention/cleanup, required-file protection, upload-limit checks or persistent media table.
- **Limits, permissions, metadata & dashboard:** `ImageGeneration`/`AudioGeneration`/`ApiSetting`/`ErrorLog`/`feature_settings` are unapplied/unused; no runtime DB writes for media/usage/errors/history. `fun_image` bypasses group config/locks/permissions and works with `group=None`; no enable/disable, admin/role gate, request/rate limits, cooldown, quota, duplicate suppression, cost tracking, or delivery-status persistence (`RateLimitMiddleware` no-op). No image/TTS dashboard card/API for toggles, providers, secure credentials, voice/language/speed, quotas/status, history/delivery results or errors. `NVIDIA_API_KEY` stays env-only and absent from user errors (preserve). Telegram remains a stub (webhook 503).

### 11.2 Planned Part 07 architecture (not implemented)

1. **Provider adapter layer:** replaceable image and TTS adapter interfaces with registry/selection; non-secret config and active provider persisted (settings/`api_settings` after migration) while secret keys stay env-only; normalize request options (prompt, language, voice, speed), validate responses, parse provider errors/quotas/remaining-quota when exposed, verify pricing/free quotas/terms before enabling; existing NVIDIA image call becomes one adapter with optional additional provider.
2. **Image generation service:** extend `image_gen.py`/`AIGateway` rather than duplicate; keep `fun_image`/`generate_image` tool behavior; enforce validation/prompt caps; persist metadata (group, user, prompt, provider, model, timestamps, status) in `image_generations` (after migration/extension); separate generation success from storage/delivery; avoid duplicate provider calls and return honest errors.
3. **TTS service:** new real service using chosen TTS adapter(s) to convert validated Persian/English text into actual audio bytes/files; configurable voice, language and speed; prioritize Persian and natural male robotic-assistant voice where provider supports; validate actual audio output/duration; return honest unsupported/error states with no fake success.
4. **Media storage service:** shared for images/audio; strict safe root and generated unique filenames, path-traversal protection, MIME/magic/size validation, atomic writes, checksum/size/lifetime metadata persisted (new `media_files` or extended generation tables after approval); configurable retention/cleanup that never removes files still required for pending delivery; temp-file cleanup; storage/upload-limit checks; serve/open only authorized internal paths.
5. **Media delivery service:** platform-specific adapters tracking distinct stages stored → queued → uploaded → delivered/failed with remote id/result; Eitaa adapter preserves verified photo path and adds audio/file upload only after real Web capability/format/size verification (normal audio attachment unless voice-message genuinely supported); Telegram remains blocked/unsupported until a real runtime exists; reconcile outbox/bridge results and stop treating queued as delivered.
6. **Command/permission/limit layer:** shared parser/NLU supports all Part 07 fa/en samples and natural variants without breaking existing commands/user edits; per-group/user image/TTS enable/disable, role/lock/group permission checks (without altering seven-permission semantics), request/rate limits, cooldowns, duplicate-request suppression across direct commands, agent tool, and dashboard chat; error handling persisted without secrets.
7. **Usage/quota/error tracking & dashboard:** DB-backed request/usage/cost/quota records when provider exposes data, structured safe error logs, provider status/health; dedicated dashboard section/APIs with real DB-backed controls for image/TTS on/off, active provider, credential status/env reference (never raw keys), voices/languages/speed, limits/quotas, remaining quota if available, generation history/delivery results/errors; no decorative controls or simulated success; preserve existing dashboard.
8. **Migrations/tests:** backup DB, apply `0002_assistant` with explicit approval, then additive Part 07 migration for media files/settings/usage/delivery/retention; SQLite + PostgreSQL verified; tests for parser samples, adapters/errors/timeouts/quotas, real-bytes/file storage/retention/cleanup/safe paths, audio delivery honesty, permissions/limits/dedup, dashboard persistence/no secrets, and separate verification of generation/file/upload/delivery; live Eitaa verification requires user session.

## 12. Part 08 — Web Search, Internet Research, News & Weather (Current + Planned)

### 12.1 Current implementation (static inspection; no live external source call)

- **Routing & dispatch:** `natural.py` parses weather via `_parse_weather_command()` → intent `fun_weather` with city text; news via a narrow full-match regex (`اخبار`/`خبر` plus optional limited suffixes) → `fun_news`. `herby_commands.handle_text_command()` handles both in the fun/status command block **before** group config/lock/permission checks, returning `fun_service.get_weather(city)` or `fun_service.get_news()` text replies. Existing help text mentions weather/news examples. The same text reply flows through Eitaa bridge/webhook or dashboard simulator/`/api/chat`. No general web-search/research intent, parser extraction, or service exists; Part 08 research samples and several news/weather samples fall through to generic AI/`unknown`.
- **Weather path:** `fun.get_weather(city)` normalizes/strips/caps the city (80 chars); calls Open-Meteo geocoding `geocoding-api.open-meteo.com/v1/search` (`count=1`, `language=fa` then `en`) and forecast `api.open-meteo.com/v1/forecast` with current `temperature_2m`, `relative_humidity_2m`, `apparent_temperature`, `weather_code`, `wind_speed_10m` and daily `temperature_2m_max`, `temperature_2m_min`, `weather_code`, `timezone=auto`, `forecast_days=3`. `_fetch()` uses an `httpx.AsyncClient` single GET (timeout 10s), follows redirects and raises HTTP errors; forecast/geocode failures are logged and return generic Persian messages. It formats location, current temp/feels-like/humidity/wind speed/condition, 3-day high/low/condition and static `open-meteo.com` source. **Missing:** wind direction, precipitation probability/amount, sunrise/sunset, >3-day forecast, provider update/observation time, timezone display, geocoding disambiguation and current-vs-forecast timestamp separation. No provider adapter/config/health/quota; pricing/terms unverified.
- **News path:** `fun.get_news()` calls hardcoded `https://www.mehrnews.com/rss` via `_fetch()` (default timeout 8s), parses XML with `ElementTree` and returns the first 5 `item/title` values under «آخرین اخبار ایران (خبرگزاری مهر)» plus static `mehrnews.com` source. Network/empty errors return generic Persian messages. **Missing:** per-item summaries, source names, publication dates, original links, retrieval timestamp, categories/topic/country/language filters, English sources, multiple source adapters, dedup, recency sorting and rumor-safety handling; parser suffix is ignored by service.
- **Limits, caching, settings & observability:** `fun._fetch()` has no caching, rate limiting, retry policy, dedup, health checks, usage tracking or persistent error/history records; errors are only Python logger warnings and user messages. `RateLimitMiddleware` is a no-op stub. No env/config knobs for search/news/weather provider selection or credentials (current Open-Meteo/Mehr calls need no keys); no pricing/terms verification. `GroupConfig.feature_settings`, `api_settings`, `error_logs` exist only in unapplied `0002_assistant` and are unused; no Part 08 DB tables or dashboard section/APIs exist.
- **Formatting & platforms:** weather/news replies are Persian markdown-lite/emoji text; formatting helpers convert/trim to Eitaa limits (~3900/4000 chars) and bridge payloads clip text at 4000 chars rather than splitting; no structured citation/source-link formatter or verified multi-message splitting. Eitaa delivery needs local signed-in bridge and bound group; Telegram webhook remains a legacy stub (503); no private-chat runtime. No live external source call was made in this inspection.

### 12.2 Planned Part 08 architecture (not implemented)

1. **Provider adapter layer:** replaceable search/research, news and weather adapter interfaces with registry/config; persist non-secret active provider and settings; secret keys/credentials remain environment variables only and are referenced by env-key name; normalize options (query/topic/category/country/language/recency/location/timezone/forecast horizon); validate actual provider output and surface status/remaining quota only when the provider exposes it; verify pricing/free quotas/auth/ToS/rate limits before enabling; fallback only when a real alternative is configured. Preserve/extend existing Open-Meteo/Mehr helpers instead of duplicating.
2. **Web search & research service:** real short-search and detailed multi-source research; query planning and source retrieval; reliability/relevance ranking; grounded fa/en summary plus main findings, source titles, clickable real URLs, publication/update dates, recency distinction and uncertainty/conflict/unverifiable labels. Never fabricate search results, quotes, statistics, URLs or citations; ensure any LLM summarization is constrained to retrieved sources and provider limits are handled honestly.
3. **News service:** replaceable news repositories/adapters for Persian/English sources (RSS/API as verified); categories (technology/science/AI/world/sports/economy/politics/entertainment/general) and topic/keyword/country/language queries where supported; normalize headline, short summary, source, publication date and original article link; dedup by canonical URL/headline; prioritize recent news; keep original publication time separate from Herby retrieval time; never present unverified rumor as confirmed; preserve existing Mehr path/tests while extending.
4. **Weather service:** adapter around Open-Meteo (or chosen replacement) extending current/3-day output with supported wind direction, precipitation probability/amount, sunrise/sunset and daily/multi-day forecasts; timezone-aware local date labels; provider name and last-update/observation time; explicit current observation vs forecast separation; geocoding disambiguation (country/region) and ask for location only when needed; omit/label unavailable measurements and never invent values.
5. **Intent/NLU, routing & permissions:** shared deterministic parser/NLU covers all Part 08 fa/en sample commands and natural variants (short/detailed research, news categories/topics, rain/forecast/date/weather city/location, English “What's the weather in London today?”), extracts query/topic/category/location/date/language/source count and stops/asks when ambiguous; preserve existing intents/tests/uncommitted `natural.py` edits; per-group service toggles and admin enable/disable using existing role/permission mechanism without changing seven-permission locks; private chat only where runtime exists; Eitaa delivery via local bridge; Telegram blocked until a real runtime exists.
6. **Caching, reliability, usage & error layer:** configurable TTL caching for repeated requests (DB-backed or bounded in-memory) with explicit cached-result labeling and retrieval timestamps—never label cached data as live; request rate limits/cooldowns and duplicate-request prevention across command/agent/dashboard paths; timeout handling, retry policy where safe, provider health checks, graceful quota exhaustion/unavailability; persistent structured secret-safe error logs, usage stats and request history (after schema approval).
7. **Formatting & delivery:** structured readable formatters for research (main answer/findings/sources/links/dates), news (headline/summary/source/date/link) and weather (location/current temp/feels-like/details/forecast/provider/update time); real links/dates/provider labels and useful emojis; split long answers at safe boundaries into multiple messages without losing information where Eitaa/platform limits require, verifying real Eitaa behavior; document/handle Telegram limits honestly while runtime absent.
8. **Dashboard, schema & tests:** independent DB-backed dashboard section/APIs for service on/off (search/news/weather), active provider selection, credential status/config without raw secrets, languages, request limits, cache TTL, provider status, usage, errors and request history; no decorative controls or simulated success; backup/approval for `0002_assistant` plus additive schema (settings/cache/usage/request/error/provider status) preserving existing rows/locks; tests for all P08 samples, mocked providers, citations/date/dedup/recency, caching/limits/timeouts/retries, extended weather fields/timezones, dashboard persistence/no secrets, platform/permission limitations and splitting; no live provider calls until authorized.

## 13. Part 09 — Calendar, Smart Translation & Economic Information (Current + Planned)

### 13.1 Current implementation (static inspection; no live external call)

- **Calendar/date baseline:** only `app/bot/services/welcome.py` has one-way Gregorian→Jalali conversion (`gregorian_to_jalali`, `_JALALI_MONTHS`, `_WEEKDAYS`, `_jalali_parts`) applied inside `build_welcome_context()` for welcome/goodbye template tags (`DATE`, `YEAR`, `MONTH`, `DAY`, `WEEKDAY`), using fixed `TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))`. There is **no** calendar service/module, Jalali→Gregorian reverse conversion, Islamic Hijri conversion, today-in-all-calendars command, configurable timezone, weekday lookup, national/international occasions, historical-event source, countdown logic (Nowruz/Ramadan/Eid), estimated/source-dependent lunar labels, parser intents, dashboard/API controls, DB tables or calendar-specific tests. No calendar/date library is listed in `requirements.txt`.
- **Translation gap:** there is **no** translation service/module/provider adapter/language-detection implementation/config setting/parser intent/dashboard route/DB table/tests and no translation dependency in `requirements.txt`. The only `google_translate` string is the default of `AudioGeneration.provider` in the unapplied Part 07 schema and is unrelated/unused. All Part 09 translation sample commands parse as `unknown`/generic AI fallback.
- **Reply-context plumbing (partial, reusable for reply-based translation):** Eitaa bridge `convert_web_message()` reads quoted `reply` text (clipped to 4000 chars) or `reply_to_msg_id` into `reply_to`; `ChatbotEventRequest.reply_to`/`InboundReplyTo` carries `text` (max 4000), message id and bot flags. `group_chat.process_group_event()` computes `reply_to_bot`/`reply_to_user`/`reply_to_mid` and passes `reply_to_text` only when `not is_command` (as an AI reply prompt) — command intents do **not** receive the quoted text, only context ids. `herby_commands.handle_text_command()` receives `reply_to` but currently uses it only for AI fallback. Dashboard `POST /api/groups/{id}/chatbot/simulate` accepts `reply_to_text`/`reply_to_bot`; `POST /api/chat` accepts `reply_to` (max 4000) and passes it to `handle_text_command()`. Reply context is not verified on Telegram and is not yet used to translate a replied-to original message.
- **Economic/market baseline:** `fun._fetch()` performs one `httpx.AsyncClient` GET (default 8s timeout, follows redirects, raises HTTP errors); `_tgju_current()` fetches hardcoded `https://call1.tgju.org/ajax.json`; `get_currency()` maps hardcoded keys (`price_dollar_rl`, `price_eur`, `price_gbp`, `price_aed`, `price_try`, `price_gold` 18k/gram, `price_mithqal`, `price_coin_imami`, `price_coin_bahar`) into a Persian table in `تومان` under header «نرخ ارز و طلا (بازار آزاد)» with static `tgju.org` source; `get_bourse()` reads `current["bourse"]` index/time (stock index data, not Part 09 currency/metals). Missing: silver and other precious metals, other major currencies, retrieval/update timestamp, per-item source/unit/market-category fields, last successful update, cached/stale labels, official/government vs free-market vs other-provider quotation separation, provider adapters/registry/config, caching/TTL, retry policy/health checks/rate limits/dedup, usage/request history and persistent errors (failures are Python logger warnings + generic Persian text). `RateLimitMiddleware` is a no-op stub. No live external call or pricing/terms verification was performed.
- **Routing, parser & dispatch:** `natural.py` has exact-match currency tokens (`ارز`, `دلار`, `یورو`, `طلا`, `سکه`, `قیمت`, `قیمت ارز`, `قیمت دلار`, `قیمت یورو`, `قیمت طلا`, `قیمت سکه`, `نرخ ارز`, `نرخ دلار`) → `fun_currency` and bourse tokens → `fun_bourse`; `herby_commands.handle_text_command()` dispatches `fun_currency`/`fun_bourse` in the fun block **before** group config/lock/permission checks (works with `group=None`). Only sample «قیمت یورو» matches; «قیمت دلار چنده؟»، «قیمت طلا و نقره»، «آخرین نرخ ارز»، «قیمت طلا امروز» and "Show me the latest gold and silver prices." fall through as `unknown`; no calendar or translation intents exist. Existing tests only assert `parse_natural("ارز")`/`parse_natural("بورس")` intents.
- **Persistence & settings:** local `herby.db` remains `0001_initial`; code head `0002_assistant` is unapplied. No Part 09 settings/quotes/cache/usage/request/calendar tables exist; `GroupConfig.feature_settings`, `api_settings`, `error_logs`, `activity_logs` exist only in unapplied `0002_assistant` and are unused for Part 09. No Part 09 dashboard section/APIs/controls exist.
- **Delivery reality:** existing calendar helper is internal welcome rendering; economy commands return text through Eitaa bridge/webhook or dashboard simulator only; Telegram `/api/v1/webhook/telegram` is a legacy stub returning 503 and no private-chat runtime exists. Eitaa requires signed-in local bridge + bound group. No Part 09 code/schema/test was changed in this documentation pass.

### 13.2 Planned Part 09 architecture (not implemented)

1. **Provider adapter & configuration layer:** replaceable domain adapters for calendar occasion/event sources, translation, currency and precious-metal data with a registry and validated provider settings (active provider, priority/fallback chain, supported languages/currencies/commodities, update/cache intervals, request limits, retention). Non-secret settings in DB/backend; credentials referenced by env-variable name only and never stored/returned/logged. Verify pricing/free quotas/authentication/rate limits/update frequency/licensing/ToS before enabling; fallback only to real configured alternatives; expose provider status/remaining quota only when actually reported.
2. **Calendar & event service:** dedicated multi-calendar service supporting Persian/Jalali, Gregorian and Islamic Hijri with bidirectional conversions, today's date in all supported formats, weekdays, configurable timezone (IANA) and locale labels; extract/reuse existing `welcome.gregorian_to_jalali` helper safely without breaking welcome/goodbye tags/tests. Source national/international occasions and reliable historical events from a curated verified dataset or approved external source with attribution; countdowns/remaining days for Nowruz, Ramadan, Eid and other supported events; clearly label lunar-calendar dates/occasions that are estimated or source-dependent; never fabricate historical events or present estimates as certain.
3. **Translation & language-detection service:** replaceable provider-backed multilingual translation with automatic source-language detection when possible, user-selected target language, Persian/English priority and provider languages including Chinese, Hebrew, Arabic, French, German, Spanish and others; best-effort preservation of meaning, tone, basic formatting and line breaks; mixed-language handling and explicit unsupported-language reporting. Reply-based translation: extract the replied-to original message via extended command-path reply context (Eitaa bridge/schema/simulator/`/api/chat`), parse destination language, translate the original message rather than the command, return the translation as a separate readable message preserving line breaks/basic formatting, and fall back to directly supplied text when no reply exists. Preserve existing AI quote behavior and avoid logging sensitive quoted/translated text.
4. **Currency data service:** provider-backed retrieval for USD, EUR and other major currencies with name, numerical value, unit, currency, source and retrieval/update timestamp; model official/government rates, free-market rates and other provider-specific quotations separately and never mix or relabel categories/units; report unavailable data honestly; never invent prices. Preserve/extend existing tgju currency path as a replaceable adapter baseline.
5. **Precious-metals data service:** provider-backed gold, silver and other supported metals with per-item name/value/unit/currency/source/value timestamp and market category where available; support provider units/coins; reuse/extend existing tgju gold/mithqal/coin mapping as adapter baseline; no mixing or invented values.
6. **Shared NLU/parser, routing & permissions:** extend deterministic parser/NLU for all Part 09 fa/en sample commands and natural variants — today's date in all calendars, date conversion, occasions/month listing, countdowns, reply/direct translation + destination language, currency/metal/latest/today queries — without false positives on ordinary conversation; preserve existing intents/help/tests and uncommitted `natural.py` edits. Independent per-group settings/admin enable-disable using the existing role/permission system without changing seven-permission lock semantics; private chats only where a real runtime/permission path exists; Eitaa via local signed-in bridge/session; Telegram blocked/unsupported while the runtime is a 503 stub — verify platforms separately, no assumed parity.
7. **Caching, update scheduling & reliability layer:** configurable caching aligned to provider update frequency (DB-backed or bounded in-memory), explicit cached/stale labels with retrieval/update timestamps and last-successful-update time — never describe delayed data as live; provider health checks, timeouts/retry policy, quota/auth/unavailability handling; rate limits/cooldowns/duplicate-request suppression across command/agent/dashboard paths; structured secret-safe error logs, usage tracking and request history (including provider info) with bounded retention.
8. **Dashboard, schema & tests:** independent DB-backed dashboard sections/APIs for calendar (enable/disable, supported calendar systems, timezone, occasion/event sources), translation (enable/disable, provider, default source/destination languages, supported languages, usage/errors) and economic information (enable/disable, providers, currencies/commodities, update/cache intervals, last successful update, provider status/errors); every control validated and wired to real backend/DB, no decorative controls or simulated success, credential status without raw secrets. Requires backup + explicit approval for `0002_assistant` plus additive migration for settings/event metadata/quotes/cache/provider/usage/request/error records (SQLite + PostgreSQL) preserving existing rows/locks. Tests per spec §7: calendar conversion accuracy, leap years/date boundaries/timezones, Hijri/occasions/countdowns/estimated labels, language detection/translation/formatting/mixed/unsupported, reply-based translation + direct-text fallback, units/currency formatting/source/market separation, stale/unavailable/last-success/cache labels and provider failures, dashboard/DB persistence/no secrets, permission/platform limits.

## 14. Part 10 — Rules, Full Dashboard, Unified NLU, Security, Logging & Platform Architecture (Current + Planned)

### 14.1 Current implementation (static inspection; no live call/test)

- **Group rules:** Rules text is stored per group inside `group_configs.welcome` JSON (`rules`, `rules_updated_at`). `natural.py` recognizes narrow rules tokens; `herby_commands.handle_text_command()` `set_rules` saves rules but queues `edit_about` with truncated rules (`rules_text[:250]`), and `show_rules` returns the stored rules as reply text. `herby_agent.write_group_rules` stores max `_MAX_RULES_CHARS=3500` and defaults `apply_to_about=True`, queueing `edit_about`. Existing tests (`test_agent_and_profiles.py`, `test_server_start.py`) expect this about behavior. **Known violation:** full rules are still sent to bio/about; there is no separate normal-message rules send/resend flow, no rules history/version, no saved rules-message reference/link/ID, no dashboard reference field and no welcome-template rules-link use. Rules are not auto-pinned (must remain explicit). Existing stored rules must be preserved.
- **Dashboard:** Server-rendered Jinja2 pages (`dashboard/base.html` Persian RTL, viewport + responsive grid/media query; `index.html`; `group.html`; `login.html`). Existing group console covers identity, chatbot config/simulator, Eitaa bridge, 36 locks + seven-permission lock/unlock controls, welcome templates + rules textarea, word filters, chat; index covers chat, groups, broadcast, help; endpoints cover group/config/lock/welcome/chatbot/bridge/filters/broadcast/chat/ollama status/help. Part 10 sections A–J (General System, Telegram/Eitaa, expanded Group Management, Security, Members/Stats, AI/Memory, Media, Internet, Calendar/Translation/Economic, full Group Rules) are mostly missing; `/health` is static, rules editor lacks preview/reference/send/resend, and no DB-backed settings/log views exist for the missing areas.
- **Auth/security/RBAC:** Single shared `DASHBOARD_SECRET` via login cookie or `X-Dashboard-Secret`/`?secret=`; no per-user accounts/roles/sessions/RBAC, no CSRF/security headers setup found, `RateLimitMiddleware` is a no-op stub, secrets remain env-only, media image bytes/MIME partly validated, no upload endpoint or app-level code-exec path found. Cross-group authorization currently equals possession of the shared secret.
- **NLU/command pipeline:** Split architecture—strict deterministic `natural.py` parser feeding `herby_commands.handle_text_command()` plus AI fallback and `herby_agent` tools. No unified typo/colloquial tolerance/entity/target extraction; `fun`/fun_currency/fun_weather/fun_news/fun_image handled before group config/lock/permission checks; reply context reaches command handlers only as IDs; AI tools have `allow_management`/`is_admin` guard and tool-call dedup. Uncommitted `natural.py` edits (+16 lines) must be preserved. No AI arbitrary code execution path found; rules tool violates bio rule.
- **Platforms:** Eitaa real group operation runs through local signed-in Web bridge + webhook + file outbox/results (text/photo/actions; async, file-based, no synchronous API ack; `send_file` unsupported). Telegram webhook is a legacy stub returning 503 (`bot`/`dp` None); no Telegram bot/private runtime. No platform adapter/capability registry or unified independent success/failure/pending history in DB. Spec's "Telegram must remain functional" conflicts with current repo state and must be handled honestly.
- **Logging/background/deployment:** Python logging config in `main.py`; bridge rotating file log/state (last 10 errors); `ErrorLog`/`ActivityLog`/`ApiSetting` models exist only in unapplied `0002_assistant` and are unused. App lifespan initializes `AIGateway` and optional startup/shutdown bridge notifications only—no scheduler/background worker loop. Deployment: `Dockerfile`, `docker-compose.yml`, `.env*`/deploy files, `run_herby.py` watchdog; `.gitignore` excludes secrets/DB/data/logs; DB at `0001_initial`, `0002_assistant` unapplied.

### 14.2 Planned Part 10 architecture (not implemented)

1. **Canonical group-rules service:** one service/module for per-group rules CRUD/versioning (fa/en), separate normal-message delivery/resend with platform-aware length-safe splitting, optional rules message reference/link/ID persistence after real delivery, admin dashboard registration/update, admin-controlled pinning only, and welcome-template rules-reference lookup only when configured/supported. Reuse existing stored rule content via additive migration; remove all `edit_about` use from commands, agent tools, fallbacks, tests/docs; never modify bio/about automatically and never auto-pin. Never duplicate a second rules implementation.
2. **Unified NLU/command architecture:** one consistent validated pipeline (deterministic parser + optional AI interpretation) for all features, Persian/English and common spelling/colloquial/typo variants, extracting intents, entities (dates/durations/languages/users/targets/reply context) and group/platform context; ambiguity refusal/clarification; clear result/error/unsupported outputs; route every admin action through validated handlers with permission checks **before** execution; apply to direct commands, AI/agent tool propositions and dashboard actions alike; AI can never execute code or bypass authorization. Preserve existing commands/tests/user edits while consolidating overlaps; avoid conflicting duplicate handlers.
3. **Real DB-backed dashboard/API:** preserve existing design/pages/functionality and add sections A–J with real validated APIs/DB persistence: real system status/version/runtime/platform/DB health/recent errors; independent platform status/config/capabilities/connection tests/history; expanded group/member/permission/moderation controls preserving seven-permission lock semantics; security anti-spam/filters/moderation/scheduled open-close/violation history (with real scheduler); members/stats records/join-leave/activity/reports/export; AI/memory provider/model/API config status/personality/memory/usage/errors; media provider/voices/limits/history/storage status; internet providers/status/cache/request settings; calendar/translation/economic settings/sources/update status; full rules editor/preview/save/reference. Persian RTL where Persian, responsive desktop/tablet/mobile, no placeholder/fake controls or simulated success; credential status/env-key references never raw secrets.
4. **Auth, RBAC & security layer:** authenticated dashboard users/roles/sessions (safe migration from shared-secret login; preserve compatibility only as transition), session/cookie hardening, CSRF/security headers/request validation, authorization checks per group/role/action, blocking unauthorized admin operations, cross-group isolation, command-injection/unsafe-file-path prevention, media/upload validation, real rate limits/cooldowns across command/AI/dashboard paths, secret-safe error handling; secrets stay env-only.
5. **Platform adapter/capability layer:** explicit Eitaa and Telegram adapters with capability registry and verified per-operation support; real Eitaa group operation priority (bridge actions/results/outbox, delivery verification, unsupported operation errors); Telegram runtime only if genuinely built/configured/tested (currently stub 503); unsupported operations reported clearly; independent per-platform success/failure/pending tracking; failure isolation so one platform cannot break the other; never pretend parity.
6. **Structured logging/audit/retention:** central safe logging/operation-history service capturing user/group IDs, platform, operation, feature/service, timestamp, result (success/failed/pending/unsupported), failure reason, provider info where relevant; redaction excluding API keys/passwords/tokens/unnecessary sensitive content; DB/file persistence with bounded retention/cleanup/rotation; dashboard log/history queries filtered by platform/group/feature/date; reuse/extend approved `error_logs`/`activity_logs` or additive tables rather than competing stores.
7. **Scheduler/background runtime & data preservation:** add restart-safe scheduler/worker for scheduled locks/open-close, auto-unmute, retention/cleanup and scheduled reports/tasks, with no duplicate execution; preserve deployment/startup architecture/env vars/secrets exclusions; backup + explicit approval before `0002_assistant` and additive migration(s) (rules/history/reference, logs/audit, auth/RBAC/settings, indexes/retention); reuse existing models/services where possible, no duplicate tables, transactions/safe DB errors/per-group-user isolation, SQLite+PostgreSQL compatibility, restart persistence, no data erasure.
8. **Verification & documentation:** execute full test matrix only when authorized (existing baseline + rules separation/no-bio/no-auto-pin/history/reference/welcome-link, unified NLU fa/en/typos/context, permissions before actions, lock/unlock restore/restart, platform independent operations/unsupported errors, dashboard A–J real backend/DB/no-secret, RBAC/security/rate limits/media validation/log redaction/retention, media/search/news/weather/calendar/translation/economy, deployment/startup/health/restart/data preservation); record actual results and distinguish mocked/live/blocked; synchronize all seven docs + `AGENTS.md`.

## 16. Implemented Architecture (Parts 01–10, verified offline 2026-12-26)

> This section supersedes pre-implementation "planned" descriptions above. Baseline/current notes in §§1–14 are retained as historical context; current authoritative status is in `HERBY_IMPLEMENTATION_STATUS.md`.

### 16.1 Pipeline & routing

```text
Eitaa webhook / dashboard simulator / direct command
  → natural.parse_natural() (strict legacy parser, preserves user edits)
      → extended_natural.parse_extended() hook (Part 01–10 intents; strict prose rejection)
  → group_chat inbound (member events, dedup, reply context, security evaluation, welcome/goodbye)
      → herby_commands.handle_text_command() (legacy no-group dispatch preserved; group+DB routes new services)
          → service layer: security, scheduler, analytics, memory, entertainment, media,
            web_services, translate_service, economy, calendar_service, rules
          → DB (SQLAlchemy async) + bridge outbox (text/photo/action) + activity/error logs
      → AI fallback (unified local OllamaEngine, Ollama + Gemma 4 native /api/chat) with permission checks
  → Eitaa bridge processes outbox; only result files mark success
```

- `extended_natural.py` intents include `add_memory`, `list_memory`, `delete_memory`, `clear_memory`, `analytics_report`, `member_report`, `saved_report_list/save/select/delete`, `calendar_today`, `date_convert`, `translate_text`, `web_search`, `fun_news`, `ai_poem`, `fun_quran`, `tts_generate`, `content_history`, `violation_history`, `rules_history`, `cleanup_messages`, `schedule_action/list/cancel`, `economy_rates`, `fun_image`, `fun_hafez`/jokes legacy-compatible.
- Group+DB routing uses new services for fun/status/management; no-group legacy dispatch still calls `fun_service` so existing tests/shortcuts remain intact.

### 16.2 Settings, security & scheduler

- `feature_settings.py` defines validated per-group sections in `group_configs.feature_settings`: `security` (anti-spam flags default OFF, `mute_minutes:60`, `warn_limit:3`, `delete_violation:true`), `analytics`, `memory`, `entertainment`, `media`, `search`, `news`, `weather`, `calendar`, `translation`, `economy`. Dashboard `PATCH /api/groups/{id}/features/{section}` validates keys/types/timezones/actions and writes JSON.
- `security.py` detects flood/repeat/GIF/ad/link violations from message history and filter matches (word/phrase/regex), applies warn/delete/mute according to settings, records `security_violations`/`moderation_logs`, and implements confirm-required cleanup (preview `awaiting_confirmation`, confirm queues bridge deletes + records `cleanup_reports`; pending is not delivered).
- `scheduler.py` persists `scheduled_actions`, supports one-off/daily/weekly recurrence with timezone, leases/attempts/last_error, auto-lifts expired restrictions, reuses `locks.apply_group_lock_state` + `sync_locks` for scheduled lock/unlock, runs retention cleanup (`activity_logs`, `error_logs`, `service_cache`, etc.), and starts/stops with FastAPI lifespan when `SCHEDULER_ENABLED`.
- `auth.py`/`deps.py`/`rate_limit.py`: hashed per-user passwords, hashed session/CSRF tokens, roles + group scoping, login lockout/expiry, CSRF for session mutations, legacy shared-secret compatibility flag, DB-backed rate-limit windows.
- `capabilities.py`: platform capability registry (Eitaa bridge capabilities vs Telegram honestly unsupported) + provider registry status from env-configured keys only (never values).
- `operations.py`: operation/audit recording and log scrubbing (secrets/tokens/keys redacted), outbox result reconciliation, bounded retention.

### 16.3 Feature service architecture

- **Rules (`rules.py`):** canonical `group_rules` + `group_rule_versions`; preview/splitting without loss; separate ordinary normal-message send/resend; optional reference/link registration; legacy `welcome.rules` read/backfill preserved; never bio/about, never auto-pin. Only explicit `set_group_description` AI tool uses `edit_about` (not rules, gated/audited).
- **Welcome/member events (`welcome.py`, `group_chat.py`):** lowercase/uppercase tags incl. `join_date`/`leave_date`, send modes (normal/reply), `Member.joined_at`/`left_at`, persisted/deduped `member_events`.
- **Analytics (`analytics.py`):** timezone-aware ranges, previous-period comparison, peaks, member activity sorting, 8 chart datasets, text/CSV/stdlib-XLSX exports, saved reports in `stats_prefs`, dedup/indexed queries.
- **AI/memory (`ai/` package, `memory.py`, `group_chat.py`):** one local `OllamaEngine` (Ollama native `/api/chat`, Gemma 4 default, explicit thinking off) with shared `build_messages`/`load_history`/`save_history`/`build_agent_system_prompt` (`context.py`) and `TOOL_DEFINITIONS`/`execute_tool` (`tools.py`); per-group/user memory CRUD with sensitive rejection, context injection (`use_in_ai`, max entries/retention), personality/reply style in `ai_config`; dashboard AI card without secrets. Old `AIGateway`/`OllamaService`/`AIService` modules removed; no `AI_PROVIDER_ORDER`.
- **Entertainment (`entertainment.py`):** `content_items` catalog + `content_usages` dedup/history; sourced facts/jokes, authentic Hafez with separate labelled «تعبیر», poetry styles/copyright/AI labels, Quran; per-group categories/cooldowns.
- **Media (`media.py`):** provider adapters for images (existing NVIDIA FLUX.2 Klein + config) and TTS (OpenAI/ElevenLabs/Google with Persian priority), magic-byte validation, unique safe names under `MEDIA_DIR`, SHA-256/size/MIME metadata, quotas/limits, generation vs delivery statuses, retention; Eitaa photo queues to bridge; audio delivery `unsupported` due to bridge lacking outbound audio/file action.
- **Internet (`web_services.py`):** search/research (Brave/Tavily/Serper), news (GNews/NewsAPI/RSS incl. Mehr), weather (Open-Meteo/OpenWeather/WeatherAPI); citations/URLs/timestamps; `service_cache` TTL/stale labels; dedup/limits/provider status/errors.
- **Calendar/translation/economy:** `calendar_service.py` bidirectional Jalali↔Gregorian, estimated labelled Hijri, leap/boundaries/timezones/occasions/countdowns; `translate_service.py` detection (fa/en/mixed), OpenAI/Google/DeepL/LibreTranslate adapters, line-break preservation, reply-based translation via command reply context; `economy.py` tgju + metals/goldapi adapters with units/source/timestamps/market-category separation/stale/last-success/cache.

### 16.4 Dashboard A–J

- Global (A/B): `/api/system/status`, `/api/platforms/status`, `/api/platforms/{platform}/test`, `/api/logs`, `/api/logs/cleanup`, `/api/operations`, `/api/operations/reconcile`, `/api/errors`; `index.html` system status card.
- Group cards/APIs (C–J): management/members/moderation, security/cleanup/schedules, analytics/member report/export/saved reports, AI config/memories, media, content/services/cache, canonical rules editor/preview/reference/history; existing welcome/chatbot/bridge/filters cards preserved. `group.html` `initPart10Sections()` loads real DB data; welcome save keeps legacy `rulesText` synced to canonical rules API without sending `rules` in welcome PATCH.

### 16.5 Verification boundary

- Offline/mocked tests: **118 passed** (27.61s), temp DB and temp bridge dirs; no live Eitaa/Ollama HTTP/provider/Telegram calls. Live bridge/provider verification, manual browser interaction, commit/push/deploy remain pending authorization; see `HERBY_IMPLEMENTATION_STATUS.md`.

## 17. Constraints & Related Docs

- Preserve existing Eitaa/Telegram integration surfaces, local Ollama AI configuration/behavior, dashboard functionality, existing DB rows, existing fun commands/tests (including weather/news and currency/bourse behavior), welcome Jalali helper/rendering, existing image-generation flow/photo action, reply-context capture behavior, and the seven-permission lock/unlock semantics.
- No fake operations, no simulated success, no hardcoded API keys/confidential info; verify real results before claiming success. Parts 01–10 implementation details are recorded in §16; §11.1/§12.1/§13.1/§14.1 are retained pre-implementation baseline notes. Live Eitaa/provider/Telegram verification remains pending as documented in `HERBY_IMPLEMENTATION_STATUS.md`.
- `HERBY_FEATURE_SPECIFICATION.md` (requirements Parts 01–10), `HERBY_IMPLEMENTATION_STATUS.md` (gap status), `HERBY_DATABASE.md` (schema/migrations + Part 06/07/08/09/10 storage design), `HERBY_API_LIMITATIONS.md` (provider/platform/content/media/search/news/weather/calendar/translation/market + Part 10 cross-cutting limits, §12–§16), `HERBY_ROADMAP.md` (ordered workstreams Parts 01–10 and dependencies), `HERBY_PROJECT_CONTEXT.md` (context), `AGENTS.md` (repository/agent guidance).

## 18. Unified Local AI Architecture (Ollama + Gemma 4, 2026-12-27)

```text
group_chat / dashboard chat / simulator / agent / health
        │
        ▼
app/bot/services/ai/
  ├─ engine.py   OllamaEngine  ──HTTP──►  local Ollama  (POST /api/chat, GET /api/tags)
  │              • enabled = AI_ENABLED and OLLAMA_ENABLED and base_url
  │              • model default gemma4:e4b-it-qat
  │              • build_chat_payload: model, messages, stream=false,
  │                options{temperature, num_predict, num_ctx}, tools?,
  │                think=<bool> for Gemma4/qwen3/etc. (explicit false by default)
  │              • chat() → str | friendly Persian unavailable text
  │              • chat_with_tools() → CompletionResult(text, tool_calls, provider="ollama", model, reasoning)
  │              • health() → enabled/available/reachable/model/base_url/models/provider/architecture/thinking
  │              • close() closes the shared httpx client
  ├─ context.py  build_messages(), load_history()/save_history() (ai_conversations),
  │              build_agent_system_prompt(), memory_notes()
  └─ tools.py    TOOL_DEFINITIONS + execute_tool() (permission-gated management + remember_note + generate_image
                 + web_search; font-aware rename_group)

herby_agent.py   run_agent(): tool loop over the shared context/tools; re-exports context/tool helpers
image_gen.py     isolated NVIDIA NIM FLUX.2 Klein image service (ImageGenerator); not an LLM provider
media.py         media storage/metadata + TTS adapters; translate_service.py uses OpenAI/etc. only for translation
fonts.py         Unicode text-style alphabets/aliases for group titles/messages (Latin/digits; Persian honest partial)
```

- **Single engine:** `main.py`, `webhooks.py`, `dashboard.py` (4 sites incl. simulator/chat/status/moderation), `group_chat.py` and `herby_commands.py` all construct/use `OllamaEngine` and close it. `dashboard.py /api/groups/{id}/ai` exposes `providers` (ollama only) and `ollama` info (`thinking` included); no `provider_order`.
- **Config:** `OLLAMA_MODEL=gemma4:e4b-it-qat`, `OLLAMA_ENABLED=true`, `OLLAMA_BASE_URL=http://localhost:11434`, `OLLAMA_NUM_CTX=4096`, `OLLAMA_THINK=false`. Cloud chat-LLM settings (`AI_PROVIDER_ORDER`, NVIDIA chat model/base/fallbacks/timeouts, OpenCode, OpenAI fallback list/timeout) were removed. `NVIDIA_API_KEY` remains for image generation only; `OPENAI_API_KEY/BASE_URL/MODEL` remain for separate TTS/translation only.
- **Error handling:** `_post_chat` retries once on transport/429/5xx, maps timeout/404 (`ollama pull <model>` hint)/other HTTP/invalid JSON to Persian messages; `chat()` returns those messages, `chat_with_tools()` raises `AIUnavailable`; no silent cloud fallback.
- **Verification:** offline tests (`tests/test_unified_ai_engine.py`, 11 tests) cover defaults, thinking payload, tool-call parsing, health exact-tag matching, disabled/404 messages, capability registry and shared message builder. Live HTTP chat against local Ollama was not performed in this pass; DB unchanged at `0005_part10_runtime`; total suite 118 passed at the unified-AI pass.

## 19. Web Search Tool + Unicode Title Fonts (2026-12-27)

```text
group_chat → herby_commands (rename_group parser / fallback run_agent)
  ├─ rename_group command/tool → fonts.apply_font → Group.title + edit_title action (bridge)
  └─ run_agent tool loop → tools.py web_search → web_services.search_web
        providers: keyed Brave/Tavily/Serper (optional env keys first)
                   → keyless DuckDuckGo (Instant Answer + HTML parser)
                   → keyless Wikipedia API (fa/en)
        cache: service_cache (TTL/stale/cached flags) + activity/error logs
        output: titles/snippets/URLs/provider/timestamp returned to Gemma 4 for cited answer
```

- `tools.py` adds `web_search` (non-management; available to all group members) and optional `font` parameter to `rename_group` (applies `fonts.apply_font`; font-only requests restyle the current `group.title`). `context.py::build_agent_system_prompt` instructs searching current/uncertain topics (Marvel new movies/cast/release dates/forums/news) and citing sources, and font-aware renames with the Persian/Arabic limitation.
- `web_services.py` adds keyless DuckDuckGo/Wikipedia providers with `SEARCH_KEYLESS_ENABLED` (default true), updated `SEARCH_PROVIDER` aliases/order, honest `no_results` vs `search_failed` vs `no_provider_configured`; `natural.py` parses «با فونت X»/`ba font X`/`with font X` and `ParsedCommand.font`; `herby_commands.py` applies font in the deterministic rename command and preserves the existing bridge `edit_title` flow.
- **Verification:** `tests/test_web_search_and_fonts.py` 7 passed; full offline suite `105 passed, 26 failed` (unchanged stale failures). No live HTTP search/provider, live Ollama chat or live Eitaa title action was called; no migration/DB change (`0005_part10_runtime`); plain-text Eitaa title/Persian glyph limits documented in `HERBY_API_LIMITATIONS.md`.

## 20. 3D Dashboard Front-End + Login/Account Architecture (2026-12-28)

```text
browser
  ├─ /static/css/herbie.css      (shared design system: dark 3D glass theme, tilt vars, aurora)
  ├─ /static/js/herbie.js        (csrfToken/apiFetch/readJson/showAlert/escapeHtml/fmtStatus,
  │                               10s heartbeat, stat count-up, password toggle/CapsLock/strength)
  └─ /static/js/herbie-3d.js     (dependency-free canvas engine: perspective starfield with
                                  mouse parallax + twinkle + shooting stars; login-only 3D orbit
                                  ring; CSS 3D card tilt via --rx/--ry/--mx/--my; reduced-motion,
                                  hidden-tab pause, DPR<=2, adaptive particle count)
dashboard pages (Jinja, RTL)
  ├─ base.html    header/footer chrome + 3D brand cube + nav (داشبورد/حساب من/API docs/خروج)
  ├─ login.html   full-screen 3D scene (body[data-3d-mode="login"]) + glass card + remember-me
  ├─ account.html "حساب من": profile KV cards, change-password form (+strength meter), sessions
  ├─ index.html   unchanged structure/IDs + «چت با هربی» hero quick action (→ first group page)
  └─ group.html   unchanged structure/IDs (duplicate inline helpers removed; uses herbie.js)
backend
  ├─ app/main.py: StaticFiles("/static"), brand "H.E.R.B.I.E", version 3.0.0 (CSP unchanged:
  │               default-src 'self' — all assets same-origin, no CDN/Node build needed)
  ├─ dashboard.py: POST /dashboard/login (remember Form field → create_session(ttl_hours)),
  │               GET /dashboard/account, POST /api/auth/change-password,
  │               GET /api/auth/sessions, POST /api/auth/sessions/revoke-all
  └─ core/auth.py: create_session(ttl_hours clamped to DASHBOARD_SESSION_REMEMBER_TTL_HOURS),
                   change_password (verify current, revoke other sessions, keep current),
                   list_user_sessions / session_public_dict (hash-only, no tokens),
                   revoke_all_user_sessions(except_session_id)
```

- The redesign is display-layer only: no DB/migration change, no removed API, no changed route contracts; `DASHBOARD_SESSION_REMEMBER_TTL_HOURS` (default 720h) is the only new setting. Brand rebrand is display-only (English **Herby → H.E.R.B.I.E**; internal env/cookie/header names unchanged for live-service compatibility).
- **Follow-up (2026-12-28, response headers + 3D polish):** `StaticFiles` mount uses an absolute directory (`Path(__file__).resolve().parent / "static"`); middleware adds `Cache-Control: public, max-age=86400` for successful `/static/*` responses while static 404s and `/dashboard` + `/api/*` stay `no-store`, and security headers/CSP apply to every response. `base.html` links use cache-busting query strings (currently `?v=3.2.0`) plus an inline-SVG favicon. Index hero is a 3D glass panel (`hero-panel` with core + three animated orbit rings, included in the tilt engine), stat cards use 3D tilt, aurora blobs follow the cursor through `--aurora-x/--aurora-y`, staggered card/stat/hero entrances use `animation-fill-mode: backwards` so tilt transforms are not overridden, and the index `loadBridgeStatus` duplicate `heartbeatTime` ID and group-count bug are fixed.

## 21. Dashboard 3.2 — Bridge Recreate & Resilient Add-Group Flow (2026-12-28)

```text
index #mainBridgeCard + hero [data-bridge-restart]
  ├─ click → POST /api/bridge/restart {login: true, headed: true}  (40s timeout, all restart buttons guarded)
  ├─ manage-global gate: verify_dashboard_secret + _GLOBAL_ADMIN_MUTATIONS ("/api/bridge/restart")
  ├─ eitaa_bridge.restart_bridge(login=True, headed=True)
  │    ├─ read state.pid → if alive: stop_bridge(pid) + wait exit/profile release
  │    ├─ spawn_bridge(login=True, headed=True) → fresh `--login` headed bridge
  │    └─ honest result: was_running, stopped, started, already_running, pid, login, headed, spawn, stop
  ├─ after 0.8s → bridge_status_for_group("__overview__") + restart result
  └─ UI alert + 2s/5s/10s status polls; browser-open/login trust only state file (not spawn)

group #bridgeCard login button → POST /api/groups/{id}/bridge/start {login: true, restart: true}
  └─ restart_bridge(login=body.login, headed=body.headed); non-restart still spawn_bridge()

GET /api/bridge/status → bridge_status_for_group("__overview__") for main dashboard (no group binding)

add-group form (stale-JS resilient):
  ├─ apiFetch(url, {timeoutMs}) in web/js/herbie.js: AbortController default 25s, Persian timeout/network errors
  └─ index inline submit handler:
       ├─ local addGroupAlert / addGroupFetch (timeout + CSRF header + 401) / addGroupJson fallbacks
       ├─ normalize "eitaa.com/..." → "https://eitaa.com/..."
       ├─ POST /api/groups (30s) → optional POST /api/groups/{id}/bridge/bind (30s)
       ├─ loading text, error alert, button restore unless navigating
       └─ redirect /dashboard/groups/{id}?new=1[&bound=1|&bind_error=...]
```

- Files: `app/api/v1/endpoints/dashboard.py`, `app/api/deps.py`, `app/schemas/chatbot.py`, `app/bot/services/eitaa_bridge.py`, `app/templates/dashboard/index.html`, `app/templates/dashboard/group.html`, `web/js/herbie.js`, `app/templates/dashboard/base.html`. No DB/migration change; no live Eitaa/provider calls; live server restart pending to load the new backend routes.

## 22. Eitaa Private Chats (PV / DM) (2026-12-28)

```text
DB: migration 0006_private_chat (additive, applied after backup)
  private_chat_settings · private_chat_contacts · private_chat_messages
  private_video_jobs  (legacy; retained but UNUSED after the 2026-12-28 video-analysis removal)

bridge poll loop (scripts/eitaa_bridge.py, after group polling)
  poll_private()
    ├─ read EITAA_BRIDGE_PV_FILE (written by dashboard)
    ├─ for each pollable PV (skip idle via top_message): dispatch to an independent asyncio task
    │    └─ _process_private_user(user)   # per-user guard self._pv_tasks (concurrent)
    │         ├─ paginate up to HISTORY_LIMIT/MAX_PAGES
    │         ├─ first sight → bind cursor to newest mid (no backlog replay)
    │         └─ post_private_webhook(peer, payload{private_chat, peer_id, user_id, text, media, reply_to})
    │             → POST /api/v1/webhook/eitaa/pv/{peer}  (X-Herby-Secret)
    │                 → app/bot/services/private_chat.py::process_private_event
    │                     ├─ open-access/sender==peer checks (else honest ignored)
    │                     ├─ text → local OllamaEngine (PV-scoped prompt, web_search tool only) → reply
    │                     └─ non-text media → honest "unsupported" reply (no frame extraction)
    │         ├─ send reply as real reply (_send_text, reply_to_mid)
    │         └─ cursors["pv:<id>"], state["pv"], recent tagged group_id="pv:<id>"
  process_outbox  # runs as a single background task (_run_process_outbox) so uploads never block
    → kind=="file" → _send_file(JS_FILE_SEND) → result file (ok=true)
    (a stale kind=="video" item falls to the else branch → error result + removed)

downloads (app/bot/services/pv_downloader.py): yt-dlp → kind="file" outbox
  → reconcile_download_items marks "sent" only from a real bridge result file (ok=true)

dashboard /dashboard/private (private.html, admin/legacy-only)
  GET /api/private · GET /api/private/bridge/status · GET /api/private/dialogs (positive chats only)
  PATCH /api/private/settings · GET/POST /api/private/contacts · PATCH/DELETE /api/private/contacts/{id}
  POST /api/private/reconcile · GET /api/private/downloads · POST /api/private/downloads/{id}/cancel
  /api/private ∈ _GLOBAL_ADMIN_MUTATIONS (viewer 403)
```

- Files: `alembic/versions/0006_private_chat.py`, `app/models/private_chat.py`, `app/schemas/chatbot.py`, `app/bot/services/private_chat.py`, `app/bot/services/eitaa_bridge.py`, `scripts/eitaa_bridge.py`, `app/api/v1/endpoints/webhooks.py`, `app/api/v1/endpoints/dashboard.py`, `app/api/deps.py`, `app/templates/dashboard/private.html`, `app/templates/dashboard/base.html`, `tests/test_private_chat.py`. Migration applied to live `herby.db` (head `0006_private_chat`); no live Eitaa/Ollama/provider calls; live server restart pending to load the new routes.

## 23. Eitaa PV Open Access + Media Downloader (2026-12-28)

```text
DB: migration 0007_pv_downloader (additive, applied after backup)
  private_chat_settings + open_access / downloader_enabled
  private_chat_contacts  + blocked / auto_discovered
  pv_download_requests · pv_download_items

open access (private_chat.py::process_private_event)
  sender not blocked → _auto_register_contact(auto_discovered=True) → sync_bridge_pv_config
  open_access=False → legacy allowlist-only; blocked sender → honest ignored

download form (private_chat.py, text path when downloader_enabled)
  URL/channel (kind hint read from text, e.g. "Shorts") → pv_downloader.probe_kind() (yt-dlp; sync in webhook)
  → kind menu (probe_kind/channel_tab_url resolve YouTube /shorts vs /videos; others filtered by is_short)
  → range-first step for posting_ranges plans (silver/gold): "500 تا 600"/"A-B"/bare number/"همه" → list the window → pick single/group/total inside it; the window is stored in request.entries["window"] (PROBE beyond the first cap is re-run via probe_kind(limit=))
  → count menu for non-range plans ("5", "1,3-5"/"همه"; a list is shown up to PV_DOWNLOAD_MAX_ITEMS)
  → quality menu (max PV_DOWNLOAD_MAX_HEIGHT)
  → caption-language menu (optional; skip "رد کردن" → "off")
  → header menu (yes/no: title+link message before each file)
  → destination menu (yes → add HERBIE to the group/channel, then its link/@username/peer id is resolved against state["dialogs"])
  → tag menu («بدون تگ» allowed)
  → status="downloading" + PvDownloadItem rows (form state kept in request.entries JSON) → background worker

background worker (app/main.py lifespan: start_download_worker)
  process_download_queue(db, engine)
    ├─ download_item (yt-dlp + ffmpeg selector; size/height/timeout caps)
    │    rate-limit (Too Many Requests/429/FLOOD_WAIT) → _schedule_retry (status="retrying", retry_after, PV_DOWNLOAD_MAX_RETRIES) + user notice
    ├─ generate_caption (local Gemma 4, emojis) → compose_caption(caption, tag) → item.caption (sent bold)
    └─ enqueue_private_file(outbox kind="file", media_path, caption)  [destination set → enqueue_target_file(target_peer_id) + optional enqueue_target_send header]
       → item.status="queued"
  reconcile_download_items → read result file by outbox_item_id → "sent" only on ok=true (send-side FLOOD_WAIT → retry)

bridge (scripts/eitaa_bridge.py)
  process_outbox → kind=="file" → _read_outbox_media(restrict to MEDIA_DIR/PV_DOWNLOAD_DIR)
    → bridge.sendFile(JS_FILE_SEND / sendFileBytes, base64) → result file (ok=true)
  _resolve_outbox_target: pv_user_id → "pv:<id>", target_peer_id → "dest:<peer_id>" (negative group/channel)
  getPeerInput/getUserInput → appPeersManager.getInputPeerById() (inputPeerUser{user_id,access_hash});
    fixes PEER_ID_INVALID on PV replies (live-verified ok=true for @HoseinChaman); ensure_installed checks sendText
  poll_private(): open access → every discovered PV dialog (skip blocked); new dialog answers newest msg

dashboard /dashboard/private
  open-access + downloader toggles · yt-dlp/ffmpeg tool status · block/auto badges · download archive
  GET /api/private/downloads · POST /api/private/downloads/{request_id}/cancel (manage-global only)
```

- Config: `PV_DOWNLOADER_ENABLED`, `PV_DOWNLOAD_DIR`, `PV_DOWNLOAD_MAX_MB`, `PV_DOWNLOAD_MAX_ITEMS` (default 50, max 200), `PV_DOWNLOAD_TIMEOUT_SECONDS`, `PV_DOWNLOAD_MAX_HEIGHT`, `PV_DOWNLOAD_RATE_LIMIT_RETRY_SECONDS` (default 300), `PV_DOWNLOAD_MAX_RETRIES` (default 6), `PV_FFMPEG_PATH`. Files: `alembic/versions/0007_pv_downloader.py`, `app/models/private_chat.py`, `app/bot/services/pv_downloader.py`, `app/bot/services/private_chat.py`, `app/bot/services/eitaa_bridge.py`, `scripts/eitaa_bridge.py`, `app/main.py`, `app/api/v1/endpoints/dashboard.py`, `app/schemas/chatbot.py`, `app/templates/dashboard/private.html`, `tests/test_private_chat.py`. Migration applied to live `herby.db` (head `0007_pv_downloader`); real `yt-dlp` + static `ffmpeg` installed; the guided download-form + reply-send-fix pass added **no schema** (form state reuses `pv_download_requests.entries`) and live-verified the bridge PV reply send; a live YouTube probe failed with `WinError 10061` (unreachable here); the live `:8000` server was restarted (2026-12-28 ~19:03) with startup/shutdown broadcasts temporarily suppressed to load the new PV form/HELP code and the file-upload bridge path (bridge now headless, signed in as HERBIE).

## 24. Eitaa PV Download Gate + Ready Messages + Feature Locks + Instagram (2026-12-28)

```text
DB: migration 0008_pv_gate_canned (additive, applied after backup backups/herby-20261228T183042Z.db)
  pv_canned_messages (title/text/interval_minutes/enabled/last_sent_at/next_run_at indexed/sent_count/last_error/created_by)
  private_chat_settings + web_search_enabled / canned_enabled / nontext_reply_enabled
                        + download_gate_enabled / download_gate_text
  private_chat_contacts + download_approved / download_gate_status(none|pending|approved|rejected)
                        + download_gate_note / download_gate_requested_at /
                          download_gate_decided_at / download_gate_decided_by
  head 0008_pv_gate_canned (42 tables); existing rows + group_configs.locks preserved

download gate (private_chat.py when download_gate_enabled)
  user starts a download → download_gate_required / contact_download_allowed
    → register_download_gate_request: show download_gate_text, status="pending" (queued to bridge outbox only)
  admin → POST /api/private/contacts/{id}/gate → decide_download_gate (approve/reject)
    approve → download_approved=true (unlocks); reject → re-lock; pending_gate_contacts feeds the dashboard

ready messages (PvCannedMessage; master canned_enabled + per-message enabled)
  process_due_canned_messages (called from pv_downloader._worker_loop)
    → for each due message: enqueue_private_text to every enabled non-blocked PV contact
    → advance next_run_at by that message's own interval_minutes (regardless of reachability)

feature locks (private_chat_settings)
  ai_enabled · web_search_enabled · downloader_enabled (incl. gate) · canned_enabled · nontext_reply_enabled
  nontext_reply_enabled=false → empty reply, intent="nontext_locked"

platform / intro (pv_downloader.py + private_chat.py)
  PLATFORM_OPTIONS / detect_platform / is_instagram_url → Instagram handled like YouTube (yt-dlp)
  topic-only Instagram request → honest "link required" (no topic search)
  private_chat._download_intro_text / _with_intro prepend: send a topic (YouTube search) OR a channel/post link

dashboard /dashboard/private
  feature-lock checkboxes · download-gate toggle + condition text · pending-approval panel
  ready-messages form + table · per-contact gate status badge
  GET/POST /api/private/canned · PATCH/DELETE /api/private/canned/{id} · POST /api/private/contacts/{id}/gate
  build_overview → canned_messages/canned_count + gate_pending_contacts/gate_pending_count  (manage-global only)
```

- Config: **no new keys** (reuses existing `PV_*`). Files: `alembic/versions/0008_pv_gate_canned.py`, `app/models/private_chat.py`, `app/schemas/chatbot.py`, `app/bot/services/private_chat.py`, `app/bot/services/pv_downloader.py`, `app/api/v1/endpoints/dashboard.py`, `app/templates/dashboard/private.html`, `tests/test_private_chat.py`. Migration applied to live `herby.db` (head `0008_pv_gate_canned`); offline `tests/test_private_chat.py` **30 passed**, full suite **`145 passed, 25 failed`** (same stale failures). No live bridge/provider/download/Ollama call; the change is in the working tree only and needs an app-server restart (`private_chat`/`pv_downloader`/`dashboard`/`models`/`schemas`) + dashboard template/`/static/js` re-serve, and the earlier enhancement pass still needs an app-server + bridge (`_resolve_outbox_target`) restart; no commit/push/deploy.

## 25. Eitaa ~20 MB Part Split (2026-12-28)

```text
Eitaa rejects a single video/file message above ~20 MB (PV_DOWNLOAD_PART_MAX_MB, default 20)
pv_downloader.py
  needs_split(size) / part_cap_bytes()  → True when the downloaded file exceeds the cap (forced)
  compute_segment_seconds(duration, size, part_mode, part_minutes, part_mb, max_mb)
    → seg so every part stays under the cap (8% margin); part_mode auto|minutes|mb; cap always wins
  split_media(path, ...) → ffmpeg -c copy -f segment (-segment_format per suffix); an oversized
    part is re-encoded (libx264/aac) so it fits; files already under the cap are returned unchanged
  _queue_parts(item, destination, parts, caption) → one kind="file" outbox item per part
    each with a "📦 پارت i از N" note appended to the caption (_part_caption)
private_chat.py (form)
  new step awaiting_parts (after quality) shown when _needs_part_question(request)
    = kind == "long" OR a single long video link (entries["single_long"])
    accepts «خودکار»/auto, «N دقیقه» (minutes), «N مگ» (MB); «2»/«3» alone re-prompt for the value
    stored in entries: part_mode / part_minutes / part_mb  (existing JSON, no migration)
  process_download_queue reads part_mode/part_minutes/part_mb and splits before queueing
reconcile_download_items
  a split item is sent only when EVERY part has a real bridge ok=true result
    → a pending part keeps it queued; an ok=false part re-queues the un-confirmed parts (need_resend)
config: PV_DOWNLOAD_PART_MAX_MB (20) · PV_DOWNLOAD_PART_DEFAULT_MINUTES (10) · PV_DOWNLOAD_MAX_MB default → 2048
```

- Files: `app/core/config.py`, `app/bot/services/pv_downloader.py`, `app/bot/services/private_chat.py`, `tests/test_private_chat.py`, `.env.example`. **No schema/migration change** (form state lives in the existing `pv_download_requests.entries` JSON). Offline `tests/test_private_chat.py` **33 passed** (adds part-helper unit tests, a mocked long-flow split + all-parts reconcile test, and a real-ffmpeg `split_media` test that skips when ffmpeg is absent); a real local ffmpeg split produced parts each at/under the cap. No live bridge/provider/download call; needs an app-server restart and a bridge restart to load live.

## 26. yt-dlp Anti-Bot / Common-Error Hardening (2026-12-28)

```text
Every yt-dlp call (probe/search/download) is built by _base_cmd() + _common_args() + argv:
_common_args(sleep=False|True)
  --socket-timeout 30 · --retries N · --fragment-retries N · --file-access-retries 3 · --extractor-retries 3
  --js-runtimes node:<path>   (auto-detected via js_runtime_path(): deno→node→bun→qjs)
  --remote-components <spec>  (only when PV_DOWNLOAD_REMOTE_COMPONENTS set AND yt_dlp_ejs is NOT installed)
  --user-agent <UA> · --proxy <url>  (when configured)
  --impersonate <target>      (only when curl_cffi is importable)
  --sleep-requests/--sleep-interval (only for real downloads, so the webhook probe stays fast)
  cookies: --cookies <file> (PV_DOWNLOAD_COOKIES_FILE, if the file exists) ELSE
           --cookies-from-browser <name> (PV_DOWNLOAD_COOKIES_FROM_BROWSER)

download_item → _download_attempts(url, outtmpl, quality, subtitle_lang)
  attempt 0: default (yt-dlp's own best client)
  if youtube: one attempt per PV_DOWNLOAD_PLAYER_CLIENTS entry (skipping "default"),
              then a progressive-format fallback (b"b[height<=480]/b")
  non-youtube: exactly one attempt
  a failed attempt is only retried when is_retryable_download_error() (bot-check/403/format);
  a rate-limit error short-circuits (the 429/FLOOD_WAIT scheduler handles it)

download_command(player_client=…) → --extractor-args "youtube:player_client=<c>[;po_token=<t>]"
error classification (Persian-honest, no faking):
  is_bot_check_error · is_forbidden_error · is_format_error · is_retryable_download_error
  classify_ytdlp_error → bot_check|forbidden|format_unavailable|geo_restricted|age_restricted|unavailable|download_failed
    (age is checked BEFORE bot-check: "Sign in to confirm your age" also matches "Sign in to confirm")
  explain_download_error → actionable Persian hint (set cookies / lower quality / geo / age / removed)
download_item on failure returns {ok:false, error:<class>, message:<persian>, raw_error:<tail>}
  raw_error is preserved so _schedule_retry (429/FLOOD_WAIT) still works
tool_status() now reports js_runtime / ejs_available / curl_cffi_available / cookies_configured
config: PV_DOWNLOAD_COOKIES_FILE · _COOKIES_FROM_BROWSER · _USER_AGENT · _IMPERSONATE · _PROXY ·
        _PO_TOKEN · _PLAYER_CLIENTS (default,web_safari,tv,ios,android,mweb,web_embedded) ·
        _SLEEP_REQUESTS · _SLEEP_INTERVAL · _RETRIES · _FRAGMENT_RETRIES · _REMOTE_COMPONENTS
```

- Files: `app/core/config.py`, `app/bot/services/pv_downloader.py`, `app/templates/dashboard/private.html`, `tests/test_private_chat.py`, `.env.example`, `requirements.txt`. **No schema/migration change.** Honesty: without cookies the bot-check may persist and without `curl_cffi` impersonation is skipped — the message says so rather than faking success. `yt-dlp-ejs` (0.9.0) + `curl-cffi` (0.17.1) were installed into the local venv; `node` is auto-detected. Offline `tests/test_private_chat.py` **35 passed** (adds classifier/`_common_args`/cookies/player-client-fallback tests). No live bridge/provider/download call; needs an app-server restart to load live.

## 27. Mid-Flight Download Cancellation + Long-Post Ordering & Caption Order (2026-12-29)

```text
Cancel registry (app/bot/services/pv_downloader.py, in-process, keyed by request id):
  request_cancel_token(request_id)  → adds to _CANCELLED_TOKENS + proc.kill() of _RUNNING_PROCS[request_id]
  clear_cancel_token(request_id)    → discard token (fresh window before each item)
  is_cancel_token(request_id) / _RUNNING_PROCS  ·  CANCELLABLE_ITEM_STATUSES / _TERMINAL_ITEM_STATUSES
  _run(argv, …, token=…)  registers the running yt-dlp subprocess; returns "cancelled" when flagged
  cancel_download_item(db, item, *, reason)  → _remove_outbox_ids(_item_outbox_ids(item)); status="cancelled";
      flags the token when it was the downloading item; _finalize_request()
  cancel_download_request(db, request, *, reason) → cancel every non-terminal item + request
  process_download_queue: clear_cancel_token → download_item(token=request.id) → _item_is_cancelled (status-only
      db.refresh) after download and again after split/queue → skip cancelled

Chat (app/bot/services/private_chat.py) routed in process_private_event BEFORE the download menu:
  _parse_cancel_target → ("all", None) [«لغو»/«توقف»/«stop»/«لغو دانلود»/«لغو کل»]
                         | ("item", n) [«لغو 14»/«لغو شماره ۱۴»/«14 رو لغو کن», Persian/Arabic digits folded]
  _is_status_request («وضعیت دانلود»/«دانلودها») → _handle_status_command/_download_status_text
  _live_download_request: newest request with a cancellable item (ordinary chat not hijacked otherwise)

Ordering & caption (pv_downloader + eitaa_bridge, no schema change):
  eitaa_bridge.enqueue_outbox id = f"{ms:013d}-{seq:08d}-{uuid6}"  (itertools.count, monotonic per process)
    → read_outbox_items() (sorted by filename) preserves creation order → parts/posts sent in queued order
  private_chat._parse_selection respects direction: «5 تا 1» → 5,4,3,2,1
  _part_caption(base, index, total, tag) → base · «📦 پارت i از N» · tag
  _queue_parts(item, destination, parts, base_caption, tag=""); re-sends reuse the stored part caption
  process_download_queue stores base_caption in result_detail and passes tag to _queue_parts
```

- Files: `app/bot/services/pv_downloader.py`, `app/bot/services/private_chat.py`, `app/bot/services/eitaa_bridge.py`, `app/api/v1/endpoints/dashboard.py`, `app/templates/dashboard/private.html`, `tests/test_private_chat.py`. **No schema/DB change.** Honesty: a cancel is reported as cancelled (never delivered); the killed download leaves the DB row/on-disk file in place and outbox removal only drops not-yet-sent files. Offline `tests/test_private_chat.py` **45 passed**; full suite **`197 passed, 25 failed`** (same 25 stale failures). No live bridge/provider/download call; needs an app-server restart to load live.




