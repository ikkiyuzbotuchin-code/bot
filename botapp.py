import logging
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, CommandObject
from aiogram.types import (CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message,
                           WebAppInfo)
from . import config, db

log = logging.getLogger("bot")
bot: Bot | None = Bot(config.BOT_TOKEN) if config.BOT_ENABLED else None
dp = Dispatcher()
INFO = {"username": ""}


def webapp_kb() -> InlineKeyboardMarkup | None:
    if not config.WEBAPP_URL:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎁 O‘yinni ochish", web_app=WebAppInfo(url=config.WEBAPP_URL))]])


@dp.message(CommandStart())
async def start(m: Message, command: CommandObject):
    ref = None
    if command.args and command.args.startswith("ref_") and command.args[4:].isdigit():
        ref = int(command.args[4:])
    await db.upsert_user({"id": m.from_user.id, "first_name": m.from_user.first_name,
                          "last_name": m.from_user.last_name, "username": m.from_user.username}, ref)
    await m.answer("🎁 <b>Sirli Quti</b> o‘yiniga xush kelibsiz!\n\n"
                   "Qutini bosing, tanga yig‘ing va 31-dekabr final o‘yinida sovg‘alarni yutib oling.",
                   parse_mode="HTML", reply_markup=webapp_kb())


async def notify_admins(text: str):
    """Kanalga (bo‘lmasa adminlarga) xabar yuboradi."""
    if not bot:
        log.info("[ADMIN XABAR] %s", text)
        return
    targets = [config.ADMIN_CHANNEL_ID] if config.ADMIN_CHANNEL_ID else list(config.ADMIN_IDS)
    for t in targets:
        try:
            await bot.send_message(t, text, parse_mode="HTML")
        except Exception as e:
            log.warning("notify_admins %s: %s", t, e)


async def decide_payment(pid: int, ok: bool, admin_id: int):
    """To‘lovni bir marta tasdiqlaydi/rad etadi. Qaytaradi: (payment, tier) yoki None."""
    async with db.tx() as c:
        cur = await c.execute("SELECT * FROM payments WHERE id=?", (pid,))
        p = await cur.fetchone()
        if not p or p["status"] != "pending":
            return None
        p = dict(p)
        cur = await c.execute("SELECT * FROM tiers WHERE id=?", (p["tier_id"],))
        t = dict(await cur.fetchone())
        import time
        if ok:
            await c.execute("UPDATE payments SET status='approved', decided_at=?, decided_by=? WHERE id=?",
                            (int(time.time()), admin_id, pid))
            await c.execute("UPDATE users SET tier_id=?, tap_power=MAX(tap_power,?) WHERE id=?",
                            (t["id"], t["tap_power"], p["user_id"]))
        else:
            await c.execute("UPDATE payments SET status='rejected', decided_at=?, decided_by=?, "
                            "img_hash=img_hash||':rej'||id WHERE id=?", (int(time.time()), admin_id, pid))
        return p, t


@dp.callback_query(F.data.startswith("pay:"))
async def pay_cb(cb: CallbackQuery):
    if cb.from_user.id not in config.ADMIN_IDS:
        await cb.answer("Bu tugma faqat adminlar uchun", show_alert=True)
        return
    _, act, pid = cb.data.split(":")
    ok = act == "ok"
    res = await decide_payment(int(pid), ok, cb.from_user.id)
    if not res:
        await cb.answer("Bu chek allaqachon ko‘rib chiqilgan", show_alert=True)
        return
    p, t = res
    mark = "✅ TASDIQLANDI" if ok else "❌ RAD ETILDI"
    try:
        await cb.message.edit_caption(caption=(cb.message.caption or "") + f"\n\n{mark} — {cb.from_user.full_name}",
                                      reply_markup=None)
    except Exception as e:
        log.warning("edit_caption: %s", e)
    try:
        if ok:
            await bot.send_message(p["user_id"], f"🎉 To‘lovingiz tasdiqlandi! <b>{t['name']}</b> yoqildi — "
                                   f"endi har bosishda +{t['tap_power']} tanga.", parse_mode="HTML",
                                   reply_markup=webapp_kb())
        else:
            await bot.send_message(p["user_id"], "❌ To‘lov chekingiz rad etildi. To‘g‘ri chek bilan qayta urinib ko‘ring.")
    except Exception as e:
        log.warning("user notify: %s", e)
    await cb.answer(mark)
