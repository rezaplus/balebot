#!/usr/bin/env python3
"""
Bale Web Monitor
Keeps web.bale.ai open in a headless browser and sends
Telegram notifications when new messages arrive.
"""

import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from datetime import datetime

import httpx
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout

# ── Config ────────────────────────────────────────────────────────────────────
CONFIG_FILE = Path(__file__).parent / "config.json"
SESSION_DIR = Path(__file__).parent / "session"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(Path(__file__).parent / "monitor.log"),
    ],
)
log = logging.getLogger(__name__)


def load_config() -> dict:
    if not CONFIG_FILE.exists():
        log.error(f"Config file not found: {CONFIG_FILE}")
        log.error("Please copy config.example.json to config.json and fill in your values.")
        sys.exit(1)
    with open(CONFIG_FILE) as f:
        return json.load(f)


# ── Telegram ──────────────────────────────────────────────────────────────────
async def send_telegram(bot_token: str, chat_id: str, text: str) -> bool:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_notification": False,
    }
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(url, json=payload)
            if r.status_code == 200:
                return True
            else:
                log.error(f"Telegram API error: {r.text}")
                return False
    except Exception as e:
        log.error(f"Failed to send Telegram message: {e}")
        return False


async def register_telegram_commands(bot_token: str) -> None:
    """Register bot commands with Telegram so they appear in the / menu."""
    url = f"https://api.telegram.org/bot{bot_token}/setMyCommands"
    commands = [
        {"command": "chats",   "description": "Show the last 5 Bale chats"},
        {"command": "refresh", "description": "Reload the Bale web page"},
        {"command": "help",    "description": "Show available commands"},
    ]
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(url, json={"commands": commands})
            if r.status_code == 200:
                log.info("Telegram bot commands registered")
            else:
                log.warning(f"Failed to register Telegram commands: {r.text}")
    except Exception as e:
        log.warning(f"Could not register Telegram commands: {e}")


# ── Bale Monitor ──────────────────────────────────────────────────────────────
class BaleMonitor:
    def __init__(self, config: dict):
        self.config = config
        self.bot_token = config["telegram_bot_token"]
        self.chat_id = config["telegram_chat_id"]
        self.check_interval = config.get("check_interval_seconds", 5)
        self.seen_messages: set = set()
        self.is_first_run = True
        self.page = None
        self.last_update_id = 0
        self.active_call_caller: str | None = None  # Track active incoming call
        self.last_login_alert = None  # Track last alert time
        self.last_connection_alert = None  # Track last connection alert time
        self.was_connected = True  # Track previous connection state

    async def notify(self, sender: str, preview: str, count: int = 0, chat_name: str = ""):
        now = datetime.now().strftime("%H:%M")
        chat_part = f" in <b>{chat_name}</b>" if chat_name else ""
        count_part = f" ({count} unread)" if count > 0 else ""
        text = (
            f"📨 <b>New Bale Message</b>{chat_part}\n"
            f"👤 <b>{sender}</b>{count_part} · {now}\n"
            f"💬 {preview}"
        )
        ok = await send_telegram(self.bot_token, self.chat_id, text)
        if ok:
            log.info(f"Notified: {sender} → {preview[:50]}")

    async def get_last_5_chats(self):
        """Return the 5 most recent chats from the Bale sidebar with read/unread status."""
        if not self.page:
            return []
        
        try:
            chats = await self.page.evaluate("""
                () => {
                    const results = [];
                    const rows = Array.from(document.querySelectorAll('.qHFpb6')).slice(0, 5);
                    
                    rows.forEach(function(row) {
                        // Name is in .oUKPfP
                        const nameEl = row.querySelector('.oUKPfP');
                        const name = nameEl ? nameEl.textContent.trim() : 'Unknown';
                        
                        // Preview is the title attribute of .aqFHpt (full text, no truncation)
                        const previewEl = row.querySelector('.aqFHpt');
                        const preview = previewEl ? (previewEl.getAttribute('title') || '').trim() : '';
                        
                        // Unread count badge: aria-label="count-badge-text"
                        const badgeEl = row.querySelector('[aria-label="count-badge-text"]');
                        const unread = badgeEl ? (parseInt(badgeEl.textContent.trim()) || 0) : 0;
                        
                        results.push({ name: name, preview: preview.substring(0, 200), unread: unread });
                    });
                    
                    return results;
                }
            """)
            return chats
        except Exception as e:
            log.error(f"Failed to extract chat list: {e}")
            return []

    async def check_login_status(self):
        """Check if user is logged into Bale."""
        if not self.page:
            return False
        
        try:
            # If LoginFC component is present, we're on the login page (not logged in)
            login_el = await self.page.query_selector('[data-sentry-component="LoginFC"]')
            if login_el:
                return False
            # If page is still loading (only spinner present), treat as unknown → don't alert
            spinner = await self.page.query_selector('.oval_container')
            if spinner:
                return True  # Still loading — suppress false alerts
            # App is loaded and no login page → logged in
            return True
        except Exception as e:
            log.error(f"Failed to check login status: {e}")
            return False

    async def check_connection_status(self):
        """Check Bale's connection status indicator."""
        if not self.page:
            return None  # Unknown
        
        try:
            is_connected = await self.page.evaluate("""
                () => {
                    // Look for connection status indicators in Bale web
                    
                    // Method 1: Check for "online" or "offline" status classes
                    const statusElements = document.querySelectorAll(
                        '[class*="online"], [class*="offline"], [class*="connection"], [class*="status"]'
                    );
                    
                    for (let el of statusElements) {
                        const text = el.textContent.toLowerCase();
                        const className = el.className.toLowerCase();
                        
                        if (className.includes('offline') || text.includes('offline')) {
                            return false;  // Offline
                        }
                        if (className.includes('online') || text.includes('online')) {
                            return true;  // Online
                        }
                    }
                    
                    // Method 2: Check for loading spinners (indicates connection issues)
                    const spinners = document.querySelectorAll(
                        '[class*="loading"], [class*="spinner"], [class*="skeleton"]'
                    );
                    
                    if (spinners.length > 5) {
                        return false;  // Too many loaders = connection issues
                    }
                    
                    // Method 3: Check if API is responding (network activity)
                    const apiErrors = document.querySelectorAll(
                        '[class*="error"], [class*="failed"], [class*="disconnect"]'
                    );
                    
                    if (apiErrors.length > 0) {
                        const errorText = Array.from(apiErrors)
                            .map(el => el.textContent.toLowerCase())
                            .join(' ');
                        
                        if (errorText.includes('offline') || 
                            errorText.includes('connection') ||
                            errorText.includes('disconnect')) {
                            return false;
                        }
                    }
                    
                    // If no indicators found, assume connected
                    return true;
                }
            """)
            return is_connected
        except Exception as e:
            log.error(f"Failed to check connection status: {e}")
            return None

    async def ensure_chat_is_open(self):
        """Ensure a chat window is open by clicking on the first available chat."""
        if not self.page:
            return False
        
        try:
            # Check if a chat is already open (MessagesListFC is visible)
            msgs_list = await self.page.query_selector('[data-sentry-component="MessagesListFC"]')
            if msgs_list:
                log.info("Chat already open")
                return True
            
            # Click first chat item (.qHFpb6 is Bale's chat row element)
            chat_item = await self.page.query_selector('.qHFpb6')
            if chat_item:
                await chat_item.click()
                await asyncio.sleep(3)  # Wait for messages to load
                log.info("Chat opened successfully")
                return True
            else:
                log.warning("Could not find any chat to open")
                return False
        except Exception as e:
            log.error(f"Failed to open chat: {e}")
            return False

    async def send_login_alert(self):
        """Send alerts for login/connection issues, once per hour each."""
        now = datetime.now()
        
        # Check login status
        is_logged_in = await self.check_login_status()
        
        if not is_logged_in:
            # Check if we should send an alert (once per hour)
            if self.last_login_alert:
                time_diff = (now - self.last_login_alert).total_seconds()
                if time_diff < 3600:  # Less than 1 hour
                    return
            
            self.last_login_alert = now
            await send_telegram(
                self.bot_token,
                self.chat_id,
                "⚠️ <b>Bale Not Logged In</b>\n\n"
                "The monitor detected you're not logged into Bale.\n\n"
                "Please run: <code>python setup_login.py</code>\n"
                "to log in again.",
            )
            log.warning("Sent login alert to Telegram")
        else:
            self.last_login_alert = None  # Reset alert if logged in
        
        # Check connection status
        connection_status = await self.check_connection_status()
        
        if connection_status is False:
            # Connection lost
            if not self.was_connected or not self.last_connection_alert:
                # Send alert only on first disconnect or if last alert was >1 hour ago
                if self.last_connection_alert:
                    time_diff = (now - self.last_connection_alert).total_seconds()
                    if time_diff < 3600:  # Less than 1 hour
                        return
                
                self.last_connection_alert = now
                self.was_connected = False
                
                await send_telegram(
                    self.bot_token,
                    self.chat_id,
                    "🔌 <b>Bale Connection Lost</b>\n\n"
                    "The monitor detected connection issues with Bale.\n\n"
                    "Status: Retrying automatically...\n"
                    "Monitor will resume when connection is restored.",
                )
                log.warning("Sent connection alert to Telegram")
            
            # Try to reload the page
            try:
                await self.page.reload(wait_until="domcontentloaded", timeout=15000)
                await asyncio.sleep(1)
            except Exception as e:
                log.error(f"Failed to reload page during connection loss: {e}")
        
        elif connection_status is True:
            # Connection restored
            if not self.was_connected:
                # Was disconnected, now reconnected - send recovery notification
                self.was_connected = True
                self.last_connection_alert = None
                
                await send_telegram(
                    self.bot_token,
                    self.chat_id,
                    "✅ <b>Bale Connection Restored</b>\n\n"
                    "Connection is back online. Monitor resuming normally.",
                )
                log.info("Connection restored - sent recovery notification")
            else:
                self.was_connected = True  # Ensure state is correct


    async def handle_telegram_message(self):
        """Poll Telegram for incoming messages and handle commands."""
        url = f"https://api.telegram.org/bot{self.bot_token}/getUpdates"
        
        while True:
            try:
                async with httpx.AsyncClient(timeout=30) as client:
                    params = {"offset": self.last_update_id + 1, "timeout": 25}
                    r = await client.get(url, params=params)
                    
                    if r.status_code != 200:
                        await asyncio.sleep(2)
                        continue
                    
                    data = r.json()
                    if not data.get("ok"):
                        await asyncio.sleep(2)
                        continue
                    
                    updates = data.get("result", [])
                    for update in updates:
                        self.last_update_id = max(self.last_update_id, update.get("update_id", 0))
                        
                        message = update.get("message")
                        if not message:
                            continue
                        
                        # Only respond to messages from the configured chat ID
                        if str(message.get("chat", {}).get("id")) != str(self.chat_id):
                            continue
                        
                        text = message.get("text", "").strip()
                        if text:
                            await self.process_telegram_command(text)
                    
                    if not updates:
                        await asyncio.sleep(1)
                        
            except Exception as e:
                log.error(f"Error polling Telegram: {e}")
                await asyncio.sleep(5)

    async def process_telegram_command(self, text: str):
        """Process incoming Telegram commands."""
        log.info(f"Received Telegram message: {text}")

        cmd = text.lower().split("@")[0]

        if cmd == "/help":
            await send_telegram(
                self.bot_token,
                self.chat_id,
                "🤖 <b>Bale Monitor — Available Commands</b>\n\n"
                "/chats — Show the last 5 Bale chats\n"
                "/refresh — Reload the Bale web page\n"
                "/help — Show this help message",
            )
            return

        if cmd == "/refresh":
            await send_telegram(
                self.bot_token,
                self.chat_id,
                "🔄 <b>Refreshing page…</b>",
            )
            try:
                await self.page.reload(wait_until="domcontentloaded", timeout=30000)
                await self._wait_for_app(self.page)
                await send_telegram(
                    self.bot_token,
                    self.chat_id,
                    "✅ <b>Page refreshed successfully.</b>",
                )
                log.info("Page refreshed via Telegram /refresh command")
            except Exception as e:
                log.error(f"Refresh via Telegram failed: {e}")
                await send_telegram(
                    self.bot_token,
                    self.chat_id,
                    f"❌ <b>Refresh failed:</b> {e}",
                )
            return

        if cmd != "/chats":
            # Unknown command — ignore
            return

        # First check if logged in
        is_logged_in = await self.check_login_status()
        if not is_logged_in:
            await send_telegram(
                self.bot_token,
                self.chat_id,
                "⚠️ <b>Not Logged Into Bale</b>\n\n"
                "Please run: <code>python setup_login.py</code>\n"
                "to log in first.",
            )
            return

        # Fetch last 5 chats from the sidebar
        chats = await self.get_last_5_chats()
        log.info(f"Extracted {len(chats)} chats from Bale sidebar")

        if not chats:
            await send_telegram(
                self.bot_token,
                self.chat_id,
                "❌ <b>Could not fetch chats</b>\n\n"
                "Make sure you are logged in and have at least one chat.",
            )
            return

        # Format chat list for display
        message_text = "📋 <b>Last 5 Bale Chats:</b>\n\n"
        for i, chat in enumerate(chats, 1):
            name = chat['name']
            preview = chat['preview']
            unread = chat['unread']
            if unread > 0:
                status = f"🔴 {unread} unread"
            else:
                status = "✅ read"
            line = f"{i}. <b>{name}</b> — {status}"
            if preview:
                line += f"\n    💬 {preview}"
            message_text += line + "\n\n"

        await send_telegram(
            self.bot_token,
            self.chat_id,
            message_text,
        )


    async def run(self):
        SESSION_DIR.mkdir(exist_ok=True)

        async with async_playwright() as p:
            log.info("Launching browser...")
            browser = await p.chromium.launch_persistent_context(
                user_data_dir=str(SESSION_DIR),
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--disable-blink-features=AutomationControlled",
                    "--password-store=basic",  # Must match setup_login.py so cookies are readable
                    "--user-agent=Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                ],
                viewport={"width": 1280, "height": 900},
            )

            page = browser.pages[0] if browser.pages else await browser.new_page()
            # Hide automation fingerprints so Bale web loads properly
            await page.add_init_script(
                'Object.defineProperty(navigator, "webdriver", {get: () => undefined})'
            )
            self.page = page  # Store page reference for other methods

            log.info("Navigating to web.bale.ai...")
            await page.goto("https://web.bale.ai/", wait_until="domcontentloaded")

            # Wait for app to load — either QR login screen or chat list
            log.info("Waiting for Bale to load...")
            await self._wait_for_app(page)

            log.info("Bale loaded. Starting message monitor loop...")
            await register_telegram_commands(self.bot_token)
            await send_telegram(
                self.bot_token,
                self.chat_id,
                "✅ <b>Bale Monitor started</b>\nYou will receive notifications for new messages.\n\n"
                "Commands:\n"
                "• /chats — show last 5 chats\n"
                "• /refresh — reload the Bale web page",
            )

            # Start Telegram message handler as a concurrent task
            telegram_task = asyncio.create_task(self.handle_telegram_message())

            refresh_interval = 30 * 60  # 30 minutes in seconds
            last_refresh = datetime.now()

            try:
                while True:
                    try:
                        await self._check_for_messages(page)
                        await self._check_for_calls(page)
                    except PlaywrightTimeout:
                        log.warning("Page check timed out, retrying...")
                    except Exception as e:
                        log.error(f"Error during check: {e}")
                        # Try to recover by reloading
                        try:
                            await page.reload(wait_until="domcontentloaded", timeout=30000)
                            await self._wait_for_app(page)
                        except Exception as reload_err:
                            log.error(f"Reload failed: {reload_err}")

                    # Check login status periodically (every check_interval)
                    await self.send_login_alert()

                    # Periodic refresh every 30 minutes
                    now = datetime.now()
                    if (now - last_refresh).total_seconds() >= refresh_interval:
                        log.info("Refreshing page (30 min interval)...")
                        try:
                            await page.reload(wait_until="domcontentloaded", timeout=30000)
                            await self._wait_for_app(page)
                            last_refresh = now
                        except Exception as refresh_err:
                            log.error(f"Scheduled refresh failed: {refresh_err}")

                    await asyncio.sleep(self.check_interval)
            finally:
                telegram_task.cancel()
                try:
                    await telegram_task
                except asyncio.CancelledError:
                    pass


    async def _wait_for_app(self, page):
        """Wait until Bale app loads past the spinner."""
        for attempt in range(120):  # up to 2 minutes
            try:
                # Dismiss "Install Bale" PWA overlay if it appears
                install_guide = await page.query_selector('[data-sentry-component="InstallGuide"] button')
                if install_guide:
                    await install_guide.click()
                    await asyncio.sleep(1)
                    continue

                # App has loaded when data-sentry-component elements appear
                sentry_el = await page.query_selector('[data-sentry-component]')
                if sentry_el:
                    login_el = await page.query_selector('[data-sentry-component="LoginFC"]')
                    if login_el:
                        log.warning("=" * 50)
                        log.warning("LOGIN REQUIRED — run bale-browser service to log in.")
                        log.warning("=" * 50)
                    else:
                        log.info("Logged in — chat app detected.")
                    return

            except Exception:
                pass

            await asyncio.sleep(1)

        log.warning("App load timeout — proceeding anyway.")

    async def _check_for_messages(self, page):
        """Scrape unread messages from the chat list."""
        unread_items = await page.evaluate("""
            () => {
                const results = [];
                const rows = document.querySelectorAll('.qHFpb6');
                
                rows.forEach(function(row) {
                    // Unread badge: only present on rows with new messages
                    const badgeEl = row.querySelector('[aria-label="count-badge-text"]');
                    if (!badgeEl) return;
                    const count = parseInt(badgeEl.textContent.trim()) || 0;
                    if (!count) return;
                    
                    // Name: .oUKPfP
                    const nameEl = row.querySelector('.oUKPfP');
                    const name = nameEl ? nameEl.textContent.trim() : 'Unknown';
                    
                    // Preview: title attribute of .aqFHpt (full untruncated text)
                    const previewEl = row.querySelector('.aqFHpt');
                    const preview = previewEl ? (previewEl.getAttribute('title') || '').trim() : '';
                    
                    const key = name + ':' + count;
                    results.push({ name: name, preview: preview.substring(0, 200), count: count, key: key });
                });
                
                return results;
            }
        """)

        if not unread_items:
            if self.is_first_run:
                log.info("No unread messages found (page may still be loading or selectors need tuning).")
            self.is_first_run = False
            return

        self.is_first_run = False

        for item in unread_items:
            key = item.get("key", "")
            if not key or key in self.seen_messages:
                continue

            self.seen_messages.add(key)
            name = item.get("name", "Unknown")
            preview = item.get("preview", "")
            count = item.get("count", 0)
            log.info(f"New message from: {name} — {preview[:60]}")
            await self.notify(sender=name, preview=preview, count=count)

        # Cleanup old keys to prevent memory growth (keep last 500)
        if len(self.seen_messages) > 500:
            self.seen_messages = set(list(self.seen_messages)[-500:])

    async def _check_for_calls(self, page):
        """Detect an incoming Bale call overlay and notify via Telegram."""
        try:
            caller = await page.evaluate("""
                () => {
                    // Strategy 1: data-sentry-component containing 'Call'
                    const callComponents = document.querySelectorAll(
                        '[data-sentry-component*="Call"], [data-sentry-component*="call"]'
                    );
                    for (let el of callComponents) {
                        const comp = el.getAttribute('data-sentry-component') || '';
                        // Skip call buttons inside open chats — only care about overlay/modal
                        if (comp.includes('Button') || comp.includes('Icon')) continue;
                        // Try to extract caller name from the overlay
                        const nameEl = el.querySelector('.oUKPfP, [class*="name"], [class*="title"], h3, h4');
                        const name = nameEl ? nameEl.textContent.trim() : 'Unknown';
                        return name || '__call__';
                    }

                    // Strategy 2: class names with incoming/ringing/call
                    const ringing = document.querySelector(
                        '[class*="incoming"], [class*="ringing"], [class*="IncomingCall"]'
                    );
                    if (ringing) {
                        const nameEl = ringing.querySelector('[class*="name"], [class*="title"], h3, h4');
                        return (nameEl ? nameEl.textContent.trim() : null) || '__call__';
                    }

                    // Strategy 3: audio element playing (ringtone)
                    const audios = Array.from(document.querySelectorAll('audio'));
                    for (let a of audios) {
                        if (!a.paused && !a.muted) {
                            // Audio is playing — likely a ringtone; try to find caller name nearby
                            const overlay = document.querySelector('[class*="call"], [class*="Call"]');
                            if (overlay) {
                                const nameEl = overlay.querySelector('[class*="name"], h3, h4');
                                return (nameEl ? nameEl.textContent.trim() : null) || '__call__';
                            }
                        }
                    }

                    return null;  // No call detected
                }
            """)
        except Exception as e:
            log.error(f"Error checking for calls: {e}")
            return

        if caller:
            # New call detected
            if self.active_call_caller is None:
                self.active_call_caller = caller
                display = caller if caller != '__call__' else 'Unknown'
                log.info(f"Incoming Bale call from: {display}")
                now = datetime.now().strftime('%H:%M')
                await send_telegram(
                    self.bot_token,
                    self.chat_id,
                    f"📞 <b>Incoming Bale Call</b>\n"
                    f"👤 <b>{display}</b> · {now}\n"
                    f"Open Bale to answer.",
                )
        else:
            # No call visible — reset so next call triggers again
            self.active_call_caller = None


# ── Entry Point ───────────────────────────────────────────────────────────────
async def main():
    config = load_config()
    monitor = BaleMonitor(config)
    await monitor.run()


if __name__ == "__main__":
    asyncio.run(main())
