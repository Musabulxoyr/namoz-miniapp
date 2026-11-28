import os, asyncio, json, sqlite3
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.exceptions import TelegramRetryAfter, TelegramForbiddenError
from aiogram.types import (Message, CallbackQuery, InlineKeyboardMarkup,
                           InlineKeyboardButton, WebAppInfo, MenuButtonWebApp)

TOKEN = os.environ["BOT_TOKEN"]
URL = os.environ["WEBAPP_URL"]            # https://....up.railway.app
ADMIN = int(os.environ["ADMIN_ID"])       # sizning Telegram ID raqamingiz
DB = os.environ.get("DB_PATH", "users.db")

bot = Bot(TOKEN)
dp = Dispatcher()
pending = {}
QORI = []


def db():
    return sqlite3.connect(DB)


def init_db():
    with db() as c:
        c.execute("create table if not exists users(uid integer primary key)")


async def check_qorilar():
    global QORI
    qs = json.load(open("qorilar.json", encoding="utf8"))
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
        for q in qs:
            q["url"] = None
            for u in q.pop("urls"):
                t = u.replace("{n}", "1").replace("{nnn}", "001")
                try:
                    async with s.get(t, headers={"Range": "bytes=0-1023"}) as r:
                        if r.status in (200, 206) and "html" not in r.headers.get("Content-Type", ""):
                            q["url"] = u
                            break
                except Exception as e:
                    print("audio check fail:", t, e)
    QORI = qs
    print("Ishlayotgan qorilar:", [q["id"] for q in qs if q["url"]])


async def qori_loop():
    while True:
        try:
            await check_qorilar()
        except Exception as e:
            print("qori error:", e)
        await asyncio.sleep(6 * 3600)


async def index(_):
    return web.FileResponse("index.html")


async def qorilar(_):
    return web.json_response(QORI)


@dp.message(CommandStart())
async def start(m: Message):
    with db() as c:
        c.execute("insert or ignore into users(uid) values(?)", (m.from_user.id,))
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎧 Qur'on tinglash", web_app=WebAppInfo(url=URL))]])
    await m.answer("Assalomu alaykum! Qur'onni mashhur qorilar ovozida tinglang.", reply_markup=kb)


@dp.message(Command("stat"), F.from_user.id == ADMIN)
async def stat(m: Message):
    with db() as c:
        n = c.execute("select count(*) from users").fetchone()[0]
    await m.answer(f"Foydalanuvchilar: {n}")


@dp.message(F.from_user.id == ADMIN, ~F.text.startswith("/"))
async def admin_msg(m: Message):
    pending[ADMIN] = (m.chat.id, m.message_id)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Hammaga yuborish", callback_data="send"),
        InlineKeyboardButton(text="❌ Bekor qilish", callback_data="cancel")]])
    await m.reply("Shu xabar hamma foydalanuvchiga yuborilsinmi?", reply_markup=kb)


@dp.callback_query(F.data == "cancel", F.from_user.id == ADMIN)
async def cancel(cb: CallbackQuery):
    pending.pop(ADMIN, None)
    await cb.message.edit_text("Bekor qilindi.")


@dp.callback_query(F.data == "send", F.from_user.id == ADMIN)
async def send_all(cb: CallbackQuery):
    p = pending.pop(ADMIN, None)
    if not p:
        await cb.answer("Xabar topilmadi", show_alert=True)
        return
    await cb.message.edit_text("Yuborilmoqda...")
    with db() as c:
        uids = [r[0] for r in c.execute("select uid from users")]
    ok = bad = 0
    for uid in uids:
        for _ in range(2):
            try:
                await bot.copy_message(uid, p[0], p[1])
                ok += 1
                break
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after)
            except TelegramForbiddenError:
                with db() as c:
                    c.execute("delete from users where uid=?", (uid,))
                bad += 1
                break
            except Exception:
                bad += 1
                break
        await asyncio.sleep(0.05)
    await cb.message.edit_text(f"Tayyor. Yuborildi: {ok}, yetib bormadi: {bad}")


async def main():
    init_db()
    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/api/qorilar", qorilar)
    if os.path.isdir("img"):
        app.router.add_static("/img", "img")
    r = web.AppRunner(app)
    await r.setup()
    await web.TCPSite(r, "0.0.0.0", int(os.environ.get("PORT", 8080))).start()
    asyncio.create_task(qori_loop())
    await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(
        text="Qur'on", web_app=WebAppInfo(url=URL)))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
