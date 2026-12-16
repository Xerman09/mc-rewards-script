"""Persistent Playwright browser context factory with Edge Desktop & Mobile fingerprints."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from playwright.sync_api import BrowserContext, Page, sync_playwright

logger = logging.getLogger(__name__)

EDGE_DESKTOP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)

EDGE_MOBILE_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Mobile Safari/537.36 EdgA/131.0.2903.87"
)

DESKTOP_VIEWPORT = {"width": 1366, "height": 768}
MOBILE_VIEWPORT = {"width": 412, "height": 915}

REWARDS_HOME_URL = "https://rewards.bing.com/dashboard"

STEALTH_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', {
    get: () => undefined
});
"""


def resolve_profile_dir(profile_dir: str | Path) -> Path:
    """Resolve and ensure the persistent Chromium profile directory exists."""
    path = Path(profile_dir).expanduser().resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def open_browser_context(
    profile_dir: str | Path = "./ms_profile",
    *,
    headless: bool = True,
    mobile: bool = False,
) -> Iterator[BrowserContext]:
    """Launch a persistent Chromium context configured as Edge Desktop or Edge Mobile.

    Because Chromium locks its user-data directory to one process at a time,
    desktop and mobile sessions should be opened sequentially using this
    context manager so they share the same authenticated cookies/profile.
    """
    resolved_dir = resolve_profile_dir(profile_dir)
    mode_label = "Edge Mobile" if mobile else "Edge Desktop"
    logger.info(
        "Launching %s browser context (headless=%s, profile=%s)",
        mode_label,
        headless,
        resolved_dir,
    )

    launch_kwargs: dict = {
        "user_data_dir": str(resolved_dir),
        "headless": headless,
        "user_agent": EDGE_MOBILE_USER_AGENT if mobile else EDGE_DESKTOP_USER_AGENT,
        "viewport": MOBILE_VIEWPORT if mobile else DESKTOP_VIEWPORT,
        "locale": "en-PH",
        "timezone_id": "Asia/Manila",
        "args": [
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
        ],
    }

    if mobile:
        launch_kwargs["is_mobile"] = True
        launch_kwargs["has_touch"] = True
        launch_kwargs["device_scale_factor"] = 2.625

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(**launch_kwargs)
        try:
            context.add_init_script(STEALTH_INIT_SCRIPT)
            context.set_default_timeout(20000)
            yield context
        finally:
            try:
                context.close()
            except Exception as exc:  # pragma: no cover - defensive cleanup
                logger.debug("Error closing browser context: %s", exc)


def get_or_create_page(context: BrowserContext) -> Page:
    """Return the first open page in the context or create a new one."""
    if context.pages:
        return context.pages[0]
    return context.new_page()


def _wait_for_signal_file(context: BrowserContext, signal_file: Path, timeout_sec: int = 1800) -> None:
    """Block until the GUI creates `signal_file`, the user closes the browser, or timeout."""
    import time

    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if signal_file.exists():
            break
        if not context.pages:
            logger.info("Login browser window was closed.")
            break
        time.sleep(0.5)
    try:
        signal_file.unlink(missing_ok=True)
    except Exception:
        pass


def run_login_flow(
    profile_dir: str | Path = "./ms_profile",
    signal_file: str | Path | None = None,
) -> None:
    """Open a visible browser window for manual Microsoft account sign-in (2FA/Passkeys).

    If `signal_file` is given (GUI mode), waits for that file to appear instead of Enter.
    """
    logger.info("Starting interactive login mode.")
    signal_path = Path(signal_file) if signal_file else None
    if signal_path:
        signal_path.parent.mkdir(parents=True, exist_ok=True)
        signal_path.unlink(missing_ok=True)

    with open_browser_context(profile_dir=profile_dir, headless=False, mobile=False) as context:
        page = get_or_create_page(context)
        page.goto(REWARDS_HOME_URL, wait_until="domcontentloaded")
        if signal_path:
            logger.info("Sign in in the browser window, then click \"I'm signed in\" in the GUI.")
            _wait_for_signal_file(context, signal_path)
            if not context.pages:
                return
            page = context.pages[0]
        else:
            print("\n" + "=" * 68)
            print("Microsoft Rewards Interactive Login")
            print("1. Complete sign-in (including 2FA / Passkeys) in the browser window.")
            print("2. Click 'Yes' when asked 'Stay signed in?' so the session persists.")
            print("3. Wait until your Microsoft Rewards dashboard is visible.")
            print("4. Return here and press [Enter] to save the session and exit.")
            print("=" * 68)
            input()
        # Sync Bing SSO cookies before closing the persistent context
        try:
            page.goto("https://www.bing.com/", wait_until="domcontentloaded", timeout=15000)
            page.wait_for_timeout(1500)
        except Exception:
            pass
        logger.info("Login session saved to %s", resolve_profile_dir(profile_dir))
