"""Herby application settings (Eitaa + Ollama AI)."""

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

    # Ollama (local Persian AI, final fallback)
    OLLAMA_BASE_URL: str = Field("http://localhost:11434", description="Ollama API base URL")
    OLLAMA_MODEL: str = Field("herby-persian", description="Ollama model name")
    OLLAMA_ENABLED: bool = Field(False, description="Enable Ollama AI")
    OLLAMA_NUM_CTX: int = Field(4096, description="Ollama context window")
    OLLAMA_THINK: bool = Field(
        False,
        description="Enable thinking mode for thinking-capable models (qwen3 etc.)",
    )

    # AI provider priority (comma separated): nvidia, opencode, openai, ollama
    AI_PROVIDER_ORDER: str = "nvidia,opencode,openai,ollama"

    # NVIDIA NIM (OpenAI-compatible, primary cloud AI + tool calling)
    NVIDIA_ENABLED: bool = Field(True, description="Enable NVIDIA NIM when API key is set")
    NVIDIA_API_KEY: str = ""
    NVIDIA_BASE_URL: str = "https://integrate.api.nvidia.com/v1"
    NVIDIA_MODEL: str = "qwen/qwen4-35b-a3b"
    NVIDIA_FALLBACK_MODELS: str = (
        "nvidia/nemotron-3.5-lightning-30b-a3b"
    )
    NVIDIA_TIMEOUT_SECONDS: float = 35.0

    # Free NVIDIA NIM image generation (FLUX.2 Klein).  Image generation is
    # available whenever NVIDIA_API_KEY is set; extra fields in the request
    # body are rejected by the endpoint, so only ``prompt`` is sent.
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

    # OpenCode inference (OpenAI-compatible OAuth/API key gateway)
    OPENCODE_ENABLED: bool = Field(True, description="Enable OpenCode inference when token/key is set")
    OPENCODE_API_KEY: str = ""
    OPENCODE_BASE_URL: str = "https://opencode.ai/inference/openai/v1"
    OPENCODE_MODEL: str = ""
    OPENCODE_FALLBACK_MODELS: str = ""
    OPENCODE_TIMEOUT_SECONDS: float = 35.0

    # OpenAI-compatible fallback (OpenAI, OpenRouter, local vLLM, ...)
    OPENAI_API_KEY: str = ""
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    OPENAI_MODEL: str = "gpt-4o-mini"
    OPENAI_FALLBACK_MODELS: str = ""
    OPENAI_TIMEOUT_SECONDS: float = 35.0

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

    # Database
    DATABASE_URL: str = "sqlite+aiosqlite:///./herby.db"

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"

    # Security
    DASHBOARD_SECRET: str = "change-me"
    ENCRYPTION_KEY: str = "change-me-32-char-key!!!"

    # Moderation defaults
    DEFAULT_WARN_THRESHOLD: int = 3
    DEFAULT_MUTE_DURATION_MINUTES: int = 60
    SPAM_FLOOD_MAX_MESSAGES: int = 5
    SPAM_FLOOD_INTERVAL_SECONDS: int = 10

    # Roles
    HERBY_ROLES: List[str] = [
        "OWNER", "SUPER_ADMIN", "ADMIN", "MODERATOR", "TRUSTED_MEMBER", "REGULAR_MEMBER",
    ]

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()