import os
from pathlib import Path
from typing import List

# Base Paths
ROOT_DIR = Path(__file__).resolve().parent.parent
VAULT_DIR = ROOT_DIR / "vault"
AUTH_DIR = VAULT_DIR / "auth"
BACKUP_DIR = VAULT_DIR / "backups"
PDFS_DIR = VAULT_DIR / "pdfs"
SYNTHETIC_DIR = VAULT_DIR / "synthetic_test_data"
SCHEMA_DIR = VAULT_DIR / "schema"

DB_PATH = VAULT_DIR / "cv_copilot.db"
STORAGE_STATE_PATH = AUTH_DIR / "storage_state.json"
AUTH_TOKEN_PATH = AUTH_DIR / "auth_token.json"
CREDENTIALS_FILE_PATH = AUTH_DIR / "credentials.json"
SCHEMA_MAP_PATH = SCHEMA_DIR / "schema_map.json"

# Safety and Sandbox Defaults
DEFAULT_SANDBOX_MODE: bool = True
DEFAULT_WRITE_DRY_RUN: bool = True

# Target Platform URLs
BASE_URL = "https://iranoiljob.com"
API_BASE_URL = "https://api.iranoiljob.com/api/fa"
ADMIN_CV_URL_PATTERN = r"/admin/job-management/cv/(\d+)"
ADMIN_CV_PAGE_URL = "https://iranoiljob.com/admin/job-management/cv"
ADMIN_LOGIN_URL = "https://iranoiljob.com/admin/login"

# LM Studio & Multi-Provider AI Config
# Supported providers: "local" (LM Studio / Ollama), "antigravity_cli" (subprocess), "openai_api" (OpenAI / OpenRouter)
DEFAULT_LLM_PROVIDER = os.getenv("LLM_PROVIDER", "local")
AI_TIMEOUT_SECONDS = int(os.getenv("AI_TIMEOUT_SECONDS", "600"))  # 10 minutes (600s)

# 1. Local Model (LM Studio / Ollama) - supports Vision models (e.g. Gemma 4 <3GB, Qwen-VL)
LM_STUDIO_BASE_URL = os.getenv("LM_STUDIO_BASE_URL", "http://127.0.0.1:1234/v1")
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
DEFAULT_AI_MODEL = os.getenv("DEFAULT_AI_MODEL", "qwen3.5-4b")
FALLBACK_AI_MODEL = os.getenv("FALLBACK_AI_MODEL", "gemma-4-e4b-uncensored-hauhaucs-aggressive")

# 2. Antigravity CLI (subprocess)
ANTIGRAVITY_CLI_CMD = os.getenv("ANTIGRAVITY_CLI_CMD", "agy")

# 3. Standard OpenAI-Compatible / OpenRouter API
OPENAI_API_BASE_URL = os.getenv("OPENAI_API_BASE_URL", "https://openrouter.ai/api/v1")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_API_MODEL = os.getenv("OPENAI_API_MODEL", "google/gemma-4-27b-it")

# Windows Credential Service Name
KEYRING_SERVICE_NAME = "IranOilJob_CVCopilot"
