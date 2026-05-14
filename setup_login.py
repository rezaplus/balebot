#!/usr/bin/env python3
"""
One-time login helper.
Run this ONCE on a machine with a display (or via VNC/X11)
to log into Bale and save the session.

After running this, the session is saved in ./session/
and monitor.py will use it automatically (no login needed again).
"""

import asyncio
import sys
from pathlib import Path

SESSION_DIR = Path(__file__).parent / "session"


async def main():
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        print("ERROR: Playwright not installed.")
        print("Run: pip install playwright && playwright install chromium")
        sys.exit(1)

    SESSION_DIR.mkdir(exist_ok=True)

    print("=" * 60)
    print("BALE LOGIN HELPER")
    print("=" * 60)
    print("A browser window will open.")
    print("Log in to Bale (QR code or phone number).")
    print("Once you see your chats, press ENTER here to save and exit.")
    print("=" * 60)

    async with async_playwright() as p:
        browser = await p.chromium.launch_persistent_context(
            user_data_dir=str(SESSION_DIR),
            headless=False,  # Visible browser via Xvfb/noVNC
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--disable-blink-features=AutomationControlled",
                "--password-store=basic",  # Disable OS keychain so session transfers between containers
                "--user-agent=Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            ],
            viewport={"width": 1280, "height": 900},
        )

        page = browser.pages[0] if browser.pages else await browser.new_page()
        await page.goto("https://web.bale.ai/", wait_until="domcontentloaded")

        print("\nBrowser opened on virtual display.")
        print("View it at: http://<your-vps-ip>:6080")
        print("Waiting for you to log in (up to 5 minutes)...")

        # Auto-detect login: wait for LoginFC component to disappear
        logged_in = False
        for attempt in range(60):  # 60 x 5s = 5 minutes
            try:
                # Dismiss the "Install Bale" PWA overlay if it appears
                install_guide = await page.query_selector('[data-sentry-component="InstallGuide"] button')
                if install_guide:
                    await install_guide.click()
                    await asyncio.sleep(1)
                    continue

                # LoginFC present = still on login page (not yet logged in)
                login_el = await page.query_selector('[data-sentry-component="LoginFC"]')
                if login_el is not None:
                    print(f"  Waiting for login... ({attempt + 1}/60)")
                    await asyncio.sleep(5)
                    continue

                # No spinner and no LoginFC = logged in
                spinner = await page.query_selector('.oval_container')
                if spinner is None and login_el is None:
                    # Make sure page actually loaded (not blank)
                    body_text = await page.evaluate('() => document.body.innerText.trim()')
                    if body_text:
                        logged_in = True
                        break
            except Exception:
                pass
            print(f"  Waiting for login... ({attempt + 1}/60)")
            await asyncio.sleep(5)

        if logged_in:
            print("✅ Login detected! Saving session...")
        else:
            print("⚠️  Timeout reached. Saving current session state...")

        await browser.close()

    print("\n✅ Session saved to ./session/")
    print("You can now run: python monitor.py")
    print("(The session works headlessly on your VPS)")


if __name__ == "__main__":
    asyncio.run(main())
