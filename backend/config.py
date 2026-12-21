"""
Centralized configuration and runtime resolution for IranOilJob CV Copilot v2.1 (Production 1).

Fixes Audit Bugs:
- #10: Unified precedence for AI provider, endpoint, model, API key, and timeout.
- #12: Automatic `.env` loading via `python-dotenv` with safe defaults.
"""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - graceful fallback before pip install
    load_dotenv = None


# ---------------------------------------------------------------------------
# Base Paths & Persistent AppData Vault (Safe for Weekly .exe Updates)
# ---------------------------------------------------------------------------
IS_FROZEN: bool = bool(getattr(sys, "frozen", False))
BUNDLE_DIR: Path = (
    Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    if IS_FROZEN
    else Path(__file__).resolve().parent.parent
)
APP_EXEC_DIR: Path = (
    Path(sys.executable).resolve().parent
    if IS_FROZEN
    else Path(__file__).resolve().parent.parent
)
ROOT_DIR: Path = BUNDLE_DIR

_LOCAL_APP_DATA_ROOT = Path(
    os.getenv("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")
) / "IranOilJob_CV_Copilot"

_env_use_appdata = os.getenv("IOJ_USE_LOCALAPPDATA", "").strip().lower() in {"1", "true", "yes", "on"}
USE_LOCALAPPDATA: bool = IS_FROZEN or _env_use_appdata

# Load .env from executable folder, persistent AppData root, or bundle dir
_env_candidates = [
    APP_EXEC_DIR / ".env",
    _LOCAL_APP_DATA_ROOT / ".env",
    BUNDLE_DIR / ".env",
]
ENV_FILE_PATH = next((p for p in _env_candidates if p.exists()), APP_EXEC_DIR / ".env")

if load_dotenv is not None and ENV_FILE_PATH.exists():
    load_dotenv(dotenv_path=ENV_FILE_PATH, override=False)

# Re-check IOJ_USE_LOCALAPPDATA after loading .env
if not USE_LOCALAPPDATA:
    USE_LOCALAPPDATA = os.getenv("IOJ_USE_LOCALAPPDATA", "").strip().lower() in {"1", "true", "yes", "on"}

VAULT_DIR: Path = (_LOCAL_APP_DATA_ROOT / "vault") if USE_LOCALAPPDATA else (APP_EXEC_DIR / "vault")


def migrate_legacy_vault_if_needed() -> None:
    """
    Safe First-Run Migration:
    When running with %LOCALAPPDATA% vault, if the target DB does not yet exist
    and a legacy `vault/` exists beside the executable or working directory,
    safely copy `cv_copilot.db`, `auth/`, `backups/`, `pdfs/`, `schema/`, and `lookups_cache/`
    WITHOUT deleting the original source files.
    """
    if not USE_LOCALAPPDATA:
        return
    VAULT_DIR.mkdir(parents=True, exist_ok=True)
    target_db = VAULT_DIR / "cv_copilot.db"
    if target_db.exists():
        return

    legacy_candidates = [APP_EXEC_DIR / "vault", Path.cwd() / "vault"]
    for src_vault in legacy_candidates:
        if src_vault.resolve() == VAULT_DIR.resolve():
            continue
        src_db = src_vault / "cv_copilot.db"
        if src_db.exists():
            try:
                shutil.copy2(src_db, target_db)
            except Exception:
                pass
            for sub in ("auth", "backups", "pdfs", "schema", "lookups_cache"):
                src_sub = src_vault / sub
                if src_sub.exists() and src_sub.is_dir():
                    try:
                        shutil.copytree(src_sub, VAULT_DIR / sub, dirs_exist_ok=True)
                    except Exception:
                        pass
            break

    # Also copy .env to AppData root if present beside app and missing in AppData
    if ENV_FILE_PATH.exists() and ENV_FILE_PATH.parent.resolve() != _LOCAL_APP_DATA_ROOT.resolve():
        target_env = _LOCAL_APP_DATA_ROOT / ".env"
        if not target_env.exists():
            try:
                _LOCAL_APP_DATA_ROOT.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ENV_FILE_PATH, target_env)
            except Exception:
                pass


migrate_legacy_vault_if_needed()

AUTH_DIR = VAULT_DIR / "auth"
BACKUP_DIR = VAULT_DIR / "backups"
PDFS_DIR = VAULT_DIR / "pdfs"
SYNTHETIC_DIR = VAULT_DIR / "synthetic_test_data"
SCHEMA_DIR = VAULT_DIR / "schema"
LOOKUPS_CACHE_DIR = VAULT_DIR / "lookups_cache"

# Bundled read-only policy seed cards (resolved from _MEIPASS when frozen)
_bundled_policy_dir = BUNDLE_DIR / "vault" / "policy"
if not (_bundled_policy_dir / "seed_policies.json").exists():
    _alt_policy_dir = BUNDLE_DIR / "backend" / "policy"
    if (_alt_policy_dir / "seed_policies.json").exists():
        _bundled_policy_dir = _alt_policy_dir
POLICY_DIR = _bundled_policy_dir

DB_PATH = VAULT_DIR / "cv_copilot.db"
STORAGE_STATE_PATH = AUTH_DIR / "storage_state.json"
AUTH_TOKEN_PATH = AUTH_DIR / "auth_token.json"
CREDENTIALS_FILE_PATH = AUTH_DIR / "credentials.json"  # Legacy plaintext path (for migration/cleanup only)
SCHEMA_MAP_PATH = SCHEMA_DIR / "schema_map.json"
POLICY_SEED_PATH = POLICY_DIR / "seed_policies.json"


# ---------------------------------------------------------------------------
# Environment Parsing Helpers
# ---------------------------------------------------------------------------
def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _env_str_list(name: str, default: Optional[List[str]] = None) -> List[str]:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return list(default or [])
    return [item.strip() for item in raw.split(",") if item.strip()]


def _env_int_list(name: str, default: List[int]) -> List[int]:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return list(default)
    result: List[int] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            result.append(int(item))
        except ValueError:
            continue
    return result if result else list(default)


# ---------------------------------------------------------------------------
# Safety, Sandbox, Pilot & HAR Feature Flags
# ---------------------------------------------------------------------------
DEFAULT_SANDBOX_MODE: bool = _env_bool("SANDBOX_MODE", True)
DEFAULT_WRITE_DRY_RUN: bool = _env_bool("WRITE_DRY_RUN", True)
SANDBOX_ALLOWED_CV_IDS: List[str] = _env_str_list("SANDBOX_ALLOWED_CV_IDS", [])
LIVE_SYNC_ON_STARTUP: bool = _env_bool("LIVE_SYNC_ON_STARTUP", True)
AI_AUTO_QUEUE_ON_STARTUP: bool = _env_bool("AI_AUTO_QUEUE_ON_STARTUP", False)
PILOT_MODE: bool = _env_bool("PILOT_MODE", True)

# HAR Feature Flags (Production 1 safe defaults: Dry-Run / Operator Manual Queue)
ENABLE_LIVE_PHOTO_DELETE: bool = _env_bool("ENABLE_LIVE_PHOTO_DELETE", False)
ENABLE_LIVE_OIL_TAG_WRITE: bool = _env_bool("ENABLE_LIVE_OIL_TAG_WRITE", False)


# ---------------------------------------------------------------------------
# Target Platform URLs
# ---------------------------------------------------------------------------
BASE_URL: str = os.getenv("SITE_ADMIN_ORIGIN", "https://iranoiljob.com").rstrip("/")
API_BASE_URL: str = os.getenv("SITE_API_BASE_URL", "https://api.iranoiljob.com/api/fa").rstrip("/")
ADMIN_CV_URL_PATTERN: str = r"/admin/job-management/cv/(\d+)"
ADMIN_CV_PAGE_URL: str = f"{BASE_URL}/admin/job-management/cv"
ADMIN_LOGIN_URL: str = f"{BASE_URL}/admin/login"
SESSION_REAUTH_HOURS: int = _env_int("SESSION_REAUTH_HOURS", 168)  # 7 days (168h)


# ---------------------------------------------------------------------------
# Multi-Provider AI & Vision Configuration
# Supported providers: "local" | "antigravity_cli" | "openai_api"
# ---------------------------------------------------------------------------
DEFAULT_LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "local").strip().lower()
AI_TIMEOUT_SECONDS: int = _env_int("AI_TIMEOUT_SECONDS", 600)  # 10 minutes (600s) preserved
CONFIDENCE_THRESHOLD: float = _env_float("CONFIDENCE_THRESHOLD", 0.85)
AI_MAX_VISION_PAGES: int = _env_int("AI_MAX_VISION_PAGES", 6)

# 1. Local Model (LM Studio / Ollama) - supports Vision models (e.g. Gemma 4, Qwen-VL)
LM_STUDIO_BASE_URL: str = os.getenv("LM_STUDIO_BASE_URL", "http://127.0.0.1:1234/v1").rstrip("/")
OLLAMA_BASE_URL: str = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/")
DEFAULT_AI_MODEL: str = os.getenv("DEFAULT_AI_MODEL", "qwen3.5-4b")
FALLBACK_AI_MODEL: str = os.getenv("FALLBACK_AI_MODEL", "gemma-4-e4b-uncensored-hauhaucs-aggressive")

# 2. Antigravity CLI (subprocess)
ANTIGRAVITY_CLI_CMD: str = os.getenv("ANTIGRAVITY_CLI_CMD", "agy")

# 3. Standard OpenAI-Compatible / OpenRouter API
OPENAI_API_BASE_URL: str = os.getenv("OPENAI_API_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_API_MODEL: str = os.getenv("OPENAI_API_MODEL", "google/gemma-4-27b-it")


# ---------------------------------------------------------------------------
# Snapshot Lifecycle (90 Days) & Empty Profile TTL (45 Days)
# ---------------------------------------------------------------------------
SNAPSHOT_RETENTION_DAYS: int = _env_int("SNAPSHOT_RETENTION_DAYS", 90)
SNAPSHOT_CONFIRM_DELETE_DAYS: int = _env_int("SNAPSHOT_CONFIRM_DELETE_DAYS", 7)
SNAPSHOT_WARN_1_DAYS: int = _env_int("SNAPSHOT_WARN_1_DAYS", 14)
SNAPSHOT_WARN_2_DAYS: int = _env_int("SNAPSHOT_WARN_2_DAYS", 7)

_review_queue_raw = os.getenv("REVIEW_QUEUE_DIR", "vault/review_queue").strip()
REVIEW_QUEUE_DIR: Path = (
    Path(_review_queue_raw)
    if Path(_review_queue_raw).is_absolute()
    else (
        VAULT_DIR / "review_queue"
        if _review_queue_raw.replace("\\", "/").strip("/") == "vault/review_queue"
        else (APP_EXEC_DIR / _review_queue_raw)
    )
)

EMPTY_PROFILE_TTL_DAYS: int = _env_int("EMPTY_PROFILE_TTL_DAYS", 45)
EMPTY_PROFILE_NUDGE_DAYS: List[int] = _env_int_list("EMPTY_PROFILE_NUDGE_DAYS", [0, 7, 21, 38])


# ---------------------------------------------------------------------------
# Faraz SMS / IranPayamak REST API v1 & Support Phone
# ---------------------------------------------------------------------------
SMS_PROVIDER: str = os.getenv("SMS_PROVIDER", "faraz_iranpayamak").strip()
FARAZ_SMS_BASE_URL: str = os.getenv(
    "FARAZ_SMS_BASE_URL",
    os.getenv("SMS_BASE_URL", "https://api.iranpayamak.com/ws/v1"),
).rstrip("/")
FARAZ_SMS_API_KEY: str = os.getenv(
    "FARAZ_SMS_API_KEY",
    os.getenv("SMS_API_KEY", ""),
).strip()
FARAZ_SMS_LINE_NUMBER: str = os.getenv(
    "FARAZ_SMS_LINE_NUMBER",
    os.getenv("SMS_LINE_NUMBER", ""),
).strip()
SMS_DRY_RUN: bool = _env_bool("SMS_DRY_RUN", True)
FARAZ_SMS_PATTERN_AWAITING_ANSWER: str = os.getenv(
    "FARAZ_SMS_PATTERN_AWAITING_ANSWER",
    os.getenv("SMS_PATTERN_AWAITING_ANSWER", ""),
).strip()
FARAZ_SMS_PATTERN_WARN_14D: str = os.getenv(
    "FARAZ_SMS_PATTERN_WARN_14D",
    os.getenv("SMS_PATTERN_WARN_14D", ""),
).strip()
FARAZ_SMS_PATTERN_WARN_7D: str = os.getenv(
    "FARAZ_SMS_PATTERN_WARN_7D",
    os.getenv("SMS_PATTERN_WARN_7D", ""),
).strip()
SUPPORT_PHONE: str = os.getenv("SUPPORT_PHONE", "").strip()


# ---------------------------------------------------------------------------
# Windows Credential Manager Service Name
# ---------------------------------------------------------------------------
KEYRING_SERVICE_NAME: str = "IranOilJob_CVCopilot"


# ---------------------------------------------------------------------------
# Structured Settings & AI Runtime Resolution
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class AppSettings:
    site_api_base_url: str = API_BASE_URL
    site_admin_origin: str = BASE_URL
    sandbox_mode: bool = DEFAULT_SANDBOX_MODE
    write_dry_run: bool = DEFAULT_WRITE_DRY_RUN
    sandbox_allowed_cv_ids: List[str] = field(default_factory=lambda: list(SANDBOX_ALLOWED_CV_IDS))
    live_sync_on_startup: bool = LIVE_SYNC_ON_STARTUP
    pilot_mode: bool = PILOT_MODE

    enable_live_photo_delete: bool = ENABLE_LIVE_PHOTO_DELETE
    enable_live_oil_tag_write: bool = ENABLE_LIVE_OIL_TAG_WRITE

    llm_provider: str = DEFAULT_LLM_PROVIDER
    ai_timeout_seconds: int = AI_TIMEOUT_SECONDS
    confidence_threshold: float = CONFIDENCE_THRESHOLD
    ai_max_vision_pages: int = AI_MAX_VISION_PAGES
    lm_studio_base_url: str = LM_STUDIO_BASE_URL
    ollama_base_url: str = OLLAMA_BASE_URL
    default_ai_model: str = DEFAULT_AI_MODEL
    fallback_ai_model: str = FALLBACK_AI_MODEL
    antigravity_cli_cmd: str = ANTIGRAVITY_CLI_CMD
    openai_api_base_url: str = OPENAI_API_BASE_URL
    openai_api_key: str = OPENAI_API_KEY
    openai_api_model: str = OPENAI_API_MODEL

    snapshot_retention_days: int = SNAPSHOT_RETENTION_DAYS
    snapshot_confirm_delete_days: int = SNAPSHOT_CONFIRM_DELETE_DAYS
    snapshot_warn_1_days: int = SNAPSHOT_WARN_1_DAYS
    snapshot_warn_2_days: int = SNAPSHOT_WARN_2_DAYS
    review_queue_dir: Path = REVIEW_QUEUE_DIR
    empty_profile_ttl_days: int = EMPTY_PROFILE_TTL_DAYS
    empty_profile_nudge_days: List[int] = field(default_factory=lambda: list(EMPTY_PROFILE_NUDGE_DAYS))

    sms_provider: str = SMS_PROVIDER
    faraz_sms_base_url: str = FARAZ_SMS_BASE_URL
    faraz_sms_api_key: str = FARAZ_SMS_API_KEY
    faraz_sms_line_number: str = FARAZ_SMS_LINE_NUMBER
    sms_dry_run: bool = SMS_DRY_RUN
    faraz_sms_pattern_awaiting_answer: str = FARAZ_SMS_PATTERN_AWAITING_ANSWER
    faraz_sms_pattern_warn_14d: str = FARAZ_SMS_PATTERN_WARN_14D
    faraz_sms_pattern_warn_7d: str = FARAZ_SMS_PATTERN_WARN_7D
    support_phone: str = SUPPORT_PHONE


settings = AppSettings()


@dataclass(frozen=True)
class AiRuntimeConfig:
    provider: str
    endpoint: str
    model: str
    api_key: str
    timeout_seconds: int
    max_vision_pages: int
    confidence_threshold: float
    antigravity_cli_cmd: str


def _is_local_url(url: str) -> bool:
    low = (url or "").strip().lower()
    return low.startswith("http://127.0.0.1") or low.startswith("http://localhost")


def resolve_ai_runtime_config(
    db_config: Optional[Dict[str, Any]] = None,
    vault_api_key: Optional[str] = None,
) -> AiRuntimeConfig:
    """
    Deterministic configuration precedence (Audit Bug #10 fix):
      1. Active DB configuration (when non-empty and compatible with selected provider)
      2. Environment variables (`.env`)
      3. Safe defaults

    Prevents a local LM Studio DB endpoint from overriding `openai_api` or `antigravity_cli`.
    """
    cfg = db_config or {}

    provider = str(cfg.get("llm_provider") or DEFAULT_LLM_PROVIDER or "local").strip().lower()
    if provider not in {"local", "antigravity_cli", "openai_api"}:
        provider = "local"

    # Timeout precedence: DB > .env > 600s default
    raw_timeout = cfg.get("ai_timeout_seconds") or cfg.get("timeout_seconds")
    try:
        timeout_seconds = int(raw_timeout) if raw_timeout is not None and int(raw_timeout) > 0 else AI_TIMEOUT_SECONDS
    except (TypeError, ValueError):
        timeout_seconds = AI_TIMEOUT_SECONDS

    raw_threshold = cfg.get("confidence_threshold")
    try:
        confidence_threshold = (
            float(raw_threshold)
            if raw_threshold is not None and 0.0 < float(raw_threshold) <= 1.0
            else CONFIDENCE_THRESHOLD
        )
    except (TypeError, ValueError):
        confidence_threshold = CONFIDENCE_THRESHOLD

    raw_max_pages = cfg.get("ai_max_vision_pages")
    try:
        max_vision_pages = (
            int(raw_max_pages)
            if raw_max_pages is not None and int(raw_max_pages) > 0
            else AI_MAX_VISION_PAGES
        )
    except (TypeError, ValueError):
        max_vision_pages = AI_MAX_VISION_PAGES

    if provider == "openai_api":
        db_ep = str(cfg.get("openai_api_base_url") or cfg.get("ai_endpoint") or "").strip()
        # Never let a stale local LM Studio URL clobber cloud OpenAI-compatible endpoint
        if db_ep and not _is_local_url(db_ep):
            endpoint = db_ep.rstrip("/")
        else:
            endpoint = OPENAI_API_BASE_URL
        model = str(cfg.get("openai_api_model") or cfg.get("ai_model") or OPENAI_API_MODEL).strip()
        api_key = str(vault_api_key or OPENAI_API_KEY or cfg.get("openai_api_key") or "").strip()
    elif provider == "antigravity_cli":
        endpoint = ""
        model = str(cfg.get("antigravity_model") or cfg.get("ai_model") or "antigravity_cli").strip()
        api_key = str(vault_api_key or OPENAI_API_KEY or "").strip()
    else:
        db_ep = str(cfg.get("lm_studio_base_url") or cfg.get("ai_endpoint") or "").strip()
        endpoint = (db_ep or LM_STUDIO_BASE_URL).rstrip("/")
        model = str(cfg.get("ai_model") or DEFAULT_AI_MODEL).strip()
        api_key = str(vault_api_key or cfg.get("local_api_key") or "lm-studio").strip()

    cli_cmd = str(cfg.get("antigravity_cli_cmd") or ANTIGRAVITY_CLI_CMD).strip()

    return AiRuntimeConfig(
        provider=provider,
        endpoint=endpoint,
        model=model,
        api_key=api_key,
        timeout_seconds=timeout_seconds,
        max_vision_pages=max_vision_pages,
        confidence_threshold=confidence_threshold,
        antigravity_cli_cmd=cli_cmd,
    )
