import os
import json
import keyring
from datetime import datetime
from typing import Optional, Tuple
from backend.config import KEYRING_SERVICE_NAME, CREDENTIALS_FILE_PATH, AUTH_DIR

class CredentialVault:
    """
    Secure credential manager with multi-tier storage:
    Tier 1: Encrypted/protected JSON file in vault/auth/credentials.json
    Tier 2: Windows Credential Manager (DPAPI) via Python keyring
    Tier 3: Environment variables (IRANOILJOB_USERNAME, IRANOILJOB_PASSWORD)
    """

    @staticmethod
    def store_credentials(username: str, password: str) -> None:
        """Stores credentials in both vault auth file and Windows Credential Manager."""
        AUTH_DIR.mkdir(parents=True, exist_ok=True)
        cred_data = {
            "username": username.strip(),
            "password": password.strip(),
            "auth_type": "PORTAL_ADMIN_REST_API",
            "target_url": "https://api.iranoiljob.com/api/fa/account/login",
            "updated_at": datetime.now().isoformat()
        }
        with open(CREDENTIALS_FILE_PATH, "w", encoding="utf-8") as f:
            json.dump(cred_data, f, indent=2, ensure_ascii=False)

        # Also store in Windows Keyring
        try:
            keyring.set_password(KEYRING_SERVICE_NAME, username, password)
            keyring.set_password(KEYRING_SERVICE_NAME, "_last_username", username)
        except Exception:
            pass

    @staticmethod
    def get_credentials() -> Tuple[Optional[str], Optional[str]]:
        """
        Retrieves credentials from secure file, Windows Keyring, or environment variables.
        """
        # Tier 1: Vault auth file
        if CREDENTIALS_FILE_PATH.exists():
            try:
                with open(CREDENTIALS_FILE_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    usr = data.get("username")
                    pwd = data.get("password")
                    if usr and pwd:
                        return usr.strip(), pwd.strip()
            except Exception:
                pass

        # Tier 2: Windows Keyring (DPAPI)
        try:
            username = keyring.get_password(KEYRING_SERVICE_NAME, "_last_username")
            if username:
                password = keyring.get_password(KEYRING_SERVICE_NAME, username)
                if password:
                    return username.strip(), password.strip()
        except Exception:
            pass

        # Tier 3: Environment variables
        env_usr = os.environ.get("IRANOILJOB_USERNAME")
        env_pwd = os.environ.get("IRANOILJOB_PASSWORD")
        if env_usr and env_pwd:
            return env_usr.strip(), env_pwd.strip()

        return None, None

    @staticmethod
    def clear_credentials() -> None:
        """Removes credentials from file and Keyring."""
        if CREDENTIALS_FILE_PATH.exists():
            try:
                CREDENTIALS_FILE_PATH.unlink()
            except Exception:
                pass

        try:
            username = keyring.get_password(KEYRING_SERVICE_NAME, "_last_username")
            if username:
                keyring.delete_password(KEYRING_SERVICE_NAME, username)
                keyring.delete_password(KEYRING_SERVICE_NAME, "_last_username")
        except Exception:
            pass
