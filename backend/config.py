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

# LM Studio & AI Config
LM_STUDIO_BASE_URL = "http://127.0.0.1:1234/v1"
DEFAULT_AI_MODEL = "qwen3.5-4b"
FALLBACK_AI_MODEL = "gemma-4-e4b-uncensored-hauhaucs-aggressive"

# Windows Credential Service Name
KEYRING_SERVICE_NAME = "IranOilJob_CVCopilot"
