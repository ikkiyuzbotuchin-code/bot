
import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from aiogram.types import MenuButtonWebApp, WebAppInfo

import config
import db
from api import router
from botapp import INFO, bot, dp

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("app")

INDEX = Path(__file__).resolve().parent / "index.html"


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not config.BOT_TOKEN and not config.DEV_MODE:
        raise RuntimeError(
            "BOT_TOKEN o‘rnatilmagan (Railway → Variables)"
        )

    await db.init()
    task = None

    if bot:
        me = await bot.get_me()
        INFO["username"] = me.username or ""

        try:
            if config.WEBAPP_URL:
                await bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(
                        text="🎁 O‘yin",
                        web_app=WebAppInfo(url=config.WEBAPP_URL)
                    )
                )
        except Exception as e:
            log.warning("menu button: %s", e)

        task = asyncio.create_task(
            dp.start_polling(bot, handle_signals=False)
        )

        log.info(
            "Bot ishga tushdi: @%s | webapp: %s",
            INFO["username"],
            config.WEBAPP_URL or "(domen yo‘q!)"
        )

    try:
        yield
    finally:
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        if bot:
            await bot.session.close()

        await db.close()


app = FastAPI(
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None
)

app.include_router(router)


@app.get("/health")
async def health():
    return {"ok": True}


@app.get("/")
async def index():
    return FileResponse(
        INDEX,
        headers={"Cache-Control": "no-store"}
    )
    
