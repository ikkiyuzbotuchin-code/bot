# Sirli Quti — Railway deploy

## Project structure
Keep the `app/` folder intact. Do not move `main.py`, `api.py`, `db.py`, `botapp.py`,
`config.py`, or `security.py` to the repository root. The imports beginning with
`from .` are package-relative imports and require this structure.

## Railway setup
1. Upload/push the contents of this folder to the GitHub repository root.
2. In Railway, connect the repository and use the included `railway.json`.
3. Add a Volume and mount it at `/data`.
4. Add Railway Variables:
   - `BOT_TOKEN` — token from BotFather
   - `ADMIN_IDS` — Telegram numeric admin IDs, comma-separated
   - `ADMIN_CHANNEL_ID` — optional channel ID (the bot must be an admin there)
   - `DB_PATH=/data/app.db` — recommended with the Volume
5. Generate a public domain in Railway Networking.
6. After the first deploy, check `/health`; it should return `{"ok": true}`.
7. Open the bot and send `/start`. The Mini App button uses the Railway public domain.

Do not put real bot tokens in GitHub. Use Railway Variables only.

## Important
- `app/` and `webapp/` must stay at the repository root.
- Start command: `python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- `DEV_MODE=1` is for local testing only. Do not enable it in production.
- For Telegram channel missions, the bot must have the required channel permissions.
