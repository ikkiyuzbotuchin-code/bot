import hashlib, json, random, time
from fastapi import APIRouter, Body, Depends, File, Form, Header, HTTPException, UploadFile
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from . import config, db
from .botapp import INFO, bot, notify_admins
from .security import verify_init_data

router = APIRouter(prefix="/api")
_last_tap: dict[int, float] = {}


def price_text(p: int) -> str:
    return f"{int(p):,}".replace(",", " ") + " so‘m"


async def current_user(x_init_data: str = Header(default=""), x_dev_user: str = Header(default="")):
    if config.DEV_MODE and x_dev_user.isdigit():
        tg = {"id": int(x_dev_user), "first_name": f"Dev{x_dev_user}"}
    else:
        tg = verify_init_data(x_init_data, config.BOT_TOKEN)
    return await db.upsert_user(tg)


async def admin_user(u=Depends(current_user)):
    if u["id"] not in config.ADMIN_IDS:
        raise HTTPException(403, "Faqat admin")
    return u


def game_over(s: dict) -> bool:
    return s.get("paused") == "1" or time.time() > int(s.get("end_ts", 0) or 0)


def _prizes(s):
    try:
        return json.loads(s.get("prizes", "[]"))
    except Exception:
        return []


async def build_state(u: dict, s: dict) -> dict:
    mx = int(s.get("max_daily_taps", 500))
    used = u["taps_used"] if u["taps_day"] == db.today() else 0
    rank = (await db.fetchone("SELECT COUNT(*)+1 AS r FROM users WHERE coins>?", (u["coins"],)))["r"]
    tiers = await db.fetchall("SELECT * FROM tiers WHERE active=1 ORDER BY sort, tap_power")
    for t in tiers:
        t["price_text"] = price_text(t["price"])
    done = {r["mission_id"] for r in await db.fetchall(
        "SELECT mission_id FROM user_missions WHERE user_id=? AND done_at IS NOT NULL", (u["id"],))}
    missions = [{"id": m["id"], "title": m["title"], "subtitle": m["subtitle"], "reward": m["reward"],
                 "icon": m["icon"], "url": m["url"], "kind": m["kind"], "done": m["id"] in done}
                for m in await db.fetchall("SELECT * FROM missions WHERE active=1 ORDER BY sort")]
    pend = await db.fetchone("SELECT tier_id FROM payments WHERE user_id=? AND status='pending'", (u["id"],))
    tier = next((t for t in tiers if t["id"] == u["tier_id"]), None)
    me = {"id": u["id"], "name": u["name"], "coins": u["coins"], "tap_power": u["tap_power"],
          "tier_id": u["tier_id"], "tier_name": tier["name"] if tier else "Oddiy",
          "taps_left": max(0, mx - used), "max_taps": mx, "rank": rank, "referrals": u["referrals"],
          "is_winner": bool(u["is_winner"]), "is_premium": bool(u["tier_id"]),
          "is_admin": u["id"] in config.ADMIN_IDS,
          "invite_link": f"https://t.me/{INFO['username']}?start=ref_{u['id']}" if INFO["username"] else ""}
    out = {"me": me, "tiers": tiers, "missions": missions, "pending_tier": pend["tier_id"] if pend else None,
           "settings": {"card_number": s.get("card_number", ""), "card_owner": s.get("card_owner", ""),
                        "max_daily_taps": mx, "referral_reward": int(s.get("referral_reward", 1000)),
                        "end_ts": int(s.get("end_ts", 0)), "paused": s.get("paused") == "1",
                        "game_over": game_over(s), "prizes": _prizes(s)}}
    if me["is_admin"]:
        out["pending_payments"] = (await db.fetchone("SELECT COUNT(*) c FROM payments WHERE status='pending'"))["c"]
    return out


@router.get("/state")
async def state(u=Depends(current_user)):
    return await build_state(u, await db.get_settings())


# ---------------- TAP ----------------
@router.post("/tap")
async def tap(body: dict = Body(...), u=Depends(current_user)):
    s = await db.get_settings()
    if game_over(s):
        raise HTTPException(423, "O‘yin to‘xtatilgan")
    count = max(1, min(int(body.get("count", 1)), 60))
    now = time.time()
    last = _last_tap.get(u["id"], now - 1)
    _last_tap[u["id"]] = now
    allowed = int((now - last) * 15) + 3          # ~15 bosish/soniya dan oshmasin
    mx = int(s.get("max_daily_taps", 500))
    async with db.tx() as c:
        cur = await c.execute("SELECT coins,tap_power,taps_used,taps_day FROM users WHERE id=?", (u["id"],))
        r = await cur.fetchone()
        used = r["taps_used"] if r["taps_day"] == db.today() else 0
        n = min(count, max(0, mx - used), allowed)
        if n > 0:
            await c.execute("UPDATE users SET coins=coins+?, taps_used=?, taps_day=? WHERE id=?",
                            (n * r["tap_power"], used + n, db.today(), u["id"]))
        coins = r["coins"] + n * r["tap_power"]
    return {"coins": coins, "taps_left": max(0, mx - used - n), "accepted": n}


# ---------------- MISSIONS ----------------
@router.post("/missions/{mid}/start")
async def mission_start(mid: str, u=Depends(current_user)):
    async with db.tx() as c:
        await c.execute("INSERT OR IGNORE INTO user_missions(user_id,mission_id,started_at) VALUES(?,?,?)",
                        (u["id"], mid, int(time.time())))
    return {"ok": True}


@router.post("/missions/{mid}/claim")
async def mission_claim(mid: str, u=Depends(current_user)):
    s = await db.get_settings()
    if game_over(s):
        raise HTTPException(423, "O‘yin to‘xtatilgan")
    m = await db.fetchone("SELECT * FROM missions WHERE id=? AND active=1", (mid,))
    if not m:
        raise HTTPException(404, "Missiya topilmadi")
    um = await db.fetchone("SELECT * FROM user_missions WHERE user_id=? AND mission_id=?", (u["id"], mid))
    if um and um["done_at"]:
        raise HTTPException(409, "Allaqachon bajarilgan")
    if m["kind"] == "tg" and m["chat"]:
        try:
            mem = await bot.get_chat_member(m["chat"], u["id"])
            if mem.status not in ("member", "administrator", "creator"):
                raise HTTPException(400, "Siz hali kanalga obuna bo‘lmagansiz")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, "Obunani tekshirib bo‘lmadi. Admin bot kanalda admin ekanini tekshirsin")
    else:  # link: Instagram avtomatik tekshirilmaydi — havola ochilgandan keyin kamida 8 soniya o‘tishi kerak
        if not um or time.time() - um["started_at"] < 8:
            raise HTTPException(400, "Avval havolani ochib obuna bo‘ling, keyin qayta bosing")
    async with db.tx() as c:
        cur = await c.execute("UPDATE user_missions SET done_at=? WHERE user_id=? AND mission_id=? AND done_at IS NULL",
                              (int(time.time()), u["id"], mid))
        if cur.rowcount == 0:
            await c.execute("INSERT OR IGNORE INTO user_missions(user_id,mission_id,started_at,done_at) VALUES(?,?,?,?)",
                            (u["id"], mid, int(time.time()), int(time.time())))
        await c.execute("UPDATE users SET coins=coins+? WHERE id=?", (m["reward"], u["id"]))
    return {"reward": m["reward"]}


# ---------------- PREMIUM ----------------
def _is_image(b: bytes) -> bool:
    return b[:3] == b"\xff\xd8\xff" or b[:8] == b"\x89PNG\r\n\x1a\n" or (b[:4] == b"RIFF" and b[8:12] == b"WEBP")


@router.post("/premium/request")
async def premium_request(tier_id: str = Form(...), file: UploadFile = File(...), u=Depends(current_user)):
    tier = await db.fetchone("SELECT * FROM tiers WHERE id=? AND active=1", (tier_id,))
    if not tier:
        raise HTTPException(404, "Tarif topilmadi")
    if tier["tap_power"] <= u["tap_power"]:
        raise HTTPException(400, "Sizda bu yoki undan yuqori tarif bor")
    data = await file.read()
    if len(data) > 8 * 1024 * 1024 or not _is_image(data):
        raise HTTPException(400, "Chek rasmi (JPG/PNG/WEBP, 8 MB gacha) kerak")
    h = hashlib.sha256(data).hexdigest()
    try:
        async with db.tx() as c:
            cur = await c.execute("SELECT 1 FROM payments WHERE user_id=? AND status='pending'", (u["id"],))
            if await cur.fetchone():
                raise HTTPException(409, "Oldingi chekingiz hali tekshirilmoqda")
            cur = await c.execute("INSERT INTO payments(user_id,tier_id,status,img_hash,created_at) VALUES(?,?,?,?,?)",
                                  (u["id"], tier_id, "pending", h, int(time.time())))
            pid = cur.lastrowid
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(409, "Bu chek rasmi avval yuborilgan")
    caption = (f"💳 To‘lov #{pid}\n👤 {u['name']}" + (f" (@{u['username']})" if u["username"] else "") +
               f"\n🆔 {u['id']}\n📦 {tier['name']} — {price_text(tier['price'])}")
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Tasdiqlash", callback_data=f"pay:ok:{pid}"),
        InlineKeyboardButton(text="❌ Rad etish", callback_data=f"pay:no:{pid}")]])
    try:
        if not bot:
            raise RuntimeError("bot o‘chiq")
        targets = [config.ADMIN_CHANNEL_ID] if config.ADMIN_CHANNEL_ID else list(config.ADMIN_IDS)
        sent = 0
        for t in targets:
            f = BufferedInputFile(data, "chek.jpg")
            try:
                await bot.send_photo(t, f, caption=caption, reply_markup=kb)
            except Exception:
                await bot.send_document(t, BufferedInputFile(data, "chek.jpg"), caption=caption, reply_markup=kb)
            sent += 1
        if not sent:
            raise RuntimeError("admin yo‘q")
    except Exception:
        async with db.tx() as c:
            await c.execute("DELETE FROM payments WHERE id=?", (pid,))
        raise HTTPException(502, "Chekni adminga yuborib bo‘lmadi, keyinroq urinib ko‘ring")
    return {"ok": True, "payment_id": pid}


# ---------------- LEADERBOARD ----------------
@router.get("/leaderboard")
async def leaderboard(u=Depends(current_user)):
    rows = await db.fetchall("SELECT u.id,u.name,u.coins,t.name AS tier FROM users u LEFT JOIN tiers t ON t.id=u.tier_id "
                             "ORDER BY u.coins DESC, u.created_at ASC LIMIT 50")
    top = [{"rank": i + 1, "name": r["name"], "coins": r["coins"], "badge": (r["tier"] or "").replace("-Premium", "-Prem"),
            "is_me": r["id"] == u["id"]} for i, r in enumerate(rows)]
    rank = (await db.fetchone("SELECT COUNT(*)+1 AS r FROM users WHERE coins>?", (u["coins"],)))["r"]
    return {"top": top, "me": {"rank": rank, "coins": u["coins"], "name": u["name"]}}


# ---------------- GIFTS (9 quti) ----------------
@router.get("/gifts")
async def gifts(u=Depends(current_user)):
    s = await db.get_settings()
    boxes = await db.fetchall("SELECT idx,prize,opened_by FROM boxes ORDER BY idx")
    mine = sum(1 for b in boxes if b["opened_by"] == u["id"])
    per = int(s.get("box_per_winner", 1))
    over = game_over(s)
    return {"game_over": over, "is_winner": bool(u["is_winner"]), "is_premium": bool(u["tier_id"]),
            "can_open": over and bool(u["is_winner"]) and bool(u["tier_id"]) and mine < per,
            "per_winner": per, "my_opened": mine,
            "boxes": [{"idx": b["idx"], "opened": b["opened_by"] is not None,
                       "prize": b["prize"] if b["opened_by"] is not None else None,
                       "mine": b["opened_by"] == u["id"]} for b in boxes]}


@router.post("/gifts/open")
async def gifts_open(body: dict = Body(...), u=Depends(current_user)):
    s = await db.get_settings()
    idx = int(body.get("idx", 0))
    if not game_over(s):
        raise HTTPException(403, "Sovg‘alar o‘yin tugagandan keyin ochiladi")
    if not u["is_winner"]:
        raise HTTPException(403, "Faqat g‘oliblar ochishi mumkin")
    if not u["tier_id"]:
        raise HTTPException(403, "Qutilarni faqat Premium olganlar ochadi")
    per = int(s.get("box_per_winner", 1))
    async with db.tx() as c:
        cur = await c.execute("SELECT COUNT(*) n FROM boxes WHERE opened_by=?", (u["id"],))
        if (await cur.fetchone())["n"] >= per:
            raise HTTPException(409, "Siz qutini allaqachon ochgansiz")
        cur = await c.execute("SELECT * FROM boxes WHERE idx=?", (idx,))
        b = await cur.fetchone()
        if not b:
            raise HTTPException(404, "Quti topilmadi")
        if b["opened_by"] is not None:
            raise HTTPException(409, "Bu quti ochilgan")
        await c.execute("UPDATE boxes SET opened_by=?, opened_at=? WHERE idx=? AND opened_by IS NULL",
                        (u["id"], int(time.time()), idx))
        prize = b["prize"]
    await notify_admins(f"🎁 <b>Quti ochildi!</b>\n👤 {u['name']}" +
                        (f" (@{u['username']})" if u["username"] else "") +
                        f"\n🆔 <code>{u['id']}</code>\n📦 Quti #{idx}\n💰 Yutuq: <b>{price_text(prize)}</b>")
    return {"prize": prize, "prize_text": price_text(prize)}


# ---------------- ADMIN ----------------
SETTING_KEYS = {"card_number", "card_owner", "max_daily_taps", "referral_reward", "end_ts", "box_per_winner"}


@router.get("/admin/overview")
async def admin_overview(u=Depends(admin_user)):
    s = await db.get_settings()
    stats = {
        "users": (await db.fetchone("SELECT COUNT(*) c FROM users"))["c"],
        "premium": (await db.fetchone("SELECT COUNT(*) c FROM users WHERE tier_id IS NOT NULL"))["c"],
        "pending": (await db.fetchone("SELECT COUNT(*) c FROM payments WHERE status='pending'"))["c"],
        "approved": (await db.fetchone("SELECT COUNT(*) c FROM payments WHERE status='approved'"))["c"],
        "opened": (await db.fetchone("SELECT COUNT(*) c FROM boxes WHERE opened_by IS NOT NULL"))["c"],
    }
    return {"stats": stats, "settings": {k: s.get(k, "") for k in SETTING_KEYS} | {"paused": s.get("paused") == "1",
            "prizes": _prizes(s)},
            "tiers": await db.fetchall("SELECT * FROM tiers ORDER BY sort, tap_power"),
            "missions": await db.fetchall("SELECT * FROM missions ORDER BY sort"),
            "boxes": await db.fetchall("SELECT b.idx,b.prize,b.opened_by,u.name AS opener FROM boxes b "
                                       "LEFT JOIN users u ON u.id=b.opened_by ORDER BY b.idx"),
            "winners": await db.fetchall("SELECT id,name,username,coins,tier_id FROM users WHERE is_winner=1 ORDER BY coins DESC")}


@router.post("/admin/settings")
async def admin_settings(body: dict = Body(...), u=Depends(admin_user)):
    vals = {k: v for k, v in body.items() if k in SETTING_KEYS}
    for k in ("max_daily_taps", "referral_reward", "end_ts", "box_per_winner"):
        if k in vals:
            vals[k] = int(vals[k])
    if "prizes" in body and isinstance(body["prizes"], list):
        vals["prizes"] = json.dumps(body["prizes"][:3], ensure_ascii=False)
    await db.set_settings(vals)
    return {"ok": True}


@router.post("/admin/pause")
async def admin_pause(body: dict = Body(...), u=Depends(admin_user)):
    await db.set_settings({"paused": "1" if body.get("paused") else "0"})
    return {"ok": True}


@router.post("/admin/tier")
async def admin_tier(body: dict = Body(...), u=Depends(admin_user)):
    tid = str(body["id"])[:40]
    async with db.tx() as c:
        await c.execute(
            "INSERT INTO tiers(id,name,tap_power,price,badge,style,sort,active) VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name,tap_power=excluded.tap_power,price=excluded.price,"
            "badge=excluded.badge,style=excluded.style,sort=excluded.sort,active=excluded.active",
            (tid, str(body["name"])[:40], int(body["tap_power"]), int(body["price"]), str(body.get("badge", ""))[:60],
             body.get("style", "amber") if body.get("style") in ("sky", "amber", "rose", "emerald") else "amber",
             int(body.get("sort", 0)), 1 if body.get("active", True) else 0))
    return {"ok": True}


@router.post("/admin/tier/delete")
async def admin_tier_delete(body: dict = Body(...), u=Depends(admin_user)):
    async with db.tx() as c:
        await c.execute("UPDATE tiers SET active=0 WHERE id=?", (body["id"],))   # tarixni buzmaslik uchun o‘chirilmaydi, yashiriladi
    return {"ok": True}


@router.post("/admin/mission")
async def admin_mission(body: dict = Body(...), u=Depends(admin_user)):
    async with db.tx() as c:
        await c.execute(
            "INSERT INTO missions(id,title,subtitle,reward,icon,kind,url,chat,sort,active) VALUES(?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET title=excluded.title,subtitle=excluded.subtitle,reward=excluded.reward,"
            "icon=excluded.icon,kind=excluded.kind,url=excluded.url,chat=excluded.chat,sort=excluded.sort,active=excluded.active",
            (str(body["id"])[:40], str(body["title"])[:120], str(body.get("subtitle", ""))[:120], int(body["reward"]),
             str(body.get("icon", "🎯"))[:8], "tg" if body.get("kind") == "tg" else "link", str(body.get("url", ""))[:300],
             str(body.get("chat", ""))[:100], int(body.get("sort", 0)), 1 if body.get("active", True) else 0))
    return {"ok": True}


@router.post("/admin/mission/delete")
async def admin_mission_delete(body: dict = Body(...), u=Depends(admin_user)):
    async with db.tx() as c:
        await c.execute("UPDATE missions SET active=0 WHERE id=?", (body["id"],))
    return {"ok": True}


@router.get("/admin/users")
async def admin_users(q: str = "", u=Depends(admin_user)):
    q = q.strip()
    if q:
        like = f"%{q.lstrip('@')}%"
        rows = await db.fetchall("SELECT id,name,username,coins,tier_id,is_winner FROM users WHERE name LIKE ? "
                                 "OR username LIKE ? OR CAST(id AS TEXT)=? ORDER BY coins DESC LIMIT 30", (like, like, q))
    else:
        rows = await db.fetchall("SELECT id,name,username,coins,tier_id,is_winner FROM users ORDER BY coins DESC LIMIT 30")
    return {"users": rows}


@router.post("/admin/winner")
async def admin_winner(body: dict = Body(...), u=Depends(admin_user)):
    async with db.tx() as c:
        await c.execute("UPDATE users SET is_winner=? WHERE id=?", (1 if body.get("value") else 0, int(body["user_id"])))
    return {"ok": True}


@router.post("/admin/winners/top3")
async def admin_winners_top3(u=Depends(admin_user)):
    async with db.tx() as c:
        await c.execute("UPDATE users SET is_winner=0")
        await c.execute("UPDATE users SET is_winner=1 WHERE id IN (SELECT id FROM users ORDER BY coins DESC, created_at ASC LIMIT 3)")
    return {"ok": True}


@router.post("/admin/boxes")
async def admin_boxes(body: dict = Body(...), u=Depends(admin_user)):
    prizes = [int(x) for x in body.get("prizes", [])]
    if len(prizes) != 9 or any(p <= 0 for p in prizes):
        raise HTTPException(400, "9 ta musbat summa kerak")
    if body.get("shuffle"):
        random.shuffle(prizes)
    async with db.tx() as c:
        cur = await c.execute("SELECT COUNT(*) n FROM boxes WHERE opened_by IS NOT NULL")
        if (await cur.fetchone())["n"]:
            raise HTTPException(409, "Quti ochilgandan keyin o‘zgartirib bo‘lmaydi")
        for i, p in enumerate(prizes, 1):
            await c.execute("UPDATE boxes SET prize=? WHERE idx=?", (p, i))
    return {"ok": True}
