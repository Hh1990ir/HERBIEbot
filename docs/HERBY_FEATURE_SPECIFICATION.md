# HERBY — Feature Specification

> Persistent store for ALL requirements received from the user's master-prompt parts. Append/merge each incoming message here; never drop a requirement. Status lives in `HERBY_IMPLEMENTATION_STATUS.md`; order in `HERBY_ROADMAP.md`.
>
> **Addendum 2026-12-29 (PV channel link announces videos + shorts counts, then asks kind):** the requested conversation is implemented end-to-end. **(Root cause fixed)** `pv_downloader.probe` silently truncated **every** result to `PV_DOWNLOAD_MAX_ITEMS` (200) even with `limit=0` ("no cap"), so a 3032-post channel always reported 200 — it now truncates only when `limit > 0`. **(Both counts)** new `pv_downloader.channel_kind_counts(url)` returns `{"ok": True, "long": N, "short": M}`: it reads the header count of each tab (`/videos`, `/shorts`) in the hidden browser first, else enumerates each tab fully with yt-dlp (`limit=0`); a Shorts-only channel honestly reports `long=0`. `_start_download_request` calls it for a YouTube channel link (no kind hint) and stores `long_count`/`short_count`; `_kind_menu_text` announces **both** and then asks the kind. No entry list is fetched at this step (the chosen kind is enumerated once at the range step). Flow: channel link → announce videos + shorts → ask long/short → user picks → range question with that kind's real total → user picks range → the range list is shown and the user picks the video number → download continues. No new requirement contradicts earlier parts; **no migration**. New `tests/test_yt_channel.py` (+4) and `tests/test_private_chat.py::test_pv_channel_link_announces_both_counts`; `tests/test_yt_channel.py` **17 passing**, `tests/test_private_chat.py` **66 passing**; full suite `283 passed, 23 failed` (same documented stale failures). No live Eitaa/bridge/provider call; needs an app-server restart to load live.
>
> **Previous addendum 2026-12-29 (PV channel-count reporting + missing-tab fallback):** when a user sends a YouTube **channel link** the bot now always tries to report the **real post count** so the user can choose a range, and never keeps a stale capped list. `pv_downloader.channel_post_count(url)` reads the browser header count first (`yt_channel`) and falls back to a full yt-dlp enumeration (`limit=0`); `probe_kind` attaches `header_count` (browser header, else the enumerated count) and **falls back to the base channel** when the requested tab does not exist (e.g. a Shorts-only channel asked for «ویدیوی بلند» — previously the probe failed and the form silently showed the stale capped list, which is exactly the SinShinTV report). `_start_download_request` stores `header_count`; `_kind_menu_text`/`_count_menu_text` show it; `_prepare_range_entries` and the `awaiting_kind` branch fall back to the base channel and always set a real `header_count` (last resort `channel_post_count`). No new requirement contradicts earlier parts; **no migration**. New `tests/test_yt_channel.py` (+3) and `tests/test_private_chat.py::test_pv_range_reports_total_when_kind_tab_missing`; `tests/test_yt_channel.py` **13 passing**, `tests/test_private_chat.py` **65 passing**; full suite `278 passed, 23 failed` (same documented stale failures). No live Eitaa/bridge/provider call; needs an app-server restart to load live.
>
> **Previous addendum 2026-12-29 (PV topic-search mode — ask shorts/long, then list posts):** in **search mode** (the user sends a *topic*, not a link) the PV downloader now asks «چه نوع محتوایی میخواهی؟» (شورت / ویدیوی بلند / هردو) and then lists the matching posts for download. `pv_downloader.search(query, *, limit, kind=None)` gained a `kind` filter that fetches extra candidates when narrowed and filters via `filter_entries_by_kind`; the `awaiting_kind` branch re-runs the search filtered to the chosen kind (nothing invented; an empty result returns honest `download_kind_empty`). A kind already named in the message (e.g. «شورت …») filters the first search and skips the question. `PV_DOWNLOAD_SEARCH_LIMIT` (default 20, max 60) caps the list; the download intro now says the bot will ask shorts vs. long. No new requirement contradicts earlier parts; **no migration** (search state lives in the existing request `entries` JSON). New `tests/test_private_chat.py::test_pv_topic_search_asks_kind_then_lists`; `tests/test_private_chat.py` **64 passing**; full suite `274 passed, 23 failed` (same documented stale failures). No live Eitaa/bridge/provider call; needs an app-server restart to load live.
>
> **Previous: Addendum 2026-12-29 (browser channel reader — real YouTube channel page):** the PV downloader can open the **real** channel page in a hidden signed-in Chromium (Playwright, reusing the managed YouTube cookies), read the post count shown next to the channel name, and scroll the grid to list a chosen range; `pv_downloader.probe_kind` uses it first for YouTube when `PV_DOWNLOAD_CHANNEL_BROWSER` is on (default) and falls back to yt-dlp automatically when YouTube refuses the page. The PV range menu shows the header count. New `tests/test_yt_channel.py` **10 passing** (full suite `273 passed, 23 failed` — the same documented stale failures). No live Eitaa/bridge/provider call; needs an app-server restart to load live.
>
> **Previous: Addendum 2026-12-29 (PV tag-gap question / warning-ceiling auto-removal / platform ban-restriction sync):** three follow-ups. **(1)** The PV download form now always asks how much blank-line spacing to leave between the caption and the tag (`awaiting_tag_gap`; accepts «۰..۳ خط خالی» or words) and the chosen gap is applied to every part/long post; a «بدون تگ» reply skips the question. **(2)** When a user reaches the group's warning ceiling they are removed or restricted instead of just warned: the dashboard group page gained a «سقف اخطار» + «اقدام هنگام سقف» control (`security.warn_limit`/`warn_action`: ban/kick/mute/none, default ban), and automatic (anti-spam) warnings do the same. **(3)** Whenever Herby's account is an admin of a group, the bridge reads the platform's banned (kicked) and restricted participant lists and the scheduler matches Herby's own `bans`/`restrictions` to them (`moderation_sync`; a failed read never clears a list). New `tests/test_tag_gap_warn_moderation.py` **5 passing**; full suite `263 passed, 23 failed` (same documented stale failures). No live Eitaa/bridge/provider call; needs an app-server restart to load live.
>
> **Previous: Addendum 2026-12-29 (group ready-message broadcast / creator-only start-stop / mute-by-username / plan-aware command list):** four follow-ups. **(1)** The «پیام خودکار همگانی» (ready messages) now also broadcast to **all groups**: `private_chat.process_due_canned_messages` enqueues each due `PvCannedMessage` to every active group via `bridge_service.enqueue_send`, exactly like the PV broadcast. **(2)** Start/stop notices must not go to groups: `app/main.py` `notify_creator` resolves the creator's private peer (@`CREATOR_PV_USERNAME` default `HoseinChaman`, or numeric `CREATOR_PV_USER_ID`) from the signed-in bridge dialogs and queues the notice only to that PV. **(3)** A mute duration above 4 digits (e.g. 9999999) is minutes, and a bare number in a mute command is never a target so it cannot be confused with a user id; to mute a user, use @username or reply (`«سکوت @user 10»`). **(4)** The command list of each group («راهنما») changes with the subscription: `natural.plan_help_text(features)` filters the help sections by plan feature, so a bronze group never sees silver/gold-only features (AI assistant/chat, games & image generation). New `tests/test_mute_and_plan_help.py` **5 passing** + a group-broadcast test; full suite **`258 passed, 23 failed`** (same documented stale failures). No live Eitaa/bridge/provider call; needs an app-server restart to load live.
>
> **Addendum 2026-12-29 (range step sees all posts / admins cannot harm Herby / curse-word 500):** the user asked for three things. **(1)** At the range-selection step, when a user sends the channel link, the bot must go and **see every existing post** of that channel and tell the user, so the user can choose the range. Implemented: `private_chat._prepare_range_entries` enumerates the whole channel via `pv_downloader.probe_kind(..., limit=0)` (`probe(url, *, limit=)` `limit=0` = no cap) and `_range_menu_text` reports the real total («این کانال را کامل از پل بررسی کردم و N پست دارد (۱ تا N)»). **(2)** Group admins must not be able to do anything bad to Herby — not kick, not mute, etc. — with a **dashboard variable**. Implemented as `self_protect` (default on) in the group chatbot config, a dashboard AI-card toggle «🛡 محافظت از هربی», and a guard in `herby_commands.handle_text_command` that refuses `kick_user`/`ban_user`/`mute_user`/`remove_admin` commands whose target is Herby's own account (name/username/id from the bridge `self`, `BOT_USERNAME`, or a reply to Herby's message). **Honesty note:** an Eitaa admin can still remove/kick the account at the platform level; the guard blocks only chat-driven self-harm. **(3)** In the obscene/curse-word section, adding words to the admin list showed «خطای سرور: 500». Root cause: an unhandled `sqlite3.OperationalError: database is locked` (plus a follow-on `PendingRollbackError`) under concurrent writers. Fixed with SQLite `PRAGMA journal_mode=WAL`, `busy_timeout=<SQLITE_BUSY_TIMEOUT_MS>`, `synchronous=NORMAL` per connection (`SQLITE_WAL`/`SQLITE_BUSY_TIMEOUT_MS`) and an honest 503 on `SQLAlchemyError`. New `tests/test_self_protect.py` **5 passing**; `tests/test_private_chat.py` **62 passing**; full suite **`252 passed, 23 failed`** (same documented stale failures). No live Eitaa/bridge/provider call; needs an app-server restart to load live.
>
> **Addendum 2026-12-29 (PV range-first download flow):** the user asked to reorder the PV download form so the **range is chosen first**, with this dialogue:
> ```
> + لینک چنل
> - درخواست برای انتخاب بازه
> + کاربر بازه را انتخاب میکند (500 تا 600)
> - باز شدن لیست ویدیو های 500 ام تا 600 ام کانال
> + انتخاب شماره ای، گروهی یا تکی پست
> - ادامه مراحل (انتخاب کیفیت، کپشن، تگ و....)
> ```
> Requirement: after the channel link, ask for the range; the user sends e.g. «500 تا 600»; the bot opens the list of posts #500–#600; the user picks a single/group/numbered post; then the form continues to quality/caption/tag. Implemented as a new `awaiting_range` step (`private_chat._range_menu_text`/`_resolve_window`/`_requested_end`) for `posting_ranges` plans (silver/gold) followed by `awaiting_selection` (`_window_list_text` lists the window; pick a single «550»/«فقط 550», a group/range «500–510»/`1,3-5`, or «همه» **inside** the window; a number outside returns `download_selection_out_of_range`). A window beyond the first probe (capped at `PV_DOWNLOAD_MAX_ITEMS`) is re-enumerated via `pv_downloader.probe_kind(..., limit=need)` / `probe(url, *, limit=)` (`--playlist-end`), so 500–600 is listed honestly, never invented; free/bronze plans keep the existing count/single path (plan gating unchanged). No new requirement contradicts earlier parts; no migration (the window lives in the existing `entries` JSON). New `tests/test_private_chat.py::test_pv_range_first_then_list_then_select` + `_resolve_window`/`_requested_end` unit checks; `tests/test_private_chat.py` **61 passed**; full suite **`246 passed, 23 failed`** (same documented stale failures). No live Eitaa/bridge/provider call; needs an app-server restart to load live.
>
> **Addendum 2026-12-29 (PV download UX: range listing, undo/back, honest failure/done, quota reminder, rate-limit colour + joined-groups picker):** the user asked for seven PV downloader improvements — (1) choose a range (e.g. posts 550–600 of the latest) and have it **listed before** downloading, for both long and short content; (2) raise the default number of listed posts (e.g. allow 100+) instead of the old 50; (3) in **every** stage allow undo/return to the previous step so a wrong count can be revised; (4) on a failed download/upload (especially a long video) write the **main reason** in the dashboard and explain it to the user, and do **not** send the «پایان فرایند ارسال» message until **all** requested posts have been sent; (5) remind the user of their subscription's allowed count and how many they may download, and **cancel/stop** a request that exceeds the allowance instead of silently starting it; (6) on a «Too Many Requests» error change the dashboard error colour, and when a bridge send succeeds make that video's status green; (7) always keep checking the groups the account is a member of, and when the user asks to send videos to a group, give the **complete list** of all joined groups and let them pick one, then deliver there. Implemented as: `_selection_confirm_text` (range echo before quality), `PV_DOWNLOAD_MAX_ITEMS` 50 → 200, a `stage_history` undo stack + `_go_back`/`_menu_for_status` («قبلی»/«بازگشت»), a request-level `request.error` main reason + `process_download_queue` interim note + a single all-sent `_maybe_notify_done`, a per-plan quota reminder + over-limit stop (intent `download_quota_exceeded_count`), a `rate_limited` dashboard colour + green `sent`, and `joined_destinations`/`_destination_from_choice` (numbered pick of every joined group/channel, delivery only to the chosen `target_peer_id`). No new requirement contradicts earlier parts; no migration (form/destination state lives in the existing `entries` JSON). `tests/test_private_chat.py` **60 passed**; full suite **`245 passed, 23 failed`** (same documented stale failures). No live Eitaa/bridge/provider call; needs an app-server restart to load live.
> 
> **Addendum 2026-12-29 (fix: YouTube login must not close HERBY — load it, sign in, debug):** the user reported «وقتی داخل یوتوب ورود می‌کنم ، هربی بسته میشه … خودت ی سل بار کن ، توش وارد اکانت یوتوب شو و مشکل رو حل کن» and requires that signing into YouTube for the cookie harvest (a) opens a **real, non-sandboxed browser window** and (b) **never closes/downs the app**, with the harvest never faking a token/cookie. Root cause: the in-loop cookie harvester's blocking DevTools-readiness check froze the app's asyncio loop and killed uvicorn's accept task, so the watchdog restarted the server. Requirement captured as: run the harvester **out-of-process** (`app/bot/services/yt_login_worker.py`), open the real system browser, reuse the already-open window on a repeat click, bound every wait, and keep `/health` responsive throughout. `tests/test_downloader_plugins.py` **20 passed**; full suite **`241 passed, 23 failed`** (same documented stale failures). No live Eitaa/bridge/provider call beyond the harvest browser; needs an app-server restart to load live.
>
> **Addendum 2026-12-29 (per-user download limit + saved presets/queue + custom YouTube fallback + anti-refusal AI):** a four-part user request. **(1) Increase/decrease/reset the download limit from the dashboard** — a per-user override (`download_limit_override`, NULL = plan limit, `0` = unlimited) + a usage reset (`download_quota_reset_at`), with −/+/↺/۰ buttons on `/dashboard/private` and `POST /api/private/contacts/{id}/limit`. **(2) A ready-made list** — saved presets (`pv_download_presets`) the user triggers by name/«دانلود ۱» so the bot fetches step by step with the saved quality/count/time (no repeated menu); a per-user default profile auto-applies to a multi-link message. **(3) A custom self-made YouTube downloader** to beat bot-check limits — a light in-repo extractor (`pv_custom.py`) used as a fallback when yt-dlp is blocked, plus correct cookies (dashboard upload `cookies.txt` + browser auto-detect). Honest: it does **not** replace yt-dlp and cannot bypass YouTube's server-side bot wall. **(4) Smarter Gemma 4 answers** — Herby must not reply «نمی‌توانم»/«نمی‌دانم»/«نمی‌خواهم»/«نشد» but search, analyse and answer (`ai/style.py`). Migration `0010_pv_limits_presets` applied to the live DB after backup `backups/herby-20261229T003000Z.db`; DB head `0010_pv_limits_presets`. `tests/test_ai_anti_refusal.py` **6 passed**; `tests/test_private_chat.py` +6; full suite **`213 passed, 23 failed`** (same documented stale failures). No live call; needs an app-server restart to load live.
>
> **Addendum 2026-12-29 (PV selection + group games/image + dashboard quick-jump + concurrent queues + cookie auto-detect):** a seven-part user request. **(1) PV single-item download** — a user can ask for one specific post («فقط 30»/«شماره ۳۰»/«پست 10»/«#30») and only that post downloads (a bare number still means the last N). **(2) PV range selection gated by plan** — «20 تا 50»/«1,3-5»/«همه» only when the PV plan's `posting_ranges` feature is on (silver/gold), else an honest locked reply. **(3) Group games** (silver/gold) — dice, coin, rock-paper-scissors, random number, lottery, riddles via `app/bot/services/games.py`. **(4) Group image creation** (silver/gold) — a user prompt («عکس بساز: …» / «یه عکس از … بساز» / "draw an image of …") generates and sends an image via the isolated image service. **(5) Dashboard quick-jump** — a floating 🧭 panel to jump to a section (e.g. «شرط‌ها») without scrolling. **(6) Concurrent/multiple download queues** — up to `PV_DOWNLOAD_CONCURRENCY` requests download in parallel. **(7) YouTube cookies bot-check** — auto-detect an installed browser (`PV_DOWNLOAD_COOKIES_AUTO_BROWSER`, default true) and pass `--cookies-from-browser` when nothing is configured. `tests/test_private_chat.py` **47 passed**; new `tests/test_group_games_image.py` **5 passed**; full suite **`207 passed, 23 failed`** (same documented stale failures). No live call; needs an app-server restart to load live.
>
> **Addendum 2026-12-28 (yt-dlp anti-bot / common-error hardening):** the PV downloader now solves the documented yt-dlp common download errors. Every yt-dlp call carries `_common_args` (`--socket-timeout`/`--retries`/`--fragment-retries`/`--file-access-retries`/`--extractor-retries`, an auto-detected JS runtime `--js-runtimes node:<path>`, cookies `--cookies` from `PV_DOWNLOAD_COOKIES_FILE` else `--cookies-from-browser`, optional `--user-agent`/`--proxy`/`--impersonate` [only with `curl_cffi`]/`--remote-components`); real downloads add `--sleep-requests`/`--sleep-interval`. `_download_attempts` retries a bot-check/403/format failure through a `PV_DOWNLOAD_PLAYER_CLIENTS` player-client chain plus a progressive-format fallback; failures return an honest Persian `explain_download_error` message (`classify_ytdlp_error` = bot_check/forbidden/format_unavailable/geo/age/unavailable) while the raw provider text is kept (`raw_error`) so the 429/`FLOOD_WAIT` scheduler still works. New config keys `PV_DOWNLOAD_COOKIES_FILE`/`_COOKIES_FROM_BROWSER`/`_USER_AGENT`/`_IMPERSONATE`/`_PROXY`/`_PO_TOKEN`/`_PLAYER_CLIENTS`/`_SLEEP_REQUESTS`/`_SLEEP_INTERVAL`/`_RETRIES`/`_FRAGMENT_RETRIES`/`_REMOTE_COMPONENTS`; `yt-dlp-ejs` + `curl-cffi` installed and documented in `requirements.txt`. `tests/test_private_chat.py` **35 passed**; full suite **`178 passed, 25 failed`** (same stale failures). Honest: without cookies the bot-check may persist and without `curl_cffi` impersonation is skipped; no live call; needs an app-server restart to load live.
>
> **Addendum 2026-12-28 (PV big-file part split):** Eitaa rejects a single video/file message above ~20 MB, so the PV downloader **forces** any bigger downloaded item to split into parts before delivery: `pv_downloader.split_media` (ffmpeg `-c copy` segmenting, `-segment_format` per suffix; only a part still over the cap is re-encoded) uses `compute_segment_seconds` so every part stays under `PV_DOWNLOAD_PART_MAX_MB` (default 20), and `_queue_parts` queues each part as its own outbox `kind="file"` item with a `📦 پارت i از N` caption note (`_part_caption`). For **long** content (an explicit «long» kind or a single long video link) the in-chat form adds a **part-size question** (`awaiting_parts`) accepting «خودکار»/auto, «N دقیقه» (minutes) or «N مگ» (MB); the choice is stored in the existing `pv_download_requests.entries` JSON (`part_mode`/`part_minutes`/`part_mb`), so **no migration**. `reconcile_download_items` marks a split item `sent` only when **every** part has a real bridge `ok=true` result (a pending part keeps it queued; an `ok=false` part re-queues the un-confirmed parts). New config `PV_DOWNLOAD_PART_MAX_MB`/`PV_DOWNLOAD_PART_DEFAULT_MINUTES`; `PV_DOWNLOAD_MAX_MB` default → 2048. `tests/test_private_chat.py` **33 passed** (incl. a real-ffmpeg split test); no live call; needs an app-server + bridge restart to load live.
>
> **Addendum 2026-12-28 (creator identity + protection):** Herby's creator/owner is **«حسین چمن»**. A shared `app/bot/services/ai/identity.py` provides `CREATOR_NAME_FA`/`CREATOR_NAME_EN`, an `IDENTITY_PROMPT` appended to every AI system prompt (group agent, group chatbot, dashboard chat, simulator, PV) so Herby always introduces herself as built by «حسین چمن» and is proud of him, and a conservative deterministic guard `mentions_creator`/`is_creator_insult`/`creator_guard_reply` (Persian-normalized *creator-name + insult* match) that answers a creator insult with a firm Persian defence which never echoes the insult and asks the user to be respectful — even when the bot was not tagged. Prompt + text only: no management action, no fabricated claims. `tests/test_creator_identity.py` **23 passed**; full suite **`173 passed, 25 failed`** (same stale failures); no schema/migration; needs an app-server restart to load live.
>
> **Addendum 2026-12-28 (PV download gate + scheduled ready messages + feature locks + Instagram):** adds an admin-authored **download gate** (`download_gate_enabled`/`download_gate_text`) shown to a user who attempts a download; the request is queued for **manual dashboard approval** (`download_gate_status` `none|pending|approved|rejected`; `POST /api/private/contacts/{id}/gate`; only `download_approved=true` unlocks, a reject re-locks), **scheduled ready messages** (`pv_canned_messages`, dashboard-authored, each broadcast on its own `interval_minutes` to every enabled non-blocked PV contact by the background worker, never claimed delivered), **five independent PV feature locks** (AI / web search / downloader / ready messages / non-text replies), **Instagram** handled like YouTube (`detect_platform`/`is_instagram_url`/`PLATFORM_OPTIONS`; a topic-only Instagram request is answered honestly that a link is required), and an always-shown **download intro** (`_download_intro_text`/`_with_intro`) offering a topic-search OR a channel/post link with its platform. Migration `0008_pv_gate_canned` (applied after backup `backups/herby-20261228T183042Z.db`) adds `pv_canned_messages` + additive settings/contacts columns; head `0008_pv_gate_canned` (42 tables), existing rows + locks preserved. New manage-global endpoints `GET/POST /api/private/canned`, `PATCH/DELETE /api/private/canned/{id}`, `POST /api/private/contacts/{id}/gate`. Verified offline: `tests/test_private_chat.py` **30 passed**; full suite **`145 passed, 25 failed`** (same stale failures). No live bridge/provider/download/Ollama call, no commit/push/deploy; the change is in the working tree only and needs an app-server restart + dashboard/template/`/static/js` re-serve (the earlier enhancement pass also still needs an app-server + bridge restart). Requirements preserved; see `HERBY_IMPLEMENTATION_STATUS.md`.
>
> **Addendum 2026-12-28 (Eitaa PV open access + media downloader):** «پیوی باید برای همه باز باشه و بتونه از یوتیوب/هر لینکی ویدیو دانلود کنه و بفرسته؛ دیفالتش PV باشه». PV is now **open to everyone by default** (`private_chat_settings.open_access` true; master `enabled` still off until switched on) — any non-`blocked` sender is auto-registered and replied to; `open_access=False` restores allowlist-only and `private_chat_contacts.blocked` refuses a sender even in open access. New real media downloader `app/bot/services/pv_downloader.py` (yt-dlp installed + static ffmpeg) with an in-chat channel/URL → post/quality/language menu, a background download worker, Gemma-4 captions and `kind="file"` bridge delivery restricted to `MEDIA_DIR`/`PV_DOWNLOAD_DIR`; `reconcile_download_items` marks `sent` only from a real bridge result (`ok=true`). Migration `0007_pv_downloader` (applied after backup `backups/herby-20261228T140735Z.db`) adds `pv_download_requests`/`pv_download_items` + the open-access columns; dashboard `/dashboard/private` gains toggles/tool status/block-archive plus `GET /api/private/downloads`, `POST /api/private/downloads/{request_id}/cancel`. Verified offline: `tests/test_private_chat.py` **19 passed**; full suite **`134 passed, 25 failed`** (same stale failures). No live Eitaa/YouTube/download/Ollama/provider call, no commit/push/deploy; live server needs a restart. Requirements preserved; see `HERBY_IMPLEMENTATION_STATUS.md`.

> **Addendum 2026-12-28 (PV downloader enhancement):** the in-chat download form now supports listing/selecting **more than 10 posts** (up to `PV_DOWNLOAD_MAX_ITEMS` = 50, max 200) including `A تا B`/`A to B`/`A-B` ranges, makes the **caption language** and the **link/header message** genuinely optional, adds an optional **destination** (files go only to a chosen group/channel the bot has been added to, resolved from the live bridge dialog list; otherwise the user's PV), and waits out provider `Too Many Requests`/429 or bridge `FLOOD_WAIT` with a bounded notify-then-retry instead of failing. No schema change (state reuses `pv_download_requests.entries`/`pv_download_items.result_detail`). Offline `tests/test_private_chat.py` **25 passed**; full suite **`140 passed, 25 failed`** (same stale failures). No live download/destination/retry call; needs an app-server + bridge restart to load.
>
> **Previous Addendum 2026-12-28 (Eitaa private chats / PV / DM):** «پیام خصوصی رو کامل تا انتها پیاده کن؛ داشبورد تا ایتا». Full allowlist-only private-chat support: migration `0006_private_chat` (applied after backup), inbound PV webhook `POST /api/v1/webhook/eitaa/pv[/{peer_id}]` → `private_chat.process_private_event` (only allowlisted peers; sender must equal peer; local Gemma 4 reply with a PV-scoped prompt and only non-admin `web_search`; no group tools), video workflow (browser frame extraction → local Gemma 4 vision → proposed caption → «تأیید»/«ویرایش: …»/«لغو» → bridge re-upload; `sent` only from a real bridge result file), bridge `poll_private()` (reads only the dashboard allowlist file, first-sight binds to newest, forwards/replies, tags `pv:<user_id>`), dashboard `/dashboard/private` + `/api/private*` (manage-global only). Verified offline: `tests/test_private_chat.py` **13 passed**; full suite **`128 passed, 25 failed`** (same stale failures). No live Eitaa PV/video/Ollama/provider call, no commit/push/deploy; live server needs a restart. Requirements preserved; see `HERBY_IMPLEMENTATION_STATUS.md`.
>
> **Addendum 2026-12-28 (dashboard 3.2):** «یک گزینه برای ایجاد دوباره پل به داشبورد اصلی اضافه کن که ایتاوب رو باز کنه، الان برای مثال وقتی که لینک و اسم گروه رو وارد میکنم صفحه گیر میکنه و کاری انجام نمیده، مشکلشو حل کن» → main dashboard gained `#mainBridgeCard` + hero `data-bridge-restart` button calling new global `POST /api/bridge/restart` (manage-global only; default `login=True, headed=True`) + `GET /api/bridge/status`; `eitaa_bridge.restart_bridge` stops any running bridge process tree first (including headless), waits for profile release, then spawns a fresh `--login` headed bridge and reports honest stop/start/PID details; group-page login now sends `restart: true` to `POST /api/groups/{id}/bridge/start`; browser opening/login is confirmed only through bridge state-file polls, never spawn alone. Add-group hang root cause (stale/missing `/static/js/herbie.js` making inline submit throw on undefined helpers before POST) fixed with `apiFetch` default 25s AbortController timeout + Persian errors, self-contained `addGroupAlert`/`addGroupFetch`/`addGroupJson` fallbacks (timeout, CSRF header, 401 redirect), pasted `eitaa.com/...` → `https://` normalization, loading progress, error alerts and button restore; static query bumped to `?v=3.2.0`; rebuilt bundles, `--check` and `node --check` clean. Verified offline: `tests/test_group_connection.py` 4 passed (overview/restart/admin-only/stop-before-spawn/group restart), `tests/test_dashboard_auth.py` 10 passed, full suite **`115 passed, 25 failed`** (same stale failures); isolated Playwright temp-server check with mocked restart verified no console errors, manual add-group redirect and blocked-`herbie.js` fallback. No live bridge restart/browser call, no live provider/Ollama call, no DB/migration change (`0005_part10_runtime`), no commit/push/deploy; live `:8000` needs a restart to load new backend routes (user had restarted at 13:21:59 restoring `/static/*`). Requirements preserved; see `HERBY_IMPLEMENTATION_STATUS.md` for honest status.
>
> **Previous Addendum 2026-12-28 (dashboard 3.1 user requirements):** «داشبورد هنوز به اون زیبایی ای که میخوام نرسیده، با نود جی اس بهترش کن، فونتشو قشنگ تر کن» → dashboard polished further with a Node.js/esbuild build pipeline (`package.json`, `scripts/build_dashboard.mjs`, `web/` sources), self-hosted Vazirmatn Variable (body/UI) + Lalezar (headings/brand) Persian fonts, Three.js 3D backdrop, Three.js/CSS 3D tilt/glare/aurora/cube retained, login logo overlap and index JS guard errors fixed. «از حالا به بعد میخوام هربی رو داخل گروه‌هایی غیر از مارول گپ فعال کنم، بخش اتصال به گروه رو درست کن که بتونم هر گروهی که میخوام رو داخل داشبورد اد کنم و یک پنل مدیریتی دقیقا شبیه مارول گپ داشته باشیم برای گروه‌های جدیدی که توش ثبت کنم» → add-group flow (`#addGroupForm` → `POST /api/groups` with optional dialog picker/bind), new `GET /api/bridge/dialogs` (admin-only, groups/channels only, no private chats), shared full management panel/`#bridgeCard` on every group page with real bridge start/stop/bind/unbind + dialog list, honest `bot_is_admin=False` for new groups, `PATCH /api/groups/{id}` edit fix, bridge + principal-scoped `groups[]` overview in `GET /api/system/status`, honest pending/unverified states. Verified offline: new `tests/test_group_connection.py` 2 passed, suite `113 passed, 25 failed` (same stale failures), isolated Playwright visual check, no live Eitaa/Ollama/provider calls, no DB/migration change (`0005_part10_runtime`), no live-server restart. Requirements preserved; see `HERBY_IMPLEMENTATION_STATUS.md` for honest status.
>
> **Implementation status (2026-12-27):** All Parts 01–10 were originally implemented in the working tree; the later **Eitaa-only cleanup/dashboard/curse-word pass** intentionally removed legacy welcome/goodbye, image commands, persistent memory, TTS, auto-replies, scoring/points, dashboard chat-bot sections F/G, 36-lock DIGI-ANTI UI, functional Telegram and non-Eitaa hyperlink options, kept the seven Eitaa permissions and added the dashboard-managed curse-word list (`word_filters` category `insult`, action `delete`) plus full-history `«پاک‌سازی کلمه»` cleanup through the Eitaa bridge (enabled filter specs, paginated entire chat history, Persian-normalized matching, 100-message deletion chunks, confirmed-count reply from real bridge execution; non-bridge paths honest `pending_bridge`; bounded `service_cache` `inbound_message_index` remains for local auto-enforcement, no schema change). **Latest web-search/font addendum (2026-12-27):** the group chatbot/agent now has a `web_search` tool (keyless DuckDuckGo/Wikipedia + optional Brave/Tavily/Serper, honest source/cache/error reporting) and Unicode styled fonts for group rename commands/tools (`fonts.py`; Latin/digits only, Persian honest partial/unsupported) — see the final addendum below. `«پاک‌سازی n»` parses 1–7 digit counts and deletes exactly `n` newest messages with no type exclusion/100-message cap (bridge fails honestly and deletes nothing if fewer than `n` exist; dashboard/API amount clamp `1..100000`). Dashboard redesigned with glass/gradient visual system, hero/stat cards, pill tabs, command-reference tab, collapsible update panel, branded login and preserved IDs/JS helpers/10-second heartbeat. Latest full offline run: **98 passed, 26 failed** (stale legacy/old-UI tests); `tests/test_curse_words_cleanup.py` 6 passed; `tests/test_dashboard_auth.py` 5 passed; bridge JS additionally checked with an ad-hoc local Node mock harness (mocked managers, not live Eitaa). Local DB remains at `0005_part10_runtime`. **Unified local AI update (2026-12-27):** chat/tool-calling/agent/dashboard now use one local **Ollama + Gemma 4** engine (`OLLAMA_MODEL=gemma4:e4b-it-qat`, explicit `OLLAMA_THINK=false`), no cloud chat-LLM fallback; NVIDIA NIM isolated to image media and OpenAI keys isolated to separate TTS/translation.

## A. Incoming Master-Prompt Intake Log

| Part | Date received | Summary | Doc sections updated |
|------|---------------|---------|----------------------|
| Init | 2026-12-26 | Session initialization instructions only: inspect project, create persistent docs, preserve existing features, wait for separate specification parts before implementing. No new feature requirements yet. | All five HERBY docs created |
| 01 | 2026-12-26 | Member Management & Admin Commands: kick/remove, ban/block, unban, promote, demote, timed mute, unmute, pin, unpin; unified intent engine; dashboard/DB history & status; Eitaa + Telegram with per-platform capability honesty; final report requirements. **Stored only — no implementation yet.** | FEATURE_SPECIFICATION §C Part 01; IMPLEMENTATION_STATUS; ROADMAP; API_LIMITATIONS; CONTEXT (minor) |
| 02 | 2026-12-26 | Group Security, Anti-Spam & Message Cleanup: configurable anti-spam (flood/repeat/GIF/ads/links), word/phrase filters with categories & normalization, real message cleanup with verified counts, violation/security reports, scheduled group lock/unlock reusing existing 7-permission system, security dashboard, scheduler persistence, Eitaa/Telegram per-platform limits. **Stored only — no implementation yet.** | FEATURE_SPECIFICATION §C Part 02; IMPLEMENTATION_STATUS; ROADMAP; API_LIMITATIONS; CONTEXT (minor) |
| 03 | 2026-12-26 | Member Events, Welcome & Goodbye System: join/leave detection, per-group customizable welcome/goodbye templates with lowercase variables + fallbacks, direct vs reply send mode, multi-member joins, persistent member event/join/leave timestamps with honest legacy-data handling, member info management, dedicated dashboard section, restart-safe dedup/logging, Eitaa/Telegram per-platform analysis. **Stored only — no implementation yet.** | FEATURE_SPECIFICATION §C Part 03; IMPLEMENTATION_STATUS; ROADMAP; API_LIMITATIONS; CONTEXT (minor) |
| 04 | 2026-12-26 | Group Analytics & Statistics System: time ranges (24h, daily, weekly, monthly, yearly, custom), real metrics, member activity/sorting, dashboard charts, report selection/period comparison, natural-language analytics commands, readable text reports + CSV/Excel export, data accuracy/timezone/indexing/aggregates, Eitaa vs Telegram constraints, DB design. **Stored only — no implementation yet.** | FEATURE_SPECIFICATION §C Part 04; IMPLEMENTATION_STATUS; ROADMAP; API_LIMITATIONS; CONTEXT (minor) |
| 05 | 2026-12-26 | AI Engine, Qwen Enhancement & Persistent Memory: preserve current Qwen/Ollama connection, quality & timeout handling, configurable provider/model, natural-language understanding + specialized routing, user/group persistent memory + summaries/selective retrieval, memory commands (remember/forget/show/edit/clear), context continuity, configurable reply/personality settings per group, private/group response rules, cost/token/rate limits, AI→management command validation & confirmations, AI dashboard, DB schema/migrations, tests. **Stored only — no implementation yet.** | FEATURE_SPECIFICATION §C Part 05; IMPLEMENTATION_STATUS; ROADMAP; API_LIMITATIONS; ARCHITECTURE; DATABASE; CONTEXT |
| 06 | 2026-12-26 | Entertainment, Random Facts, Jokes, Hafez & Poetry: one-at-a-time facts with topics/accuracy/no repetition/source; jokes with types, safety and dashboard on/off; authentic Hafez ghazals with separate interpretation/labelled `تعبیر`/dedup/source edition; poetry categories & poets with attribution/AI separation/contemporary copyright compliance; entertainment intent detection (fa/en, topic/style, mixed/ambiguous no guess); recent-content repetition tracking; dedicated entertainment dashboard with toggles/categories/limits/cooldown/source management/errors/request history; replaceable content sources/external API checks/error logging; tests. **Stored only — no implementation yet.** | FEATURE_SPECIFICATION §C Part 06; IMPLEMENTATION_STATUS; ROADMAP; API_LIMITATIONS (§5 sources, §12 Part 06 matrix); ARCHITECTURE (§10); DATABASE (§6); CONTEXT |
| 07 | 2026-12-26 | Image Generation, Text-to-Speech & Audio Features: natural fa/en image and TTS commands; real replaceable/configurable image and TTS providers with low-cost/reliability, Persian and natural male assistant voice priorities; actual generated image/audio files (not fake URLs), Eitaa/Telegram delivery; media metadata in DB; error/timeout/quota/delivery handling; safe file storage/unique names/retention/cleanup/upload limits; real dashboard controls (toggles, providers, secure credentials, voices/languages, limits/quotas/status, history/errors); cost/resource/rate limits and no secrets; independent Eitaa vs Telegram media capabilities; modular services/adapters/storage/delivery/usage/logging; input/path/permission/security; verify generation/file/upload/delivery separately; docs. **Re-sent in recovery session and reconciled against stored requirements with no additions or changes; stored only — no implementation yet.** | FEATURE_SPECIFICATION §C Part 07; IMPLEMENTATION_STATUS; ROADMAP; API_LIMITATIONS (§2–4, §6, §13 Part 07 matrix); ARCHITECTURE (§11); DATABASE (§7); CONTEXT |
| 08 | 2026-12-26 | Web Search, Internet Research, News & Weather Services: real multi-source web research with Persian/English summaries, source titles/clickable URLs/dates, recency distinction, no invented citations; dedicated news retrieval with categories/topic/country/language filters, headline/summary/source/date/link, dedup and publication-vs-retrieval time; full real weather (current, feels-like, humidity, wind speed/direction, precipitation, sunrise/sunset, daily/multi-day forecast, location extraction, timezones, provider/update time, current-vs-forecast separation); readable formatting and length-safe splitting; replaceable providers with verified pricing/quotas/auth, env-only secrets, configured fallbacks; caching with TTL/cached labels, rate limits, dedup, timeouts/retries, health checks, errors/usage; real dashboard controls; Eitaa/Telegram independent configuration, permissions, per-group admin toggles and private chat where permitted. **Stored only — no implementation yet.** | FEATURE_SPECIFICATION §C Part 08; IMPLEMENTATION_STATUS; ROADMAP; API_LIMITATIONS (§5, §14 Part 08 matrix); ARCHITECTURE (§12); DATABASE (§8); CONTEXT |
| 09 | 2026-12-26 | Calendar, Smart Translation & Economic Information: multi-calendar service (Persian/Jalali, Gregorian, Islamic Hijri) with conversions, today's dates/weekdays, national/international occasions, reliable historical events, countdowns (Nowruz/Ramadan/Eid etc.), timezone correctness, estimated/source-dependent lunar labels; smart multilingual translation (Persian/English priority plus provider languages incl. Chinese/Hebrew/Arabic/French/German/Spanish and others, auto source detection, target selection, tone/formatting preservation, mixed-language, unsupported reporting) including reply-based translation of the original replied message or direct text fallback with preserved formatting; real provider-backed economic/market data for USD/EUR/other currencies, gold, silver and other metals with name/value/unit/currency/source/retrieval-or-update time, official-vs-free-market-vs-other quotation separation, no invented prices or mixed markets, unavailable reporting; replaceable provider management with verified pricing/rate limits/update frequency/licensing, cache aligned to update frequency, stale/last-success labels, secure credentials, request history; functional dashboard controls for calendar/translation/economic info wired to backend/DB; Eitaa/Telegram group and permitted private-chat support with independent per-group settings, permissions and reply context; modular services and tests (conversion/leap-year/boundaries, detection/translation/reply, units/source/stale/provider failures). **Stored only — no implementation yet.** | FEATURE_SPECIFICATION §C Part 09; IMPLEMENTATION_STATUS; ROADMAP; API_LIMITATIONS (§5, §15 Part 09 matrix); ARCHITECTURE (§13); DATABASE (§9); CONTEXT |
| 10 | 2026-12-26 | Final master-spec part: complete per-group Persian/English group-rules management (create/edit/update/save/retrieve, send as a separate normal message, retrieve/resend saved rules, long texts within platform limits, change history where practical); rules must NEVER go in group bio/about, never auto-modify bio/about, never auto-pin (admin decides pinning), save/register a rules-message reference/link/ID where supported via dashboard, use that registered reference for welcome messages when configured/supported; required rules samples in Persian/English. Complete authenticated dashboard preserving existing design/functionality: Persian RTL where Persian, responsive desktop/tablet/mobile, clear sections, every setting real/backend-connected with no placeholder/fake controls; sections A–J: General System, Telegram/Eitaa, Group Management, Security, Members/Stats, AI/Memory, Media, Internet Services, Calendar/Translation/Economic Data, Group Rules. Backend/DB consistency (review/reuse existing models/migrations/endpoints/services, no duplicate tables or competing implementations, migrations only when necessary, preserve users/groups/config/data, isolate group settings and user memory, indexes, safe DB errors, transactions, restart persistence, never delete/overwrite existing data for convenience). Unified NLU/command architecture (one consistent fa/en pipeline, spelling/typo tolerance, intent/entity/date/duration/language/user/reply-context/target-group/platform extraction, permission checks before admin actions, routing, clear results/errors, conflict avoidance; AI never arbitrary code or bypass permissions; all admin actions through validated handlers). Preserve existing seven-permission lock/unlock system without a second implementation and verify restore/restart behavior. Platform capability adapters for Eitaa/Telegram (verify actual operations, document unsupported, never pretend, independent error isolation/tracking, real Eitaa priority while Telegram remains functional). Security (dashboard authentication, credential protection, request validation, role-based permissions, unauthorized-action blocking, command-injection/unsafe-file prevention, rate limits, uploaded/generated media validation, safe logs, cross-group isolation). Consistent structured logging/monitoring with filters/dashboard/retention. Full verification/testing and deployment/env preservation with no secrets in GitHub/no data erasure. Synchronize all seven docs including new `AGENTS.md`; honest status distinctions. Final instruction: DO NOT implement or modify app/tests/migrations/DB/deployment in this session; only record Part 10 and await explicit implementation authorization. **Stored only — no implementation yet.** | FEATURE_SPECIFICATION §A row/§C Part 10; IMPLEMENTATION_STATUS; API_LIMITATIONS §16; ARCHITECTURE §14 (constraints renumbered §15); DATABASE §10 (safety rules renumbered §11); ROADMAP Part 10 workstream/blockers; PROJECT_CONTEXT; new `AGENTS.md` |

### Intake rules (from user)

- Incoming messages may arrive separately and must be treated as parts of ONE larger development specification.
- Read every message, classify requirements, preserve every requested feature, detect dependencies/conflicts with existing code.
- Do not start implementation or execute feature requests merely because a requirements message arrived.
- Implementation starts only when the user explicitly says all parts are provided and instructs to start.
- Do not ask the user to resend already-provided info; do not repeat long project summaries.
- Every message must be recorded here (or in the matching section) without losing details.

## B. Existing Baseline Requirements (already in project before new spec)

Source: `docs/FEATURES_CHECKLIST.md` (26 assistant capabilities) and `DIGI_ANTI_FEATURES.md`. These are pre-existing requirements that must be preserved.

| # | Capability (fa) | Requirement summary | Key files |
|---|-----------------|---------------------|-----------|
| 1 | حذف/اخراج/بن/رفع بن | Delete/kick/ban/unban with precise distinction and natural command/reply handling | `herby_commands.py`, `natural.py`, `scripts/eitaa_bridge.py` |
| 2 | پیام خوشامد خودکار | Automatic welcome message with edit/state toggle/logging | `welcome.py`, `group_chat.py` |
| 3 | پیام خداحافظی خودکار | Automatic goodbye message with edit/state toggle | `welcome.py`, `group_chat.py` |
| 4 | آمار پیشرفته | Advanced stats by day/week/month/year + top members/message types | `_build_stats` |
| 5 | فکت متنوع | Varied facts without repetition | `fun.py` |
| 6 | جوک متنوع | Varied jokes without repetition | `fun.py` |
| 7 | تولید تصویر | Image generation via natural language + real send + settings + history | `image_gen.py`, `herby_agent.py`, `ai_provider.py`, bridge photo |
| 8 | چت‌بات هوشمندتر + حافظه | Smarter chatbot + persistent manageable memory (`یادت باشه ...`) | `herby_agent.py`, `group_memories` |
| 9 | عملیات مدیریتی طبیعی ایتا | Natural-language Eitaa admin ops (members, restriction lists/cleanup, delete, permissions, profile name/about/photo, settings) | `herby_commands.py`, `natural.py` |
| 10 | تبدیل متن به گفتار | Real Persian TTS with audio file + fallback | `media.py` (OpenAI/ElevenLabs/Google adapters; files stored; audio delivery honestly `unsupported` on current Eitaa bridge; offline-tested) |
| 11 | هوای واقعی | Real weather with full detail, source, honest time | `web_services.py` + preserved `fun.py` |
| 12 | ارتقا/عزل مدیر | Promote/demote admin with real permission checks | `herby_commands.py`, `eitaa_bridge.py` |
| 13 | ضداسپم قابل تنظیم | Configurable anti-spam (consecutive messages, GIF count, interval, mute duration, warning text, on/off, FP prevention, logs) | `spam_engine.py`, `group_chat.py` |
| 14 | سکوت دستی زمان‌دار | Manual timed mute (`سکوت`/`Mute`/`Silence`/`سکوت 99`, reply target, auto-unmute, end report) | `herby_commands.py`, `natural.py`, scheduler |
| 15 | قفل/باز زمان‌بندی‌شده | Scheduled lock/unlock with timezone and DB persistence | `scheduler.py` + `scheduled_actions` (reuses lock profiles/`sync_locks`; offline-tested) |
| 16 | موتور فیلتر کلمات | Word filter engine + manual `پاکسازی` with categorized counts + dashboard CRUD | `filter_engine.py`, `word_filters.category` |
| 17 | پاسخ خودکار سفارشی | Custom auto-replies (trigger/response, exact/partial, case sensitivity, on/off, delay, reply-to-original, no repetition) | `AutoReply`, `group_chat.py` |
| 18 | خبر/جستجوی اینترنتی | Valid internet news/search with summary, source, uncertainty | `web_services.py` + preserved `fun.py` |
| 19 | فال حافظ | Truly random Hafez fortune with authentic verse and interpretation | `entertainment.py` + `content_items` (sourced Hafez with separate labelled «تعبیر») |
| 20 | تقویم | Dynamic Persian/Gregorian/Hijri calendar + occasions and countdown | `calendar_service.py` (estimated Hijri explicitly labelled; offline-tested) |
| 21 | شعر | Poetry with poet attribution and copyright compliance | `entertainment.py` (styles/poets/copyright/AI-labelled poems) |
| 22 | ترجمه چندزبانه | Multilingual translation via reply/command with copyable output | `translate_service.py` (detection/adapters/reply context; offline-tested) |
| 23 | ارز/طلا/نقره/فلزات | Live currency/gold/silver/metals with unit, time, source, market separation | `economy.py` + preserved `fun.py`/tgju (adapters; live unverified) |
| 24 | تاریخ عضویت و وضعیت عضو | Member join date and status with honest fallback | `Member` + `member_events` + `group_chat.py`/`analytics.py` (offline-tested) |
| 25 | قوانین | Generate/edit/save/update/publish group rules WITHOUT automatically putting them in bio/about | **Resolved:** canonical `rules.py` + `group_rules`/`group_rule_versions`; separate ordinary message send/resend/reference; no `edit_about`, no bio/about modification, no auto-pin; only separate explicit `set_group_description` tool uses `edit_about` (never rules/welcome/fallback) |
| 26 | پین/آنپین | Real pin/unpin via reply/natural command and message ID + result confirmation | `natural.py`, `eitaa_bridge.py` |

### Existing DIGI ANTI parity requirements (preserved)

- 36 content locks and quick commands `قفل گروه` / `باز`.
- Admin/special user management: add/remove/list.
- User control: ban/unban/list/clear, timed mute/unmute/list/clear, warn/unwarn/warn-limit, kick, pin, delete message, bulk delete `حذف 100`, purge spam, clear all lists.
- Welcome panel: template, enable/disable, preview, send test, auto join/leave events; DIGI ANTI + Herby variables (`{TIME}`, `{DATE}` Persian, `{YEAR}`, `{MONTH}`, `{DAY}`, `{WEEKDAY}`, `{USERID}`/`{USER_ID}`, `{CHATID}`/`{GROUP_ID}`, `{GROUP_NAME}`/`{GAP_NAME}`, `{BOTUSER}`, `{BOT_NAME}`, `{USERNAME}`, `{FIRST_NAME}`, `{LAST_NAME}`, `{PERSON}`, `{MEMBER_COUNT}`).
- Word filters CRUD + auto-reply CRUD.
- Fun/info: joke, fact, Hafez, currency/gold, bourse, Iran news RSS, reputation +/- , reputation list, `لود` health.
- In-group chatbot: enable/disable, trigger modes (all / addressed via reply-mention-name / prefix / commands only), custom prefix, AI replies, admin-only management commands, reply context, join/leave welcome/goodbye, dashboard simulator, secured inbound webhook, bridge real message ingestion.
- Automatic notifications on startup, graceful shutdown, watchdog crash notification/restart.
- Dashboard management console (groups, config, locks, welcome, chatbot, bridge, filters, broadcast, chat, help).
- Group lock/unlock system with seven permissions (locked = all 7 banned, open = 4 open / 3 banned) — MUST NOT be rebuilt.

## C. New Requirements from Master Prompt Parts

### PART 01 — Member Management & Admin Commands (received 2026-12-26; implemented 2026-12-26 — see last addendum; original intake baseline below)

**Overall goal:** Complete member-management system in existing HERBY for **Eitaa and Telegram** groups. First review current code, preserve existing capabilities, only fix/complete incomplete parts.

**Platform constraint:** Eitaa and Telegram API limitations must be examined separately. A capability unsupported by a platform must NOT be presented as active on that platform. Real operations only; report success only after actual API confirmation; all admin operations require permission checks and moderation logging.

#### P01-1. Kick / Remove member
Commands (Persian/English, using Reply on target user's message):
- `ریم`
- `حذفش کن`
- `اخراجش کن`
- `Remove`
- `Kick`
- `Remove this member`

Requirements:
- Automatically detect target user from Reply message.
- Check HERBY management permission (actor must be authorized).
- Execute real operation through API.
- Announce real operation result (only after confirmed).
- Record operation in moderation report/log.

#### P01-2. Ban / Block
Commands: `بن`, `مسدودش کن`, `بلاکش کن`, `Ban`, `Block`.
Requirements:
- Detect target via Reply.
- Preserve distinction between simple remove (kick), ban/block, and temporary restriction (mute).
- Support unban command.
- Check permission and API limitation before execution.

#### P01-3. Unban
Commands: `آنبن`, `آزادش کن`, `رفع مسدودیت`, `Unban`.
- Identify target and, if API supports it, actually remove the ban.

#### P01-4. Promote member to admin
Commands: `ادمینش کن`, `مدیرش کن`, `Promote`, `Make admin`.
Requirements:
- Identify target via Reply.
- Check permission to promote admin.
- Use real API for promotion.
- Prevent granting unauthorized permissions (defined admin rights only).
- Announce result and log report.

#### P01-5. Demote / Remove admin
Commands: `دیس ادمین`, `عزلش کن`, `حذف مدیریت`, `Demote`, `Remove admin`.
- Remove target member's admin access if actor has required permission.

#### P01-6. Timed Mute
Commands: `سکوت`, `میوت`, `ساکتش کن`, `Mute`, `Mute 99`, `سکوت ۹۹`.
Requirements:
- Support restriction duration in minutes, and if supported by API also hours and days.
- Example: «سکوت ۹۹» = exactly 99 minutes.
- Detect duration from Persian and English text.
- Execute on Reply target.
- Store restriction start and end time in database.
- Automatically lift restriction after end time.
- Restore active restrictions after bot restart (persistence/scheduler recovery).
- Prevent unwanted re-restriction and handle extending mute duration.

#### P01-7. Unmute
Commands: `رفع سکوت`, `آزادش کن`, `آنمیوت`, `Unmute`.
- Remove user restriction and report real result.

#### P01-8. Pin message
Commands: `پین`, `سنجاق`, `سنجاقش کن`, `Pin`.
- Target message identified via Reply.

#### P01-9. Unpin message
Commands: `آنپین`, `برداشتن پین`, `Unpin`.
- Identify target message and actually unpin if API supports.

#### P01-10. Unified command/intent detection engine
All commands must pass through one unified intent detection system. It must:
- Recognize Persian and English commands.
- Recognize different spellings/writing variants of a command.
- Extract Reply and target user ID.
- Detect duration and command parameters.
- Distinguish similar commands (kick vs ban vs mute, etc.).
- If target is ambiguous, do NOT execute.
- Check required permission before operation.
- Prevent accidental execution of sensitive commands.
- Avoid scattered/duplicated conditionals across code; connect commands to independent, extensible handlers.

#### P01-11. Dashboard & database
As needed:
- Record moderation operation history.
- Store timed restrictions.
- Display member restriction status.
- Record executing admin.
- Record time, operation type, target user, and result.
- Display API errors.
- Related settings must be manageable in dashboard and connected to real backend and database.

#### P01-12. Important requirements
- No simulated/fake operations.
- Announce success only after real API confirmation.
- Check Eitaa and Telegram API limitations separately.
- Do not present unsupported platform capabilities as active.
- Do not break any working existing feature.
- Do NOT change existing 7-permission group lock/unlock system.
- Do not rewrite project structure unnecessarily.
- Admin operations must include permission check + logging.

#### P01-13. Required end report when this part is executed
Report: (1) previously found capabilities, (2) newly implemented capabilities, (3) changed files, (4) DB/migration changes, (5) real tests performed, (6) Eitaa and Telegram API limitations, (7) remaining items.

#### P01 — Existing-code gap analysis (spec only; no code changed)

| Req | Existing in code | Gap / conflict to address when implementation is allowed |
|-----|------------------|----------------------------------------------------------|
| Kick/remove | `natural.py` kick intents (اخراج/کیک etc.), `herby_commands.py` `kick_user` queues bridge `kick_user`; moderation log; tests | Reply target auto-detection + exact aliases (`ریم`, `حذفش کن`, `Remove`, `Remove this member`) need verification/extension; current reply-to-action text says queued, not confirmed API result; Telegram backend absent |
| Ban/block | `ban_user` intent/action, `Ban`/`unban_user`, lists/clear; tests | Aliases `مسدودش کن`, `بلاکش کن`, `Block`; distinction messaging; async result confirmation; Telegram none |
| Unban | `unban_user` command + bridge action; tests | Ensure `رفع مسدودیت`, reply target, real confirmation |
| Promote | Current `add_admin` sets `Member.herby_role="ADMIN"` and queues bridge `set_admin` with fixed JS rights; existing tests cover admin add | Spec asks promote with permission checks, no unauthorized rights, real result, logging; current single `add_admin` path may conflict with separate role vs platform admin concepts; need explicit rights set + check + failure reporting |
| Demote | Current `remove_admin` clears `herby_role` to `REGULAR_MEMBER` and queues `remove_admin`; refuses if not HERBY role admin | Verify actual admin status/permissions and real result; logging requirement |
| Timed mute | `natural.py` `_parse_duration` supports Persian/English minutes/hours/days; `herby_commands.py` stores `Restriction` with `until_date` and queues `mute_user` with minutes; tests for parser/bridge | **Missing scheduler** to auto-unmute at end; **no restore/resume of active restrictions after restart**; no renew/extend logic; no result confirmation from bridge; migration `0002` `lifted_at/lift_reason` unapplied |
| Unmute | `unmute_user` clears restriction + queues bridge action; tests | Aliases and real confirmation |
| Pin | `pin_message` intent + bridge `pin_message`; supports reply context; test coverage | Verify aliases `سنجاق` variants and confirm result |
| Unpin | Bridge JS supports `unpin_message`; natural parser has `unpin` token (uncommitted edit) and token map; **no dedicated `unpin` command handler verified in `herby_commands.py`** | Implement dedicated unpin path through unified intent/handler + confirm result |
| Unified intent engine | `natural.py` central parser returning `ParsedIntent`; `herby_commands.py` central dispatcher; `group_chat.py` management-intent list | Gaps: aliases may be scattered, `_MANAGEMENT_INTENTS` in `group_chat.py` lacks `promote/demote/unpin`; need extensible handler mapping and ambiguous-target guard; avoid new duplicate conditionals |
| Dashboard/DB | `ModerationLog` (actor, target, action, reason, duration, expires_at, metadata), `Restriction`, `Ban`; dashboard group page shows some lists; no dedicated moderation-history/API endpoints verified | Need moderation history display, target admin, status, result/error fields or metadata, restriction status, dashboard settings wired to backend; additive migrations only |
| Platform honesty | Eitaa bridge supports kick/ban/unban/mute/unmute/pin/unpin/set_admin/remove_admin; Telegram is stub (endpoint 503) | Telegram commands cannot honestly execute until a real Telegram bot runtime is added; surface unsupported state rather than fake success; Eitaa results arrive asynchronously via outbox result files |
| Permissions | `group_chat.py` admin-only management intents + member `is_admin`; `herby_agent.py` admin-only tools; `Member.herby_role` roles | Add consistent actor-permission check for all member-management handlers (including dashboard-triggered and reply commands); dashboard has secret auth only, no per-operator identity verified |
| Confirmation | Bridge outbox writes result files asynchronously; tests inspect queued actions | Need mechanism to report real API result (or clearly report pending/queued, not claimed success) and record final result/error in moderation log |

**Resolved by implementation (2026-12-26):** rules publishing no longer uses `edit_about`; canonical `rules.py` sends rules as separate ordinary normal messages with no bio/about modification and no auto-pin. The separate explicit `set_group_description` tool is not part of rules/welcome/fallback.

**Dependencies:** migration `0002_assistant` (adds `restrictions.lifted_at/lift_reason`), scheduler/watchdog infrastructure, bridge result handling, dashboard moderation APIs/UI, Eitaa bridge actions already present; Telegram runtime missing.

**Open questions for later (do not ask user to resend):**
- Does Part 01 require a real Telegram bot runtime, or is Eitaa-first with Telegram compatibility/limitation messaging acceptable?
- Which admin rights set is allowed for Promote on Eitaa?
- Should progress/result messages be sent by editing original message or follow-up after async bridge result?

### PART 02 — Group Security, Anti-Spam & Message Cleanup (received 2026-12-26; implemented 2026-12-26 — see last addendum; original intake baseline below)

**Overall goal:** Complete the automatic group security and moderation system in existing HERBY for Eitaa and Telegram. Review existing security features first, preserve working capabilities, and avoid parallel/duplicate systems.

#### P02-1. Anti-Spam system
HERBY must automatically detect and manage spam behavior:
- Many messages in a short period (flood).
- Identical repeated messages.
- Consecutive GIFs and similar content.
- Repeated/unwanted advertising.
- Advertising links when link filter is enabled.
- Unusual behavior / message flood.

**Dashboard-configurable settings (all required):**
- Enable/disable anti-spam.
- Max allowed message count.
- Time window for checking messages.
- Allowed GIF count within a window.
- Mute/restriction duration for offending user.
- Action type for violations.
- Number of warnings before applying restriction.
- Allow exempting admins or specific members.
- View and manage violation history.

**Bot behavior:**
- Detect violations according to settings.
- Avoid false positives on normal messages.
- Send appropriate warning.
- Apply restriction only when permission exists AND API supports it.
- Record all actions in database.
- Prevent applying one punishment multiple times for the same single violation.

#### P02-2. Word/phrase filter
Define forbidden words and phrases list.
Suggested categories:
- Profanity/insults
- Unwanted ads
- Disallowed links
- Spam phrases
- Custom admin words

**Filter capabilities:**
- Add word, delete word, edit word.
- Enable/disable each filter.
- Categorize words.
- Support multiple phrases.
- Detect Persian/Arabic letter differences as much as possible (ی/ي، ک/ك etc.).
- Handle spaces and similar writing variants.
- Prevent false matches on normal words.

**On violation:**
1. Detect violation type.
2. Delete message via API if possible.
3. Warn user if needed.
4. Apply configured restriction if enabled.
5. Record result in logs.

#### P02-3. Message Cleanup system
Implement a real system to inspect and clean accessible group messages.

Capabilities:
- Clean messages containing forbidden words.
- Clean detected advertising messages.
- Clean duplicate messages.
- Clean spam messages.
- Select violation category for cleanup.
- Set time range if API supports.
- Show count of checked messages.
- Show count of deleted messages.
- Show count of messages that could not be deleted.

Requirements:
- Normal messages must NOT be randomly deleted.
- Get admin confirmation before broad cleanup where needed.
- Only inspect messages the API actually provides to the bot.
- Only delete messages the API permits deleting.
- Never claim deletion success without real confirmation.

#### P02-4. Violations management & security reporting
Create or complete violation logging system. Record:
- User ID, username/display name if available.
- Violation type, message ID, violation time.
- Action taken, restriction duration, operation result.
- Possible API errors.

Dashboard must support viewing records and filtering reports.

#### P02-5. Scheduled group lock/unlock
Add automatic scheduled lock and unlock of groups:
- Set lock time, set unlock time.
- Choose days of week.
- Support multiple schedules.
- Enable/disable schedule.
- Timezone setting.
- Store schedules in database.
- Execute even after bot restart.
- Record history of successful and failed executions.

**CRITICAL existing-system note:** The group lock/unlock system based on the **7 permissions** already exists in HERBY.
- Do NOT rewrite it.
- Do NOT create a parallel system.
- Do NOT change current permission values.
- Do NOT break current lock/unlock behavior.
- Only connect scheduling to the existing Handler/system.
- If restoring permission state is needed, use existing logic (`lock_group`/`unlock_group` semantics: `apply_group_lock_state(..., full=True)` + `sync_locks`).

#### P02-6. Security dashboard
Create or complete a dedicated group security section in dashboard containing:
- Anti-spam status/settings.
- Message count & window settings.
- GIF settings.
- Restriction duration.
- Forbidden words management.
- Filter categories management.
- Violation history.
- Cleanup report.
- Scheduled lock/unlock settings.
- Latest security errors.

All buttons/settings must be truly connected to backend.

#### P02-7. Technical requirements
- Modular architecture.
- Keep anti-spam logic, filters, cleanup, and scheduling separate.
- Prevent duplicate processing of messages.
- Use a durable Scheduler; task state stored in DB.
- Restore tasks after restart.
- Record/manage API errors.
- Duplicate/concurrent operations must not cause multiple punishments.
- Settings are per-group independent.
- Dashboard settings wired to real backend/DB.

#### P02-8. Eitaa and Telegram support
- Analyze each platform's capabilities separately; never assume Telegram features exist on Eitaa.
- For each operation specify: required API, supported or not, needed permission, limitations, whether truly testable.
- If capability is absent, document limitation and provide a non-fake fallback behavior.

#### P02-9. Reporting
Store all Part 02 in FEATURE_SPECIFICATION and status in IMPLEMENTATION_STATUS. At execution end report: (1) existing security features, (2) new features, (3) changed files, (4) DB changes, (5) tests, (6) API limitations, (7) remaining work.

#### P02 — Existing-code gap analysis (spec only; no code changed)

| Req | Existing in code | Gap / conflict to address later |
|-----|------------------|----------------------------------|
| Anti-spam engine | `spam_engine.py` `SpamEngine` with flood (count/window from env settings), repeated text (>=3), excessive links (>3); tests `test_spam.py` | **Not wired into `group_chat.py` or any runtime path** (only imported by tests). Uses process-local in-memory state, global env settings not per-group DB; no GIF counting, ad detection, exemptions, warnings-before-mute, escalation, dedup punishment across concurrent/restart, DB logging; no DB wiring |
| Per-group anti-spam config | `GroupConfig.anti_spam` JSON exists; seeds have `{"enabled": true, "max_messages": 5, "interval_seconds": 10}`; config API can PATCH `anti_spam` | No schema validation for anti-spam settings, no dashboard UI controls; code isn't reading these values at runtime |
| Anti-link | `SpamEngine.is_link_allowed(group, url)` uses `anti_link` JSON (enabled, whitelist, blacklist, block_all); `GroupConfig.anti_link` exists | Not called at runtime; no dashboard UI verified; link filtering only per-message via event text, limited to bridge-visible messages |
| Word filter engine | `filter_engine.py` `FilterEngine` (word/regex, Persian normalization, casefold, enabled/action); tests `test_filters.py`, `test_verify_filters.py`; `WordFilter` model has pattern, pattern_type, action, case_insensitive, persian_normalized, is_enabled, category (migration 0002 unapplied); CRUD commands in `herby_commands.py` and API GET/POST/DELETE `/filters` | **Engine not wired into runtime message flow**; no enforcement (delete/warn/mute) on inbound messages; no PATCH/edit API; dashboard schema lacks category/is_edit; API action whitelist `{warn, delete, mute}` and model comment mismatch; no phrase multi-pattern set beyond single pattern row; no spaced/character-variant obfuscation beyond normalization; duplicate prevention only partial; no DB violation logging |
| Cleanup | Bridge JS `purge_messages` (history up to ~100, delete real via `channels.deleteMessages`/`messages.deleteMessages`) and `purge_spam` heuristic (last 60 messages, repeated text >=3, forwarded or link, delete up to 50); `herby_commands.py` merely queues purge action; moderation log entry | No category-selectable cleanup engine; no scanned/deleted/failed counts; no admin confirmation flow; bridge heuristic is hardcoded, not configured by filters/time range; only limited history the bridge can fetch; no persistent cleanup report |
| Violation/security reporting | `ModerationLog` (actor, target, action, reason, duration, expires_at, metadata) and `ModerationLog` history via DB; `ActivityLog`/`ErrorLog` models only in unapplied 0002 | No dedicated security violation model/report or dashboard filtering; no API error recording wiring for bridge/action results; `error_logs` table not migrated |
| Scheduled lock/unlock | Existing 7-permission lock system in `locks.py` + bridge `sync_locks`; `ScheduledAction` model exists in `features.py` (action, payload, run_at, timezone, status, created_by, executed_at, result, error); migration 0002 creates table (unapplied) | **No scheduler runner, no recurring days-of-week support, no cron-like next-run calculation, no dashboard/API CRUD, no execution history, no restart recovery**; must reuse `locks.py` profile logic (`_group_profile`, full lock/open) and not alter permission semantics |
| Scheduler/restart | None found; `run_herby.py` only supervises server | Need durable periodic scheduler tied to app lifespan/watchdog, DB-backed task claiming/locking, idempotent execution, error recording |
| Message dedup | Inbound event message_id exists in stats; bridge `SentTracker` for outgoing echo; no processed-message table | Need unique processing key (group + message id) persistent dedup for punishment/cleanup idempotency |
| Security dashboard | Group page has locks, welcome, filters CRUD UI, chatbot, bridge sections and filter API; filters UI add/delete only | Missing dedicated security dashboard: anti-spam settings/status, GIF/window/restriction/warn/exempt config, filter edit/category/enable toggle, violation history, cleanup report, schedules, latest errors; no API endpoints for these |
| Telegram | Runtime is stub (`/webhook/telegram` 503; no bot client/handlers) | All Part 02 automation (anti-spam, filters enforcement, cleanup, scheduling execution) cannot run on Telegram without real runtime; document unsupported honestly; Eitaa first |
| 7-permission lock preservation | Implemented + tested in `locks.py` and `test_agent_and_profiles.py` | Scheduler must call existing lock/unlock path only; do not change constants `GROUP_MEMBER_RIGHTS`, open/locked profiles, `LOCK_RIGHTS_MAP` |

**Dependencies:** migration `0002_assistant` (WordFilter.category, Restriction.lift fields, ScheduledAction/ErrorLog/ActivityLog tables), scheduler foundation, bridge result reading, inbound event enrichment (message type/media/GIF metadata from bridge), dashboard APIs/UI, persistent dedup storage.

**Open questions for later (do not ask user to resend):**
- Cleanup scope: bridge `getHistory` can fetch limited recent messages; acceptable max range/count and confirmation UX in dashboard?
- Should anti-spam use existing env defaults as fallback when group config missing?
- Recurring schedules: timezone `Asia/Tehran` default; first lock/unlock actions must reuse full group lock/open (7 permissions) only?
- Is Telegram implementation requested in this stage, or documented unsupported until a runtime exists?

### PART 03 — Member Events, Welcome & Goodbye System (received 2026-12-26; implemented 2026-12-26 — see last addendum; original intake baseline below)

**Overall goal:** Create/complete intelligent member join/leave detection system in existing HERBY for Eitaa and Telegram. Review current system, preserve existing capabilities. Must be independently configurable per group.

#### P03-1. Automatic Welcome Message
When a new member joins, HERBY must detect entry and send welcome message.

**Join detection requirements:**
- Detect new-member join event.
- Extract user ID if API provides it.
- Get display name and username if platform provides them.
- Detect one or multiple simultaneous joins.
- Prevent duplicate welcome message for one event.
- Record member join time in database.

**Template:** admin can customize welcome text. Variables when info available:
- `{name}` display name
- `{username}` username
- `{user_id}` user ID
- `{group_name}` group name
- `{join_date}` join date

Example: «سلام {name} عزیز، به گروه {group_name} خوش اومدی! امیدواریم کنارمون لحظات خوبی داشته باشی.»

If info like username is unavailable, use suitable fallback; never send broken/incomplete placeholders.

**Settings:**
- Enable/disable welcome.
- Edit welcome text.
- Preview message.
- Choose normal send or Reply send (if supported).
- Per-group independent message.
- Define behavior for simultaneous multi-member joins.

#### P03-2. Automatic Goodbye Message
When a member leaves or is removed by admin, HERBY must detect exit if corresponding event is received.

**Requirements:**
- Detect normal member leave.
- Detect member kick/removal if API provides event.
- Extract member info within platform access.
- Record leave time.
- Prevent recording one event multiple times.
- Send configurable goodbye message.

Example: «{name} از گروه خارج شد. امیدواریم دوباره ببینیمت!»

**Variables:** `{name}`, `{username}`, `{user_id}`, `{group_name}`, `{leave_date}`. Use suitable fallback if info unavailable.

**Settings:**
- Enable/disable goodbye message.
- Edit text.
- Preview.
- Independent per-group setting.
- Ability to disable goodbye for specific exits, if API events support it.

#### P03-3. Member join/leave recording system
Create/complete stable structure for member events.
Suggested data:
- Group ID, member ID.
- Display name, username if available.
- Join date/time, leave date/time.
- Event type, event source.
- Data validity status.

**Important:** If Eitaa/Telegram API does not provide member join history, do NOT fabricate past data. Record observable joins/leaves from activation onwards. Old membership date may only be shown when truly available from a valid source.

#### P03-4. Member information management
Provide admin access to obtainable member info:
- User ID, display name, username if exists.
- Membership status.
- First join date recorded by HERBY.
- Last observed event.
- Restriction history recorded by bot.

Info must come from real DB/API; no guessed/fabricated data.

#### P03-5. Dashboard settings
Create/complete independent member join/leave section:
- Enable welcome, enable goodbye.
- Edit both message texts.
- Preview templates.
- View latest joined members.
- View left members.
- Search by ID or name.
- View event history.
- Independent settings per group.

All settings must truly save and be retrieved from backend.

#### P03-6. Technical requirements
- Handle join/leave events independently.
- Prevent duplicate event recording.
- Use existing DB; create compatible Migration if needed; preserve existing data.
- On connection interruption, process recoverable events according to API capability.
- After restart, event recording system works without reconfiguration.
- Failed message sends logged.
- Prevent duplicate welcome/goodbye for duplicate events.

#### P03-7. Eitaa and Telegram support analysis
Analyze separately per platform:
- How join event is received.
- How leave event is received.
- Are name and user ID available?
- Can simultaneous multiple joins be detected?
- Can kick be distinguished from normal leave?
- Is previous join date obtainable?
Do not present unsupported capabilities as active.

#### P03-8. Documentation
Store all Part 03 in FEATURE_SPECIFICATION, status per capability in IMPLEMENTATION_STATUS, DB structure and API limitations in respective files. **Wait for explicit implementation start.**

#### P03 — Existing-code gap analysis (spec only; no code changed)

| Req | Existing in code | Gap / conflict to address later |
|-----|------------------|----------------------------------|
| Join event ingestion | Bridge `convert_web_message` in `app/bot/services/eitaa_bridge.py` recognizes join actions (`messageActionChatAddUser`, `ChatAddUsers`, `ChatJoinedByLink`, `ChatJoined`, `ChatReturn`), extracts user IDs and builds individual `member_join` payloads with `first_name`, `last_name`, `username`, `is_admin`, `message_id`, `date`; bridge polls bound groups; webhook `/api/v1/webhook/eitaa/{group_ref}` accepts `member_join` | Works only for bridge-visible events; no Telegram runtime; multiple joins in one service message are emitted as **separate payloads sharing same message_id**; no persisted dedup on event (group+message_id+user+event); inbound bridge event `send_to_group=False` |
| Welcome message | `group_chat.py` handles `member_join`: upserts member, checks `welcome_enabled(config)`, renders `preview_welcome`, sends via `_send_to_group` when `event.send_to_group`; logs recent in-memory event; tests in `test_server_start.py` | Bridge payloads set `send_to_group=False`; bridge itself sends returned webhook reply with `reply_to_mid` (service message) — verify reply-target support and whether welcome actually reaches group for bridge events; welcome is sent as reply only via bridge path; no normal-vs-reply setting; no multi-join aggregation behavior choice; duplicate event guard missing; failed-send logs only in-memory event/recent log, not persistent DB |
| Template variables | `welcome.py`: `DEFAULT_WELCOME_TEMPLATE`, DIGI ANTI tags `{FIRST_NAME}`, `{LAST_NAME}`, `{PERSON}`, `{USERNAME}`, `{USERID}`, `{CHATID}`, `{GROUP_NAME}`, `{GAP_NAME}`, `{MEMBER_COUNT}`, `{BOT_NAME}`, `{BOTUSER}`, `{TIME}`, `{DATE}` Jalali, `{YEAR}`, `{MONTH}`, `{DAY}`, `{WEEKDAY}`; renderer case-insensitive for `{TAG}`/`[TAG]`/`%TAG%`; fallbacks exist (display_name fallback etc.) | Missing new lowercase tags `{name}`, `{username}`, `{user_id}`, `{group_name}`, `{join_date}`, `{leave_date}` in context/tag list; keep existing tags backwards-compatible; ensure username fallback works cleanly |
| Goodbye message | `welcome.py` `goodbye_enabled`, `goodbye_template`, `DEFAULT_GOODBYE_TEMPLATE`; `group_chat.py` handles `member_leave` similarly; dashboard saves goodbye enabled/text with welcome; tests for member_leave | Same bridge send_to_group/DM reply nuance; no `{leave_date}`; no goodbye preview/send-test endpoint verified (only welcome preview/send); no per-specific-exit suppression; no differentiation kicked vs normal leave |
| Member event persistence | `Member` model: user_id, names, username, status, is_telegram_admin, herby_role, restriction fields, warning_count, reputation_score, joined_at; `MemberEvent` model in `features.py` (group_id, user_id, event, detail) created only in **unapplied migration 0002**; code currently uses neither `MemberEvent` nor persist leave time | `joined_at` is set only when Member row first created (may be arbitrary first seen message/simulator, not proven join time); leave doesn't store leave timestamp; `MemberEvent` unused; needs event log table with source/validity/timestamps, dedup constraint, migration |
| Duplicate prevention | No persistent event id/dedup; in-memory recent chatbot events only | Need unique key (group, event, user, message id or event id) and idempotent handling; prevent duplicate welcome/goodbye sends |
| Kick vs leave distinction | Bridge maps `messageActionChatDeleteUser`, `ChatLeave`, `ChatLeaveYou` all to `member_leave`; does not propagate action subtype or actor (who kicked) in payload; join actors ignored | Cannot honestly distinguish kick by admin from voluntary leave with current payload; could propagate action type/actor from bridge service message without inventing missing data |
| Member info & admin queries | `Member` table populated by events/messages; dashboard group page currently shows chatbot recent events (in-memory) and member count, no member list/search/events view verified; no API for members | Need real member info/API/dashboard list, search by ID/name, join/leave/event history, restriction history from `Restriction`/`ModerationLog`, membership status, honest "recorded by HERBY" labels |
| Multi-member join behavior | Bridge emits separate payloads for each target user (shares message_id) | Need defined behavior: per-member welcome or aggregated; dedup per member; avoid repeated handling of shared message event; document default |
| Dashboard welcome/goodbye | Group page has welcome/goodbye enable selects, texts, welcome preview button, send-welcome-test button, reset defaults, tag chips, alert; `saveWelcome` PATCHes config welcome/goodbye; welcome preview/send APIs accept template/name/username/user_id/member_count | Missing goodbye preview/send test; no list of latest joined/left members, search, event history; no send-mode setting; no per-group multi-join setting; template tag chips only show old uppercase tags |
| Restart behavior | DB-backed config/member persists; recent chatbot events intentionally in-memory | Member event log/dedup must be DB-backed so restart does not resend or lose records; failed send logging must be persistent |
| Telegram support | Legacy stub; `/api/v1/webhook/telegram` returns 503 without runtime; schemas support generic `member_join`/`member_leave` webhook events if caller posts them | No real Telegram join/leave ingestion; must be documented unsupported/needs runtime; do not fake |

**Dependencies:** migration `0002_assistant` (creates `member_events`; may need additive fields/migration for dedup/source/join/leave/status), bridge payload enrichment (action subtype/actor, multi-target), persistent send-failure logging, dashboard member/events APIs/UI, existing welcome renderer compatibility.

**Open questions for later (do not ask user to resend):**
- Welcome/goodbye send mode default: bridge currently replies to service message; should normal vs reply be configurable per group as specified, with reply only where bridge supports it?
- Multi-member join default: one welcome per member vs one combined message?
- Should kick-vs-leave distinction be attempted using bridge `action._`/actor or left honest when unavailable?

### PART 04 — Group Analytics & Statistics System (received 2026-12-26; implemented 2026-12-26 — see last addendum; original intake baseline below)

**Overall goal:** Build/complete comprehensive activity analytics in existing HERBY for Eitaa and Telegram so admins can view group/member activity across time periods and receive understandable, accurate reports. Review current stats; preserve existing 24h stats and improve appearance, accuracy, and features.

#### P04-1. Statistics time ranges
Support:
- Last 24 hours.
- Daily.
- Weekly.
- Monthly.
- Yearly.
- Custom range with start and end date.
- All computed from real time and configurable timezone.

#### P04-2. Measurable metrics (only when underlying data exists)
- Total messages sent.
- Active members count.
- New members count.
- Left members count.
- Messages deleted by HERBY.
- Registered violations count.
- Restrictions applied count.
- Messages per member.
- Inactive users in selected period.
- Peak traffic hours and days.
- Average messages per day.
- Activity change vs previous period.

No data may be guessed or fabricated.

#### P04-3. Member activity analytics
Per member where enough data exists:
- Name & user ID.
- Message count in selected range.
- Last recorded activity time.
- Registered violations count.
- Membership status.
- Activity change vs previous period.
- Sort by most/least active.
- Never show info beyond actually collected data.

#### P04-4. Graphic reports (dashboard)
Required charts:
- Daily activity chart.
- Weekly activity chart.
- Monthly activity chart.
- Period comparison chart.
- New vs left members chart.
- Violations chart.
- Peak-hours chart.
- Member activity chart.

Charts must be readable, built from real DB data, responsive mobile/desktop, and update when time range changes.

#### P04-5. Report selection from dashboard
Admin can choose which reports are shown:
- Select desired reports.
- Set time range and start/end dates.
- Filter by member and activity type.
- Compare with previous period.
- Show only selected reports (e.g., if only monthly & daily selected, unselected reports must not appear).

#### P04-6. Natural-language stats commands
Detect natural requests, e.g.:
- «آمار گروه رو بده.»
- «آمار ۲۴ ساعت اخیر چطوره؟»
- «آمار امروز رو نشون بده.»
- «آمار این هفته چقدره؟»
- «گزارش ماهانه رو بده.»
- «فعالیت اعضا رو بررسی کن.»
- «فعال‌ترین اعضای گروه کیا هستن؟»
- «این ماه چند نفر وارد گروه شدن؟»
- «چند نفر از گروه خارج شدن؟»
- «میزان فعالیت گروه نسبت به هفته قبل چقدر تغییر کرده؟»

System must extract time range, report type, and target group.

#### P04-7. Text report & export
Readable text report includes:
- Title and time range.
- Group status summary.
- Key indicators.
- Important changes.
- Comparison with previous period if enough data.
- Last update time.
- CSV and Excel export when needed.

#### P04-8. Accuracy & data management
- Stats computed from real received data.
- Prevent double-counting messages.
- Duplicate messages/events not counted again.
- Times computed with proper timezone.
- State statistical limitations for incomplete data.
- Clearly show that collection starts from installation/feature activation.
- Never reconstruct/fabricate missing historical stats.

#### P04-9. Database structure
Inspect existing structure; create/complete structures as needed for:
- Message events.
- Member activity.
- Member joins/leaves.
- Violations and moderation actions.
- Report settings.
- Time ranges and aggregated data.
Avoid excessive storage/duplicate data.

#### P04-10. Performance & optimization
- Efficient heavy calculations.
- Proper indexes for large stat tables.
- Use aggregated stats if needed.
- Dashboard requests must not unnecessarily load bot.
- Stats persist after restart.

#### P04-11. Eitaa vs Telegram
Analyze separately per platform:
- What data is obtainable?
- From when is collection possible?
- What data is unavailable?
- Which stats are accurate vs incomplete?
Never display stats without real source.

#### P04-12. Status recording
Store all Part 04 in FEATURE_SPECIFICATION, status in IMPLEMENTATION_STATUS, DB/API limitations and dependencies in docs. **Do not code until explicit start.**

#### P04 — Existing-code gap analysis (spec only; no code changed)

| Req | Existing in code | Gap / conflict to address later |
|-----|------------------|----------------------------------|
| 24h stats preservation | `_build_stats` in `herby_commands.py` computes 24h messages, active users, deleted, spam, AI replies, moderation logs, new members, type breakdown, leaderboard, total members/filters/autoreplies/commands/locked count; natural intent `group_stats`; tests `test_stats_last_24h_table_and_leaderboard`, `test_short_commands_and_lock_api` | Preserve existing 24h output/behavior while upgrading; current computation loads **all** message/member/log rows into Python then filters in memory (inefficient; no SQL time filter) |
| Time ranges (daily/weekly/monthly/yearly/custom) | Only fixed 24h in `_build_stats`; natural parser `_is_group_stats` recognizes generic stats plus simple tail; no general stats period model | Need period parameterization with timezone (Asia/Tehran configurable), date parsing in natural parser (Persian/English dates/relative periods), custom start/end validation |
| Metrics (new/left/restrictions/violations/peak hours/inactive/avg per day/period change) | 24h has messages, active users, deleted flag, spam flag, AI replies, moderation logs, new members approximate; leaderboard by 24h messages | Missing left members, violation count (may derive ModerationLog), restrictions count, peak hours/days, inactive users, daily average, previous-period comparison, messages-per-member table beyond top 10; new members currently derived from `Member.joined_at/created_at` which is unreliable (not true join time); need real data sources |
| Member activity analytics | Leaderboard returns rank/user_id/name/messages for 24h top 10 | No range filters, last activity time, violations per member, status, change vs previous, most/least sorting, pagination/filter by member; needs SQL aggregate over `message_stats` + member/log tables |
| Growth/join/leave data | Member join/leave events handled by group_chat (Part 03); `MessageStat` records messages; `DeletedMessage` table exists empty; `ModerationLog`/`Restriction` exist | Join/leave event history table unapplied (`member_events` 0002) and leave timestamps missing; deleted-message records not populated by bridge deletion results; violations not specifically tagged; must integrate Part 02/03 data work before accurate metrics |
| Duplicate counting prevention | `MessageStat` created by `_record_stat` for each inbound event and for AI reply; no unique constraint/dedup | Duplicate bridge events/webhook retries could double count; need unique processing key/index; existing 1062 rows from before must not be destroyed |
| Time zone | `_now()` UTC; `_format_dt` used for display; `welcome.py` has Tehran timezone helper | No configurable statistics timezone in settings/group config; daily/weekly/monthly boundaries need timezone-aware grouping; `GroupConfig.stats_prefs` exists (JSON) but unused |
| Dashboard charts | None found in dashboard templates for stats/charts (no Chart.js usage); `/api/v1/stats` only lists `GroupStat` rows, table is empty/unused; `GroupConfig.stats_prefs` unused | Need real stats API endpoints, chart rendering (responsive), report selection UI, period/member/activity filters, comparison; no fake buttons; `/api/v1/stats` currently returns only aggregated model rows not computed stats |
| Report selection | `stats_prefs` JSON field exists but unused; no UI or API to save selected reports | Implement persisted per-group report prefs and enforce visibility of only selected reports |
| Natural-language analytics | `parse_natural` recognizes `group_stats`/`آمار گروه` and simple forms; no period/type/group extraction for listed examples | Extend central parser/handler mapping with ranges (24h/today/week/month/year/custom), report types (member activity, joins, leaves, change vs previous) and ensure ambiguity doesn't trigger wrong report; keep old stats command |
| Text report & export | 24h markdown-ish table + summary string with last range in text; no CSV/Excel | Need unified report builder with title, period, summary, indicators, changes, previous comparison, updated-at; add CSV/Excel export endpoints if requested (openpyxl not in requirements currently — check/add dependency) |
| Aggregated stats storage | `GroupStat` model/table exists (date, messages_count, active_users, new_members, departures, moderation_events, deleted_messages, spam_detections, warnings, mutes, bans, ai_responses, unanswered_questions, metadata) but **never populated** | Decide whether to populate daily aggregates via scheduler or compute on demand with indexes; ensure no duplicate/over-counting; `group_stats` table currently 0 rows |
| Indexes/performance | `message_stats` indexes on group_id, user_id, date, message_id individually; group_chat queries per event; dashboard export none | Need composite indexes for range+group queries if large, SQL aggregation, pagination; avoid loading all rows into memory; stats must persist (DB already) |
| Database/restart | SQLite/Postgres DB persists `message_stats`, `members`, `moderation_logs`, `restrictions`, `bans`; `member_events`/`group_stats` empty | Need additive migration only; preserve existing 1062 message_stats and member rows; apply `0002_assistant` before features needing new tables; define honest `data_since`/collection start metadata |
| Eitaa/Telegram honesty | Eitaa bridge records only messages/events it receives while running; no public API history. Telegram no runtime. | Stats only for bridged observed events; clearly label collection start, gaps during downtime, and incomplete metrics; no fabricated history; Telegram unsupported unless runtime added |

**Dependencies:** Part 03 persistent member events (joins/leaves/timestamps), Part 02 violation/deletion logging (if counted), migration `0002_assistant`, scheduler (for aggregates/retention if chosen), dashboard UI/charting assets, possibly openpyxl for Excel export.

**Open questions for later (do not ask user to resend):**
- Default timezone for statistics (`Asia/Tehran`) and whether per-group override needed?
- Preferred chart library (local/static vs CDN) and offline dashboard support?
- Excel format: true `.xlsx` (new dependency) vs CSV-only fallback?
- How to treat pre-existing `message_stats` rows (keep and count under honest collection-start note)?






### PART 05 — AI Engine, Qwen Enhancement & Persistent Memory (received 2026-12-26; implemented 2026-12-26 — see last addendum; original intake baseline below)

**Overall goal:** Upgrade the existing HERBY AI while preserving the current model, API, and settings. HERBY must converse like a smart assistant with group members, understand their intent, retain conversation context, and give natural, relevant answers.

#### P05-1. Qwen system upgrade
First inspect the current AI connection. User-stated known project settings (do not change without review):
- Local OpenAI-compatible API service.
- Current URL: `http://localhost:11434/v1`
- Current model: `qwen2.5:3b`
- Current key: `ollama`

Requirements:
- Preserve the current connection and its healthy behavior.
- Improve answer quality; understand Persian colloquial speech, Persian/English commands.
- Natural answers appropriate to the group atmosphere; avoid repeated/irrelevant answers.
- Handle timeouts and connection errors.
- Model and Provider must be changeable from settings without hardcoding.

**Code-inspection discrepancy to resolve later (do not blindly change):** current `.env`/`config.py` has `OLLAMA_BASE_URL=http://localhost:11434`, `OLLAMA_MODEL=qwen2.5:3b`, `OLLAMA_ENABLED=true`; `AIGateway._ollama_chat()` calls Ollama native `/api/chat` without an API key. The user-described OpenAI-compatible `/v1` URL + key `ollama` is not what the code currently calls. Provider order in `.env` is `nvidia,opencode,openai,ollama` (cloud providers first, local Ollama final fallback), and `NVIDIA_API_KEY` is configured. Preserve working behavior; later support configurable protocol/base URL/key (secrets env-only) rather than assuming `/v1`.

#### P05-2. Natural-language understanding (NLU)
HERBY must not depend only on predefined commands:
- Detect overall message intent, analyze request, extract topic and required parameters.
- Distinguish questions, commands, jokes, and normal conversation.
- Understand colloquial and misspelled messages as far as possible.
- Detect mixed Persian/English commands.

Examples:
- «هوا تهران چطوره؟»
- «یه فکت جالب بگو.»
- «آمار گروه رو بده.»
- «این پیام رو ترجمه کن.»
- «فلانی رو برای ۳۰ دقیقه ساکت کن.»

Requests must be routed to specialized modules, not all simply delegated to the LLM.

#### P05-3. Persistent user memory
Types of memory:
- Current conversation memory.
- Summaries of previous conversations.
- User-declared preferences.
- Information the user explicitly asks to remember.
- Information related to recurring topics.
- Prior conversation context when needed.

Requirements:
- Store in DB; survive bot restart.
- Clear scope per user and group; never mix different users' memories.
- Do not include unrelated info in answers.
- Ability to delete or edit stored info.
- Sensitive info must not be stored without necessity and appropriate permission.

#### P05-4. Memory management commands
Examples:
- «اینو یادت بمونه.»
- «این موضوع رو فراموش کن.»
- «چی از من یادت مونده؟»
- «اطلاعات ذخیره‌شده من رو نشون بده.»
- «این اطلاعات رو اصلاح کن.»
- «حافظه این گفتگو رو پاک کن.»

HERBY must detect the request and manage only that user's permitted data. Deletion must really delete the corresponding DB records and confirm the result.

#### P05-5. Contextual memory & conversation continuity
When enough info exists:
- Refer to earlier topics; consider relevant prior answers.
- Avoid unnecessarily repeating questions already answered.
- Detect continuing topics; distinguish independent conversations from related topics.
- Control Context volume via summarization and selective retrieval; never send the entire conversation history with every request.

#### P05-6. Smart replies in group and private chat
Within admin-configured limits:
- Answer members' questions; answer relevantly when replying to the bot's message; respond when addressed by name/mention.
- Converse naturally in private chat.
- Adapt answers to group topic; avoid unsolicited replies to every message.

Reply settings:
- Enable/disable smart replies.
- When the bot should reply.
- Maximum answer length; answer tone; default language.
- Memory usage amount; request rate limits; response delay.
- Independent per-group activation.

#### P05-7. HERBY personality & behavior
Configurable traits:
- Formal vs friendly; short vs detailed answers.
- Answer language; humor level; how members are addressed.
- Group conversation behavior; bot intro/identity message.
- All settings changeable from dashboard.

#### P05-8. Cost & resource management
- Avoid unnecessary Context; limit tokens and message length.
- Summarize long conversations; avoid duplicate work for similar requests.
- Log model/provider errors; allow per-group consumption limits.
- External services must be configurable.
- Never hardcode confidential info or API keys; secrets in env.

#### P05-9. Connect AI to management commands
Suggested flow:
1. Receive message.
2. Detect user intent.
3. Extract target and parameters.
4. Detect Reply and user info.
5. Check executor's permission.
6. Validate operation.
7. Run specialized Handler.
8. Check real API result.
9. Record log/report.
10. Send answer to user.

The LLM must not directly execute arbitrary code or perform management ops without validation. Ambiguous or sensitive commands must stop or ask for confirmation.

#### P05-10. AI dashboard
Must include:
- Model connection status, active model, active Provider, API URL.
- Model settings, reply settings, personality settings, memory settings.
- Consumption/usage limits, AI errors, last request status.
- Connection test + test reply.
- Confidential info/API keys must not appear in public dashboard output.

#### P05-11. Database
Inspect current DB and extend as needed for:
- AI users, chat sessions, messages needed for memory, conversation summaries.
- Persistent memory, personality settings, provider/model settings, usage/error reports.
- Compatible migrations; preserve existing data.

#### P05-12. Tests & validation
Test:
- Colloquial Persian and English replies.
- Natural request detection.
- Memory retrieval after restart; memory isolation between users; edit/delete memory.
- Management request detection; denial of unauthorized execution.
- Model disconnect handling.
- Group and private-chat behavior.

#### P05-13. Status recording
Store all Part 05 in FEATURE_SPECIFICATION, per-capability status in IMPLEMENTATION_STATUS, memory/AI architecture in ARCHITECTURE, schema in DATABASE. **Wait for explicit start order; no code now.**

#### P05 — Existing-code gap analysis (spec only; no code changed)

| Req | Existing in code | Gap / conflict to address later |
|-----|------------------|----------------------------------|
| Qwen/Ollama current connection | `.env`: `OLLAMA_ENABLED=true`, `OLLAMA_MODEL=qwen2.5:3b`, `OLLAMA_BASE_URL=http://localhost:11434`; `ai_provider.py` `AIGateway` calls native Ollama `/api/chat`; `ollama_service.py` legacy `OllamaService`; tests `test_ollama_payload_thinking_flag`, disabled-AI fallback messages | No live call was made (preserve status as configured, not live-verified). User-stated `/v1` + key `ollama` differs from actual native `/api/chat` without key. Provider order defaults cloud-first (`nvidia,opencode,openai,ollama`); `.env` has NVIDIA config. Do not break current working path; add explicit configurable endpoint/protocol/key if needed |
| Provider/model configuration | `app/core/config.py` env settings for NVIDIA, OpenCode, OpenAI-compatible, Ollama, `AI_PROVIDER_ORDER`, model fallback lists; `AIGateway.health()` checks providers (`/models`, Ollama `/api/tags`) | Env-only at startup; no DB override despite `ApiSetting` model in `features.py` (unapplied, unused); no dashboard model/provider editor; API keys must stay in env and never be shown |
| Timeout/error handling | `_post_json` timeout per endpoint, retry on 429/5xx/transport once, fallback through provider/models; friendly fallback strings; logs via Python logger | Timeout raises and moves to next provider without same-endpoint retry; no persistent `ErrorLog` writes (model unapplied/unused); no per-request latency/usage record; no circuit breaker/rate-limit backoff beyond simple retry; no last-request status persistence |
| Answer quality/repetition control | Static `_AI_RULES` prompt in `herby_commands.py`; `build_agent_system_prompt` in `herby_agent.py`; agent suppresses repeated exact tool call within one run; history includes last messages | No Persian colloquial tuning/eval tests; no response repetition detection/cache; `ai_service.py` legacy OpenAI wrapper unused; `OllamaService` legacy path separate from `AIGateway` |
| Natural-language understanding & routing | `natural.py` broad regex/Finglish parser for many commands/fun intents; `herby_commands.py` dispatches fun_weather/fact/joke/stats/math/locks/manage to local modules; unknown falls through to `run_agent` LLM/tools | Strict pattern matching, not general NLU; topic/parameter extraction limited to patterns; typos/colloquial coverage partial; translation missing (feature #22 planned, no `translate.py`); mixed-language partial; no confidence/ambiguity handling; not all non-command chat routed via specialized modules |
| Persistent conversation memory | `AIConversation` applied table (27 rows): group_id+user_id, `messages` JSON, message_count, last_activity; `herby_agent.py` `load_history`/`save_history` (TTL 24h, last 20 env, truncation 2000/3000); used by group_chat free chat and dashboard `/api/chat` under user `"dashboard"`; tests memory round-trip and isolation | No unique constraint on (group_id,user_id) (scalar_one_or_none risk on duplicate rows); no summaries; no long-term user profile/preferences; no memory usage setting per group; no private chat runtime; memory TTL/limit global env only; `ai_config` JSON not validated for new settings |
| Persistent user/group memory (explicit) | `GroupMemory` model/table in unapplied `0002_assistant` (group_id, user_id nullable, content, category, source, is_active); unused; `remember_note` tool stores notes in `GroupConfig.ai_config.memory_notes` (group-wide, max 25 notes x 500 chars), injected into agent prompt | `group_memories` not migrated/unused; `memory_notes` is group-level, not per-user, lacks scope/category CRUD; no retrieval/scoping/privacy guard; no query/list/edit/delete |
| Memory management commands/API | Only `remember_note` agent tool; no parser intents for remember/forget/list/show/edit/clear; no dashboard API | Missing real user-scoped CRUD with confirmation; real DB deletion requirement unmet; no sensitive-info filtering |
| Context management/summarization | Last-N history (20 saved, 12 in prompt); TTL; `reply_to` quoted text injected | No summarization/selective retrieval; full saved messages list grows up to 20; no token accounting; no topic continuity detection; `AI_CONTEXT_*` global env |
| Reply settings per group | `GroupConfig.ai_config` with `enabled`, `commands_enabled`, `ai_enabled`, `trigger` (all/addressed/prefix/commands_only), `prefix`, `admin_only_commands`; `PATCH /api/groups/{id}/chatbot/config`; dashboard chatbot card | No max length, tone, default language, memory amount, rate limit, response delay, private-chat enablement; `ChatbotConfigUpdate` schema only basic fields; group vs private only group via bridge |
| Personality/behavior | Static `_AI_RULES` + agent prompt | No configurable formality/length/language/humor/addressing/group behavior/identity; no dashboard UI/DB fields |
| Cost/resource control | `AI_MAX_TOKENS=800`, `AI_AGENT_MAX_TOKENS=1600`, `AI_AGENT_MAX_TOOL_ROUNDS=3`, `OLLAMA_NUM_CTX=4096`, context max/TTL env | No per-group token/request quotas or usage accounting; no token estimation/count storage; no summary storage; no response cache/dedupe for similar requests; no API error persistence; delay not configurable |
| AI→management command flow | `group_chat.py` checks `is_management_intent` + admin role when `admin_only_commands`; `run_agent` gates `_MANAGEMENT_TOOLS` via `allow_management` (from `context.is_admin`), fixed tool allowlist, validates args, duplicate exact tool-call skip; tests in `test_agent_and_profiles.py` | `_MANAGEMENT_INTENTS` misses some Part 01 commands (promote/demote/unpin etc.); no confirmation step for ambiguous/sensitive ops; tools execute immediately when LLM asks; no persistent ActivityLog audit (model unapplied/unused); generic validation layer partial; no private-chat permission context |
| AI dashboard | Group chatbot card (`enabled`, trigger, prefix, commands, ai_enabled, admin-only) + simulator; index page AI status badge via `GET /api/ollama/status`; `/api/chat` for dashboard chat | No dedicated AI management section: provider/model/API URL display (no secrets), model/personality/reply/memory/usage settings, errors list, last-request status, explicit connection test + test reply action; health badge only |
| DB migration for AI/memory | `ai_conversations` exists at `0001_initial` with 27 rows; `group_memories`, `api_settings`, `error_logs`, `activity_logs` models exist but only in unapplied `0002_assistant` | Migration unapplied; ORM models include new columns/tables that local DB lacks; no summaries/usage tables or session/chat scope model; need additive compatible migration preserving 27 rows; never apply without backup/confirmation |
| Platform scope | Eitaa group via bridge/webhook + dashboard simulator; Telegram stub (`/webhook/telegram` 503) | No real Telegram private/group runtime; Eitaa Web bridge mostly group chat replies, no user private chat channel; private-chat requirement can be implemented as generic endpoint only, not claimed live for Telegram |

**Dependencies:** migration `0002_assistant` (group_memories, api_settings, error_logs, activity_logs) + new additive migration for summaries/usage/personality settings if needed; Part 01 management permissions/intents; Part 02/03/04 specialized modules for routing; dashboard APIs/UI; AI provider must be reachable for live tests.

**Open questions for later (do not ask user to resend):**
- Should Ollama client support both native `/api/chat` (current working) and OpenAI-compatible `/v1` with optional key? Default protocol?
- Provider priority: keep cloud-first `.env` order or make local Qwen default per user description?
- Memory retention limits, summarization triggers, and which info is considered sensitive for automatic rejection?
- Private chat scope: generic webhook/API only, or wait for a real Telegram runtime?
- Confirm permissions before applying migrations.

### PART 06 — Entertainment, Random Facts, Jokes, Hafez & Poetry (received 2026-12-26; implemented 2026-12-26 — see last addendum; original intake baseline below)

**Overall goal:** Build a set of entertainment and randomized-content capabilities in HERBY for Eitaa and Telegram groups. First inspect existing capabilities, preserve working features, and avoid duplicate systems.

#### P06-1. Random Facts system
HERBY must be able to provide one interesting, valid fact in response to user requests.

**Fact topics:**
- Animals.
- Humans and the human body.
- Science and physics.
- Technology and inventions.
- History and civilizations.
- Nature and environment.
- Space and astronomy.
- Countries and geography.
- Everyday objects and tools.
- Life and natural phenomena.
- General topics and miscellaneous knowledge.

**Example commands:** «فکت»، «یه فکت بگو»، «حقیقت جالب»، «دانستنی»، `Fact`, `Random fact`.

**Requirements:**
- Provide only **one fact per request**.
- Facts should be as accurate and verifiable as possible.
- Avoid fabricated information or baseless scientific claims.
- Recent facts must not be repeated.
- The user must be able to choose a specific topic.
- Responses should be short, engaging, and understandable.
- When an external source is used, cite the relevant source.

#### P06-2. Jokes & Humor system
HERBY must be able to produce or provide humorous and entertaining content.

**Content types:**
- Short jokes.
- Everyday humor.
- Wordplay.
- Entertaining riddles.
- Friendly banter.
- Situational comedy.
- Humorous poetry.
- Local and cultural humor matching the language of the request.

**Example commands:** «جوک»، «یه جوک بگو»، «بخندونمون»، «طنز»، `Joke`, `Make us laugh`.

**Requirements:**
- Provide one independent piece of content per request.
- Avoid excessive repetition of recent content.
- Content must be appropriate for the public group atmosphere.
- Do not produce insults, degradation, or abusive content against people or groups.
- The feature must be enableable/disableable from the dashboard.

#### P06-3. Hafez Fortune (فال حافظ)
Create a Hafez fortune system using an authentic Divan-e Hafez.

**Example commands:** «فال حافظ»، «یه فال بگیر»، «حافظ»، «فال».

**Behavior:**
1. Randomly select a ghazal from an authentic collection.
2. Display the name Hafez.
3. Display the text of the selected ghazal.
4. Provide an understandable, fluent interpretation.
5. Keep the original poem text separate from the AI-generated interpretation.

**Requirements:**
- Poem text must come from an authentic source.
- Do not display incomplete or fabricated verses.
- Avoid excessive repetition of recently used ghazals.
- A new fortune must be obtainable.
- The interpretation must be labelled «تعبیر» and must not be presented as Hafez's own text.
- Hafez's works are public domain, so full authentic ghazals may be used; however, the selected edition/source must be identified.

#### P06-4. Poetry system
HERBY must be able to provide poetry matching user requests.

**Poetry categories:**
- Classical Persian poetry.
- Modern Persian poetry (شعر نو).
- Contemporary poetry.
- Romantic poetry.
- Epic poetry.
- Mystical poetry.
- Humorous/satirical poetry.
- Local/regional poetry.
- Short poetry.
- International and translated poetry.

**Poets and sources:** Ability to provide works by different poets, including Hafez, Saadi, Rumi (Molana), Ferdowsi, Khayyam, Attar, contemporary Persian poets, and international poets.

**Example commands:** «شعر»، «یه شعر بگو»، «شعر عاشقانه»، «شعر نو»، «شعر حافظ»، «شعر فردوسی»، «یه شعر حماسی بگو».

**Requirements:**
- Detect the requested topic and style.
- Show the poet's name when known.
- Never attribute an AI-generated poem to a real poet.
- Use authentic sources for real poems.
- Respect copyright for contemporary works.
- Do not publish full copyrighted contemporary poems; in those cases use a permitted short excerpt, summary, introduction, or a new original AI-generated poem.
- A request for a new poem must be possible.

#### P06-5. Entertainment request-detection engine
All entertainment commands must go through the intent-detection system. The system must:
- Recognize Persian and English commands.
- Extract the requested topic or style.
- Distinguish facts, jokes, poetry, and Hafez fortune.
- Handle mixed/composite requests.
- Prevent responding with the wrong content type.
- When a request is ambiguous, avoid guessing an answer.

#### P06-6. Content repetition management
To prevent repetition:
- Store recent facts.
- Record recent jokes.
- Mark recently used ghazals.
- Record recent poetry content to the needed extent.
- Consider independent history per group or per user where needed.

Absolute non-repetition must not be assumed guaranteed; given the available sources and content volume, repetition should be minimized.

#### P06-7. Entertainment dashboard
Create or complete an independent entertainment settings section with:
- Enable/disable facts.
- Enable/disable jokes.
- Enable/disable Hafez fortune.
- Enable/disable poetry.
- Select allowed categories.
- Configure request-count limits.
- Configure reply intervals/cooldowns to prevent spam.
- Manage fact and poetry sources.
- View errors and request history.

Every setting must be connected to the real backend and database.

#### P06-8. Technical requirements & sources
- Use authentic sources for real works.
- Content sources must be replaceable.
- If an external API is used, its status and limitations must be reviewed.
- Public-domain content may be stored in a local database.
- When content is AI-generated, it must be distinguishable from historical/documented content.
- Avoid excessive/unbounded data storage.
- Log content-retrieval errors.

#### P06-9. Tests & validation
The following must be tested:
- Detection of every Persian command.
- Detection of English commands.
- Providing one fact per request.
- Reduction of fact repetition.
- Producing jokes appropriate to the group.
- Obtaining a valid Hafez fortune.
- Correct separation of Hafez poem text and interpretation.
- Detecting poetry style and poet in requests.
- Compliance with copyright.
- Entertainment dashboard settings.

#### P06-10. Status recording
Store all Part 06 specifications in FEATURE_SPECIFICATION, per-capability status in IMPLEMENTATION_STATUS, and sources/external dependencies in the relevant docs. **Do not write code until explicit instruction to start.**

#### P06 — Existing-code gap analysis (spec only; no code changed)

| Req | Existing in code | Gap / conflict to address later |
|-----|------------------|----------------------------------|
| Preserve existing fun commands | `app/bot/services/fun.py`: `JOKES` (16 local jokes) + 3 fallback jokes, `FACTS` (20 local facts) + 3 fallback facts, `HAFEZ_VERSES` (12 two-line excerpts), `QUOTES` (20 daily quotes); `get_joke()`, `get_fact()`, `get_hafez()`, `get_daily_quote()`; parser intents `fun_joke`, `fun_fact`, `fun_hafez`, `fun_quote`; `herby_commands.handle_text_command()` dispatches directly to these functions. Only the last joke/fact is tracked in per-process module globals. | Keep working offline behavior/tests; do not replace with duplicate system. Local content is hardcoded and limited; no source/license metadata; no DB entertainment settings/history. |
| Facts: one per request, accuracy, no baseless claims, category/topic selection, no recent repeats, source citation | `get_fact()` returns exactly one local fact from `FACTS` with fallback; `_pick` excludes only the single `_LAST_FACT` (module-global, global across all groups/users, lost on restart). No categories/topics/topic selection, no source metadata, no accuracy verification process, no external source integration. | Add topic/category metadata + validated source-backed facts, per-request one fact, per-group/user recent-history dedup, source citation, factual review; preserve existing fact strings/tests if possible. Local list currently unverified and unsourced. |
| Jokes: one independent content, types, safe for public group, no insults, prevent excessive repeats, dashboard on/off | `get_joke()` returns one local joke + fallback; `_LAST_JOKE` only avoids last global joke. No joke types/categories/language/local-culture selection, no moderation pipeline beyond curated list, no toggles/configuration, no per-group/user history. | Add categorized safe content (short/riddle/wordplay/situational/humorous poetry/local etc.), content safety policy, recent-history dedup, per-group enable/disable and limits; preserve current curated jokes. |
| Hafez: authentic full ghazal random, display name, separate labelled `تعبیر`, no incomplete/fabricated verses, recent dedup, new fortune, public-domain edition source | `get_hafez()` uses `random.choice(HAFEZ_VERSES)` of 12 hardcoded two-line poem excerpts and appends a fixed hardcoded string labelled `تعبیر`. Already separates text vs interpretation and shows «فال حافظ» heading. No full ghazal, no edition/source metadata, no repeat tracking, no AI interpretation. | Replace/augment with vetted full ghazals from an authentic Divan source/edition, record source, avoid recent repeats, allow new fortune; keep interpretation clearly labelled and separate, may be generated but never labelled as Hafez text. |
| Poetry: categories, poets (classical/contemporary/international), style/topic/poet detection, authentic attribution, AI-generated not attributed to real poets, copyright limits, new poem | **No poetry command or service exists** (`poetry.py` not found). Parser returns `unknown` for all sample poetry commands («شعر»، «یه شعر بگو»، «شعر عاشقانه»، «شعر نو»، «شعر حافظ»، «شعر فردوسی»، «یه شعر حماسی بگو»); unknown requests may fall through to generic AI agent/chat if enabled. `fun.py` has only daily quotes (`get_daily_quote()`) and Hafez excerpts. | Build dedicated poetry service/corpus/metadata, style/poet/category intent extraction, authentic-source lookup, AI-original fallback with explicit AI label and never fake attribution; enforce contemporary copyright (short excerpt/summary/intro or original AI poem only, no full protected works). |
| Entertainment intent detection (fa/en, topic/style, mixed/composite, wrong-content prevention, ambiguous no-guess) | Parser token normalization covers some English (`joke`/`jokes` → جوک; `fact`/`facts` → فکت) and Persian core commands; tests cover variants. Verified `parse_natural` recognizes «فکت»، «یه فکت بگو»، «دانستنی»، `Fact`; «جوک»، «یه جوک بگو»، `Joke`; «فال حافظ»، «حافظ»، «فال». | Sample commands NOT recognized by current parser: «حقیقت جالب»، `Random fact`, `fact about space`, «بخندونمون»، «طنز»، `Make us laugh`, «یه فال بگیر»، and every sampled poetry command return `unknown` (fall through to generic AI, not dedicated modules). No topic/style/category extraction, no mixed/composite handling, no ambiguity/confidence stop; unknown requests may be guessed by LLM without policy. |
| Repetition/content history management | Only `_LAST_JOKE` / `_LAST_FACT` module-level strings; no history for Hafez/poetry/quote; global not per-group/user; reset on process restart. No DB table/model for content history or used ghazals. | Need persistent recent-item store (e.g., group/user + content type + item id/hash + timestamp), duplicate prevention for rolling window, separate history per group/user if configured; accept non-absolute guarantee; retention bounds. |
| Entertainment dashboard/settings (toggles, categories, limits, cooldown, source management, errors/request history) | No entertainment dashboard section or API exists. Existing dashboard only has group config/chatbot card/simulator and generic AI status. `GroupConfig.feature_settings` JSON column is only in unapplied `0002_assistant` and **unused by any route**; `RateLimitMiddleware` is a no-op stub. No per-group entertainment defaults/feature config; no error/request history for fun features. | Add validated per-group entertainment settings (possibly `feature_settings` or dedicated table after migration) + backend APIs + real dashboard UI; implement request limits/cooldowns; source catalog management; persistent errors/request history; no fake toggles/buttons; preserve existing chatbot dashboard. |
| Content sources/external dependencies/replaceability/error logging | All Part 06 content (jokes/facts/Hafez) is hardcoded local Python constants; no external entertainment content API configured/called; no replaceable source adapter/interface; `fun.py` external calls are only weather (Open-Meteo), tgju currency/bourse, Mehr RSS news; `Hafez` has no source edition metadata. | Need content-source abstraction (local DB/public-domain corpus and optional external API), vetted source/edition/license metadata, API status/limits review before enabling, env-only credentials, retrieval timeout/error handling persisted (e.g., `error_logs` after 0002), and clear separation of historical text vs AI-generated content. |
| Database & migration preservation | No entertainment-specific tables in applied `0001_initial`. `group_configs.feature_settings`, `error_logs`, `activity_logs` exist only in unapplied `0002_assistant`; local DB remains `0001_initial` with existing rows preserved. | Backup + apply `0002_assistant` then additive migration only for content catalog/sources/settings/history/usage if needed; preserve existing 27 conversations and all rows; never destructive; verify SQLite/PostgreSQL compatibility. |
| Platform scope/honesty | Eitaa group text replies via local bridge/webhook work with parser/fun dispatch; tests cover dashboard chat/webhook fun paths. Telegram runtime remains stub (`/api/v1/webhook/telegram` returns 503); no private-chat runtime. | Part 06 content text can use existing Eitaa group path; do not claim Telegram/private execution; dashboard simulator is not real Eitaa delivery; no fake live source claims. |
| Tests | Existing suite has parser tests for joke/fact/quote/weather/math (`test_small_commands.py`), `parse_natural("جوک")`/`parse_natural("فال حافظ")` (`test_natural.py`), fun fallback safety, deterministic quote, server-start fun fact chat/webhook checks. No Part 06 new tests. | Required Part 06 tests missing: all Persian/English sample commands, one fact/request, lower repetition, group-appropriate jokes, valid Hafez fortune, Hafez text/interpretation separation, poetry style/poet detection, copyright compliance, dashboard settings; must run full suite and new tests when authorized. |

**Dependencies:** Part 05 NLU/intent engine and AI gateway (for topic/style extraction and optional AI interpretations/poetry), migration `0002_assistant` (`feature_settings`, `error_logs`, etc.), additive content/history migration, shared dashboard/API infrastructure, vetted public-domain/authentic content sources and licensing review for contemporary poetry, external content API only if terms/limits are acceptable and credentials stay in env.

**Open questions for later (do not ask user to resend):**
- Which authoritative Hafez edition/source (with traceable edition metadata) should be used, and may content come from a local curated dataset?
- Which sources/validation process should be used for facts, jokes, and poetry; is an external content API acceptable or is local/public-domain data preferred?
- What limits/cooldowns and repetition window should default per group; should recent-content history be shared per group or isolated per user as well?
- What exact excerpt length/usage policy should be applied to contemporary copyrighted poems?
- Should poetry/joke/fact responses ever be AI-generated by default, or only explicit categories/labels? Which provider/cost constraints apply?
- Confirm permission/migration approach before applying `0002_assistant` and any new additive migration.

### PART 07 — Image Generation, Text-to-Speech & Audio Features (received 2026-12-26; implemented 2026-12-26 — see last addendum; original intake baseline below)

> **Recovery-session reconciliation (2026-12-26):** Part 07 was sent again in the new session and checked against the requirements already stored below: §1 Image Generation, §2 TTS, §3 Audio File Handling, §4 Dashboard Integration, §5 Cost and Resource Management, §6 Platform Compatibility, §7 Architecture and Reliability, §8 Security and Verification, §9 Documentation, and §10 Current Session Instruction. All are present; no new or changed requirement was found. No duplicate section was added. No code, tests, migrations, DB or media work was performed.

**Overall goal:** implement complete, real image-generation and text-to-speech/audio capabilities for HERBY with actual generated files, honest delivery over Eitaa or Telegram, persistent metadata/settings, replaceable providers, secure storage, dashboard controls, cost/resource controls, and verification. This part extends/upgrades existing partial image generation and adds TTS/audio handling. **Store only; do not edit or execute code until explicit implementation command.**

#### P07-1. Image Generation

Requirements:
- Allow users to request images using natural Persian or English commands.
- Example commands:
  - «یه عکس از یک ربات فضایی بساز»
  - «عکس بساز: یک شهر آینده‌نگر»
  - "Generate an image of a futuristic city."
- Integrate one or more real image-generation APIs.
- Prefer free or low-cost providers, but prioritize reliability and acceptable image quality.
- Make the image-generation provider configurable and replaceable.
- Support Persian prompts as much as the selected provider allows.
- Generate an actual image file, not merely a text description or a fake image URL.
- Send the generated image to the requesting user in Eitaa or Telegram, depending on the platform.
- Save generated-file metadata, provider information, prompt, user ID, group ID, timestamp, and delivery status in the database.
- Handle provider errors, unsupported prompts, timeouts, quotas, and failed deliveries correctly.
- Never report successful generation or delivery unless it has actually been verified.

#### P07-2. Text-to-Speech (TTS)

Requirements:
- Convert user-provided Persian or English text into an actual audio file.
- Prefer a natural male voice with a robotic assistant style when supported.
- Persian speech support is a priority.
- Prefer free or affordable TTS providers.
- Allow changing the provider and voice from the dashboard.
- Support configurable voice, language, speed, and other available parameters.
- Send the resulting audio file to the user through Eitaa or Telegram.
- Use a voice-message format only if the target platform and API genuinely support it.
- Otherwise send it as a normal audio attachment.
- Do not pretend that an unsupported voice-message format is available.
- Example commands:
  - «این متن رو صوتی کن: سلام، به هربی خوش آمدید.»
  - «این پیام رو با صدای مردانه بخون.»
  - "Convert this text to speech: Hello, welcome to HERBY."

#### P07-3. Audio File Handling

Requirements:
- Generate and store actual image and audio files.
- Use unique file names and safe storage paths.
- Record file metadata in the database.
- Track file size, MIME type, provider, creation time, owner, and delivery status.
- Apply configurable file-retention and cleanup policies.
- Avoid deleting files that are still required.
- Handle upload limits and platform-specific media restrictions.
- Clean up temporary files safely after successful processing.

#### P07-4. Dashboard Integration

Add real dashboard controls for:
- Enabling or disabling image generation.
- Enabling or disabling TTS.
- Selecting the active image provider.
- Selecting the active TTS provider.
- Configuring API credentials securely.
- Selecting available voices and languages.
- Setting generation limits and request quotas.
- Viewing provider status and remaining quota when the provider exposes it.
- Viewing generation history and delivery results.
- Viewing errors and failed requests.

All dashboard settings must connect to the actual backend and database. Do not create decorative or nonfunctional controls.

#### P07-5. Cost and Resource Management

Requirements:
- Prioritize free or low-cost APIs.
- Never assume an API is free without checking its actual pricing and limitations.
- Implement configurable request limits and rate limits.
- Prevent accidental repeated requests and unnecessary API usage.
- Track usage and costs whenever provider data is available.
- Handle exhausted quotas and provider restrictions gracefully.
- Never expose API keys or credentials in frontend code, logs, or user-facing messages.

#### P07-6. Platform Compatibility

- Evaluate Eitaa and Telegram independently.
- For each platform:
  - Verify real API capabilities for image and audio uploads.
  - Verify supported file formats and size limits.
  - Use the correct upload and delivery methods.
  - Document unsupported features and practical limitations.
- Do not assume that a feature supported by Telegram is automatically supported by Eitaa.
- Actual media delivery is required. Returning only a file path or a success message is not sufficient.

#### P07-7. Architecture and Reliability

Use a modular architecture:
- Image generation service.
- Text-to-speech service.
- Provider adapters.
- Media storage service.
- Media delivery service.
- Usage and quota tracking.
- Error handling and logging.

Reuse the existing HERBY architecture wherever possible. Do not create duplicate services if equivalent components already exist.

#### P07-8. Security and Verification

- Validate user input and generated file types.
- Protect against unsafe file paths and unauthorized file access.
- Apply appropriate user and group permissions.
- Keep API credentials secure.
- Log failures without exposing sensitive information.
- Verify generation, file existence, upload, and delivery separately.

#### P07-9. Documentation

Document all new requirements and planned components in:
- `docs/HERBY_FEATURE_SPECIFICATION.md`
- `docs/HERBY_IMPLEMENTATION_STATUS.md`
- `docs/HERBY_API_LIMITATIONS.md`
- `docs/HERBY_ROADMAP.md`

Clearly distinguish:
- Planned features.
- Already implemented features.
- Partially implemented features.
- Features blocked by API limitations.

#### P07-10. Current Session Instruction

At this stage, do not implement, modify, or execute any code. Only analyze and record this feature specification in the appropriate HERBY documentation files. Preserve all existing project functionality and architecture. Wait for the user's explicit implementation command before starting development.

#### P07 — Existing-code gap analysis (spec only; no code changed or executed for this part)

**Current code assets found (read-only inspection):**
- **Image command parser:** `app/bot/handlers/natural.py` has `_parse_image_command()` producing intent `fun_image` with `text_arg` prompt. `tests/test_image_generation.py` covers Persian/Finglish/English variants (e.g., «عکس از یک گربه فضانورد بساز», "draw an image of a cat") plus empty-prompt usage.
- **Image service/provider:** `app/bot/services/image_gen.py` (`generate_image_for_command`, `public_action`, `image_dimensions`, `build_image_caption`) calls `AIGateway.generate_image()` in `app/bot/services/ai_provider.py`, fixed to NVIDIA NIM FLUX.2 Klein (`NVIDIA_IMAGE_URL`, `NVIDIA_IMAGE_MODEL`, `NVIDIA_API_KEY`, `NVIDIA_IMAGE_ENABLED`, `IMAGE_GENERATION_ENABLED`). Request body only `prompt`; prompt truncated to `NVIDIA_IMAGE_MAX_PROMPT_CHARS` (default 800; parser commands truncate to 500); timeout default 60s; one retry on timeout/transport/429/selected 5xx; handles 401/403, 400/422, content-filter responses, invalid JSON, missing/empty/small base64 output; validates image format PNG/JPEG/WebP by magic bytes and dimensions. Success returns **real image bytes** (base64) in a `send_photo` action.
- **Existing delivery path (Eitaa only, code/mock-tested; live unverified):** `herby_commands.handle_text_command()` dispatches `fun_image` directly to `generate_image_for_command`; `herby_agent.py` exposes a `generate_image` tool using the same helper. Inbound bridge events receive `actions` from webhook; bridge `_run_action` handles `send_photo` → JS `bridge.sendPhoto` → Web `appMessagesManager.sendFile` with a `File` blob, caption, `replyToMsgId`, and history polling for server id (`mid`/`id`/`unverified`). Dashboard simulator/`/api/chat` queues non-bridge actions via `enqueue_photo` into the file outbox; bridge `process_outbox` handles kind `photo` and writes result file. `group_chat` suppresses duplicate text caption when photo action is pending. Existing tests mock provider HTTP, bridge JS/handlers/outbox and assert error fallback text; no live Eitaa/image API was exercised.
- **TTS/audio:** **no implementation found** — no parser intent, service module, provider call, audio generation, playback/attachment, config, or dashboard. `AudioGeneration` model and `audio_generations` table exist only in unapplied `0002_assistant` migration (fields include text, provider default `google_translate`, voice, status, error, file_name, mime, size_bytes, duration_ms, message_id, meta) and are **unused**. `requirements.txt` has no TTS library. Bridge inbound conversion recognizes incoming `audio`/`voice` media metadata only; `EitaaClient.send_file` explicitly returns unsupported, and bridge outbox has no audio/file/voice action.
- **Media files/storage:** no generated image/audio is written to a file on disk or DB in current flow; images exist as in-memory bytes/base64 inside webhook JSON actions/outbox JSON/agent action detail. `public_action()` strips `image_b64` from dashboard API responses (`has_image: true` remains). No media storage service, unique-file paths, MIME/size DB rows, retention/cleanup, or quota enforcement exists.
- **Metadata/DB:** `ImageGeneration` (`image_generations`) and `AudioGeneration` (`audio_generations`) models exist in `app/models/features.py`; both tables, plus `api_settings`, `error_logs`, `group_configs.feature_settings`, are only in **unapplied** `0002_assistant`. No runtime code writes/reads them. Local DB remains `0001_initial`; no Part 07 generation rows/files exist. Existing rows must be preserved.
- **Dashboard:** no image-generation or TTS dashboard section/controls/APIs. Existing dashboard has group chatbot settings (`ai_config`: enabled, commands_enabled, ai_enabled, trigger, prefix, admin_only_commands, memory notes), simulator/chat, bridge card, lock card, AI status endpoint. `GroupConfig.ai_config` is chatbot config; `feature_settings` is unapplied/unused. No provider selection, voice/language, secure credential UI, generation limits, quotas, provider status/remaining quota, media history, delivery results, or errors views for Part 07.
- **Permissions/limits/security:** `fun_image` is handled before group config/locks/role checks (works even with `group=None`), so any inbound request that reaches the command path (or dashboard chat) can trigger provider usage; no admin-only gate, per-group enable/disable, cooldown, quota, dedup request guard, or cost accounting. API key stays env-only (`NVIDIA_API_KEY`) and is not included in user-facing errors; error text may include truncated provider `detail`. Prompt length/empty checks exist; no generated file path handling yet; no response byte-size limit; generated image bytes are present in unredacted webhook/outbox payloads. `RateLimitMiddleware` remains a no-op stub.
- **Platforms:** Eitaa group delivery depends on signed-in local Web bridge + bound group; photo upload code exists (no live verification; Eitaa server format/size limits not verified). File/audio/voice outbound is unsupported. Telegram runtime in this repo is a legacy stub (`bot`/`dp` are `None`; `/api/v1/webhook/telegram` returns 503) and has no media send capability.

**Command sample check (static code inspection; no execution):**
- «یه عکس از یک ربات فضایی بساز» → matches existing `_parse_image_command` pattern `noun + from + prompt + verb` → `fun_image`, prompt «یک ربات فضایی».
- «عکس بساز: یک شهر آینده‌نگر» → **does not match** the current parser's exact colon form: `_parse_image_command` keeps `:` after `_answer_normalize` and regex patterns expect whitespace after the verb before the prompt; thus this exact sample falls through as `unknown` (non-colon phrasing like «عکس از ... بساز» is covered).
- "Generate an image of a futuristic city." → matches existing English pattern (`generate ... image of ...`, trailing period stripped) → `fun_image`, prompt "a futuristic city".
- All three TTS samples («این متن رو صوتی کن: ...», «این پیام رو با صدای مردانه بخون.», "Convert this text to speech: ...") have **no parser intent/service** and fall through to generic AI/chat handling, not TTS.

**Requirement → current status → gap table**

| Requirement area | Current code reality | Gap / conflict to address later |
|---|---|---|
| Natural fa/en image commands (all samples) | Partial: parser handles many Persian/Finglish/English image patterns + empty usage; tests cover variants. Two of three samples statically match; exact colon sample «عکس بساز: یک شهر آینده‌نگر» is not matched. | Extend parser/NLU for colon and natural variants, preserve current parsing/tests and uncommitted `natural.py` user edit; avoid false positives on ordinary mention of photos. |
| Real image generation, real bytes not fake URL | **Implemented/partial:** real NVIDIA NIM FLUX.2 Klein HTTP integration returns decoded/validated image bytes; tests mock HTTP; no live provider call made. | Keep real path; verify live provider/API status and actual prompt behavior; never return success on fake/missing/failed bytes. |
| Configurable/replaceable provider(s), low-cost/reliability, Persian prompt support | Partial: only NVIDIA image endpoint, URL/model/key via env, hardcoded `provider="nvidia"`; no adapter/registry, no provider selection, no fallback image provider, no dashboard control; Persian prompts passed unchanged (support depends on provider; unverified live); code comment calls it free, pricing/quota not verified. | Add provider adapter interface/config via env + DB non-secret settings; evaluate pricing/quotas/availability/Persian quality; document limits; provide fallback/error handling without assuming free. |
| Actual image file generated/stored + metadata in DB (file, size, MIME, provider, prompt, user, group, timestamp, delivery status) | Partial/Missing: image bytes exist in memory/base64; no file on disk, unique filename, checksum, size metadata persistence, retention/cleanup, or DB row. `ImageGeneration` model/table only in unapplied 0002 and unused; action/detail carries transient provider/model/MIME/bytes/dimensions/prompt; bridge logs limited previews/outbox files. | Implement real media storage service with safe unique names, size/MIME/checksum/owner/time; persist `image_generations` (migrate/upgrade fields as needed) and delivery status; keep temp cleanup/retention. |
| Send image to requesting user on Eitaa/Telegram & verify delivery | Partial: Eitaa bridge/outbox `send_photo` uploads via signed-in Web `sendFile` (code + mocked tests only, live unverified); bridge error triggers fallback error text. Dashboard `/api/chat` marks `sent_to_group=True` when action is merely queued into outbox; generation success does not equal delivery. Telegram unsupported (stub 503). | Add verified delivery state (queued/uploading/delivered/failed) separate from generation; reconcile bridge/outbox results; do not claim sent on queue; implement/maintain honest Telegram support only if runtime exists, otherwise document blocked. Verify real Eitaa upload and limits live. |
| Provider errors, unsupported prompts, timeout, quotas, failed delivery | Partial: handles HTTP/timeouts/transport, 401/403, 400/422, 429/5xx, content filter, invalid JSON/empty/small image; retry once; friendly Persian messages; bridge photo failure triggers error text. No quota/usage checks or exhausted-quota handling, no delivery persistence, errors only logs/state files. | Add quota tracking/provider status, configure timeouts/limits, persist failures without secrets, handle quota exhaustion gracefully, verify every failure path and delivery separately. |
| TTS: actual Persian/English text → actual audio file, configurable provider/voice/language/speed, natural male assistant voice, Persian priority, cheap/free providers | **Missing:** no TTS service/provider/parser/config/dashboard; `AudioGeneration` model/table only in unapplied 0002 and unused (default `google_translate` label not an implementation); no TTS dependency in requirements. | Choose and integrate real TTS provider(s) after pricing/limits/Persian/voice review; build adapter + TTS service producing validated audio bytes/files; support voice/language/speed; handle provider errors/timeouts/quotas; tests. |
| Audio delivery & voice-message honesty (Eitaa/Telegram) | Missing: no audio/voice/file send action in bridge/service; `EitaaClient.send_file` returns unsupported; bridge handles only text/photo; inbound audio/voice metadata exists but no outbound; Telegram stub 503; voice-message format unsupported. | Implement real audio attachment delivery on whichever platform genuinely supports upload; only use voice-message format if platform/API verified; otherwise send normal audio attachment; document Eitaa/Telegram differences and test. |
| Audio/media file handling: unique names, safe paths, DB metadata (size/MIME/provider/created/owner/delivery), retention/cleanup, required-file protection, upload limits, temp cleanup | Missing: no generated media files; base64 travels inside action/outbox JSON; no file paths/retention/cleanup/upload-limit checks. Existing `AudioGeneration` has file_name/mime/size_bytes/duration_ms placeholders but unused/unapplied. | Build shared media storage service (`MediaStorageService`) for images + audio with safe root, generated unique filename, validation, metadata table/columns, configurable retention/cleanup that never deletes referenced/pending files, temp cleanup on success/failure, storage quota/upload checks. |
| Dashboard: image/TTS toggles, provider selection, secure credential config, voices/languages, limits/quotas, provider status/remaining quota, generation/delivery history, errors | Missing: no Part 07 dashboard section or APIs; only chatbot card/simulator, generic AI status, bridge card. `api_settings`/`feature_settings`/`error_logs` unapplied/unused. Credentials currently env-only. | Add real backend-persisted per-group/global controls and UI with validation; environment-only secrets (never return keys/frontend); real provider status/quota when exposed; real history/delivery/error views; no fake controls/success; preserve existing dashboard features. |
| Cost/resource management: low-cost providers, verify pricing not assume free, request/rate limits, prevent accidental duplicate requests, usage/cost tracking, quota handling, no secret exposure | Missing/Partial: only prompt truncation, timeout, single retry; no rate limits/quotas/cooldown/usage/cost accounting/dedup guard; `RateLimitMiddleware` no-op; env-only NVIDIA key not logged/returned (preserve). Pricing not verified in repo. | Add per-group/user limits/cooldowns/quota and duplicate suppression; record usage/cost when provider exposes; enforce on both command + agent tool paths; verify pricing/limits; keep secrets env-only and redact logs/errors. |
| Platform compatibility Eitaa vs Telegram independently (API capabilities, formats, size limits, upload methods, unsupported docs) | Partial/Eitaa-only: Eitaa bridge `send_photo` path coded/mock-tested; format (`image/jpeg|png|webp`) detection by code; no actual Eitaa format/size verification, no audio/file delivery. Telegram stub 503, no runtime/deps. | Verify Eitaa media upload limits/capabilities live; implement/extend upload methods for image + audio only where supported; document unsupported; Telegram requires real runtime before any delivery claim. Never assume Telegram capability carries to Eitaa. |
| Modular architecture: image service, TTS service, provider adapters, media storage, delivery, usage/quota, error logging; reuse existing, no duplicates | Partial: `image_gen.py` + `AIGateway.generate_image` + bridge/outbox photo path exist; no TTS, provider adapters, storage, usage/quota, delivery service, persistent error logging. | Extend existing image path rather than duplicating; add TTS/storage/delivery/usage/logging services and adapter layer; preserve existing imports/tests/agent tool/bridge photo behavior. |
| Security/verification: validate input/file types, safe paths, unauthorized access, group/user permissions, credentials, safe failure logs, verify generation/file/upload/delivery separately | Partial: empty prompt, prompt length cap, provider image min-size + magic-byte MIME sniff; no max byte/pixel/resource limits, no file storage/path handling yet; no permissions/group toggle/admin gate (fun_image bypasses group/locks and works group=None); base64 in webhook/outbox JSON; credentials env-only and not in user errors. Delivery not verified separately from generation. | Add validation/size caps, safe generated paths and access controls, per-group permissions/toggles matching spec, secret-safe logging, explicit verification stages for generated bytes → stored file exists → uploaded → delivered; fix any queued-as-sent reporting. |
| Database/migrations preserve existing data | Not started: Part 07 tables only in unapplied `0002_assistant`; no `0001_initial` media tables; no rows/files for Part 07. | Back up DB; obtain approval; apply `0002_assistant`, add additive migration for media files/settings/usage/delivery/retention if needed; verify SQLite/PostgreSQL; preserve all existing rows and lock semantics. |
| Tests | Partial existing only: `tests/test_image_generation.py` (18 tests: parser variants, dimension parsing, base64 redaction, mocked NVIDIA success/content-filter/422/disabled/empty prompt, command/action build, bridge photo helpers/run_action/outbox/poll caption dedup/failure error text, agent tool, group_chat caption dedup); server tests cover dashboard queue paths. No TTS/file-storage/live-media/dashboard Part 07/quota/path-security/Telegram tests. | Add required tests for all example commands (image + TTS), real file bytes/storage/metadata/retention/cleanup, provider adapter selection/config/errors/timeouts/quotas, TTS params/Persian/voice/fallback format honesty, Eitaa/Telegram delivery capability paths, permissions/limits/dedup, dashboard controls/DB persistence/no secrets, verification stages; run full suite when authorized. |
| Documentation & mode | Stored now in all seven docs; **no code, test, migration, or DB changes made for Part 07; no test suite or live provider/media delivery call run**. | Wait for explicit user implementation command after all parts; preserve existing functionality and uncommitted `natural.py` edits. |

**Existing tests performed for Part 07:** no test suite was run for this part (documentation-only stage; static code/test inspection only). Prior initialization suite snapshot remains 88 passed.

**Dependencies:** Part 05 provider/NLU/settings infrastructure (for intent extraction, provider settings, persistent logging/quota, admin validation), migration `0002_assistant` (for `image_generations`, `audio_generations`, `api_settings`, `error_logs`, `feature_settings`) plus additive Part 07 migration, real image/TTS provider selection with pricing/limits/ToS/Persian/voice review, media storage directory/cleanup scheduler or cleanup runtime, Eitaa bridge extension for audio/file upload and live session verification, Telegram runtime (currently absent), dashboard API/UI infrastructure, rate limiting/usage tracking, and audio tooling/dependencies for chosen TTS provider.

**Open questions for later (do not ask user to resend):**
- Which image and TTS providers should be supported first, what are their current pricing/free quotas/limits, and is the existing NVIDIA NIM image account/key approved for live use? (Do not assume any provider is free.)
- Which TTS voices/languages qualify as natural male robotic-assistant style for Persian, and what audio formats/codecs/size/duration limits are acceptable?
- Where should generated media files be stored (local disk path/volume), what per-group/user storage quota and retention/cleanup TTL should apply, and who may request image/TTS (all members vs admins/authorized roles)?
- How should credential UI work if secrets must remain env-only (e.g., selecting env-var key names/configured status rather than storing raw keys)?
- Eitaa Web upload support for normal audio/file attachments needs live capability verification; Telegram requires a real runtime decision. Confirm scope/priority when implementation begins.
- Confirm approval/backup before applying `0002_assistant` and any new additive migration.

### PART 08 — Web Search, Internet Research, News & Weather Services (received 2026-12-26; implemented 2026-12-26 — see last addendum; original intake baseline below)

**Overall goal:** Add real web-search and internet research, dedicated news retrieval, and a complete real weather service to HERBY for Persian and English users. Preserve existing working weather/news utility behavior where possible, never fabricate results or sources, verify real external data before presenting it, and keep providers replaceable and credentials secure. **Store only; no code, tests, migrations, DB or live external calls are authorized for this part yet.**

#### P08-1. Web Search and Internet Research

Requirements:
- Allow users to search the internet about general topics using natural Persian or English commands.
- Support both short searches and detailed research requests.
- Search multiple relevant sources when necessary.
- Summarize findings in clear, organized Persian or English.
- Provide source titles and clickable URLs whenever available.
- Include publication dates or update dates when available.
- Distinguish recent information from older information.
- Prefer reliable, reputable, and relevant sources.
- Do not invent search results, websites, quotations, statistics, or URLs.
- Clearly indicate when information cannot be verified.
- Never present outdated information as current.

Example commands:
- «درباره هوش مصنوعی تحقیق کن.»
- «آخرین اخبار تکنولوژی رو پیدا کن.»
- «این موضوع رو از چند منبع معتبر بررسی کن.»
- "Search the web for the latest technology news."
- "Research this topic and summarize the results."

#### P08-2. News Retrieval

Requirements:
- Retrieve actual news from reliable and accessible news sources or APIs.
- Support categories such as: Technology, Science, Artificial Intelligence, World News, Sports, Economy, Politics, Entertainment, General News.
- Allow searching by topic, keyword, country, language, or category where supported.
- Display the headline, short summary, source name, publication date, and original article link.
- Support Persian and English news where sources are available.
- Prioritize recent news when users request the latest updates.
- Avoid duplicate headlines and repeated articles.
- Clearly distinguish the original publication date from the time HERBY retrieved the article.
- Do not fabricate news or rewrite an unverified rumor as confirmed information.

Example commands:
- «آخرین اخبار هوش مصنوعی»
- «اخبار امروز جهان»
- «خبرهای جدید تکنولوژی رو بفرست.»
- "Show me the latest science news."

#### P08-3. Weather Service

Users must be able to request:
- Current weather and current temperature.
- Weather conditions and feels-like temperature.
- Humidity.
- Wind speed and direction.
- Probability and amount of precipitation when available.
- Sunrise and sunset when available.
- Daily forecasts.
- Multi-day forecasts when supported.

Example commands:
- «هوای تهران چطوره؟»
- «آب‌وهوای امروز مشهد»
- «فردا در شیراز بارون میاد؟»
- «پیش‌بینی هوای هفته آینده»
- "What's the weather in London today?"

Requirements:
- Automatically extract the requested city or location from natural-language messages.
- Ask for a location only when it cannot reasonably be determined.
- Support Persian and international city names.
- Use correct local time zones for forecast dates.
- Display the weather provider and last update time.
- Distinguish current observations from forecasts.
- Never invent weather measurements or forecasts.

#### P08-4. Response Formatting

Present results in a clean, readable format suitable for Eitaa and Telegram.

- **Web research:** main answer, important findings, source list with links, publication/update dates when available.
- **News:** headline, short summary, source, publication date, original link.
- **Weather:** location, current conditions, temperature and feels-like temperature, relevant weather details, forecast, last update time and data source.

Use readable formatting and appropriate emojis when useful; avoid unnecessarily long messages. If the platform imposes message-length limits, split long responses into multiple messages without losing information.

#### P08-5. Provider and API Management

- Prefer reliable free or affordable services.
- Verify actual API pricing, quotas, authentication requirements, and restrictions.
- Make search, news, and weather providers replaceable.
- Do not hard-code one provider throughout the application.
- Keep credentials securely in backend configuration.
- Never expose API keys in frontend code or logs.
- Support provider fallback only when a real alternative is configured.
- Handle unavailable services and exhausted quotas gracefully.

#### P08-6. Performance and Reliability

Implement:
- Appropriate caching for repeated requests.
- Configurable cache expiration.
- Request rate limiting.
- Duplicate-request prevention.
- Timeout handling.
- Retry policies where appropriate.
- Provider health checks.
- Error logging.
- Usage tracking.

Do not return cached information as live information. Clearly identify cached results and their retrieval timestamps when relevant.

#### P08-7. Dashboard Integration

Add functional dashboard controls for:
- Enabling or disabling web search, news retrieval, and weather services.
- Selecting active providers.
- Configuring API credentials.
- Configuring supported languages.
- Setting request limits and cache duration.
- Viewing provider status, usage statistics, errors and request history.

All settings must be connected to the actual backend and database. Do not create decorative or nonfunctional dashboard controls.

#### P08-8. Eitaa and Telegram Integration

- Support these services in both Eitaa and Telegram.
- Allow independent configuration for each group.
- Respect the existing permission system.
- Allow administrators to enable or disable each service per group.
- Support private-chat requests where permitted.
- Verify actual platform capabilities before implementation.
- Do not assume Telegram and Eitaa have identical API behavior.

#### P08-9. Documentation and Implementation Status

Record all requirements in:
- `docs/HERBY_FEATURE_SPECIFICATION.md`
- `docs/HERBY_IMPLEMENTATION_STATUS.md`
- `docs/HERBY_API_LIMITATIONS.md`
- `docs/HERBY_ROADMAP.md`

Document required APIs/providers, authentication requirements, pricing and usage restrictions, supported languages, actual platform compatibility, planned implementation, and existing functionality that can be reused.

#### P08-10. Current Session Instruction

Do not implement or execute any code at this stage. Only record and organize this specification in the appropriate HERBY documentation files. Do not overwrite existing documentation or remove previously recorded requirements. Preserve the existing project architecture and functionality. Wait for the user's explicit implementation command before starting development.

#### P08 — Existing-code gap analysis (spec only; no code changed or executed)

Static read-only inspection of existing code/tests; no live external source call was made. Baseline test suite was previously 88 passed; not rerun for this documentation-only part.

| Req | Existing in code | Gap / conflict to address when implementation is allowed |
|-----|------------------|----------------------------------------------------------|
| Web search / research service | **Missing.** No `web_search`/research service, provider, parser intent, config/env setting, dashboard route, or DB table. No general web-search API configured. | Build real provider-backed search/research service; route natural fa/en requests; no LLM-only guessing. |
| Web research recognition & parameters | Unknown general research messages (including all P08-1 samples) are not deterministic intents; they can fall through to generic AI agent/chat when enabled. No query/topic/recency/language/source-count extraction. | Extend shared NLU/parser/router for short searches and detailed research; preserve strict command separation and existing intents. |
| Multi-source findings, citations & dates | No result aggregation, source titles, clickable URLs, publication/update dates, reliability ranking, or recent-vs-old distinction. LLM fallback could produce unsupported claims/links. | Return only real provider-retrieved sources/URLs/dates; cite sources; clearly mark unverifiable/conflicting info; never invent URLs/quotes/statistics. |
| News retrieval core | **Partial:** `fun.get_news()` fetches `https://www.mehrnews.com/rss` with `fun._fetch()` and returns only the first **5 titles** from `item/title`, header «آخرین اخبار ایران (خبرگزاری مهر)», source label `mehrnews.com`. No summary, per-item source, publication date, retrieval timestamp, or original article link. | Preserve existing command/utility path where useful, but normalize provider adapters and required output fields. |
| News parser & sample commands | Parser recognizes only full-match Persian `(?:اخبار|خبر)` with optional suffix limited to `ایران|جهان|روز|ورزشی|فوری|سیاسی|اقتصادی` (e.g. test covers `اخبار ایران`). Suffix is **ignored by `get_news()`**, so all variants return the same Mehr top stories. Static check: «آخرین اخبار هوش مصنوعی»، «اخبار امروز جهان»، «خبرهای جدید تکنولوژی رو بفرست.» and "Show me the latest science news." are not matched → `unknown`/generic fallback. | Extend parser/NLU for all fa/en news samples, categories (technology/science/AI/world/sports/economy/politics/entertainment/general), topic/keyword/country/language; pass parameters to real provider; do not return Iran general news for a different requested category. |
| News sources, Persian/English, dedup & recency | Single hardcoded Persian Mehr RSS endpoint. No English sources, category/topic/country/language search, multiple-source support, dedup by headline/URL/canonical key, recency prioritization, or distinction between original publication vs retrieval time. | Add replaceable news providers/adapters (RSS/API as verified), language/category mapping, real dedup, and separate publication/retrieval timestamps. |
| Weather service baseline | **Partial/working:** `fun.get_weather(city)` uses Open-Meteo geocoding (`geocoding-api.open-meteo.com/v1/search`, `count=1`, language `fa` then `en`) and forecast (`api.open-meteo.com/v1/forecast`) with current `temperature_2m`, `relative_humidity_2m`, `apparent_temperature`, `weather_code`, `wind_speed_10m`; daily `temperature_2m_max`, `temperature_2m_min`, `weather_code`, `forecast_days=3`, `timezone=auto`; shows location, current values, 3-day forecast, source `open-meteo.com`. Tests mock the HTTP calls and cover parser + formatting + unknown place. | Preserve real API integration; remove hardcoded endpoint/provider inside service by adding adapter/config. Extend fields/output without breaking existing safe fallbacks/tests. |
| Weather required fields & update metadata | Missing wind direction, precipitation probability/amount, sunrise/sunset, longer/multi-day forecast beyond 3 days (no hourly forecast), explicit provider last-update time, observation-vs-forecast timestamp separation, and local timezone display. Source label is static text. No provider settings/health. | Add provider-supported fields only; request/format timezone-aware local dates, current observation time vs forecast, provider name and last-update time; never fabricate unavailable measurements. |
| Weather parser/location/date examples | Tests cover variants such as «هوا تهران», «آب و هوای مشهد», `weather London`, no-city usage, conversational rejection; English tokens `weather`/`forecast` map to «هوا». Static check: «هوای تهران چطوره؟» matches; «آب‌وهوای امروز مشهد» matches but trailing-`امروز` stripping is absent so city arg becomes «امروز مشهد» (geocoding likely fails); «فردا در شیراز بارون میاد؟»، «پیش‌بینی هوای هفته آینده» and "What's the weather in London today?" do not match the current strict prefix parser → `unknown`. No country/region disambiguation (takes first geocode result). | Expand deterministic parser/NLU location extraction, time/date/rain/forecast parsing, Persian/international city names, disambiguation/question when uncertain; preserve no-false-positive behavior for normal conversation. |
| Provider management, auth, pricing & quotas | Hardcoded URLs inside `fun.py`; no env/config knobs for search/news/weather providers, no fallback chain, no quota/usage capture, no health checks. Current code uses no API keys for Open-Meteo/Mehr RSS; no search provider exists. Pricing/free-tier limits/ToS/rate limits for existing or future providers are **not verified** in this pass. | Add replaceable adapters with verified pricing/auth/quota/terms; credentials env-only; fallback only when configured; preserve secrets out of API/logs/frontend. |
| Caching, rate limits, retries, usage & errors | No cache/cache TTL, rate limiting, duplicate-request suppression, retry policy, provider health check, usage tracking, or persistent error/request history. `fun._fetch()` is one `httpx.AsyncClient` GET, timeout 8s default (weather geocode/forecast 10s), follows redirects, raises HTTP errors; failures logged via Python logger only (except friendly user text). `RateLimitMiddleware` is a no-op stub. | Add configurable cache + timestamps/labels, anti-duplicate/rate limits, timeout/retry policy, health checks, persistent error/usage/history without secrets; never label cached data live. |
| Dashboard settings/APIs | **Missing:** no web-search/news/weather section or APIs for toggles, provider selection, credential status/config, languages, request limits, cache duration, provider status, usage, errors, or request history. Existing dashboard has group chatbot/bridge/locks/welcome/filters and generic AI health only. | Add real DB-backed controls/APIs per group/global; no decorative controls; preserve existing dashboard; secure credential handling (secret values never returned). |
| Response formatting & long-message splitting | Current weather/news return Persian markdown-lite text/emojis and source labels; formatting helpers convert for Eitaa/dashboard. No link/source citation framework; no verified split-into-multiple-messages flow. Bridge payloads clip text to 4000 chars and formatting helpers trim to Eitaa limits (~3900/4000) rather than splitting; long output can be truncated. | Build structured formatters for web/news/weather; include clickable/source URLs when real; split long messages across platforms without loss where supported; verify Eitaa length behavior and Telegram capability. |
| Eitaa / Telegram / permissions / group settings | Existing weather/news work only in text command path; replies route via Eitaa Web bridge/webhook or dashboard simulator. No per-group enable/disable/search-news-weather settings, admin toggle, service-specific permission checks, or private-chat runtime. Telegram webhook is a stub (503); Eitaa bridge is group-bound and signed-in session dependent. | Per-group independent settings + admin/permission gating; reuse existing permission/role mechanisms without altering seven-permission locks; support private chat only on real runtime; document unsupported Telegram/private honestly. |
| Database / migrations | No search/news/weather settings, cache, usage, provider or request-history tables in applied `0001_initial`. `GroupConfig.feature_settings` and `api_settings`/`error_logs` models exist but their tables/columns are only in unapplied `0002_assistant`; none are used for Part 08. Local DB remains `0001_initial`, existing rows preserved. | Back up DB; apply `0002_assistant` only with explicit approval; add additive migration for validated settings, cache/provider/usage/request/error records as needed; verify SQLite/PostgreSQL; never alter existing rows or lock semantics. |
| Existing tests | Existing tests cover parser weather variants (`tests/test_small_commands.py`), mocked Open-Meteo weather formatting/unknown-place messages, command dispatch, and news parser `اخبار ایران` (`tests/test_natural.py`); baseline 88 passed at initialization. No tests for web search, real news provider parsing/fields, cache/limits/dedup, new weather fields, dashboard settings, platform toggles or long splitting. | Add focused tests when authorized (parser all P08 fa/en samples, mocked providers, citations/source integrity, recency/dedup, cache labeling, rate limits, weather fields/timezones, DB settings persistence, Eitaa/Telegram limitation handling, secret redaction); run full suite. |

**Dependencies:** Part 05 NLU/topic/location/date routing and AI summarization controls; shared provider adapter/config/logging patterns from Parts 06/07; migration `0002_assistant` (`feature_settings`, `api_settings`, `error_logs`, `activity_logs`) plus additive migration for cache/usage/request-history if needed; dashboard API/UI infrastructure; `httpx` (already in requirements); real external provider selection and verified pricing/auth/quotas/terms; Eitaa bridge for real group delivery and a real Telegram runtime for Telegram support. No live web search, news, weather or platform calls were made in this documentation pass.

**Open questions for later (do not ask user to resend):**
- Which search/research provider(s) are approved and reachable from the server (pricing/free tier/ToS/rate limits, Persian/English query quality, citation metadata)? What env var names should hold their credentials?
- Which Persian and English news sources/APIs should be integrated beyond Mehr RSS; are RSS summaries/links acceptable, and what copyright/excerpt policy applies? How should country/language/category filtering map when a provider lacks it?
- Should Open-Meteo remain the primary weather provider, or should additional/failover providers be added? Confirm verified pricing/limits/commercial-use terms, required forecast horizon, and whether sunrise/sunset/precipitation fields are mandatory across providers.
- Default cache TTLs per service, rate limits/cooldowns, usage retention, and whether caches should be DB-backed (survive restart) or bounded in-memory with DB settings/usage.
- How should HERBY summarize findings (direct provider snippets vs configured AI summarization) while guaranteeing citations/URLs come only from retrieved results and marking unverified/conflicting info?
- Should long answers be split at a target character budget on Eitaa; what Telegram behavior is required while its runtime remains a stub?
- Confirm permission scope (all members vs admins) and private-chat scope; confirm backup/migration approval before applying `0002_assistant` or additive schema.

### PART 09 — Calendar, Smart Translation & Economic Information (received 2026-12-26; implemented 2026-12-26 — see last addendum; original intake baseline below)

**Overall goal:** Add a multi-calendar service (Persian/Jalali, Gregorian, Islamic Hijri), a smart multilingual translation service (including reply-based translation), and real provider-backed economic/market information (currencies, gold, silver and other metals) to HERBY for Persian and English users, with reliable/verified sources, replaceable providers, secure credentials, real caching/status, functional dashboard controls, and honest Eitaa/Telegram capabilities. **Store only; no code, tests, migrations, DB or live external calls are authorized for this part yet.**

#### P09-1. Multi-Calendar System

Implement a calendar service supporting:
- Persian (Jalali) calendar.
- Gregorian calendar.
- Islamic Hijri calendar.

Requirements:
- Convert dates between supported calendars.
- Display today's date in all supported calendar formats.
- Identify weekdays.
- Retrieve important national and international occasions.
- Retrieve relevant historical events when reliable data is available.
- Support countdowns to important dates and occasions.
- Include Nowruz, Ramadan, Eid occasions, and other supported events.
- Display the remaining days until an event.
- Handle timezone differences correctly.
- Clearly identify estimated or source-dependent dates, especially for lunar-calendar occasions.

Example commands:
- «امروز چندمه؟»
- «تاریخ میلادی امروز»
- «تاریخ امروز به شمسی و قمری»
- «چند روز تا عید نوروز مونده؟»
- «مناسبت‌های این ماه رو بگو.»
- "Convert this date to the Persian calendar."

#### P09-2. Smart Translation

Implement a multilingual translation service.

Requirements:
- Translate messages and text between supported languages.
- Automatically detect the source language when possible.
- Allow users to specify the target language.
- Preserve the original meaning, tone, formatting, and context as much as possible.
- Support Persian and English as priority languages.
- Support other languages offered by the configured provider, including Chinese, Hebrew, Arabic, French, German, Spanish, and additional available languages.
- Handle mixed-language messages.
- Clearly report when a language or translation feature is unsupported.

**Reply-Based Translation**

A user should be able to reply to a message and request its translation.

Example commands:
- «ترجمه کن به انگلیسی»
- «به چینی ترجمه کن»
- «این پیام رو فارسی کن»
- "Translate this message into English."
- "Translate to Hebrew."

Requirements:
- Extract the replied-to message.
- Identify the requested destination language.
- Translate the original message rather than the command itself.
- Return the translation as a separate, readable message.
- Preserve line breaks and basic formatting where possible.
- If no replied-to message exists, translate the text supplied directly by the user.

#### P09-3. Economic Information and Market Data

Implement a real-time or provider-updated economic information service.

Support available data for:
- US Dollar.
- Euro.
- Other major currencies.
- Gold.
- Silver.
- Other precious metals when supported.

Requirements:
- Retrieve data from real and verifiable providers.
- Display the currency or commodity name.
- Display the numerical value.
- Clearly identify the unit and currency.
- Display the market or pricing source.
- Display the retrieval or update timestamp.
- Distinguish official rates from free-market rates when the source provides that distinction.
- Support multiple currencies and units where available.
- Do not mix different market types or units without clearly labeling them.
- Do not invent unavailable prices.
- If a provider is unavailable, report that the data could not be retrieved.

For Iranian market information, clearly distinguish between:
- Official or government-published rates.
- Free-market rates.
- Other provider-specific market quotations.

Never present one category as another.

Example commands:
- «قیمت دلار چنده؟»
- «قیمت یورو»
- «قیمت طلا و نقره»
- «آخرین نرخ ارز»
- «قیمت طلا امروز»
- "Show me the latest gold and silver prices."

#### P09-4. Data Reliability and Provider Management

- Use reliable APIs or verified data sources.
- Prefer free or affordable providers when practical.
- Make providers replaceable through a modular adapter architecture.
- Verify API pricing, rate limits, update frequency, and data licensing.
- Configure caching based on the provider's update frequency.
- Never describe delayed data as live.
- Display the last successful update time.
- Handle unavailable sources and API errors correctly.
- Keep credentials secure.
- Record provider information and request history where appropriate.

#### P09-5. Dashboard Integration

Add functional dashboard settings for:

**Calendar**
- Enable or disable calendar features.
- Select supported calendar systems.
- Configure timezone.
- Configure available occasions and event sources.

**Translation**
- Enable or disable translation.
- Select the translation provider.
- Configure default source and destination languages.
- Configure supported languages.
- View usage and errors.

**Economic Information**
- Enable or disable market-data features.
- Select data providers.
- Configure supported currencies and commodities.
- Configure update and cache intervals.
- View the last successful update.
- View provider status and errors.

All dashboard controls must connect to actual backend functionality and database records.

#### P09-6. Eitaa and Telegram Integration

- Make these features available in both Eitaa and Telegram.
- Support private chats and authorized groups.
- Support reply-based translation where the platform provides reply context.
- Allow independent feature settings for each group.
- Respect existing user and administrator permissions.
- Verify actual API capabilities separately for Eitaa and Telegram.

#### P09-7. Architecture and Testing

Use separate modular services for:
- Calendar conversion and event retrieval.
- Translation and language detection.
- Currency data retrieval.
- Precious-metal data retrieval.
- Provider configuration.
- Caching and update scheduling.

Add tests for:
- Calendar conversion accuracy.
- Leap years and date boundaries.
- Language detection and translation.
- Reply-based translation.
- Units and currency formatting.
- Market-source identification.
- Stale or unavailable data.
- Provider failures.

#### P09-8. Documentation

Record all requirements and implementation details in:
- `docs/HERBY_FEATURE_SPECIFICATION.md`
- `docs/HERBY_IMPLEMENTATION_STATUS.md`
- `docs/HERBY_API_LIMITATIONS.md`
- `docs/HERBY_ROADMAP.md`

Clearly distinguish planned, implemented, partially implemented, and unsupported features.

#### P09-9. Current Session Instruction

Do not implement, modify, or execute any code at this stage. Only record this specification in the appropriate HERBY documentation files. Preserve all existing project functionality and previously recorded requirements. Wait for the user's explicit implementation command before starting development.

#### P09 — Existing-code gap analysis (spec only; no code changed or executed)

Static read-only inspection of existing code/tests; no live translation/market/calendar provider call was made. No Part 09 code, migration, DB change, test run or new test was performed; prior initialization suite snapshot remains 88 passed. Note: the default `google_translate` string on `AudioGeneration.provider` is an unapplied Part 07 TTS schema placeholder, not a translation feature.

| Req | Existing in code | Gap / conflict to address when implementation is allowed |
|-----|------------------|----------------------------------------------------------|
| Calendar conversion/service | **Missing service; partial helper:** `app/bot/services/welcome.py` has `gregorian_to_jalali(gy, gm, gd)` plus `_JALALI_MONTHS`, `_WEEKDAYS`, `_jalali_parts()` and `build_welcome_context()`; only converts Gregorian→Jalali for welcome/goodbye template tags (`DATE`, `YEAR`, `MONTH`, `DAY`, `WEEKDAY`), using fixed `TEHRAN_TZ` (+03:30). No Jalali→Gregorian, no Hijri conversion, no `calendar_service.py`, parser intent/help, dashboard or DB. | Extract/reuse the helper in a dedicated calendar service (or extend safely) without breaking welcome rendering/tests; add full bidirectional conversions, Hijri support, weekday, timezone configuration and accuracy tests for leap years/date boundaries. |
| Today's dates + weekdays in all calendars | **Partial only inside welcome context:** `_jalali_parts()` formats a Jalali date/weekday for welcome/goodbye tags in fixed Tehran timezone. No command/service displaying today in Persian/Gregorian/Hijri formats; no user/group timezone setting. | Add today's date in all supported formats/weekdays via service + parser/NLU; support timezone configuration; all calendar sample commands currently have no matching intent (`unknown`/generic AI fallback). |
| Occasions, events & countdowns | **Missing:** no Nowruz/Ramadan/Eid occasion data, national/international occasion source, historical-event source, countdown logic, days-remaining output, source/estimated-date labeling for lunar occasions, or event-source management. | Add reliable/source-attributed occasion/event retrieval (or curated verified data where appropriate), Nowruz/Ramadan/Eid and other supported events, countdowns, distinct estimated/source-dependent lunar labels and timezone correctness; never fabricate historical events or present estimates as certain. |
| Calendar parser (all fa/en samples) | **Missing:** `natural.py` has no calendar intents/tokens for «امروز چندمه؟»، «تاریخ میلادی امروز»، «تاریخ امروز به شمسی و قمری»، «چند روز تا عید نوروز مونده؟»، «مناسبت‌های این ماه رو بگو.» or "Convert this date to the Persian calendar."; existing parser is strict whole-sentence command matching and must keep false positives low. | Extend shared NLU/parser for date, target calendar, event/month, countdown and explicit date conversion; preserve existing intents/help/tests and uncommitted `natural.py` edits; handle colloquial/mixed Persian-English variants. |
| Translation service/language detection | **Missing:** no `translate.py`, translation service/module, provider adapter/client, language-detection implementation, parser intent, env/config knobs, dashboard route, DB table, or test coverage. `requirements.txt` has no translation/language-detection dependency found. | Build a modular multilingual translation service with provider adapters, automatic source-language detection when possible, user-selected target language, Persian/English priority and provider-supported languages (Chinese, Hebrew, Arabic, French, German, Spanish, others as available); report unsupported languages/features clearly. |
| Translation quality/formatting/mixed language | **Missing:** no preservation logic for meaning, tone, formatting, line breaks, context or mixed-language messages; no supported-language metadata; no provider limits/terms verification. | Choose/verify translation provider(s) for fa/en quality and language coverage, pricing/auth/limits/terms; preserve meaning/tone/formatting/line breaks and mixed-language behavior as far as provider allows; clearly label limitations; never claim unsupported language handling. |
| Reply-based translation & reply context | **Feature Missing; partial infrastructure:** Eitaa bridge `convert_web_message()` reads quoted `reply` (quoted text clipped to 4000 chars) or `reply_to_msg_id` into `reply_to`; `InboundReplyTo` schema has `text` (max 4000), message id and bot flags; `ChatbotEventRequest.reply_to` carries it. `group_chat.process_group_event()` extracts `event.reply_to.text` only when `not is_command` (as an AI prompt); for command intents it passes only `reply_to_mid`/`reply_to_user` via `context`, not the quoted text. Dashboard simulator has `reply_to_text`; `/api/chat` accepts `reply_to` (max 4000) and passes it to `handle_text_command`. | Add command-path access to replied-to text (without treating command text as target), extract destination language, translate original message rather than command, return separate readable translation preserving line breaks/formatting; if no replied message, translate directly supplied text. Preserve Eitaa reply-send behavior/AI quote behavior and avoid leaking quoted content in logs. Telegram reply context cannot be verified without a real runtime. |
| Translation parser (all fa/en samples) | **Missing:** no `ترجمه`/`translate`/target-language tokens or reply translation intents in `natural.py`; example commands «ترجمه کن به انگلیسی»، «به چینی ترجمه کن»، «این پیام رو فارسی کن»، "Translate this message into English." and "Translate to Hebrew." are not recognized → `unknown`/generic AI fallback. | Extend deterministic parser/NLU to recognize direct and reply translation commands, destination language names in fa/en, source-text fallback, and preserve strict command separation/false-positive rejection; pass quoted text/context reliably from Eitaa bridge/dashboard simulator. |
| Economic/market data baseline | **Partial/working:** `fun._fetch()` httpx GET; `_tgju_current()` fetches `https://call1.tgju.org/ajax.json` and returns `current`; `get_currency()` maps hardcoded keys (`price_dollar_rl`, `price_eur`, `price_gbp`, `price_aed`, `price_try`, `price_gold` 18k/gram, `price_mithqal`, `price_coin_imami`, `price_coin_bahar`) into a Persian table in `تومان`; source label `tgju.org`. `get_bourse()` reads `current.bourse` index + `t` timestamp (stocks, not Part 09 currency/metal requirement). Tests only assert parser intents `ارز`/`بورس`; no mocked tests found for `get_currency`/`get_bourse`. | Preserve/extend existing real integration contract and tests where useful; turn hardcoded fetch into replaceable provider adapter(s); add silver and other precious metals/major currencies where supported; verify real data values, units, names, source, timestamps and provider terms before claiming correctness. |
| Market categories, units, timestamps & no mixing | **Partial/Missing:** output header labels «نرخ ارز و طلا (بازار آزاد)» and static note «نرخ‌ها ممکن است لحظه‌ای تغییر کنند»; rows show labels/prices with `تومان` unit and price formatting via `fa_number`; no retrieval/update timestamp, no official/government vs free-market vs other-provider quotation model, no per-item market type/source, no actual provider update time, no silver/other metals. | Model and display market/pricing source + retrieval/update timestamp + name/value/unit/currency; distinguish official/government, free-market and other provider quotations (Iranian market) without mixing or relabeling; use provider-supplied distinction where available; never invent prices; report unavailable data clearly; cache/stale labels aligned with provider update frequency. |
| Economic parser (all fa/en samples) | **Partial:** parser exact-match set includes `ارز`, `دلار`, `یورو`, `طلا`, `سکه`, `قیمت`, `قیمت ارز`, `قیمت دلار`, `قیمت یورو`, `قیمت طلا`, `قیمت سکه`, `نرخ ارز`, `نرخ دلار` → `fun_currency`; `بورس`, `بورسی`, `قیمت بورس`, `بورس چطوره`, `بورس چطور است` → `fun_bourse`. Static sample check: only «قیمت یورو» matches exactly; «قیمت دلار چنده؟»، «قیمت طلا و نقره»، «آخرین نرخ ارز»، «قیمت طلا امروز» and "Show me the latest gold and silver prices." are not matched → `unknown`/generic AI fallback. | Extend parser/NLU for currency/metal queries, filters (single currency/commodity, gold+silver, latest/current, today), units/market category and Persian/English variants; fix «قیمت دلار چنده؟»/«قیمت طلا امروز» and English samples; preserve existing intents/help/tests and avoid misrouting general economic conversation. |
| Provider management/pricing/auth/fallback | **Partial/Missing:** tgju URL hardcoded in `fun.py`; no replaceable adapter/registry, provider selection, priority/fallback chain, health/quota status, or config/env knobs for market data. Current tgju call uses no API key. No translation provider or calendar occasion/event provider configured; `api_settings` exists only in unapplied `0002_assistant` and is unused. | Verify pricing/free tiers/rate limits/update frequency/licensing/terms for tgju and chosen currency/precious-metal/translation/calendar sources; do not assume free or live; make providers replaceable; keep credentials env-only and never expose secrets in frontend/logs; fallback only to real configured alternatives; handle quota/auth/unavailability. |
| Caching, update scheduling, stale/live labels, errors/history | **Missing/Partial:** every currency/bourse request calls `_tgju_current()` via `_fetch()` (8s default timeout, one GET, follows redirects, raises HTTP errors). Errors are Python logger warnings plus generic Persian user text. No cache/TTL aligned to provider update frequency, no last-successful-update time, no stale/cached labeling, no request/rate limiting, dedup, retry policy, provider health checks, usage tracking or persistent request/error history. `RateLimitMiddleware` is a no-op stub. No translation/calendar network path exists. | Add configurable caching based on provider update frequency, explicit stale/delayed labels + retrieval/update timestamps + last successful update, scheduled/on-demand refresh where appropriate (no false "live" claims), timeouts/retry/health/error handling, rate limits/duplicate suppression, usage/request history and secret-safe error logs; preserve honest unavailable messages. |
| Dashboard settings/APIs | **Missing:** no Part 09 dashboard section/routes/controls/APIs for calendar (toggle, systems, timezone, occasions/event sources), translation (toggle, provider, default source/destination, supported languages, usage/errors) or market data (toggle, providers, currencies/commodities, update/cache intervals, last successful update, provider status/errors). Existing dashboard has group/chatbot config & simulator, bridge, locks, welcome, filters, `/api/chat`, `/api/ollama/status`. | Add real validated DB-backed settings and routes for each area; wire every control to actual backend behavior/DB records, no decorative/fake controls or simulated success; preserve existing dashboard pages; credentials shown only as configured/not-configured via env-key reference, never raw values. |
| Eitaa/Telegram, per-group settings, permissions & private chat | **Partial/Blocked:** existing calendar helper is internal welcome rendering only; translation feature absent; currency/bourse text commands run in `herby_commands` fun block before group config/lock/permission checks and work with `group=None`. Eitaa replies text via signed-in local bridge/webhook or dashboard simulator; Telegram webhook is stub (`503`); no private-chat runtime. Reply context captured by Eitaa bridge/simulator, not verified on Telegram. | Add independent per-group enable/disable/settings for calendar, translation and market data, admin controls using existing role/permission system without changing seven-permission locks; preserve Eitaa group flow and reply context; support private chats only where a real runtime/permission path exists; Telegram remains blocked/unsupported until real runtime is built—no assumed parity. |
| Modular architecture | **Partial/Missing:** reusable pieces exist only as `welcome.gregorian_to_jalali` and `fun._tgju_current`/`get_currency`/`get_bourse`. No separate calendar conversion/event service, translation/language-detection service, currency vs precious-metal data services/adapters, provider configuration service or caching/update scheduler for Part 09. | Create/separate modular services per requirement (calendar + events; translation/detection; currency retrieval; precious-metal retrieval; provider config; cache/update scheduling) and integrate with parser/router/dashboard; reuse existing helpers/tests without duplicating functionality or breaking welcome/fun behavior. |
| DB schema/migrations | **Not started/blocked:** local DB remains `0001_initial`; code head `0002_assistant` unapplied. No calendar/occasion/event, translation, market data, provider settings, cache, usage or request-history tables exist. `GroupConfig.feature_settings`, `api_settings`, `error_logs` and `activity_logs` only exist in unapplied `0002_assistant` and are unused. Existing rows preserved. | Back up DB; get explicit approval; apply/verify `0002_assistant`; add one additive Part 09 migration (SQLite `batch_alter_table` + PostgreSQL compatible) for validated settings/cache/market snapshots/event metadata/usage/request/error records as needed; preserve existing rows and seven-permission locks; secrets env-only; bounded retention. |
| Tests & documentation | **Partial (existing only):** `tests/test_natural.py` covers `ارز`/`بورس` parser intents only; no tests for calendar conversion/leap/boundaries/welcome helper edge cases, Hijri/events/countdowns, translation/detection/mixed/unsupported/reply-based extraction, `get_currency`/`get_bourse` output/units/market categories/timestamps, caching/stale/update times or provider failures. Baseline 88 passed at initialization; no Part 09 test run or new tests during this documentation-only stage. | When authorized add focused tests per Part 09 §7: calendar conversion accuracy, leap years/date boundaries/timezones, estimated lunar/source labels, occasions/countdowns, language detection/translation/formatting/mixed/unsupported, reply-based translation + direct-text fallback, market service parsing/units/currency formatting/source & official-vs-free-market labels, stale/unavailable/cache labels, provider failures/timeouts, dashboard/DB persistence/no secrets, permissions/Eitaa/Telegram limitations; run full suite and update all docs. |

**Dependencies:** Part 05 shared NLU/intent/settings/error-log foundations; provider-adapter/config/caching conventions from Parts 07/08 as useful; migration `0002_assistant` (`feature_settings`, `api_settings`, `error_logs`, `activity_logs`) plus additive migration for calendar/translation/market settings/cache/usage/request history; dashboard API/UI infrastructure; `httpx` (already in requirements); verified calendar occasion/event sources, translation provider(s) and market-data providers; Eitaa bridge/session and reply-context path for real group/reply translation; a real Telegram runtime for Telegram/private support. No live external provider call or test run was made in this documentation pass.

**Open questions for later (do not ask user to resend):**
- Which calendar occasion/historical-event sources are approved (curated verified dataset vs external API), how should lunar occasions/estimates be labeled and sourced, and what timezone default/configuration should apply?
- Which translation provider(s) are approved (pricing/free tier/limits/terms/language list/language detection/fa-en quality), and what env variable names hold credentials? How should unsupported languages and mixed-language text be reported?
- Which providers should supply Iranian official/government vs free-market currency and gold/silver/other-metal rates, units, update frequency and licensing, and is existing `tgju.org` approved for continued use? How should provider-specific market quotations be labeled?
- Default cache/update intervals per provider (calendar/translation/market), rate limits, retention for request/usage history, and whether caches are DB-backed or bounded in memory? How should private/quoted text be handled in cache/history to avoid unnecessary retention?
- Permission scope (all members vs admins) and private-chat scope; confirm backup and explicit approval before applying `0002_assistant` or any additive Part 09 schema.

### PART 10 — Group Rules Management, Full Dashboard, Unified NLU, Security, Logging, Testing, Deployment & Final Documentation (received 2026-12-26; FINAL specification part; implemented 2026-12-26 — see last addendum; original intake baseline below)

**Overall goal:** Complete HERBY as a unified, secure, maintainable Eitaa-first group-management system that preserves all existing working functionality/data, fully manages per-group rules without abusing group bio/about, exposes a real authenticated dashboard across all functional areas, uses one consistent NLU/command architecture, preserves the seven-permission lock/unlock system, verifies platform capabilities honestly, and ships with real security, logging, testing and deployment discipline. This is the final incoming master-spec part; do not implement until the user explicitly instructs implementation.

#### P10-1. Complete Group-Rules Management (fa/en, per group)

- Manage group rules completely for each group: admin can create, edit, update, save and retrieve Persian and English rule text; rules are group-specific and isolated from other groups.
- Sending rules must be a **separate normal message** in the group (not a bio/about edit, not embedded in an unrelated message); retrieve/resend previously saved rules.
- Support long rule texts within platform limits; split safely across messages if needed without losing information and without claiming success for unsent parts.
- Keep rule-change history where practical (who changed, when, previous/new content or version, group/actor), with safe retention and bounded growth.
- **NEVER put full rules in the group bio/description/about. NEVER automatically modify the group bio/about. NEVER auto-pin a rules message.** The human admin decides whether to pin; if pinning is requested it must follow platform capability and explicit action.
- Where the platform supports message references, save the rules-message reference/link/message ID (e.g., delivered rules message) with the group's rule record; allow the admin to register/update the rules reference via the dashboard. Use the registered reference in welcome messages when configured and supported (e.g., "see group rules" link/button/text), without pretending a link exists when it does not.
- Required rules command samples (all must be recognized in fa/en):
  - «قوانین گروه رو ثبت کن»
  - «قوانین گروه رو نمایش بده»
  - «قوانین رو ویرایش کن»
  - «قوانین گروه رو ارسال کن»
  - "Show group rules."
  - "Update the group rules."
- Existing rules command/agent paths must be fixed/merged—not duplicated—and must stop using `edit_about` for rules or rules-fallback behavior. Preserve useful rule text already stored in `group_configs.welcome` (or migrate additively after approval) so existing groups do not lose content.

#### P10-2. Complete Functional Dashboard

- Preserve existing dashboard design, pages and functionality; do not rebuild from scratch or break existing chatbot/simulator/bridge/locks/welcome/filters/broadcast/chat/AI-health/help views.
- Use Persian RTL layout wherever the dashboard is Persian; support responsive layouts for desktop, tablet and mobile; keep sections clear, organized and navigable.
- Every setting/control must be real and connected to the backend/database/API and actual operation; **no placeholder/fake/decorative controls and no simulated success**. Unsupported actions must be disabled with an honest explanation or omitted, not faked.
- Required dashboard sections (A–J):
  - **A. General System:** service status, version, runtime environment, connected platforms, database/service health, recent errors.
  - **B. Telegram/Eitaa:** independent status for each platform, bot/group configuration, platform capabilities, API connection tests, delivery/operation history.
  - **C. Group Management:** members, permissions, existing lock/unlock controls and seven-permission system, mute/ban settings, group configuration.
  - **D. Security:** anti-spam, flood, forbidden words, links, GIF/repeat controls, automatic moderation, scheduled open/close, violation history.
  - **E. Members/Stats:** member records, join/leave history, activity/message statistics, moderation reports, exportable reports.
  - **F. AI/Memory:** provider, active model, API configuration (secrets never returned), connection status, personality, memory configuration, usage/errors.
  - **G. Media:** image/TTS providers, voices/settings, limits/quotas, media history, storage status.
  - **H. Internet Services:** search/news/weather providers, status, API/cache/request settings.
  - **I. Calendar/Translation/Economic Data:** calendar settings/event sources, translation provider/languages, currency/commodity providers, update status.
  - **J. Group Rules:** rules editor, preview, save/update, rules-message reference, group-specific rules.
- Sections/endpoints may be organized into shared views, but every required area must be reachable, functional and DB-backed. Credential fields show configuration status/env-key references only, never raw secret values.

#### P10-3. Backend & Database Consistency / Data Preservation

- Review existing models, migrations, endpoints and services first; reuse/extend existing structures wherever possible; do not create duplicate tables or competing implementations for the same feature.
- Add migrations only when genuinely necessary; they must be additive, SQLite + PostgreSQL compatible, and preserve existing users, groups, configuration and operational data.
- Isolate group-level settings and user memory/settings correctly (per-group and per-user scope as intended; no cross-group leakage).
- Add appropriate database indexes/constraints for lookups, logs/history and retention cleanup; handle database errors safely without leaking internals/secrets.
- Use transactions for multi-step/atomic operations; ensure settings and history survive restarts.
- Never delete, reset, overwrite or abandon existing data for implementation convenience. Back up before migration and obtain explicit approval; keep row-count verification.
- Existing `0002_assistant` remains unapplied in the local DB and continues to require backup + explicit approval before any migration.

#### P10-4. Unified NLU / Command Processing Architecture

- Use one consistent architecture for command/NLU processing across all features: Persian and English, common spelling/typo and colloquial/variation tolerance where practical, intent recognition, entity extraction (dates, durations, languages, users, targets, quoted/reply context, group/platform identifiers), target-group/platform resolution, and routing to the correct handler.
- Handle reply context and conversation context consistently across direct commands and AI paths, preserving existing behavior/tests and uncommitted `natural.py` edits; resolve ambiguity safely (ask/refuse rather than guess) and avoid conflicting/repeated handler execution.
- Permission checks must happen **before** any admin action; route all admin actions through validated handlers; return clear results or clear failure/unsupported errors.
- AI/LLM must never execute arbitrary code or bypass permissions; AI-proposed actions are only suggestions that must pass the same validated handler/permission pipeline as direct commands. No eval/exec/shell/code execution from model output or user text.
- Avoid duplicate/competing intent systems: extend the existing parser/command engine and AI tool integration coherently rather than building a parallel conflicting system.

#### P10-5. Preserve the Seven-Permission Lock/Unlock System

- Inspect the existing seven-permission lock/unlock implementation first; preserve its models, functions, services, bridge/DB structures and semantics.
- Do **not** rebuild it or create a second implementation; existing commands and dashboard controls must keep working unchanged.
- Verify permission restoration after unlock and lock state persistence after restarts, and keep it compatible with new moderation/group features (schedule locks, rules, security, dashboard) without altering its semantics.

#### P10-6. Platform Capability Management (Eitaa / Telegram)

- Treat Eitaa and Telegram as separate platforms with separate adapters/capabilities; verify each operation against the actual API/runtime rather than assuming parity.
- Document unsupported operations honestly; never pretend unavailable features work; return clear unsupported errors; prevent one platform's limits/failures from breaking the other.
- Track successes/failures/pending independently per platform/operation; real Eitaa group operations are the priority; Telegram must remain functional as required by the specification, but the repo's Telegram runtime currently appears to be only a legacy stub—document the conflict honestly and do not fake Telegram functionality.
- Do not assume Eitaa supports every Telegram operation (or vice versa) for media, rules links, pinning, replies, private chats, etc.

#### P10-7. Security Requirements

- Authenticate dashboard users; protect credentials/secrets (env-only, never stored/returned/logged); validate all incoming requests/payloads.
- Enforce role-based permissions/authorization; block unauthorized admin actions; enforce cross-group data isolation (no access to another group's data).
- Prevent command injection and unsafe file handling/path traversal; validate uploaded/generated media (type/MIME/magic bytes/size/safe names/retention); enforce rate limits/cooldowns; no sensitive information in logs/errors; never provide a path that bypasses authorization.
- Existing single shared `DASHBOARD_SECRET` auth is not per-user RBAC; implementation must address authenticated users/roles and session security without breaking existing login compatibility unless safely migrated.

#### P10-8. Logging & Monitoring

- Use consistent structured logging across modules; include where relevant user ID, group ID, platform, operation, feature/service, timestamp, result, failure reason, and provider info.
- Clearly distinguish successful, failed, pending and unsupported outcomes; avoid logging API keys, passwords, tokens, secrets or unnecessary sensitive message content.
- Provide dashboard access to logs/operation history with filters by platform/group/feature/date and safe retention/cleanup/rotation; support diagnosing failures and recent errors (General System, platform, security, media, internet, calendar/translation/economy, rules, AI).
- Do not claim persistence/rotation that is not actually implemented; file log retention and DB retention must be bounded.

#### P10-9. Testing & Verification Requirements

- Verify existing functionality, dashboard pages/controls, DB rows/data preservation, AI configuration/connectivity, and Eitaa/Telegram connection/honesty before and after changes.
- Group management: restrictions, mute/unmute, ban/unban, promote/demote, pin where supported, seven-permission lock/unlock + restore after unlock/restart.
- Anti-spam/filters: flood, forbidden words, repeated messages, links/GIF, automatic moderation, scheduled restrictions/open-close, exemptions.
- NLU/commands: Persian/English commands, natural-language variants, reply/context handling, memory persistence and isolation, permission validation, target/group/platform resolution.
- Media: actual image/TTS generation, storage, cleanup, delivery per platform (do not mark passed without real/mocked-verified execution as appropriate; distinguish mocked vs live, and never claim live delivery without it).
- Internet/data: web search/research, news, weather with source links, timestamps/sources, failure/quota handling; calendar/date/events/countdowns, translation, currency/commodity units, timestamps/sources.
- Dashboard: every setting/config/backend round-trip, responsive layout, real error states; no fake controls.
- **NEVER mark a test passed unless it was actually executed and verified.** Record exactly what was executed, results, environment and limitations; mocked tests are not live-provider verification.

#### P10-10. Deployment & Environment

- Preserve existing deployment/startup architecture (`run_herby.py`, Dockerfile, docker-compose, env files, bridge session paths); review environment requirements without breaking current variables.
- Preserve current env var names/settings; never commit secrets to GitHub/repo; keep `.env`/production/deploy credential files out of version control.
- Verify DB migrations, startup, health checks, background tasks, persistent storage, restart recovery and no data erasure; do not introduce new hosting/cloud services unless explicitly required.
- Any schema changes require backup + explicit approval; do not alter production settings in this documentation session.

#### P10-11. Final Documentation Synchronization

- Keep `HERBY_PROJECT_CONTEXT.md`, `HERBY_FEATURE_SPECIFICATION.md`, `HERBY_IMPLEMENTATION_STATUS.md`, `HERBY_API_LIMITATIONS.md`, `HERBY_ROADMAP.md`, and `AGENTS.md` synchronized (plus supporting architecture/database docs).
- Clearly distinguish fully implemented, partial, planned, failed/blocked, platform limits/dependencies, required credentials/external services, and actual test results; never claim complete merely because UI/commands exist.
- `AGENTS.md` must be created as repository/agent guidance (currently absent) without touching application code.

#### P10-12. Current-Session Instruction (Final Part)

- **DO NOT begin implementation, rewrite application files, install packages, run migrations, change production settings, deploy, or remove features in this session.**
- Only record/organize the Part 10 requirements in the appropriate documentation files, preserving all ten parts and existing docs/data/code.
- After storing Part 10, provide a concise final summary covering: (1) ten parts received, (2) documentation files updated, (3) missing info/conflicting requirements, (4) existing project limitations discovered, (5) confirmation that no implementation started.
- Then **WAIT** for explicit user instruction to begin development.

#### P10 — Existing-code gap analysis (static, spec-only; no code changed or executed)

Static read-only inspection on 2026-12-26; no Part 10 code, tests, migrations, DB changes or live platform/provider calls were made. Baseline test snapshot remains 88 passed from initialization (not re-run for Part 10).

| Req | Existing in code | Gap / conflict to address when implementation is allowed |
|-----|------------------|----------------------------------------------------------|
| Complete rules management (separate normal message, resend, history, long text) | Partial | `herby_commands.py` `set_rules` stores `rules`/`rules_updated_at` in `GroupConfig.welcome` JSON but queues `edit_about` with `rules_text[:250]`; `show_rules` returns rules text in `CommandResult.reply`; `herby_agent.py` `write_group_rules` stores max `_MAX_RULES_CHARS=3500` and defaults `apply_to_about=True` queuing `edit_about`; no dedicated rules service/table/history/version, no separate "send rules as normal message" flow, no message reference/link/ID persistence, no dashboard rules reference field, no welcome rules-link usage. Existing tests (`tests/test_agent_and_profiles.py`, `tests/test_server_start.py`) encode `edit_about`/rules behavior and must be updated when implementation is authorized. | Build one canonical rules service/flow (reuse stored rules, additive schema for history/reference after approval); NEVER edit bio/about automatically; remove `edit_about` from all rules paths/tools/fallbacks; send rules as separate normal message; persist delivered message id/link when platform supports and allow dashboard registration/edit; use registered reference in welcome only when configured/supported. |
| Rules parser/NLU samples (6 fa/en) | Partial/Missing | Existing parser recognizes narrow rules tokens (e.g., `تنظیم قوانین`/`قوانین` forms in tests); required samples «قوانین گروه رو ثبت کن», «قوانین گروه رو نمایش بده», «قوانین رو ویرایش کن», «قوانین گروه رو ارسال کن», "Show group rules.", "Update the group rules." need verification/extension; edit flow requires target/content handling and admin permission. | Extend shared NLU/parser with rules-create/show/edit/update/send intents, fa/en variants/typos, admin permission + target resolution, reply/context editing support, ambiguity handling; preserve existing commands/tests. |
| Dashboard sections A–J | Mostly Missing | Existing dashboard has `dashboard/base.html` RTL (`lang=fa dir=rtl`, viewport, responsive grid/media query), `index.html` (chat, groups, broadcast, help), `group.html` (group identity, chatbot, bridge, locks including 7-permission card, welcome/rules textarea, filters, chat), `login.html`; endpoints cover groups/config/locks/welcome/chatbot/bridge/filters/broadcast/chat/ollama health/help. Missing dedicated sections/APIs for A General System, B platform status/config/capabilities/tests/history, D Security (beyond filters/locks), E Members/Stats analytics/export, F AI/Memory settings/usage, G Media, H Internet, I Calendar/Translation/Economy, J full rules management/reference. Existing rules textarea sits inside welcome card; no preview/save-dedicated rules UI or bio-rule guard. | Preserve existing pages/design/functionality; add validated DB-backed sections/APIs and real controls for all A–J; Persian RTL + responsive; wire every control to real backend/DB; show honest unsupported/disabled states; credential status only (no raw secrets). |
| Dashboard auth/RBAC/security | Partial/Missing | `app/api/deps.py` uses single shared `DASHBOARD_SECRET` (login sets cookie; APIs accept `X-Dashboard-Secret` or `?secret=` query or cookie); no user accounts/roles/RBAC/session table; `/health` static `{"status":"ok","platform":"eitaa"}`; `RateLimitMiddleware` is no-op stub; no CSRF/security-header/CORS setup found; no input-size/upload-file handling surface found; secrets env-only (preserve). | Implement authenticated dashboard users/RBAC or approved compatible auth upgrade, session/cookie hardening, request validation, rate limits, CSRF/security headers as appropriate, cross-group authorization checks, secret protection; preserve existing login flow until safely migrated. |
| Backend/DB consistency & pending schema | Partial/Blocked | Applied DB `0001_initial`; code head `0002_assistant` unapplied; `features.py` models (`GroupMemory`, `ScheduledAction`, `ImageGeneration`, `AudioGeneration`, `ApiSetting`, `ErrorLog`, `ActivityLog`, `MemberEvent`) unused; no rules/history/reference, audit/operation log, dashboard settings, RBAC or log tables in applied DB. Existing `ai_conversations` has no unique `(group_id,user_id)` constraint; `GroupStat` unused/empty; some indexes exist (`group_id`/`user_id`). | Reuse/extend existing models/services; no duplicate competing tables; backup + explicit approval before `0002_assistant`; add only necessary additive migration(s) for rules/history/reference, safe logging/audit/operation history, settings/isolation, auth/RBAC if required and indexes; SQLite+PostgreSQL compatible; transactions; safe DB errors; restart persistence; never erase data. |
| Unified NLU/command architecture | Partial | Existing split: strict deterministic `natural.py` parser + `herby_commands.py` dispatch, plus AI fallback/agent tools in `herby_agent.py`; some fun/currency/weather/news/image commands run before group config/lock/permission checks and can work with `group=None`; editor/tool intents have broad exact-token lists; no typo tolerance; reply context forwarded to commands only as IDs (quoted text not available); uncommitted `natural.py` edits (+16 lines) must be preserved. | Consolidate into one consistent validated intent/NLU + handler pipeline (fa/en, typo/colloquial tolerance, entity/date/duration/language/user/reply-context/target resolution) without breaking existing intents/tests/user edit; enforce permission checks before admin actions on every path (commands, AI/agent tools, dashboard); resolve ambiguity safely; avoid double dispatch. AI must never execute code or bypass permissions. |
| Seven-permission lock/unlock preservation | Implemented (must preserve) | `app/bot/services/locks.py` + `sync_locks` bridge action implement 7 member permissions, lock/open profiles stored under `group_configs.locks` (`_group_profile`), 36 content locks (14 mapped), dashboard `POST /api/groups/{id}/lock` and commands; tested in `tests/test_agent_and_profiles.py`. | Do not rebuild/add second implementation; integrate new moderation/scheduled lock features carefully; verify unlock restores permissions and locked/open state survives restart; preserve tests and existing command behavior. |
| Platform capability management (Eitaa/Telegram) | Partial/Blocked | Eitaa via signed-in local Web bridge + file outbox/result files supports text/photo/delete/purge/ban/unban/mute/unmute/kick/promote/demote/pin/unpin/sync_locks/invite/title/about/leave; outbox results async; no capability registry/adapter abstraction; `EitaaClient.send_file` unsupported. Telegram webhook returns 503 with stub `bot`/`dp`; no real bot/private-chat runtime. Spec says Telegram must remain functional—conflicts with current repo state and must be reported honestly. | Introduce per-platform capability registry/adapters with verified operations and explicit unsupported errors; track pending/success/failure per platform; real Eitaa group operation priority; preserve existing bridge actions; Telegram cannot be marked functional without a real runtime/tests (would require explicit scope/credentials). Do not let one platform's failure affect the other. |
| Rules bio/about & pinning guard | Broken/Known violation | `set_rules` queues `edit_about`; `herby_agent.write_group_rules` defaults `apply_to_about=True` and queues `edit_about`; README references rules via about; tests expect `edit_about`; bridge supports `edit_about` and `pin_message` but no automatic pin in rules path. | Remove all automatic `edit_about`/bio use for rules and rules fallback; never auto-modify bio/about; never auto-pin; admin chooses pinning explicitly; add regression tests proving bio/about untouched and no automatic pin. |
| Logging/monitoring & history | Mostly Missing | Python logging config in `main.py` and bridge logs/state; `ErrorLog`/`ActivityLog`/`ApiSetting` models only in unapplied 0002 and unused; no unified structured operation log, no dashboard log filters by platform/group/feature/date, no retention/cleanup; logs may include message content/errors (not audited for secret redaction); bridge state has bounded `errors` last 10. | Add consistent structured safe logging (IDs, platform, operation, feature, timestamp, result/failure/provider), distinguish success/failure/pending/unsupported, redact secrets/sensitive content, bounded retention, dashboard views/filters; reuse `error_logs`/`activity_logs` if approved or additive tables; do not log keys/passwords. |
| Testing & verification | Untested for Part 10 | Existing 88 tests at initialization cover profiles/locks, rules/edit-about behavior, dashboard login/chat/commands, webhook/bridge conversion/actions/outbox, image gen mocks, filters/spam units, natural parser; no Part 10 test run; no tests for rules separation/no-bio/dashboard A–J/RBAC/logging/security/restart restore of new features/live Eitaa or Telegram; rules tests currently assert forbidden `edit_about`; virtual/no live calls. | When authorized, add/execute focused tests for every Part 10 requirement, update obsolete rules expectations, run full suite, separate mocked vs live verification, and record actual commands/results. Never report unexecuted tests as passed. |
| Deployment/startup | Partial/Untested | `app/main.py` initializes `AIGateway`, optional startup/shutdown bridge notifications; no scheduler/background worker startup found; watchdog `run_herby.py` restarts uvicorn; Dockerfile/compose/.env files exist (secrets in env; `.gitignore` excludes `.env`, `herby.db`, `data/`, logs, `deploy/runflare.env`); DB `0002` unapplied; bridge needs local browser/session; Redis wiring unverified; full production deployment/restart/data-preservation not tested in this pass. | Preserve deployment/env vars/startup architecture; verify env docs (no secrets committed), migrations/backup, health, background jobs/scheduler, persistent storage, restart recovery/no data erasure; no new hosting unless required; obtain approval before any migration/production change. |
| Documentation & AGENTS.md | Partial | Seven `docs/HERBY_*.md` updated through Part 09; `AGENTS.md` absent; Part 10 requires synchronized docs + `AGENTS.md` and honest status distinctions. | Create `AGENTS.md` guidance; add Part 10 requirements/status/gaps/architecture/schema/roadmap/context entries; keep honest implemented/partial/planned/blocked/platform/test distinctions; preserve Parts 01–09. |

**Dependencies:** approved additive schema/migration after backup (`0002_assistant` prerequisite + Part 10 tables/columns), existing locks/commands/AI/dashboard/bridge preservation, approved dashboard auth/RBAC design, platform-runtime decision for Telegram, local signed-in Eitaa Web bridge session for live verification, verified external providers/credentials from Parts 07–09, safe logging/storage infrastructure, and explicit user authorization to implement.

**Open questions for later (do not ask user to resend):**
- Dashboard auth model: keep shared `DASHBOARD_SECRET` compatibility and add users/roles/sessions, or replace with a chosen auth approach? What roles map to admin/moderator/viewer permissions?
- Rules storage/migration choice: reuse `group_configs.welcome.rules` as source of truth with additive history/reference tables, or migrate into dedicated rules tables? What retention for rule-change history, and how should message references be captured/updated for Eitaa/Telegram?
- Rules long-text limits/splitting per platform and whether rules message link works for Eitaa bound groups (need live verification).
- Exact scope for Telegram "functional" requirement: real bot runtime/credentials/webhook scope vs documented unsupported stub (repo has no runtime today); confirm when implementation is authorized.
- Approved external providers, credentials and budgets for Parts 07–09 features shown in the dashboard; what to show when providers are unconfigured.
- Log retention durations, storage (DB vs rotating files), redaction rules, and whether existing `error_logs`/`activity_logs` after `0002` are sufficient.
- Migration timing/backup approval and production deployment verification window.

## D. Cross-Cutting Constraints (from user)

- HERBY is existing; never rebuild from scratch.
- Preserve Telegram and Eitaa integrations, AI + Qwen functionality, dashboard functionality, existing DB data.
- Never rebuild the seven-permission group lock/unlock system.
- Do not assume Eitaa supports every Telegram operation.
- Use env vars for secrets/API keys.
- Keep architecture modular/maintainable; do not modify unrelated modules.
- Use real APIs/backend operations; no fake buttons, simulated API responses, or nonfunctional dashboard settings.
- Never claim success without verification.
- Update docs after each implementation step.

---

## Final Implementation Addendum (2026-12-26)

> All requirements above are preserved. This addendum records verified implementation status; authoritative detail is in `HERBY_IMPLEMENTATION_STATUS.md`, database state in `HERBY_DATABASE.md`, capability limits in `HERBY_API_LIMITATIONS.md` §19, architecture in `HERBY_ARCHITECTURE.md` §16, and current snapshot in `HERBY_PROJECT_CONTEXT.md`.

- **Status:** Parts 01–10 implemented in the working tree (uncommitted); local `herby.db` migrated additively to **`0007_pv_downloader`** (see the Eitaa private-chat addendum and the PV open-access/downloader addendum below) with backups under `backups/`.
- **Verified offline:** `.\.venv\Scripts\python.exe -m pytest -q` → **`118 passed, 619 warnings in 27.61s`** (was `107 passed` at the 2026-12-26 Parts 01–10 pass; 11 new unified AI tests in `tests/test_unified_ai_engine.py`); offline/mocked tests only, isolated temp DB/bridge paths, no live Eitaa/Ollama HTTP/provider/Telegram calls and no test writes to live DB/data/logs.
- **Implemented highlights:** extended fa/en/Finglish NLU + member management; anti-spam/filter/security cleanup + persistent scheduler (scheduled lock/unlock reuses existing seven-permission profiles/`sync_locks`, restriction auto-lift, retention); welcome/goodbye + persisted member events; analytics/reports/CSV/XLSX/saved reports; persistent AI memory/personality config; entertainment catalog (sourced facts/jokes, authentic Hafez with separate labelled «تعبیر», poetry copyright/AI labels, Quran); media image/TTS real-file storage with magic-byte/SHA-256 metadata and honest generation-vs-delivery status; search/news/weather adapters with citations/cache/stale labels; calendar/translation/economy services with honest labels; canonical rules service with version history, splitting, separate ordinary message send/resend/reference and **no bio/about/no auto-pin**; dashboard A–J endpoints/cards; hashed session auth/RBAC/group-scoping/CSRF/rate limits; structured redacted logs/retention.
- **Honest boundaries:** Eitaa bridge retains text/photo/action only — **outbound audio/file/voice is unsupported**, so TTS delivery is `unsupported` while audio files/metadata are real; image delivery queues via bridge photo path (`pending` until bridge result); Telegram remains legacy **503 stub/unsupported**; all external provider calls/live Eitaa actions/manual browser click-through/deploy/commit/push are unperformed and require authorization/credentials. Live DB counts grow naturally from the running bot; tests do not write live data.

## Unified Local AI Architecture Addendum (2026-12-27)

> Requirements above remain unchanged (including preserving/improving the local AI connection, memory, settings, dashboard and tests). This addendum records the architecture change that replaced the Qwen model and cloud chat-LLM provider chain.

- **Single local engine:** `app/bot/services/ai/` — `engine.py` (`OllamaEngine`, compatibility alias `OllamaService`; Ollama native `POST /api/chat` + `GET /api/tags`; default `OLLAMA_MODEL=gemma4:e4b-it-qat`, `OLLAMA_ENABLED=true`, `OLLAMA_BASE_URL=http://localhost:11434`, `OLLAMA_THINK=false`), `context.py` (shared `build_messages`, persistent `load_history`/`save_history` on `ai_conversations`, `build_agent_system_prompt`) and `tools.py` (`TOOL_DEFINITIONS`, permission-gated `execute_tool`). Group chatbot, dashboard chat, simulator, agent loop and health all use this one engine. Thinking-capable models (including `gemma4`) always receive an explicit `think: <bool>` in the payload so Gemma 4's server-side default thinking is off unless `OLLAMA_THINK=true`.
- **Removed:** `app/bot/services/ai_provider.py` (`AIGateway` provider chain), `app/bot/services/ollama_service.py`, `app/bot/services/ai_service.py`; config settings `AI_PROVIDER_ORDER`, `NVIDIA_ENABLED/BASE_URL/MODEL/FALLBACK_MODELS/TIMEOUT`, `OPENCODE_*`, `OPENAI_FALLBACK_MODELS/TIMEOUT`; `openai` dependency; dashboard `provider_order`. Capability registry lists only `ollama` as an AI provider.
- **Isolated media/feature providers retained:** NVIDIA NIM FLUX.2 Klein image generation lives in `app/bot/services/image_gen.py` (`ImageGenerator`) using only `NVIDIA_API_KEY` + `NVIDIA_IMAGE_*`/`IMAGE_GENERATION_ENABLED`; `OPENAI_API_KEY/BASE_URL/MODEL` are only for separate Part 07/09 TTS/translation services. Neither is part of a chat-provider fallback chain.
- **No schema change:** local `herby.db` remains at Alembic `0005_part10_runtime`; `ai_conversations` schema unchanged.
- **Verified offline:** `pytest -q` → **118 passed, 619 warnings in 27.61s** (including 11 new tests in `tests/test_unified_ai_engine.py`). No live Ollama HTTP chat call was performed; local `gemma4:e4b-it-qat` install was inspected via `ollama show` (Apache 2.0, tool/thinking/vision/audio capabilities). See `HERBY_IMPLEMENTATION_STATUS.md` and `HERBY_ARCHITECTURE.md` §18 for authoritative details.

## Web Search in Chatbot + Unicode Title Fonts Addendum (2026-12-27)

> Requirements above remain unchanged. This addendum records two added capabilities requested after the Eitaa-only cleanup pass.

- **Chatbot web search:** `app/bot/services/ai/tools.py` exposes `web_search(query, max_results 1..10)` to the group chatbot/agent (all members, no admin gate), delegating to existing `web_services.search_web` (per-group `feature_settings.search.enabled/max_results`, `SEARCH_ENABLED`, `SEARCH_MAX_RESULTS`, `service_cache` TTL/stale flags). `web_services.py` adds keyless **DuckDuckGo** (Instant Answer + HTML result parser) and **Wikipedia** (`fa` then `en`) providers alongside keyed Brave/Tavily/Serper; `SEARCH_KEYLESS_ENABLED` (default true) enables keyless search, `SEARCH_PROVIDER` accepts `auto|duckduckgo|ddg|wikipedia|wiki|brave|tavily|serper|google`, auto order is keyed providers → DuckDuckGo → Wikipedia. Tool results carry titles/snippets/source URLs/provider/timestamp/cache flags; empty/failed/disabled conditions return honest `no_results`/`search_failed`/`no_provider_configured` messages. `ai/context.py` tells Gemma 4 to search before answering current/factual/uncertain questions (explicitly Marvel Cinematic Universe new movies/cast/release dates/forums/news), cite source URLs, and admit unavailable/empty search instead of inventing live data. Existing `جستجو ...` command remains.
- **Unicode title fonts:** `app/bot/services/fonts.py` provides Unicode mathematical/styled alphabets (`bold`, `italic`, `bold_italic`, `sans`, `sans_bold`, `sans_italic`, `sans_bold_italic`, `monospace`, `double_struck`, `fraktur`, `bold_fraktur`, `script`, `bold_script`, `circled`, `fullwidth`, `plain`) with English/Persian/Finglish aliases. `natural.py` parses «اسم گپ رو با فونت بولد بساز»-style requests (font-only restyle), new-title+font renames and `ba font X`/`with font X` Finglish/English variants (`ParsedCommand.font`). `herby_commands.py` rename handling and `tools.py::rename_group(font=...)` apply the style to the new or current title, queue the existing bridge `edit_title` action, record font metadata, and report honest errors for unknown fonts or pure-Persian styled titles (title unchanged); mixed titles report `partial`. Eitaa titles are plain text — no CSS/HTML font control exists, and Persian/Arabic letters have no joined styled Unicode alphabet.
- **No schema/migration:** local `herby.db` remains at `0005_part10_runtime`; cached results use existing `service_cache`, tool calls/history use existing `ai_conversations`/logs.
- **Verified offline:** `tests/test_web_search_and_fonts.py` → **7 passed**; full offline suite **105 passed, 26 failed** (the same stale removed-feature/old-UI tests as before). `compileall` clean. No live web search HTTP, Ollama chat, Eitaa action/title change, commit/push/deploy; live DuckDuckGo/Wikipedia/provider behavior and actual Eitaa title update remain unverified.

## Eitaa Private Chats (PV / DM) Addendum (2026-12-28)

> New capability requested after the dashboard passes: full private-chat (PV / DM) support from the dashboard to real Eitaa Web. Requirements above are unchanged; seven-permission locks, existing data and the pre-existing `natural.py` uncommitted edit are preserved.

- **Migration `0006_private_chat` (additive; applied after backup `backups/herby-20261228T132800Z.db`):** adds `private_chat_settings` (master `enabled`/`ai_enabled`; a legacy `video_enabled` column remains but is unused after the 2026-12-28 removal), `private_chat_contacts` (allowlist: `user_id`/`username`/name/`note`/`enabled`/`last_message_at`), `private_chat_messages` (in/out history), `private_video_jobs` (legacy/unused). Existing rows and the `group_configs.locks` state were preserved (locks hash matched; fk_check 0). Head is now `0006_private_chat` (39 tables).
- **Inbound routing:** `POST /api/v1/webhook/eitaa/pv` and `/api/v1/webhook/eitaa/pv/{peer_id}` (same `X-Herby-Secret` guard) → `private_chat.process_private_event`; the group webhook route rejects `private_chat: true` (400). Discovery endpoint reports `private_inbound`/`private_bridge`.
- **Behavior:** PV is allowlist-only and off by default; only enabled contacts are polled. Non-allowlisted peers are ignored with no reply; a forwarded payload whose `user_id` ≠ `peer_id` is ignored (`sender_mismatch`). Replies use the single local Ollama + Gemma 4 engine with a PV-scoped system prompt and only the non-admin `web_search` tool (no group tools/permissions); history is stored per contact. With Ollama disabled/unreachable the reply is an honest "AI disabled" message.
- **Video workflow (REMOVED 2026-12-28):** the original PV video-analysis workflow — inbound video → browser frame extraction (`_pv_extract_frames`/`JS_PV_FRAMES`, capped by `PRIVATE_CHAT_VIDEO_FRAMES`/`PRIVATE_CHAT_MAX_VIDEO_MB`) → local Gemma 4 vision caption → `private_video_jobs` `awaiting_confirm` → «تأیید»/«ویرایش: …»/«لغو» → outbox `kind=="video"` re-upload via `_send_video`/`JS_VIDEO_SEND` — was **removed** at the user's request (GIF/video spam). Inbound non-text PV media (photo/video/file/voice/sticker) now gets an honest "unsupported" reply; there is no frame extraction, no vision caption and no re-upload. The `private_video_jobs` table remains in the applied `0006_private_chat` migration but is unused (no new migration). PV replies are now **concurrent** per user (`poll_private` → `_process_private_user`) and the bridge outbox runs as a background task so large uploads do not block the loop.
- **Bridge:** `poll_private()` runs after group polling, reads only the dashboard-written allowlist file (`EITAA_BRIDGE_PV_FILE`, written by `sync_bridge_pv_config`), paginates each allowlisted PV (first-sight binds to newest; no backlog replay), forwards to the webhook, sends the returned reply as a real reply, and tags state/recent as `pv:<user_id>` so PV never leaks into group panels.
- **Dashboard:** `/dashboard/private` (`private.html`, nav «💬 پیوی‌ها», manage-global only) + APIs `GET /api/private`, `GET /api/private/bridge/status`, `GET /api/private/dialogs` (positive PV chats only), `PATCH /api/private/settings`, `GET/POST /api/private/contacts`, `PATCH/DELETE /api/private/contacts/{contact_id}`, `POST /api/private/reconcile`; `/api/private` ∈ `_GLOBAL_ADMIN_MUTATIONS` (viewer 403).
- **Verified offline:** new `tests/test_private_chat.py` **13 passed**; full suite **`128 passed, 25 failed`** (the same 25 stale removed-feature/old-UI tests). No live Eitaa PV receive/send, video frame/vision, Ollama HTTP or provider call was performed; the live server needs a restart to load the new routes. `.env.example` gained `PRIVATE_CHAT_*`/`RATE_LIMIT_PRIVATE_CHAT_PER_MINUTE`.
