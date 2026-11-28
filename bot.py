import os, re, asyncio, json, sqlite3
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command, CommandObject
from aiogram.exceptions import TelegramRetryAfter, TelegramForbiddenError
from aiogram.types import (Message, CallbackQuery, InlineKeyboardMarkup,
                           InlineKeyboardButton, WebAppInfo, MenuButtonWebApp)

TOKEN = os.environ["BOT_TOKEN"].strip().replace(" ", "").replace("\n", "")
URL = os.environ["WEBAPP_URL"].strip().rstrip("/")            # https://....up.railway.app
# bitta yoki bir nechta admin: ADMIN_ID=111111111 yoki ADMIN_ID=111111111,222222222
ADMINS = {int(x) for x in os.environ["ADMIN_ID"].replace(" ", "").split(",") if x}
ADMIN = min(ADMINS)
DB = os.environ.get("DB_PATH", "users.db")
AUDIO_DIR = os.environ.get("AUDIO_DIR", "audio")   # o'zbek qorilar mp3 fayllari papkasi
# qori rasmlari: AUDIO_DIR bilan bir papkada (masalan /data/img), xohlasangiz IMG_DIR bilan o'zgartiring
IMG_DIR = os.environ.get("IMG_DIR") or os.path.join(os.path.dirname(AUDIO_DIR.rstrip("/")), "img")

bot = Bot(TOKEN)
dp = Dispatcher()
pending = {}
QORI = []
BOT_USER = ""


def db():
    return sqlite3.connect(DB)


def init_db():
    with db() as c:
        c.execute("create table if not exists users(uid integer primary key)")
        c.execute("create table if not exists tgaudio(qid text, n integer, file_id text, kind text, primary key(qid, n))")


def load_qorilar():
    qs = json.load(open("qorilar.json", encoding="utf8"))
    for q in qs:
        q["urls"] = q.get("urls", [])
        q["url"] = q["urls"][0] if q["urls"] else None
    return qs


async def check_qorilar():
    global QORI
    qs = load_qorilar()
    QORI = qs  # darhol ishlaydi, tekshiruv keyin yaxshilaydi
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
        for q in qs:
            for u in q["urls"]:
                t = u.replace("{n}", "1").replace("{nnn}", "001")
                if u.startswith("/audio/"):  # o'zimizning serverdagi fayl
                    folder = os.path.join(AUDIO_DIR, q["id"])
                    if os.path.isdir(folder) and any(x.endswith(".mp3") for x in os.listdir(folder)):
                        q["url"] = u
                        break
                    continue
                try:
                    async with s.get(t, headers={"Range": "bytes=0-1023"}) as r:
                        if r.status in (200, 206) and "html" not in r.headers.get("Content-Type", ""):
                            q["url"] = u
                            break
                except Exception as e:
                    print("audio check fail:", t, e)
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


async def img(request):
    name = os.path.basename(request.match_info["name"])
    for d in (IMG_DIR, "img"):  # avval volume, keyin repodagi img papka
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return web.FileResponse(p)
    raise web.HTTPNotFound()


async def qorilar(_):
    with db() as c:
        rows = c.execute("select qid, n from tgaudio").fetchall()
    tg = {}
    for qid, n in rows:
        tg.setdefault(qid, []).append(n)
    out = []
    for q in QORI:
        d = dict(q)
        local = [u for u in q["urls"] if u.startswith("/audio/")]
        if local:
            folder = os.path.join(AUDIO_DIR, q["id"])
            have = []
            if os.path.isdir(folder):
                have = sorted(int(x[:3]) for x in os.listdir(folder) if re.fullmatch(r"\d{3}\.mp3", x))
            d["url"] = local[0] if have else None
            d["have"] = have
        else:
            d["have"] = None
        d["tg"] = sorted(tg.get(q["id"], []))
        if not d["url"] and d["tg"]:
            d["url"] = "tg"
        d["bot"] = BOT_USER
        d.pop("urls", None)
        out.append(d)
    return web.json_response(out)


@dp.message(CommandStart())
async def start(m: Message, command: CommandObject):
    with db() as c:
        c.execute("insert or ignore into users(uid) values(?)", (m.from_user.id,))
    arg = re.fullmatch(r"([a-z]+)_(\d{1,3})", command.args or "")
    if arg:
        with db() as c:
            row = c.execute("select file_id, kind from tgaudio where qid=? and n=?",
                            (arg.group(1), int(arg.group(2)))).fetchone()
        if row:
            q = next((x for x in QORI if x["id"] == arg.group(1)), None)
            cap = f"{q['name'] if q else arg.group(1)} - {int(arg.group(2))}-sura"
            send = m.answer_audio if row[1] == "a" else m.answer_document
            await send(row[0], caption=cap)
            return
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎧 Qur'on tinglash", web_app=WebAppInfo(url=URL))]])
    await m.answer("Assalomu alaykum! Qur'onni mashhur qorilar ovozida tinglang.", reply_markup=kb)


@dp.message(Command("stat"), F.from_user.id.in_(ADMINS))
async def stat(m: Message):
    with db() as c:
        n = c.execute("select count(*) from users").fetchone()[0]
    await m.answer(f"Foydalanuvchilar: {n}")


CUR = {}  # admin tanlagan qori: /qori alijon


def parse_audio(m: Message):
    """(qori_id, sura_raqami) yoki None. Izoh 'alijon 5' yoki /qori rejimi + fayl nomidagi raqam."""
    if m.from_user.id not in ADMINS or not (m.audio or m.document):
        return None
    cap = re.fullmatch(r"([A-Za-z]+)\s+(\d{1,3})", (m.caption or "").strip())
    if cap:
        return cap.group(1).lower(), int(cap.group(2))
    if CUR.get("q"):
        f = m.audio or m.document
        # 1) izohdagi "СУРА 7" / "Sura 7" ; 2) fayl nomidagi raqam ; 3) izohdagi birinchi raqam
        num = (re.search(r"(?:сура|sura|surah)\s*[-№#:]?\s*(\d{1,3})", m.caption or "", re.I)
               or re.search(r"\d{1,3}", f.file_name or "")
               or re.search(r"\d{1,3}", m.caption or ""))
        if num:
            return CUR["q"], int(num.group(1) if num.re.groups else num.group())
    return None


@dp.message(Command("qori"), F.from_user.id.in_(ADMINS))
async def set_qori(m: Message):
    arg = (m.text or "").split(maxsplit=1)
    ids = [x["id"] for x in QORI]
    if len(arg) < 2:
        CUR.clear()
        await m.answer("Rejim o'chirildi. Qori idlari: " + ", ".join(ids) +
                       "\nYoqish: /qori alijon")
        return
    qid = arg[1].strip().lower()
    if qid not in ids:
        await m.answer("Bunday qori yo'q. Idlar: " + ", ".join(ids))
        return
    CUR["q"] = qid
    await m.answer(f"Endi yuborgan audiolaringiz {qid} uchun saqlanadi.\n"
                   "Fayl nomida sura raqami bo'lsin: 001.mp3, 002.mp3 ... 114.mp3\n"
                   "Tugagach: /qori")


@dp.message(F.from_user.id.in_(ADMINS), F.audio | F.document, parse_audio)
async def save_audio(m: Message):
    qid, n = parse_audio(m)
    q = next((x for x in QORI if x["id"] == qid), None)
    if not q:
        await m.reply("Bunday qori yo'q. Ro'yxat: " + ", ".join(x["id"] for x in QORI))
        return
    if not 1 <= n <= 114:
        await m.reply(f"Sura raqami 1 dan 114 gacha bo'lsin (keldi: {n}).")
        return
    f = m.audio or m.document
    if f.file_size and f.file_size > 20 * 1024 * 1024:
        # katta fayl: yuklab olmaymiz, faqat Telegram file_id ni eslab qolamiz
        with db() as c:
            c.execute("insert or replace into tgaudio(qid, n, file_id, kind) values(?,?,?,?)",
                      (qid, n, f.file_id, "a" if m.audio else "d"))
        try:
            await m.reply(f"Saqlandi (Telegram orqali, katta fayl): {qid} / {n:03d}")
        except Exception:
            pass
        return
    folder = os.path.join(AUDIO_DIR, qid)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{n:03d}.mp3")
    try:
        await bot.download(f, destination=path)
    except Exception as e:
        await m.reply(f"{n:03d}: saqlanmadi: {e}")
        return
    local = f"/audio/{qid}/{{nnn}}.mp3"
    if local not in q["urls"]:
        q["urls"].append(local)
    if not q["url"]:
        q["url"] = local
    try:
        await m.reply(f"Saqlandi: {qid} / {n:03d}")
    except Exception:
        pass


def parse_photo(m: Message):
    """Rasm izohida qori id si bo'lsa (masalan: alijon) shu id ni qaytaradi."""
    if m.from_user.id not in ADMINS:
        return None
    is_img = bool(m.photo) or (m.document and (m.document.mime_type or "").startswith("image/"))
    cap = (m.caption or "").strip().lower()
    if is_img and cap in [q["id"] for q in QORI]:
        return cap
    return None


@dp.message(F.from_user.id.in_(ADMINS), F.photo | F.document, parse_photo)
async def save_photo(m: Message):
    qid = parse_photo(m)
    f = m.photo[-1] if m.photo else m.document
    os.makedirs(IMG_DIR, exist_ok=True)
    try:
        await bot.download(f, destination=os.path.join(IMG_DIR, f"{qid}.jpg"))
    except Exception as e:
        await m.reply(f"Rasm saqlanmadi: {e}")
        return
    await m.reply(f"Rasm saqlandi: {qid}")


@dp.message(F.from_user.id.in_(ADMINS), ~F.text.startswith("/"))
async def admin_msg(m: Message):
    pending[m.from_user.id] = (m.chat.id, m.message_id)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Hammaga yuborish", callback_data="send"),
        InlineKeyboardButton(text="❌ Bekor qilish", callback_data="cancel")]])
    await m.reply("Shu xabar hamma foydalanuvchiga yuborilsinmi?", reply_markup=kb)


@dp.callback_query(F.data == "cancel", F.from_user.id.in_(ADMINS))
async def cancel(cb: CallbackQuery):
    pending.pop(cb.from_user.id, None)
    await cb.message.edit_text("Bekor qilindi.")


@dp.callback_query(F.data == "send", F.from_user.id.in_(ADMINS))
async def send_all(cb: CallbackQuery):
    p = pending.pop(cb.from_user.id, None)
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
    global QORI
    init_db()
    QORI = load_qorilar()
    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/api/qorilar", qorilar)
    os.makedirs(AUDIO_DIR, exist_ok=True)
    app.router.add_static("/audio", AUDIO_DIR)
    os.makedirs(IMG_DIR, exist_ok=True)
    app.router.add_get("/img/{name}", img)
    r = web.AppRunner(app)
    await r.setup()
    await web.TCPSite(r, "0.0.0.0", int(os.environ.get("PORT", 8080))).start()
    asyncio.create_task(qori_loop())
    global BOT_USER
    BOT_USER = (await bot.get_me()).username or ""
    await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(
        text="Qur'on", web_app=WebAppInfo(url=URL)))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
