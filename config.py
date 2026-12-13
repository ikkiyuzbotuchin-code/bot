import os
from datetime import timezone, timedelta

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {
    int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",")
    if x.lstrip("-").isdigit()
}
_ch = os.getenv("ADMIN_CHANNEL_ID", "").strip()
ADMIN_CHANNEL_ID = int(_ch) if _ch.lstrip("-").isdigit() else None
DEV_MODE = os.getenv("DEV_MODE") == "1"          # faqat lokal sinov uchun!
BOT_ENABLED = bool(BOT_TOKEN) and os.getenv("DISABLE_BOT") != "1"
DB_PATH = os.getenv("DB_PATH") or ("/data/app.db" if os.path.isdir("/data") else "app.db")
_dom = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
WEBAPP_URL = (os.getenv("WEBAPP_URL") or (f"https://{_dom}" if _dom else "")).rstrip("/")
TZ = timezone(timedelta(hours=5))  # Toshkent
