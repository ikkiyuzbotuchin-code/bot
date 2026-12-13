import asyncio, json, random, time
from contextlib import asynccontextmanager
from datetime import datetime
import aiosqlite
from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
 id INTEGER PRIMARY KEY, name TEXT, username TEXT,
 coins INTEGER NOT NULL DEFAULT 0, tap_power INTEGER NOT NULL DEFAULT 1, tier_id TEXT,
 taps_used INTEGER NOT NULL DEFAULT 0, taps_day TEXT, referrals INTEGER NOT NULL DEFAULT 0,
 referred_by INTEGER, is_winner INTEGER NOT NULL DEFAULT 0, created_at INTEGER);
CREATE INDEX IF NOT EXISTS idx_users_coins ON users(coins DESC);
CREATE TABLE IF NOT EXISTS tiers(id TEXT PRIMARY KEY, name TEXT, tap_power INTEGER, price INTEGER,
 badge TEXT, style TEXT DEFAULT 'amber', sort INTEGER DEFAULT 0, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS missions(id TEXT PRIMARY KEY, title TEXT, subtitle TEXT, reward INTEGER,
 icon TEXT, kind TEXT DEFAULT 'link', url TEXT DEFAULT '', chat TEXT DEFAULT '',
 sort INTEGER DEFAULT 0, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS user_missions(user_id INTEGER, mission_id TEXT, started_at INTEGER,
 done_at INTEGER, PRIMARY KEY(user_id, mission_id));
CREATE TABLE IF NOT EXISTS payments(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, tier_id TEXT,
 status TEXT, img_hash TEXT UNIQUE, created_at INTEGER, decided_at INTEGER, decided_by INTEGER);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS boxes(idx INTEGER PRIMARY KEY, prize INTEGER, opened_by INTEGER, opened_at INTEGER);
"""

_db: aiosqlite.Connection | None = None
_lock = asyncio.Lock()


def today() -> str:
    return datetime.now(config.TZ).strftime("%Y-%m-%d")


async def init():
    global _db
    from pathlib import Path
    db_file = Path(config.DB_PATH)
    if str(db_file.parent) not in ("", "."):
        db_file.parent.mkdir(parents=True, exist_ok=True)
    _db = await aiosqlite.connect(str(db_file), isolation_level=None)
    _db.row_factory = aiosqlite.Row
    await _db.execute("PRAGMA journal_mode=WAL")
    await _db.executescript(SCHEMA)
    await _seed()


async def close():
    if _db:
        await _db.close()


@asynccontextmanager
async def tx():
    """Yozuvlar uchun bitta-bitta (seriyali) tranzaksiya."""
    async with _lock:
        await _db.execute("BEGIN IMMEDIATE")
        try:
            yield _db
            await _db.execute("COMMIT")
        except BaseException:
            await _db.execute("ROLLBACK")
            raise


async def fetchone(sql, args=()):
    cur = await _db.execute(sql, args)
    r = await cur.fetchone()
    return dict(r) if r else None


async def fetchall(sql, args=()):
    cur = await _db.execute(sql, args)
    return [dict(r) for r in await cur.fetchall()]


async def get_settings() -> dict:
    return {r["key"]: r["value"] for r in await fetchall("SELECT key,value FROM settings")}


async def set_settings(values: dict):
    async with tx() as c:
        for k, v in values.items():
            await c.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v)))


async def _seed():
    if not await fetchone("SELECT 1 FROM settings LIMIT 1"):
        end = int(datetime.fromisoformat("2026-12-31T23:59:59+05:00").timestamp())
        prizes = [
            {"icon": "📱", "place": "1-O‘RIN", "title": "Telefon"},
            {"icon": "🎁", "place": "2-O‘RIN", "title": "Sirli Quti"},
            {"icon": "💵", "place": "3-O‘RIN", "title": "1 000 000 so‘m"},
        ]
        await set_settings({
            "paused": "0", "end_ts": end, "card_number": "8600 0000 0000 0000",
            "card_owner": "SIRLI QUTI ADMIN", "max_daily_taps": 500, "referral_reward": 1000,
            "box_per_winner": 1, "prizes": json.dumps(prizes, ensure_ascii=False),
        })
    if not await fetchone("SELECT 1 FROM tiers LIMIT 1"):
        async with tx() as c:
            for t in [("prem1", "1-Premium", 3, 19000, "START • 3X TEZLIK", "sky", 1),
                      ("prem2", "2-Premium", 7, 39000, "TOP TANLOV • 7X TEZLIK", "amber", 2),
                      ("prem3", "3-Premium", 10, 69000, "VIP MAX • 10X TEZLIK", "rose", 3)]:
                await c.execute("INSERT INTO tiers(id,name,tap_power,price,badge,style,sort) VALUES(?,?,?,?,?,?,?)", t)
    if not await fetchone("SELECT 1 FROM missions LIMIT 1"):
        async with tx() as c:
            for m in [("m_ig_main", "@sirliquti.uz Instagram profiliga obuna bo‘lish", "Rasmiy sahifamizga obuna bo‘ling", 500, "📸", "link", "https://instagram.com/sirliquti.uz", "", 1),
                      ("m_tg_main", "Rasmiy Telegram kanalga obuna bo‘lish", "Yutuqlar va yangiliklar kanali", 500, "✈️", "tg", "", "", 2),
                      ("m_ig_sponsor1", "Homiy Instagram #1 ga obuna bo‘lish", "Birinchi hamkor sahifaga obuna", 500, "🤝", "link", "", "", 3),
                      ("m_ig_sponsor2", "Homiy Instagram #2 ga obuna bo‘lish", "Ikkinchi hamkor sahifaga obuna", 500, "⭐", "link", "", "", 4)]:
                await c.execute("INSERT INTO missions(id,title,subtitle,reward,icon,kind,url,chat,sort) VALUES(?,?,?,?,?,?,?,?,?)", m)
    if not await fetchone("SELECT 1 FROM boxes LIMIT 1"):
        prizes = [50000] * 4 + [100000] * 3 + [200000] * 2
        random.shuffle(prizes)
        async with tx() as c:
            for i, p in enumerate(prizes, 1):
                await c.execute("INSERT INTO boxes(idx,prize) VALUES(?,?)", (i, p))


async def upsert_user(tg: dict, ref: int | None = None) -> dict:
    uid = int(tg["id"])
    name = (tg.get("first_name") or "") + (" " + tg["last_name"] if tg.get("last_name") else "")
    name = name.strip() or f"user{uid}"
    uname = tg.get("username") or ""
    async with tx() as c:
        cur = await c.execute("SELECT * FROM users WHERE id=?", (uid,))
        row = await cur.fetchone()
        if row:
            await c.execute("UPDATE users SET name=?, username=? WHERE id=?", (name, uname, uid))
        else:
            referrer = None
            if ref and ref != uid:
                cur = await c.execute("SELECT id FROM users WHERE id=?", (ref,))
                if await cur.fetchone():
                    referrer = ref
            await c.execute("INSERT INTO users(id,name,username,referred_by,created_at) VALUES(?,?,?,?,?)",
                            (uid, name, uname, referrer, int(time.time())))
            if referrer:
                cur = await c.execute("SELECT value FROM settings WHERE key='referral_reward'")
                r = await cur.fetchone()
                reward = int(r["value"]) if r else 1000
                await c.execute("UPDATE users SET coins=coins+?, referrals=referrals+1 WHERE id=?", (reward, referrer))
    return await fetchone("SELECT * FROM users WHERE id=?", (uid,))
