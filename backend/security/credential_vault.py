"""
Secure credential & secret vault for IranOilJob CV Copilot v2.1 (Production 1).

Fixes Audit Bug #14:
- Eliminates ALL plaintext storage of admin passwords, JWT tokens, and API keys
  in `vault/auth/credentials.json` or SQLite `SystemConfig`.
- Tier 1: OS Keyring (Windows Credential Manager / DPAPI via `keyring`).
- Tier 2: Encrypted Fernet fallback (`cryptography.fernet`) with machine-local key
  stored outside the repository (`~/.iranoiljob_copilot/.vault.key`).
- Tier 3: Environment variables (read-only fallback for CI / headless setups).
- Automatic safe migration & deletion of any legacy plaintext `vault/auth/credentials.json`.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Tuple

try:
    import keyring
except ImportError:  # pragma: no cover
    keyring = None

try:
    from cryptography.fernet import Fernet
except ImportError:  # pragma: no cover
    Fernet = None

from backend.config import AUTH_DIR, CREDENTIALS_FILE_PATH, KEYRING_SERVICE_NAME

ENCRYPTED_SECRETS_FILE: Path = AUTH_DIR / "secrets.enc"
LOCAL_KEY_DIR: Path = Path.home() / ".iranoiljob_copilot"
LOCAL_KEY_FILE: Path = LOCAL_KEY_DIR / ".vault.key"


class CredentialVault:
    """
    Zero-plaintext secret manager supporting:
    - Portal admin username/password (`store_credentials`, `get_credentials`, `clear_credentials`)
    - Generic named secrets (`save_secret`, `get_secret`, `delete_secret`) for:
      `jwt_token`, `openai_api_key`, `faraz_sms_api_key`, etc.
    """

    # ------------------------------------------------------------------
    # Internal Encrypted Fallback (Used only if OS Keyring fails)
    # ------------------------------------------------------------------
    @staticmethod
    def _get_fernet() -> Optional["Fernet"]:
        if Fernet is None:
            return None
        LOCAL_KEY_DIR.mkdir(parents=True, exist_ok=True)
        if LOCAL_KEY_FILE.exists():
            key_bytes = LOCAL_KEY_FILE.read_bytes().strip()
        else:
            key_bytes = Fernet.generate_key()
            LOCAL_KEY_FILE.write_bytes(key_bytes)
            try:
                os.chmod(LOCAL_KEY_FILE, 0o600)
            except OSError:
                pass
        return Fernet(key_bytes)

    @classmethod
    def _load_encrypted_store(cls) -> Dict[str, str]:
        if not ENCRYPTED_SECRETS_FILE.exists():
            return {}
        fernet = cls._get_fernet()
        if fernet is None:
            return {}
        try:
            raw = ENCRYPTED_SECRETS_FILE.read_bytes()
            decrypted = fernet.decrypt(raw).decode("utf-8")
            data = json.loads(decrypted)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    @classmethod
    def _save_encrypted_store(cls, store: Dict[str, str]) -> bool:
        fernet = cls._get_fernet()
        if fernet is None:
            return False
        AUTH_DIR.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(store, ensure_ascii=False).encode("utf-8")
        encrypted = fernet.encrypt(payload)
        ENCRYPTED_SECRETS_FILE.write_bytes(encrypted)
        try:
            os.chmod(ENCRYPTED_SECRETS_FILE, 0o600)
        except OSError:
            pass
        return True

    # ------------------------------------------------------------------
    # Generic Secret API (AI API Keys, SMS API Key, JWT Token, etc.)
    # ------------------------------------------------------------------
    @classmethod
    def save_secret(cls, key: str, value: str, service: str = KEYRING_SERVICE_NAME) -> bool:
        """Stores a secret securely in OS Keyring, falling back to Fernet-encrypted store."""
        clean_key = key.strip()
        clean_val = value.strip()
        if not clean_key:
            return False

        stored_in_keyring = False
        if keyring is not None:
            try:
                keyring.set_password(service, clean_key, clean_val)
                stored_in_keyring = True
            except Exception:
                stored_in_keyring = False

        if not stored_in_keyring:
            store = cls._load_encrypted_store()
            store[f"{service}::{clean_key}"] = clean_val
            return cls._save_encrypted_store(store)

        return True

    @classmethod
    def get_secret(
        cls,
        key: str,
        service: str = KEYRING_SERVICE_NAME,
        env_fallback: Optional[str] = None,
    ) -> Optional[str]:
        """Retrieves a secret from OS Keyring -> encrypted fallback -> optional env var."""
        clean_key = key.strip()
        if not clean_key:
            return None

        if keyring is not None:
            try:
                val = keyring.get_password(service, clean_key)
                if val:
                    return val.strip()
            except Exception:
                pass

        store = cls._load_encrypted_store()
        enc_val = store.get(f"{service}::{clean_key}")
        if enc_val:
            return enc_val.strip()

        if env_fallback:
            env_val = os.getenv(env_fallback)
            if env_val and env_val.strip():
                return env_val.strip()

        return None

    @classmethod
    def delete_secret(cls, key: str, service: str = KEYRING_SERVICE_NAME) -> None:
        """Deletes a secret from both OS Keyring and encrypted fallback."""
        clean_key = key.strip()
        if not clean_key:
            return

        if keyring is not None:
            try:
                keyring.delete_password(service, clean_key)
            except Exception:
                pass

        store = cls._load_encrypted_store()
        composite = f"{service}::{clean_key}"
        if composite in store:
            store.pop(composite, None)
            cls._save_encrypted_store(store)

    # ------------------------------------------------------------------
    # Legacy Plaintext Migration (Audit Bug #14 Cleanup)
    # ------------------------------------------------------------------
    @classmethod
    def migrate_legacy_plaintext_credentials(cls) -> bool:
        """
        If legacy plaintext `vault/auth/credentials.json` exists, migrates its
        username/password into secure storage and deletes the plaintext file.
        Returns True if migration occurred.
        """
        if not CREDENTIALS_FILE_PATH.exists():
            return False

        migrated = False
        try:
            with open(CREDENTIALS_FILE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            usr = (data.get("username") or "").strip()
            pwd = (data.get("password") or "").strip()
            if usr and pwd:
                cls.store_credentials(usr, pwd)
                migrated = True
        except Exception:
            pass
        finally:
            try:
                CREDENTIALS_FILE_PATH.unlink(missing_ok=True)
            except Exception:
                pass

        return migrated

    # ------------------------------------------------------------------
    # Backward-Compatible Admin Portal Credential Methods
    # ------------------------------------------------------------------
    @classmethod
    def store_credentials(cls, username: str, password: str) -> None:
        """Stores portal admin credentials securely (never writes plaintext JSON)."""
        clean_usr = username.strip()
        clean_pwd = password.strip()
        cls.save_secret("_last_username", clean_usr)
        cls.save_secret(f"admin_pwd::{clean_usr}", clean_pwd)
        cls.save_secret("_credentials_updated_at", datetime.now().isoformat())

        # Ensure legacy plaintext file is removed if still present
        if CREDENTIALS_FILE_PATH.exists():
            try:
                CREDENTIALS_FILE_PATH.unlink(missing_ok=True)
            except Exception:
                pass

    @classmethod
    def get_credentials(cls) -> Tuple[Optional[str], Optional[str]]:
        """Retrieves portal admin credentials (auto-migrating legacy plaintext if found)."""
        if CREDENTIALS_FILE_PATH.exists():
            cls.migrate_legacy_plaintext_credentials()

        username = cls.get_secret("_last_username")
        if username:
            password = cls.get_secret(f"admin_pwd::{username}") or cls.get_secret(username)
            if password:
                return username, password

        env_usr = os.environ.get("IRANOILJOB_USERNAME")
        env_pwd = os.environ.get("IRANOILJOB_PASSWORD")
        if env_usr and env_pwd:
            return env_usr.strip(), env_pwd.strip()

        return None, None

    @classmethod
    def clear_credentials(cls) -> None:
        """Removes stored portal admin credentials and any legacy plaintext file."""
        if CREDENTIALS_FILE_PATH.exists():
            try:
                CREDENTIALS_FILE_PATH.unlink(missing_ok=True)
            except Exception:
                pass

        username = cls.get_secret("_last_username")
        if username:
            cls.delete_secret(f"admin_pwd::{username}")
            cls.delete_secret(username)
        cls.delete_secret("_last_username")
        cls.delete_secret("_credentials_updated_at")
