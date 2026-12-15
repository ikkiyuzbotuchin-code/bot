import hashlib
import json
import logging
import random
import time
from datetime import datetime
from urllib.parse import parse_qs

from fastapi import APIRouter, Body, Depends, File, Form, Header, HTTPException, UploadFile
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup

import config
import db
from botapp import INFO, bot, notify_admins
from security import verify_init_data

log = logging.getLogger("api")
router = APIRouter(prefix="/api")
_last_tap = {}


def _settings(raw):
    s = dict(raw or {})
    for k in ("paused", "end_ts", "max_daily_taps", "referral_reward", "box_per_winner"):
        try:
            s[k] = int(s.get(k, 0))
        except (TypeError, ValueError):
            s[k] = 0
    try:
        s["prizes"] = json.loads(s.get("prizes") or "[]")
    except (TypeError, ValueError):
        s["prizes"] = []
    s["game_over"] = bool(s.get("end_ts") and time.time() >= s["end_ts"])
    return s


async def _user_from_header(x_init_data: str = Header(default=""), x_dev_user: str = Header(default="")):
    uid = None
    if config.DEV_MODE and x_dev_user.isdigit():
        uid = int(x_dev_user)
    elif x_init_data:
        try:
            verified = verify_init_data(x_init_data)
            if verified:
                if isinstance(verified, dict):
                    user = verified.get("user", verified)
                    if isinstance(user, str):
                        user = json.loads(user)
                    uid = int(user["id"])
                else:
                    parsed = parse_qs(x_init_data)
                    user = json.loads(parsed.get("user", ["{}"])[0])
                    uid = int(user["id"])
        except Exception as e:
            log.warning("Telegram initData tekshiruvi: %s", e)
            uid = None
    if not uid:
        raise HTTPException(401, "Telegram orqali botning O‘yinni ochish tugmasidan kiring.")
    user = await db.fetchone("SELECT * FROM users WHERE id=?", (uid,))
    if not user:
        raise HTTPException(403, "Avval botga /start yuboring.")
    return user


async def admin_user(u=Depends(_user_from_header)):
    if u["id"] not in config.ADMIN_IDS:
        raise HTTPException(403, "Adminlar uchun.")
    return u


def _price(n):
    return f"{int(n):,}".replace(",", " ") + " so‘m"


async def _game_state():
    s = _settings(await db.get_settings())
    return s


async def _refresh_daily(c, u):
    today = db.today()
    if u["taps_day"] != today:
        await c.execute("UPDATE users SET taps_used=0,taps_day=? WHERE id=?", (today, u["id"]))
        u["taps_used"] = 0
        u["taps_day"] = today


async def _rank(uid):
    row = await db.fetchone("SELECT COUNT(*)+1 AS n FROM users WHERE coins>(SELECT coins FROM users WHERE id=?)", (uid,))
    return int(row["n"] if row else 1)


@router.get("/state")
async def state(u=Depends(_user_from_header)):
    await db.upsert_user({"id": u["id"], "first_name": u["name"], "username": u["username"]})
    u = await db.fetchone("SELECT * FROM users WHERE id=?", (u["id"],))
    s = await _game_state()
    async with db.tx() as c:
        await _refresh_daily(c, u)
    u = await db.fetchone("SELECT * FROM users WHERE id=?", (u["id"],))
    tier = await db.fetchone("SELECT * FROM tiers WHERE id=?", (u["tier_id"],)) if u["tier_id"] else None
    missions = await db.fetchall(
        "SELECT m.*, CASE WHEN um.done_at IS NOT NULL THEN 1 ELSE 0 END AS done "
        "FROM missions m LEFT JOIN user_missions um ON um.mission_id=m.id AND um.user_id=? "
        "WHERE m.active=1 ORDER BY m.sort,m.id", (u["id"],))
    tiers = await db.fetchall("SELECT * FROM tiers WHERE active=1 ORDER BY sort,id")
    pending = await db.fetchone("SELECT tier_id FROM payments WHERE user_id=? AND status='pending' ORDER BY id DESC LIMIT 1", (u["id"],))
    rank = await _rank(u["id"])
    max_taps = max(1, s.get("max_daily_taps", 500))
    me = {
        "id": u["id"], "name": u["name"], "username": u["username"], "coins": u["coins"],
        "tap_power": u["tap_power"], "tier_id": u["tier_id"], "tier_name": tier["name"] if tier else "Oddiy",
        "taps_left": max(0, max_taps - u["taps_used"]), "max_taps": max_taps,
        "referrals": u["referrals"], "rank": rank, "is_admin": u["id"] in config.ADMIN_IDS,
        "invite_link": f"https://t.me/{INFO.get('username')}_bot?start=ref_{u['id']}" if INFO.get("username") else ""
    }
    if INFO.get("username"):
        me["invite_link"] = f"https://t.me/{INFO['username']}?start=ref_{u['id']}"
    result = {
        "me": me,
        "tiers": [{**t, "price_text": _price(t["price"])} for t in tiers],
        "missions": missions, "settings": s, "pending_tier": pending["tier_id"] if pending else None,
        "pending_payments": (await db.fetchone("SELECT COUNT(*) AS n FROM payments WHERE status='pending'"))["n"] if u["id"] in config.ADMIN_IDS else 0
    }
    return result


@router.post("/tap")
async def tap(body: dict = Body(...), u=Depends(_user_from_header)):
    count = max(1, min(30, int(body.get("count", 1))))
    s = await _game_state()
    if s["paused"] or s["game_over"]:
        raise HTTPException(423, "O‘yin vaqtincha to‘xtatilgan yoki yakunlangan.")
    now = time.monotonic()
    last = _last_tap.get(u["id"], 0)
    if now - last < 0.045:
        raise HTTPException(429, "Juda tez bosyapsiz.")
    _last_tap[u["id"]] = now
    async with db.tx() as c:
        cur = await c.execute("SELECT * FROM users WHERE id=?", (u["id"],))
        row = dict(await cur.fetchone())
        await _refresh_daily(c, row)
        remaining = max(0, int(s["max_daily_taps"]) - int(row["taps_used"]))
        actual = min(count, remaining)
        if actual <= 0:
            raise HTTPException(429, "Bugungi bosish limitingiz tugadi.")
        coins = actual * int(row["tap_power"])
        await c.execute("UPDATE users SET coins=coins+?,taps_used=taps_used+? WHERE id=?", (coins, actual, u["id"]))
        cur = await c.execute("SELECT coins,taps_used FROM users WHERE id=?", (u["id"],))
        updated = dict(await cur.fetchone())
    return {"coins": updated["coins"], "taps_left": max(0, s["max_daily_taps"] - updated["taps_used"])}


@router.post("/missions/{mid}/start")
async def mission_start(mid: str, u=Depends(_user_from_header)):
    m = await db.fetchone("SELECT id FROM missions WHERE id=? AND active=1", (mid,))
    if not m:
        raise HTTPException(404, "Missiya topilmadi.")
    async with db.tx() as c:
        await c.execute("INSERT INTO user_missions(user_id,mission_id,started_at) VALUES(?,?,?) "
                        "ON CONFLICT(user_id,mission_id) DO NOTHING", (u["id"], mid, int(time.time())))
    return {"ok": True}


@router.post("/missions/{mid}/claim")
async def mission_claim(mid: str, u=Depends(_user_from_header)):
    m = await db.fetchone("SELECT * FROM missions WHERE id=? AND active=1", (mid,))
    if not m:
        raise HTTPException(404, "Missiya topilmadi.")
    um = await db.fetchone("SELECT * FROM user_missions WHERE user_id=? AND mission_id=?", (u["id"], mid))
    if not um:
        raise HTTPException(400, "Avval missiya havolasiga o‘ting.")
    if um["done_at"]:
        raise HTTPException(409, "Bu missiya oldin bajarilgan.")
    if m["kind"] == "tg":
        if not bot:
            raise HTTPException(503, "Bot hozir ishlamayapti.")
        chat = (m.get("chat") or "").strip()
        if not chat:
            raise HTTPException(400, "Admin Telegram kanal username’ini sozlashi kerak.")
        try:
            member = await bot.get_chat_member(chat_id=chat, user_id=u["id"])
            if member.status not in ("creator", "administrator", "member"):
                raise HTTPException(400, "Kanalga obuna bo‘ling, keyin tekshiring.")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(400, "Obunani tekshirib bo‘lmadi. Bot kanalga admin qilinganini tekshiring.")
    elif int(time.time()) - int(um["started_at"] or 0) < 8:
        raise HTTPException(400, "Havolada kamida 8 soniya bo‘ling.")
    async with db.tx() as c:
        cur = await c.execute("UPDATE user_missions SET done_at=? WHERE user_id=? AND mission_id=? AND done_at IS NULL",
                              (int(time.time()), u["id"], mid))
        if cur.rowcount != 1:
            raise HTTPException(409, "Missiya allaqachon bajarilgan.")
        await c.execute("UPDATE users SET coins=coins+? WHERE id=?", (m["reward"], u["id"]))
    return {"ok": True, "reward": m["reward"]}


@router.post("/premium/request")
async def premium_request(tier_id: str = Form(...), file: UploadFile = File(...), u=Depends(_user_from_header)):
    if not bot:
        raise HTTPException(503, "Bot ishlamayapti. Keyinroq urinib ko‘ring.")
    tier = await db.fetchone("SELECT * FROM tiers WHERE id=? AND active=1", (tier_id,))
    if not tier:
        raise HTTPException(404, "Tarif topilmadi.")
    existing = await db.fetchone("SELECT id FROM payments WHERE user_id=? AND status='pending'", (u["id"],))
    if existing:
        raise HTTPException(409, "Sizning boshqa chekingiz tekshirilmoqda.")
    content_type = (file.content_type or "").lower()
    if not content_type.startswith("image/"):
        raise HTTPException(400, "Faqat rasm fayl yuboring.")
    data = await file.read()
    if not data or len(data) > 8 * 1024 * 1024:
        raise HTTPException(400, "Rasm bo‘sh yoki 8 MB dan katta.")
    digest = hashlib.sha256(data).hexdigest()
    try:
        async with db.tx() as c:
            cur = await c.execute(
                "INSERT INTO payments(user_id,tier_id,status,img_hash,created_at) VALUES(?,?,'pending',?,?)",
                (u["id"], tier_id, digest, int(time.time())))
            pid = cur.lastrowid
    except Exception:
        raise HTTPException(409, "Bu chek avval yuborilgan bo‘lishi mumkin.")
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Tasdiqlash", callback_data=f"pay:ok:{pid}"),
        InlineKeyboardButton(text="❌ Rad etish", callback_data=f"pay:no:{pid}")
    ]])
    caption = (f"💳 <b>Yangi Premium to‘lovi</b>\n\n"
               f"🆔 Chek: <code>{pid}</code>\n"
               f"👤 Foydalanuvchi: {u['name']}\n"
               f"🆔 Telegram ID: <code>{u['id']}</code>\n"
               f"📦 Tarif: <b>{tier['name']}</b>\n"
               f"💰 Summa: <b>{_price(tier['price'])}</b>")
    sent = 0
    # MUHIM: chek faqat ADMIN_IDS dagi adminlarning shaxsiy chatiga yuboriladi.
    for admin_id in sorted(config.ADMIN_IDS):
        try:
            await bot.send_photo(
                chat_id=admin_id,
                photo=BufferedInputFile(data, filename=file.filename or "receipt.jpg"),
                caption=caption, parse_mode="HTML", reply_markup=keyboard)
            sent += 1
        except Exception as e:
            log.warning("Chekni admin DM ga yuborib bo‘lmadi (%s): %s", admin_id, e)
    if sent == 0:
        async with db.tx() as c:
            await c.execute("DELETE FROM payments WHERE id=? AND status='pending'", (pid,))
        raise HTTPException(502, "Chek adminga yetkazilmadi. Admin botga /start yuborganini va ADMIN_IDS to‘g‘riligini tekshiring.")
    return {"ok": True, "payment_id": pid}


@router.get("/leaderboard")
async def leaderboard(u=Depends(_user_from_header)):
    rows = await db.fetchall(
        "SELECT u.id,u.name,u.coins,u.tier_id,t.badge FROM users u "
        "LEFT JOIN tiers t ON t.id=u.tier_id ORDER BY u.coins DESC,u.created_at ASC LIMIT 100")
    for i, row in enumerate(rows, 1):
        row["rank"] = i
        row["is_me"] = row["id"] == u["id"]
    me = await db.fetchone("SELECT id,name,coins FROM users WHERE id=?", (u["id"],))
    me["rank"] = await _rank(u["id"])
    return {"top": rows, "me": me}


@router.get("/gifts")
async def gifts(u=Depends(_user_from_header)):
    s = await _game_state()
    is_winner = bool(u["is_winner"])
    is_premium = bool(u["tier_id"])
    opened = await db.fetchone("SELECT COUNT(*) AS n FROM boxes WHERE opened_by=?", (u["id"],))
    can_open = bool(s["game_over"] and is_winner and is_premium and opened["n"] < s["box_per_winner"])
    boxes = await db.fetchall("SELECT idx,prize,opened_by,opened_at FROM boxes ORDER BY idx")
    return {"game_over": s["game_over"], "is_winner": is_winner, "is_premium": is_premium,
            "can_open": can_open, "per_winner": s["box_per_winner"],
            "boxes": [{"idx": b["idx"], "opened": bool(b["opened_by"]),
                       "mine": b["opened_by"] == u["id"], "prize": b["prize"] if b["opened_by"] else None}
                      for b in boxes]}


@router.post("/gifts/open")
async def gift_open(body: dict = Body(...), u=Depends(_user_from_header)):
    idx = int(body.get("idx", 0))
    s = await _game_state()
    if not s["game_over"] or not u["is_winner"] or not u["tier_id"]:
        raise HTTPException(403, "Qutini faqat o‘yin yakunlangach Premium g‘olib ochishi mumkin.")
    async with db.tx() as c:
        cur = await c.execute("SELECT COUNT(*) AS n FROM boxes WHERE opened_by=?", (u["id"],))
        count = (await cur.fetchone())["n"]
        if count >= s["box_per_winner"]:
            raise HTTPException(409, "Siz ruxsat etilgan qutilarni ochib bo‘lgansiz.")
        cur = await c.execute("SELECT * FROM boxes WHERE idx=? AND opened_by IS NULL", (idx,))
        box = await cur.fetchone()
        if not box:
            raise HTTPException(404, "Bu quti allaqachon ochilgan yoki mavjud emas.")
        await c.execute("UPDATE boxes SET opened_by=?,opened_at=? WHERE idx=? AND opened_by IS NULL",
                        (u["id"], int(time.time()), idx))
        prize = int(box["prize"])
    try:
        await notify_admins(f"🎁 <b>Quti ochildi!</b>\nFoydalanuvchi: {u['name']} (ID: <code>{u['id']}</code>)\nYutuq: <b>{_price(prize)}</b>")
    except Exception as e:
        log.warning("Yutuq xabari yuborilmadi: %s", e)
    return {"ok": True, "prize": prize, "prize_text": _price(prize)}


@router.get("/admin/overview")
async def admin_overview(u=Depends(admin_user)):
    s = await _game_state()
    stats = {
        "users": (await db.fetchone("SELECT COUNT(*) n FROM users"))["n"],
        "premium": (await db.fetchone("SELECT COUNT(*) n FROM users WHERE tier_id IS NOT NULL"))["n"],
        "pending": (await db.fetchone("SELECT COUNT(*) n FROM payments WHERE status='pending'"))["n"]
    }
    return {"settings": s, "stats": stats,
            "tiers": await db.fetchall("SELECT * FROM tiers ORDER BY sort,id"),
            "missions": await db.fetchall("SELECT * FROM missions ORDER BY sort,id"),
            "winners": await db.fetchall("SELECT id,name,username,coins,tier_id FROM users WHERE is_winner=1 ORDER BY coins DESC"),
            "boxes": await db.fetchall("SELECT b.*,u.name AS opener FROM boxes b LEFT JOIN users u ON u.id=b.opened_by ORDER BY b.idx")}


@router.get("/admin/users")
async def admin_users(q: str = "", u=Depends(admin_user)):
    q = q.strip()
    if q:
        like = f"%{q}%"
        rows = await db.fetchall(
            "SELECT id,name,username,coins,tier_id,is_winner FROM users "
            "WHERE name LIKE ? OR username LIKE ? OR CAST(id AS TEXT) LIKE ? "
            "ORDER BY coins DESC LIMIT 100", (like, like, like))
    else:
        rows = await db.fetchall("SELECT id,name,username,coins,tier_id,is_winner FROM users ORDER BY coins DESC LIMIT 30")
    return {"users": rows}


@router.post("/admin/settings")
async def admin_settings(body: dict = Body(...), u=Depends(admin_user)):
    allowed = {"card_number", "card_owner", "end_ts", "max_daily_taps", "referral_reward", "box_per_winner", "prizes"}
    values = {}
    for key in allowed:
        if key in body:
            value = body[key]
            if key == "prizes":
                value = json.dumps(value, ensure_ascii=False)
            elif key in {"end_ts", "max_daily_taps", "referral_reward", "box_per_winner"}:
                value = int(value)
            values[key] = value
    if "max_daily_taps" in values and not 1 <= int(values["max_daily_taps"]) <= 100000:
        raise HTTPException(400, "Kunlik limit noto‘g‘ri.")
    if "box_per_winner" in values and not 1 <= int(values["box_per_winner"]) <= 9:
        raise HTTPException(400, "Quti soni 1–9 oralig‘ida bo‘lsin.")
    await db.set_settings(values)
    return {"ok": True}


@router.post("/admin/pause")
async def admin_pause(body: dict = Body(...), u=Depends(admin_user)):
    await db.set_settings({"paused": "1" if body.get("paused") else "0"})
    return {"ok": True}


@router.post("/admin/tier")
async def admin_tier(body: dict = Body(...), u=Depends(admin_user)):
    tid = str(body.get("id", "")).strip()
    if not tid:
        raise HTTPException(400, "Tarif ID kerak.")
    values = (tid, str(body.get("name", "Tarif"))[:80], max(1, int(body.get("tap_power", 1))),
              max(0, int(body.get("price", 0))), str(body.get("badge", ""))[:100],
              str(body.get("style", "amber")), int(body.get("sort", 0)), int(bool(body.get("active", True))))
    async with db.tx() as c:
        await c.execute(
            "INSERT INTO tiers(id,name,tap_power,price,badge,style,sort,active) VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name,tap_power=excluded.tap_power,price=excluded.price,"
            "badge=excluded.badge,style=excluded.style,sort=excluded.sort,active=excluded.active", values)
    return {"ok": True}


@router.post("/admin/tier/delete")
async def admin_tier_delete(body: dict = Body(...), u=Depends(admin_user)):
    await db.fetchone("SELECT id FROM tiers WHERE id=?", (str(body.get("id", "")),))
    async with db.tx() as c:
        await c.execute("UPDATE tiers SET active=0 WHERE id=?", (str(body.get("id", "")),))
    return {"ok": True}


@router.post("/admin/mission")
async def admin_mission(body: dict = Body(...), u=Depends(admin_user)):
    mid = str(body.get("id", "")).strip()
    if not mid:
        raise HTTPException(400, "Missiya ID kerak.")
    values = (mid, str(body.get("title", ""))[:160], str(body.get("subtitle", ""))[:200],
              max(0, int(body.get("reward", 0))), str(body.get("icon", "🎯"))[:12],
              str(body.get("kind", "link")), str(body.get("url", ""))[:500],
              str(body.get("chat", ""))[:100], int(body.get("sort", 0)), int(bool(body.get("active", True))))
    async with db.tx() as c:
        await c.execute(
            "INSERT INTO missions(id,title,subtitle,reward,icon,kind,url,chat,sort,active) VALUES(?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET title=excluded.title,subtitle=excluded.subtitle,reward=excluded.reward,"
            "icon=excluded.icon,kind=excluded.kind,url=excluded.url,chat=excluded.chat,sort=excluded.sort,active=excluded.active",
            values)
    return {"ok": True}


@router.post("/admin/mission/delete")
async def admin_mission_delete(body: dict = Body(...), u=Depends(admin_user)):
    async with db.tx() as c:
        await c.execute("UPDATE missions SET active=0 WHERE id=?", (str(body.get("id", "")),))
    return {"ok": True}


@router.post("/admin/winner")
async def admin_winner(body: dict = Body(...), u=Depends(admin_user)):
    uid = int(body.get("user_id", 0))
    async with db.tx() as c:
        await c.execute("UPDATE users SET is_winner=? WHERE id=?", (1 if body.get("value") else 0, uid))
    return {"ok": True}


@router.post("/admin/winners/top3")
async def admin_winners_top3(u=Depends(admin_user)):
    async with db.tx() as c:
        await c.execute("UPDATE users SET is_winner=0")
        await c.execute("UPDATE users SET is_winner=1 WHERE id IN (SELECT id FROM users ORDER BY coins DESC LIMIT 3)")
    return {"ok": True}


@router.post("/admin/boxes")
async def admin_boxes(body: dict = Body(...), u=Depends(admin_user)):
    prizes = body.get("prizes") or []
    if len(prizes) != 9 or any(int(x) < 0 for x in prizes):
        raise HTTPException(400, "9 ta musbat yoki nol yutuq summasini kiriting.")
    async with db.tx() as c:
        cur = await c.execute("SELECT COUNT(*) AS n FROM boxes WHERE opened_by IS NOT NULL")
        if (await cur.fetchone())["n"]:
            raise HTTPException(409, "Kamida bitta quti ochilgan — yutuqlarni o‘zgartirib bo‘lmaydi.")
        vals = [int(x) for x in prizes]
        if body.get("shuffle"):
            random.shuffle(vals)
        for idx, prize in enumerate(vals, 1):
            await c.execute("UPDATE boxes SET prize=? WHERE idx=?", (prize, idx))
    return {"ok": True}
