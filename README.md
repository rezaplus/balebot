# Bale Monitor 🔔

Monitor your [Bale](https://bale.ai) messages and receive instant **Telegram notifications** — runs 24/7 on any Linux VPS or server in Docker.

```
web.bale.ai (headless Chromium)
        ↓  polls for unread badges every 5 s
  monitor.py
        ↓  new message detected
  Telegram Bot API → your phone 📱
```

**Features**
- Instant Telegram notification with sender name, message preview, and unread count
- Send any message to your bot to see the last 5 chats (with read/unread status)
- Automatic alerts if you get logged out of Bale
- One-time browser login via noVNC — no phone needed after that

---

## Quick Start (Docker) 🐳

### 1. Create your Telegram bot

1. Open Telegram → message **@BotFather** → `/newbot` → copy the token
2. Send `/start` to your new bot
3. Get your chat ID — visit:
   ```
   https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates
   ```
   Look for `"id"` inside `"chat"`.

### 2. Configure

```bash
cp config.example.json config.json
nano config.json
```

```json
{
  "telegram_bot_token": "1234567890:ABCdef...",
  "telegram_chat_id": "987654321",
  "check_interval_seconds": 5
}
```

### 3. Log in to Bale (one time only)

Start the login helper — it opens a browser you can access via noVNC:

```bash
docker compose --profile login up bale-browser
```

Open **http://your-server-ip:6080** in your browser, log in to Bale, then press **Enter** in the terminal. Your session is saved to `./session/` and reused automatically.

### 4. Start the monitor

```bash
docker compose --profile monitor up -d bale-monitor
```

You'll get a Telegram message: **✅ Bale Monitor started**

View logs:
```bash
docker compose logs -f bale-monitor
```

---

## Manual Setup (no Docker)

```bash
# Install dependencies
pip install -r requirements.txt
playwright install chromium
playwright install-deps chromium

# Configure
cp config.example.json config.json
# edit config.json

# Log in once (opens a visible browser — requires a display or X11 forwarding)
python3 setup_login.py

# Run
python3 monitor.py
```

### Run as a systemd service

```bash
# Edit bale-monitor.service — set User and WorkingDirectory to match your setup
nano bale-monitor.service

sudo cp bale-monitor.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now bale-monitor

sudo journalctl -u bale-monitor -f   # live logs
```

---

## Project Structure

```
bale-monitor/
├── monitor.py              ← Main process (runs 24/7)
├── setup_login.py          ← One-time Bale login helper
├── config.example.json     ← Config template
├── config.json             ← Your secrets (gitignored)
├── requirements.txt
├── Dockerfile              ← Monitor container
├── Dockerfile.browser      ← Login helper container (noVNC)
├── docker-compose.yml
├── entrypoint-browser.sh
├── bale-monitor.service    ← Systemd unit (optional)
└── session/                ← Browser session (gitignored)
```

---

## Troubleshooting

| Problem | Solution |
|---|---|
| "LOGIN REQUIRED" in logs | Re-run the login helper — session expired |
| No Telegram notifications | Check `config.json` token and chat ID |
| `playwright install` fails | Run `playwright install-deps chromium` |
| High CPU | Increase `check_interval_seconds` in `config.json` |
| Port 6080 unreachable | Check firewall — open port 6080 temporarily for login |

---

## License

MIT
