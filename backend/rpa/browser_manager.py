import os
from typing import Optional
from playwright.sync_api import sync_playwright, Browser, BrowserContext, Page
from backend.config import STORAGE_STATE_PATH, ADMIN_LOGIN_URL, BASE_URL

class BrowserManager:
    """
    Manages Playwright browser lifecycle and persistent session storage.
    """
    @staticmethod
    def has_session() -> bool:
        return os.path.exists(STORAGE_STATE_PATH) and os.path.getsize(STORAGE_STATE_PATH) > 10

    @staticmethod
    def get_browser_and_context(playwright, headless: bool = False, use_session: bool = True) -> tuple[Browser, BrowserContext]:
        browser = playwright.chromium.launch(channel="msedge", headless=headless, slow_mo=300)
        
        storage_state = str(STORAGE_STATE_PATH) if (use_session and BrowserManager.has_session()) else None
        
        context = browser.new_context(
            viewport={"width": 1400, "height": 900},
            storage_state=storage_state
        )
        return browser, context

    @staticmethod
    def save_session(context: BrowserContext) -> None:
        os.makedirs(os.path.dirname(STORAGE_STATE_PATH), exist_ok=True)
        context.storage_state(path=str(STORAGE_STATE_PATH))

    @staticmethod
    def check_is_logged_in(page: Page) -> bool:
        """
        Navigates to admin area to verify if session cookies are active.
        """
        try:
            page.goto(f"{BASE_URL}/admin/job-management/cv", wait_until="domcontentloaded", timeout=15000)
            page.wait_for_timeout(2000)
            url = page.url.lower()
            return "login" not in url and "auth" not in url
        except Exception:
            return False

    @staticmethod
    def login_admin(page: Page, username: str, password: str) -> bool:
        """
        Executes interactive admin login and persists the storage state and access token.
        """
        from backend.config import AUTH_TOKEN_PATH
        import json

        token_holder = {}
        def capture_token(res):
            if "login" in res.url:
                try:
                    data = res.json()
                    if "token" in data and "accessToken" in data["token"]:
                        token_holder["token"] = data["token"]["accessToken"]
                except Exception:
                    pass

        page.on("response", capture_token)

        page.goto(ADMIN_LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2000)

        # Fill credentials
        page.fill('input[type="text"], input[placeholder*="کاربری"], input[name="username"]', username)
        page.fill('input[type="password"]', password)
        page.wait_for_timeout(500)

        # Click submit button
        page.click('button[type="submit"]')
        page.wait_for_timeout(4000)

        # Check if redirected away from login
        current_url = page.url.lower()
        if "login" not in current_url:
            BrowserManager.save_session(page.context)
            if "token" in token_holder:
                AUTH_TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
                with open(AUTH_TOKEN_PATH, "w", encoding="utf-8") as f:
                    json.dump(token_holder, f)
            return True
        return False
