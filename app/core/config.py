"""Herby application settings (Eitaa + local Ollama Gemma 4 AI)."""

from functools import lru_cache
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Platform selection: "telegram" or "eitaa"
    MESSAGING_PLATFORM: str = Field("eitaa", description="telegram or eitaa")

    # Telegram (kept for compatibility / future use)
    BOT_TOKEN: str = ""
    BOT_USERNAME: str = "herby_group_bot"

    # Eitaa message formatting
    EITAA_PARSE_MODE: str = Field("html", description="Eitaa message formatting mode (html or empty)")
    EITAA_BOLD: bool = Field(True, description="Send Eitaa messages bold via HTML")
    EITAA_WEBHOOK_SECRET: str = Field(
        "",
        description="Secret for the inbound Eitaa chatbot webhook (falls back to DASHBOARD_SECRET)",
    )

    # Local Eitaa Web bridge (real in-group reader, see scripts/eitaa_bridge.py)
    EITAA_BRIDGE_ENABLED: bool = Field(
        True, description="Show the Eitaa Web bridge card in the dashboard"
    )
    EITAA_BRIDGE_AUTOSTART: bool = Field(
        False, description="Start the bridge headless together with the watchdog"
    )
    EITAA_BRIDGE_POLL_INTERVAL: float = Field(
        2.0, description="Seconds between group history polls"
    )
    EITAA_BRIDGE_PV_POLL_INTERVAL: float = Field(
        1.0, description="Seconds between private-chat (PV) polls (fast pulse)"
    )
    EITAA_BRIDGE_PV_RELOAD_INTERVAL: float = Field(
        1.0, description="Seconds between private-chat dialog reloads (fast reload)"
    )
    EITAA_BRIDGE_KEEPALIVE: bool = Field(
        True, description="Relaunch and reconnect the bridge instead of exiting"
    )
    EITAA_BRIDGE_HEADLESS: bool = Field(
        True, description="Run the background bridge without a visible browser"
    )
    EITAA_BRIDGE_PROFILE_DIR: str = Field(
        "", description="Chrome profile folder for the Eitaa Web login (default data/eitaa_bridge_profile)"
    )
    EITAA_BRIDGE_BROWSER_PATH: str = Field(
        "", description="Path to Chrome/Edge executable (auto-detected when empty)"
    )
    EITAA_BRIDGE_WEB_URL: str = Field(
        "https://web.eitaa.com/", description="Eitaa Web URL opened by the bridge"
    )

    # Local Ollama AI (single unified chat/tool engine, Gemma 4 by default)
    OLLAMA_BASE_URL: str = Field("http://localhost:11434", description="Ollama API base URL")
    OLLAMA_MODEL: str = Field("gemma4:e4b-it-qat", description="Ollama model name")
    OLLAMA_ENABLED: bool = Field(True, description="Enable local Ollama AI")
    OLLAMA_NUM_CTX: int = Field(4096, description="Ollama context window")
    OLLAMA_THINK: bool = Field(
        False,
        description=(
            "Enable thinking mode for thinking-capable models (Gemma 4, qwen3, etc.); "
            "off by default for fast Persian replies"
        ),
    )

    # Local speech-to-text (ASR) for voice messages in PV and groups.
    # Uses faster-whisper (CTranslate2) fully offline; the model is downloaded
    # once into ASR_DOWNLOAD_DIR.  Voice messages are transcribed and handled
    # exactly like typed text.  Nothing is fabricated: when ASR is disabled or
    # the model is unavailable the bot says so honestly.
    ASR_ENABLED: bool = Field(True, description="Enable local speech-to-text (ASR) for voice messages")
    ASR_MODEL: str = Field("small", description="faster-whisper model name/size (tiny/base/small/medium/large-v3)")
    ASR_DEVICE: str = Field("cpu", description="ASR device (cpu/cuda)")
    ASR_COMPUTE_TYPE: str = Field("int8", description="ASR compute type (int8/int8_float16/float16)")
    ASR_LANGUAGE: str = Field("fa", description="ASR language code (fa, en, … or empty for auto)")
    ASR_BEAM_SIZE: int = Field(1, ge=1, le=10, description="ASR beam size")
    ASR_DOWNLOAD_DIR: str = Field("data/asr_models", description="Where faster-whisper models are stored")
    ASR_LOCAL_FILES_ONLY: bool = Field(False, description="Never download an ASR model (use only local files)")

    # Isolated image generation (NVIDIA NIM FLUX.2 Klein) — media service only,
    # NOT part of the chat/agent LLM provider chain.  Extra fields in the
    # request body are rejected by the endpoint, so only ``prompt`` is sent.
    NVIDIA_API_KEY: str = ""
    IMAGE_GENERATION_ENABLED: bool = Field(
        True, description="Enable image generation commands/tools globally"
    )
    NVIDIA_IMAGE_ENABLED: bool = Field(
        True, description="Enable NVIDIA NIM image generation when API key is set"
    )
    NVIDIA_IMAGE_URL: str = (
        "https://ai.api.nvidia.com/v1/genai/black-forest-labs/flux.2-klein-4b"
    )
    NVIDIA_IMAGE_MODEL: str = "black-forest-labs/flux.2-klein-4b"
    NVIDIA_IMAGE_TIMEOUT_SECONDS: float = 60.0
    NVIDIA_IMAGE_MAX_PROMPT_CHARS: int = 800

    # Optional OpenAI-compatible endpoint for the separate Part 09 translation
    # service and media TTS adapters only (not used as a chat LLM provider).
    OPENAI_API_KEY: str = ""
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    OPENAI_MODEL: str = "gpt-4o-mini"

    # Agent / memory behaviour
    AI_ENABLED: bool = True
    AI_AGENT_ENABLED: bool = True
    AI_AGENT_MAX_TOOL_ROUNDS: int = 3
    AI_MAX_TOKENS: int = 800
    AI_AGENT_MAX_TOKENS: int = 1600
    AI_CONTEXT_MAX_MESSAGES: int = 20
    AI_CONTEXT_TTL_HOURS: int = 24

    # Deployment
    DEPLOYMENT_MODE: str = Field("polling", description="polling or webhook")
    WEBHOOK_URL: str = ""
    WEBHOOK_SECRET: str = ""
    API_HOST: str = "0.0.0.0"
    API_PORT: int = 8000
    DEBUG: bool = False

    # Automatic group notifications
    STARTUP_BROADCAST_ENABLED: bool = True
    SHUTDOWN_BROADCAST_ENABLED: bool = True
    BROADCAST_DELAY_SECONDS: float = 0.15
    # Start/stop notices go ONLY to the creator's private chat, never to the
    # groups.  Resolved from the signed-in bridge dialogs by @username, or by a
    # numeric id override.
    CREATOR_PV_USERNAME: str = "HoseinChaman"
    CREATOR_PV_USER_ID: str = ""

    # Database
    DATABASE_URL: str = "sqlite+aiosqlite:///./herby.db"
    # SQLite concurrency: the app, the bridge, the scheduler and the dashboard
    # all write to the same file. WAL lets readers proceed while one writer
    # holds the lock, and the busy timeout makes writers wait for the lock
    # instead of failing immediately with "database is locked".
    SQLITE_WAL: bool = Field(
        True, description="Enable SQLite WAL journal mode (better concurrent write/read)."
    )
    SQLITE_BUSY_TIMEOUT_MS: int = Field(
        30000, ge=0, description="SQLite busy_timeout in ms before a locked write fails."
    )

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"

    # Security
    DASHBOARD_SECRET: str = "change-me"
    ENCRYPTION_KEY: str = "change-me-32-char-key!!!"

    # Dashboard auth / sessions / RBAC (Phase 2)
    DASHBOARD_LEGACY_AUTH_ENABLED: bool = Field(
        True, description="Temporarily allow legacy shared DASHBOARD_SECRET login"
    )
    DASHBOARD_SESSION_TTL_HOURS: int = Field(168, ge=1, le=24 * 90)
    DASHBOARD_SESSION_REMEMBER_TTL_HOURS: int = Field(
        720,
        ge=1,
        le=24 * 180,
        description="Session TTL in hours when 'remember me' is checked at login (default 30 days)",
    )
    DASHBOARD_COOKIE_SECURE: bool = Field(
        False, description="Force Secure flag on session cookie (enable behind HTTPS)"
    )
    DASHBOARD_SESSION_COOKIE: str = "herby_session"
    DASHBOARD_LOGIN_MAX_FAILURES: int = Field(5, ge=1, le=50)
    DASHBOARD_LOGIN_LOCKOUT_MINUTES: int = Field(15, ge=1, le=1440)
    DASHBOARD_OWNER_USERNAME: str = ""
    DASHBOARD_OWNER_PASSWORD: str = ""

    # Rate limiting
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_LOGIN_PER_MINUTE: int = Field(20, ge=1, le=1000)
    RATE_LIMIT_CHAT_PER_MINUTE: int = Field(30, ge=1, le=1000)
    RATE_LIMIT_MUTATION_PER_MINUTE: int = Field(120, ge=1, le=5000)
    RATE_LIMIT_COMMAND_PER_MINUTE: int = Field(20, ge=1, le=1000)

    # Private chats (Eitaa PV) via the signed-in local Web bridge only.
    # Disabled by default until the admin enables it in the dashboard and
    # explicitly allowlists the user; no group commands/tools run in PV.
    RATE_LIMIT_PRIVATE_CHAT_PER_MINUTE: int = Field(20, ge=1, le=1000)
    PRIVATE_CHAT_MAX_CAPTION_CHARS: int = Field(1000, ge=10, le=4000)
    PRIVATE_CHAT_MAX_MESSAGE_CHARS: int = Field(4000, ge=50, le=8000)

    # PV chatbot media downloader (YouTube and any yt-dlp-supported site).
    # Downloaded files are stored under MEDIA_DIR and are only reported as
    # delivered when the bridge returns a real outbox result file.
    PV_DOWNLOADER_ENABLED: bool = True
    PV_DOWNLOAD_DIR: str = "data/media/pv_downloads"
    # Largest single item downloaded before splitting it into Eitaa-sized parts.
    # Raised well above the old 200 MB so long posts are still delivered (the
    # parts are what actually go to Eitaa, each under PV_DOWNLOAD_PART_MAX_MB).
    PV_DOWNLOAD_MAX_MB: int = Field(2048, ge=1, le=4096)
    # Maximum posts fetched/listed and selectable per request. The user may ask
    # for e.g. the last 30 posts, a single post, or a range like "20 تا 50"; the
    # default was raised from 50 to 200 so long channels can be listed/picked.
    PV_DOWNLOAD_MAX_ITEMS: int = Field(200, ge=1, le=200)
    # How many YouTube search results a topic search lists (search mode: the user
    # sends a topic, not a link).  Extra candidates are fetched when the user
    # narrows to shorts/long so the filtered list is useful.
    PV_DOWNLOAD_SEARCH_LIMIT: int = Field(20, ge=1, le=60)
    PV_DOWNLOAD_TIMEOUT_SECONDS: int = Field(900, ge=30, le=7200)
    PV_DOWNLOAD_MAX_HEIGHT: int = Field(1080, ge=144, le=4320)
    # Eitaa re-compresses an uploaded video, so a file sent at the exact requested
    # resolution arrives a tier lower.  When enabled, Herby downloads one tier
    # above the requested resolution (e.g. target 720 -> download 1080, target
    # 360 -> download 480) so the user receives the quality they picked.  The
    # compensated height is capped by PV_DOWNLOAD_COMPENSATE_MAX_HEIGHT (never
    # below the target or the plan ceiling).
    PV_QUALITY_COMPENSATE: bool = Field(True)
    PV_DOWNLOAD_COMPENSATE_MAX_HEIGHT: int = Field(1080, ge=144, le=4320)
    # When a provider ("Too Many Requests"/429/FLOOD_WAIT) rate-limits a
    # download or a bridge send, wait this long and retry instead of failing
    # outright (bounded by PV_DOWNLOAD_MAX_RETRIES).
    PV_DOWNLOAD_RATE_LIMIT_RETRY_SECONDS: int = Field(300, ge=30, le=3600)
    PV_DOWNLOAD_MAX_RETRIES: int = Field(6, ge=1, le=50)
    # Multi-task downloader: every download *request* gets its own independent
    # worker lane (its own task + session + per-request download folder), so one
    # long queue never delays other requests.  0 = unlimited (one lane for every
    # request, the default); a positive number caps how many request lanes run at
    # the same time.  Items inside one request stay ordered.
    PV_DOWNLOAD_CONCURRENCY: int = Field(0, ge=0, le=200)
    # Download send strategy (the requested "send all at once" vs "send each
    # post as soon as it is downloaded" choice).  "all_first" (default) = every
    # post/part is downloaded first, then uploaded one by one; "stream" = each
    # post is queued for upload the moment its own download finishes (no waiting
    # for the other posts to finish downloading).  Split (multi-part) posts
    # always use "all_first" — every part must exist before the post is sent.
    # The per-request chat question overrides this default; the dashboard can
    # change it (stored next to the downloads, no env restart needed).
    PV_DOWNLOAD_SEND_STRATEGY: str = Field("all_first")
    # The PV webhook answers the bridge within this many seconds.  When a step is
    # slow (e.g. a channel-link probe/enumeration that takes minutes) the webhook
    # returns an immediate acknowledgement and the real reply is queued to the
    # bridge outbox when it finishes, so a long probe can never time out the
    # bridge HTTP call and silently lose the reply.
    PV_WEBHOOK_REPLY_WAIT_SECONDS: float = Field(90.0, ge=0.05, le=170.0)
    # Budget for reading a channel link's long/short counts before falling back
    # to the honest "counts unavailable, pick a kind" flow.
    PV_CHANNEL_COUNT_BUDGET_SECONDS: int = Field(20, ge=5, le=170)
    # Eitaa rejects a single file/video message above ~20 MB.  A downloaded
    # file bigger than this is split into parts (ffmpeg) before delivery; the
    # user is asked how they want the parts (auto / N minutes / N MB).
    PV_DOWNLOAD_PART_MAX_MB: int = Field(20, ge=1, le=4096)
    PV_DOWNLOAD_PART_DEFAULT_MINUTES: int = Field(10, ge=1, le=600)
    # Enable the hand-made yt-dlp-free YouTube fallback (progressive, direct-URL
    # formats).  Honest: it cannot bypass YouTube's bot wall; it is a best-effort
    # extra path used when yt-dlp is unavailable or blocked.
    PV_DOWNLOAD_CUSTOM_EXTRACTOR: bool = Field(True)
    PV_FFMPEG_PATH: str = Field("", description="Optional explicit ffmpeg path for yt-dlp merging")
    # --- yt-dlp anti-bot / auth / network workarounds -----------------------
    # "Sign in to confirm you're not a bot" and HTTP 403 are the most common
    # yt-dlp failures; the recommended fix is to pass cookies, either from a
    # Netscape cookies.txt file or from a signed-in browser.  Provide one of
    # these (or leave both empty and the downloader still tries the fallbacks).
    PV_DOWNLOAD_COOKIES_FILE: str = ""
    PV_DOWNLOAD_COOKIES_FROM_BROWSER: str = ""
    # When both of the two settings above are empty, auto-detect an installed
    # browser (Chrome/Edge/Brave/…/Firefox) and read its cookies.  This is the
    # most effective fix for YouTube's "Sign in to confirm you're not a bot".
    PV_DOWNLOAD_COOKIES_AUTO_BROWSER: bool = True
    # Optional User-Agent and impersonation target.  Impersonation needs the
    # optional ``curl_cffi`` package (``pip install curl-cffi``); it is skipped
    # automatically when the package is missing so downloads never break.
    PV_DOWNLOAD_USER_AGENT: str = ""
    PV_DOWNLOAD_IMPERSONATE: str = ""
    # Optional HTTP(S)/SOCKS proxy and a pre-fetched YouTube PO token
    # (``CLIENT.CONTEXT+TOKEN``; see the yt-dlp PO Token Guide).
    PV_DOWNLOAD_PROXY: str = ""
    PV_DOWNLOAD_PO_TOKEN: str = ""
    # YouTube player clients tried in order to work around PO-token/bot blocks.
    # "default" first keeps yt-dlp's own (best) choice; the rest are fallbacks
    # used only when an attempt fails with a bot-check/403/format error.
    PV_DOWNLOAD_PLAYER_CLIENTS: str = "default,web_safari,tv,ios,android,mweb,web_embedded"
    # Politeness / network retries.  YouTube's guest limit (~300 videos/hour) is
    # reached easily, so the sleeps keep us well below it; a retryable error is
    # retried inside yt-dlp before the download is given up.
    PV_DOWNLOAD_SLEEP_REQUESTS: float = Field(1.0, ge=0, le=60)
    PV_DOWNLOAD_SLEEP_INTERVAL: float = Field(1.0, ge=0, le=120)
    # Subtitle requests — especially YouTube auto-*translated* captions — are
    # frequently rate-limited with "HTTP Error 429: Too Many Requests".  The
    # yt-dlp maintainers' documented fixes are fresh cookies (already passed by
    # ``_common_args``) and/or sleeping ~60 s before fetching the auto-subs.
    # A subtitle failure never fails the media download regardless (see
    # ``pv_downloader.download_item``); this only controls the optional wait.
    PV_DOWNLOAD_SLEEP_SUBTITLES: float = Field(0.0, ge=0, le=600)
    PV_DOWNLOAD_RETRIES: int = Field(10, ge=0, le=50)
    PV_DOWNLOAD_FRAGMENT_RETRIES: int = Field(10, ge=0, le=50)
    # Optional extra yt-dlp remote components (e.g. "ejs:github") fetched when a
    # JavaScript runtime/EJS build is not installed locally.  Empty by default.
    PV_DOWNLOAD_REMOTE_COMPONENTS: str = ""
    # --- Downloader plugins -------------------------------------------------
    # Ordered list of downloader plugins (backends) the worker tries.  Each key
    # must exist in ``app/bot/services/downloader_plugins.py``; unknown keys are
    # ignored honestly.  ``pot_provider`` is the bgutil PO-token plugin path and
    # only activates when a provider URL/script is configured.
    PV_DOWNLOAD_PLUGINS: str = "ytdlp,pot_provider,custom"
    # bgutil PO-token provider (the documented yt-dlp plugin that generates a
    # "Proof of Origin" token so YouTube stops demanding a bot check).  Point
    # one of these at a running provider: the HTTP server
    # (``brainicism/bgutil-ytdlp-pot-provider``) base URL, or the Node script
    # build (``server/build/generate_once.js``).  Both are optional and honest:
    # without a running provider the plugin reports "not configured".
    PV_DOWNLOAD_POT_PROVIDER_URL: str = ""
    PV_DOWNLOAD_POT_PROVIDER_SCRIPT: str = ""
    # The bgutil provider can also be run locally as a Node HTTP server (the
    # documented "native" option).  HERBY builds/ships it under
    # ``tools/bgutil-pot-provider/server`` (git-ignored); when it is built and
    # ``PV_DOWNLOAD_POT_AUTOSTART`` is true the app starts it on
    # ``PV_DOWNLOAD_POT_PORT`` (default 4416, the plugin's own default) so the
    # bgutil:http provider answers without any extra flag.
    PV_DOWNLOAD_POT_SERVER_DIR: str = ""
    PV_DOWNLOAD_POT_PORT: int = Field(4416, ge=1, le=65535)
    PV_DOWNLOAD_POT_AUTOSTART: bool = True
    # --- Browser channel reader (opens the real YouTube channel page) --------
    # When true the downloader opens the *actual* channel page in a hidden,
    # signed-in Chromium (reusing the saved YouTube cookies, the same session as
    # the cookie harvester), reads the post count shown next to the channel name
    # and, when a range is requested, scrolls the page to list the posts of that
    # range.  If YouTube refuses the page ("sign in to confirm you're not a
    # bot", consent wall, not signed in) the whole thing falls back to yt-dlp
    # automatically.  Nothing is ever faked — a failed read reports honestly.
    PV_DOWNLOAD_CHANNEL_BROWSER: bool = True
    PV_DOWNLOAD_CHANNEL_HEADLESS: bool = True
    PV_DOWNLOAD_CHANNEL_TIMEOUT_SECONDS: int = Field(60, ge=10, le=300)
    # Only scroll the live page when the requested window is at most this large
    # (scrolling thousands of tiles is slow); longer/full enumerations use
    # yt-dlp while the header count still comes from the page.
    PV_DOWNLOAD_CHANNEL_SCROLL_MAX: int = Field(600, ge=20, le=5000)
    # Topic search runs through a real browser first (open the YouTube search
    # for the topic, select the Shorts/Videos tab, scroll-list the requested
    # count) so a «شورت» request returns actual Shorts.  When the browser cannot
    # help (Playwright missing, bot wall, not signed in, empty result) the
    # yt-dlp search is used instead.  Nothing is ever faked.
    PV_DOWNLOAD_SEARCH_BROWSER: bool = True

    # --- Subscription plans (group management + PV/downloader) ---------------
    # Two plan families are assignable per group (``group_configs``) and per PV
    # user (``private_chat_contacts``).  The catalog lives in
    # ``app/bot/services/subscriptions.py``.  Enforcement is configurable and
    # defaults are set to the TOP plan so existing groups/users keep full
    # behaviour until an admin explicitly downgrades someone.  Set
    # ``SUBSCRIPTION_DEFAULT_*`` to the lowest plan and/or
    # ``SUBSCRIPTION_ENFORCED=false`` to change that policy.
    SUBSCRIPTION_ENFORCED: bool = True
    SUBSCRIPTION_DEFAULT_GROUP_PLAN: str = "gold"
    SUBSCRIPTION_DEFAULT_PV_PLAN: str = "free"
    # Default usage mode for a PV user without an explicit ``billing_mode``:
    # ``plan`` (ready presets/subscription) or ``tokens`` (pay-as-you-go).
    SUBSCRIPTION_DEFAULT_BILLING_MODE: str = "plan"

    # Background scheduler / retention (Phase 3)
    SCHEDULER_ENABLED: bool = True
    SCHEDULER_INTERVAL_SECONDS: float = Field(5.0, ge=0.2, le=300)
    SCHEDULER_LEASE_SECONDS: int = Field(60, ge=5, le=3600)
    SCHEDULER_MAX_ATTEMPTS: int = Field(3, ge=1, le=20)
    RECONCILE_INTERVAL_SECONDS: float = Field(5.0, ge=0.2, le=300)
    OPS_LOG_RETENTION_DAYS: int = Field(30, ge=1, le=3650)
    ERROR_LOG_RETENTION_DAYS: int = Field(90, ge=1, le=3650)
    AUDIT_LOG_RETENTION_DAYS: int = Field(180, ge=1, le=3650)
    OUTBOX_RESULT_RETENTION_DAYS: int = Field(7, ge=1, le=365)
    MEDIA_RETENTION_DAYS: int = Field(30, ge=1, le=3650)
    PROVIDER_CACHE_TTL_SECONDS: int = Field(300, ge=0, le=86400)
    WEATHER_CACHE_TTL_SECONDS: int = Field(600, ge=0, le=86400)
    NEWS_CACHE_TTL_SECONDS: int = Field(900, ge=0, le=86400)

    # Part 07 media: image + TTS/audio
    MEDIA_DIR: str = "data/media"
    IMAGE_MAX_BYTES: int = Field(8 * 1024 * 1024, ge=1024)
    TTS_ENABLED: bool = True
    TTS_PROVIDER: str = "auto"  # auto | openai | elevenlabs | google
    TTS_DEFAULT_VOICE: str = "alloy"
    TTS_MAX_CHARS: int = Field(1200, ge=10, le=4000)
    TTS_TIMEOUT_SECONDS: float = Field(45.0, ge=1.0, le=300.0)
    OPENAI_TTS_MODEL: str = "gpt-4o-mini-tts"
    OPENAI_TTS_BASE_URL: str = "https://api.openai.com/v1"
    ELEVENLABS_API_KEY: str = ""
    ELEVENLABS_BASE_URL: str = "https://api.elevenlabs.io/v1"
    ELEVENLABS_MODEL: str = "eleven_multilingual_v2"
    ELEVENLABS_VOICE_ID: str = ""
    GOOGLE_TTS_API_KEY: str = ""

    # Part 08 internet services: search/research, news, weather
    SEARCH_ENABLED: bool = True
    SEARCH_PROVIDER: str = "auto"  # auto | duckduckgo | wikipedia | brave | tavily | serper
    SEARCH_KEYLESS_ENABLED: bool = True
    BRAVE_SEARCH_API_KEY: str = ""
    BRAVE_SEARCH_BASE_URL: str = "https://api.search.brave.com/res/v1"
    TAVILY_API_KEY: str = ""
    TAVILY_BASE_URL: str = "https://api.tavily.com"
    SERPER_API_KEY: str = ""
    SERPER_BASE_URL: str = "https://google.serper.dev"
    SEARCH_TIMEOUT_SECONDS: float = Field(20.0, ge=1.0, le=120.0)
    SEARCH_MAX_RESULTS: int = Field(5, ge=1, le=10)

    NEWS_ENABLED: bool = True
    NEWS_PROVIDER: str = "auto"  # auto | gnews | newsapi | rss
    GNEWS_API_KEY: str = ""
    NEWS_API_KEY: str = ""
    NEWSAPI_BASE_URL: str = "https://newsapi.org/v2"
    GNEWS_BASE_URL: str = "https://gnews.io/api/v4"
    NEWS_RSS_FEEDS: str = ""
    NEWS_TIMEOUT_SECONDS: float = Field(20.0, ge=1.0, le=120.0)
    NEWS_MAX_ITEMS: int = Field(8, ge=1, le=20)

    WEATHER_ENABLED: bool = True
    WEATHER_PROVIDER: str = "auto"  # auto | open-meteo | openweathermap | weatherapi
    OPENWEATHER_API_KEY: str = ""
    WEATHERAPI_KEY: str = ""
    WEATHER_TIMEOUT_SECONDS: float = Field(20.0, ge=1.0, le=120.0)
    WEATHER_FORECAST_DAYS: int = Field(5, ge=1, le=7)

    # Part 09 calendar, translation, economic information
    CALENDAR_ENABLED: bool = True
    CALENDAR_DEFAULT_TIMEZONE: str = "Asia/Tehran"
    TRANSLATION_ENABLED: bool = True
    TRANSLATION_PROVIDER: str = "auto"  # auto | openai | google | deepl | libretranslate
    GOOGLE_TRANSLATE_API_KEY: str = ""
    DEEPL_API_KEY: str = ""
    DEEPL_BASE_URL: str = "https://api-free.deepl.com/v2"
    LIBRETRANSLATE_URL: str = ""
    TRANSLATION_TIMEOUT_SECONDS: float = Field(25.0, ge=1.0, le=120.0)
    TRANSLATION_MAX_CHARS: int = Field(1500, ge=10, le=5000)

    ECONOMY_ENABLED: bool = True
    ECONOMY_PROVIDER: str = "auto"  # auto | tgju | metals | goldapi
    METALS_API_KEY: str = ""
    METALS_BASE_URL: str = "https://metals-api.com/api"
    GOLDAPI_KEY: str = ""
    GOLDAPI_BASE_URL: str = "https://www.goldapi.io/api"
    TGJU_BASE_URL: str = "https://call1.tgju.org/ajax.json"
    ECONOMY_TIMEOUT_SECONDS: float = Field(20.0, ge=1.0, le=120.0)
    ECONOMY_CACHE_TTL_SECONDS: int = Field(180, ge=0, le=86400)

    # Moderation defaults
    DEFAULT_WARN_THRESHOLD: int = 3
    DEFAULT_MUTE_DURATION_MINUTES: int = 60
    SPAM_FLOOD_MAX_MESSAGES: int = 5
    SPAM_FLOOD_INTERVAL_SECONDS: int = 10

    # Roles
    HERBY_ROLES: List[str] = [
        "OWNER", "SUPER_ADMIN", "ADMIN", "MODERATOR", "TRUSTED_MEMBER", "REGULAR_MEMBER",
    ]

    # «ادمین پست» (post-admin, Section 5): an always-connected Herby copies posts
    # from an outside source channel into the operator's Eitaa channel or a
    # post-repository.  Telegram sources use a real Telethon client whose
    # credentials live only in the environment (never in the DB/dashboard).
    POST_ADMIN_ENABLED: bool = Field(
        True, description="Enable the «ادمین پست» (post-admin) service"
    )
    POST_ADMIN_DIR: str = Field(
        "data/media/post_admin", description="Where fetched/censored post media is stored"
    )
    POST_ADMIN_SCHEDULE_INTERVAL_SECONDS: int = Field(
        60, ge=10, le=3600, description="Worker poll interval for due post-admin runs"
    )
    POST_ADMIN_MAX_POSTS_PER_RUN: int = Field(
        20, ge=1, le=100, description="Safety cap on posts copied per run"
    )
    POST_ADMIN_DEFAULT_TIMEZONE: str = Field(
        "Asia/Tehran", description="Timezone used for hourly scheduling"
    )
    # Telegram source client (Telethon).  A user session (string) is required to
    # join and read arbitrary source channels; a bot token can only post to
    # channels the bot itself administers.
    TELEGRAM_ENABLED: bool = Field(
        False, description="Enable the Telegram source client (requires credentials)"
    )
    TELEGRAM_API_ID: int = Field(0, description="Telegram API id (my.telegram.org)")
    TELEGRAM_API_HASH: str = Field("", description="Telegram API hash")
    TELEGRAM_BOT_TOKEN: str = Field("", description="Telegram bot token (optional)")
    TELEGRAM_SESSION: str = Field(
        "", description="Telethon StringSession for the operator account (join/read sources)"
    )
    TELEGRAM_TARGET_CHAT: str = Field(
        "", description="Optional Telegram target channel id/@username for mirroring"
    )
    TELEGRAM_TIMEOUT_SECONDS: float = Field(30.0, ge=5.0, le=180.0)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()