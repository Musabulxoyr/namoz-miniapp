import os, re, asyncio, json, sqlite3
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command, CommandObject
from aiogram.exceptions import TelegramRetryAfter, TelegramForbiddenError
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup,
    InlineKeyboardButton, WebAppInfo, MenuButtonWebApp
)

TOKEN = os.environ["BOT_TOKEN"].strip().replace(" ", "").replace("\n", "")
URL = os.environ["WEBAPP_URL"].strip().rstrip("/")

# Bitta yoki bir nechta admin:
# ADMIN_ID=111111111 yoki ADMIN_ID=111111111,222222222
ADMINS = {
    int(x) for x in os.environ["ADMIN_ID"].replace(" ", "").split(",") if x
}
ADMIN = min(ADMINS)

DB = os.environ.get("DB_PATH", "users.db")
AUDIO_DIR = os.environ.get("AUDIO_DIR", "audio")
IMG_DIR = os.environ.get(
    "IMG_DIR",
    os.path.join(os.path.dirname(AUDIO_DIR.rstrip("/")), "img")
)

bot = Bot(TOKEN)
dp = Dispatcher()

pending = {}
QORI = []
BOT_USER = ""
CUR = {}


def db():
    return sqlite3.connect(DB)


def init_db():
    with db() as c:
        c.execute("""
            create table if not exists users(
                uid integer primary key
            )
        """)

        c.execute("""
            create table if not exists access(
                uid integer primary key,
                status text not null default 'pending'
            )
        """)

        c.execute("""
            create table if not exists tgaudio(
                qid text,
                n integer,
                file_id text,
                kind text,
                primary key(qid, n)
            )
        """)


def is_allowed(uid: int) -> bool:
    if uid in ADMINS:
        return True

    with db() as c:
        row = c.execute(
            "select status from access where uid=?",
            (uid,)
        ).fetchone()

    return bool(row and row[0] == "approved")


async def send_access_request(m: Message):
    uid = m.from_user.id

    # Agar oldindan ruxsat berilgan bo'lsa
    if is_allowed(uid):
        return True

    with db() as c:
        row = c.execute(
            "select status from access where uid=?",
            (uid,)
        ).fetchone()

        # Yangi foydalanuvchini pending holatiga qo'yamiz.
        # Agar denied bo'lsa ham qayta so'rov berishiga ruxsat.
        if not row or row[0] != "pending":
            c.execute(
                "insert or replace into access(uid, status) values(?, 'pending')",
                (uid,)
            )

    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="✅ Ruxsat berish",
            callback_data=f"approve:{uid}"
        ),
        InlineKeyboardButton(
            text="❌ Rad etish",
            callback_data=f"deny:{uid}"
        )
    ]])

    username = f"@{m.from_user.username}" if m.from_user.username else "username yo'q"

    for admin_id in ADMINS:
        try:
            await bot.send_message(
                admin_id,
                "🔐 <b>Yangi ruxsat so'rovi</b>\n\n"
                f"👤 Ism: {m.from_user.full_name}\n"
                f"🔗 Username: {username}\n"
                f"🆔 ID: <code>{uid}</code>",
                reply_markup=kb,
                parse_mode="HTML"
            )
        except Exception as e:
            print("Admin xabar yuborish xatosi:", e)

    return False


def load_qorilar():
    qs = json.load(open("qorilar.json", encoding="utf8"))

    for q in qs:
        q["urls"] = q.get("urls", [])
        q["url"] = q["urls"][0] if q["urls"] else None

    return qs


async def check_qorilar():
    global QORI

    qs = load_qorilar()
    QORI = qs

    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=15)
    ) as s:

        for q in qs:
            for u in q["urls"]:
                t = (
                    u.replace("{n}", "1")
                     .replace("{nnn}", "001")
                )

                if u.startswith("/audio/"):
                    folder = os.path.join(AUDIO_DIR, q["id"])

                    if (
                        os.path.isdir(folder)
                        and any(x.endswith(".mp3") for x in os.listdir(folder))
                    ):
                        q["url"] = u
                        break

                    continue

                try:
                    async with s.get(
                        t,
                        headers={"Range": "bytes=0-1023"}
                    ) as r:

                        if (
                            r.status in (200, 206)
                            and "html" not in r.headers.get("Content-Type", "")
                        ):
                            q["url"] = u
                            break

                except Exception as e:
                    print("audio check fail:", t, e)

    print(
        "Ishlayotgan qorilar:",
        [q["id"] for q in qs if q["url"]]
    )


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

    for d in (IMG_DIR, "img"):
        p = os.path.join(d, name)

        if os.path.isfile(p):
            return web.FileResponse(p)

    raise web.HTTPNotFound()


async def qorilar(_):
    with db() as c:
        rows = c.execute(
            "select qid, n from tgaudio"
        ).fetchall()

    tg = {}

    for qid, n in rows:
        tg.setdefault(qid, []).append(n)

    out = []

    for q in QORI:
        d = dict(q)

        local = [
            u for u in q["urls"]
            if u.startswith("/audio/")
        ]

        if local:
            folder = os.path.join(AUDIO_DIR, q["id"])
            have = []

            if os.path.isdir(folder):
                have = sorted(
                    int(x[:3])
                    for x in os.listdir(folder)
                    if re.fullmatch(r"\d{3}\.mp3", x)
                )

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

    # Adminlar uchun cheklov yo'q.
    # Oddiy foydalanuvchi uchun admin ruxsati kerak.
    if m.from_user.id not in ADMINS:

        allowed = await send_access_request(m)

        if not allowed:
            with db() as c:
                c.execute(
                    "insert or ignore into users(uid) values(?)",
                    (m.from_user.id,)
                )

            with db() as c:
                row = c.execute(
                    "select status from access where uid=?",
                    (m.from_user.id,)
                ).fetchone()

            if row and row[0] == "pending":
                await m.answer(
                    "🔒 <b>Botdan foydalanish uchun admin ruxsati kerak.</b>\n\n"
                    "📩 Sizning ruxsat so'rovingiz adminga yuborildi.\n"
                    "Admin ruxsat bergandan keyin botdan foydalanishingiz mumkin.",
                    parse_mode="HTML"
                )
            else:
                await m.answer(
                    "❌ Sizga hozircha botdan foydalanishga ruxsat berilmagan."
                )

            return

    # Faqat ruxsat berilgan foydalanuvchilar statistikaga qo'shiladi.
    with db() as c:
        c.execute(
            "insert or ignore into users(uid) values(?)",
            (m.from_user.id,)
        )

    arg = re.fullmatch(
        r"([a-z]+)_(\d{1,3})",
        command.args or ""
    )

    if arg:
        with db() as c:
            row = c.execute(
                "select file_id, kind from tgaudio "
                "where qid=? and n=?",
                (
                    arg.group(1),
                    int(arg.group(2))
                )
            ).fetchone()

        if row:
            q = next(
                (
                    x for x in QORI
                    if x["id"] == arg.group(1)
                ),
                None
            )

            cap = (
                f"{q['name'] if q else arg.group(1)} - "
                f"{int(arg.group(2))}-sura"
            )

            send = (
                m.answer_audio
                if row[1] == "a"
                else m.answer_document
            )

            await send(
                row[0],
                caption=cap
            )

            return

    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="🎧 Qur'on tinglash",
            web_app=WebAppInfo(url=URL)
        )
    ]])

    await m.answer(
        "Assalomu alaykum! Qur'onni mashhur qorilar ovozida tinglang.",
        reply_markup=kb
    )


# =========================
# ADMIN: RUXSAT BERISH
# =========================

@dp.callback_query(
    F.data.startswith("approve:"),
    F.from_user.id.in_(ADMINS)
)
async def approve_user(cb: CallbackQuery):
    uid = int(cb.data.split(":")[1])

    with db() as c:
        c.execute(
            "insert or replace into access(uid, status) "
            "values(?, 'approved')",
            (uid,)
        )

        c.execute(
            "insert or ignore into users(uid) values(?)",
            (uid,)
        )

    await cb.message.edit_text(
        f"✅ <b>Ruxsat berildi.</b>\n\n"
        f"Foydalanuvchi ID: <code>{uid}</code>",
        parse_mode="HTML"
    )

    try:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="🎧 Qur'on tinglash",
                web_app=WebAppInfo(url=URL)
            )
        ]])

        await bot.send_message(
            uid,
            "✅ <b>Admin sizga ruxsat berdi!</b>\n\n"
            "Endi botdan foydalanishingiz mumkin.",
            reply_markup=kb,
            parse_mode="HTML"
        )

    except TelegramForbiddenError:
        pass
    except Exception as e:
        print("Userga ruxsat xabari yuborilmadi:", e)

    await cb.answer("Ruxsat berildi")


# =========================
# ADMIN: RAD ETISH
# =========================

@dp.callback_query(
    F.data.startswith("deny:"),
    F.from_user.id.in_(ADMINS)
)
async def deny_user(cb: CallbackQuery):
    uid = int(cb.data.split(":")[1])

    with db() as c:
        c.execute(
            "insert or replace into access(uid, status) "
            "values(?, 'denied')",
            (uid,)
        )

    await cb.message.edit_text(
        f"❌ <b>Ruxsat rad etildi.</b>\n\n"
        f"Foydalanuvchi ID: <code>{uid}</code>",
        parse_mode="HTML"
    )

    try:
        await bot.send_message(
            uid,
            "❌ Hozircha botdan foydalanishga ruxsat berilmadi.\n\n"
            "Keyinroq yana /start bosib ruxsat so'rashingiz mumkin."
        )
    except TelegramForbiddenError:
        pass
    except Exception as e:
        print("Userga rad javobi yuborilmadi:", e)

    await cb.answer("Rad etildi")


# =========================
# STATISTIKA
# =========================

@dp.message(Command("stat"), F.from_user.id.in_(ADMINS))
async def stat(m: Message):

    with db() as c:
        total = c.execute(
            "select count(*) from users"
        ).fetchone()[0]

        approved = c.execute(
            "select count(*) from access where status='approved'"
        ).fetchone()[0]

        pending_count = c.execute(
            "select count(*) from access where status='pending'"
        ).fetchone()[0]

        denied = c.execute(
            "select count(*) from access where status='denied'"
        ).fetchone()[0]

    await m.answer(
        "📊 <b>Bot statistikasi</b>\n\n"
        f"👥 Foydalanuvchilar: {total}\n"
        f"✅ Ruxsat berilgan: {approved}\n"
        f"⏳ Kutilayotgan: {pending_count}\n"
        f"❌ Rad etilgan: {denied}",
        parse_mode="HTML"
    )


# =========================
# ADMIN: RUXSATNI BEKOR QILISH
# =========================

@dp.message(
    Command("revoke"),
    F.from_user.id.in_(ADMINS)
)
async def revoke(m: Message):

    parts = (m.text or "").split()

    if len(parts) != 2 or not parts[1].isdigit():
        await m.answer(
            "Foydalanuvchidan ruxsatni olish uchun:\n"
            "<code>/revoke USER_ID</code>",
            parse_mode="HTML"
        )
        return

    uid = int(parts[1])

    if uid in ADMINS:
        await m.answer("❌ Adminning ruxsatini bekor qilib bo'lmaydi.")
        return

    with db() as c:
        c.execute(
            "update access set status='denied' where uid=?",
            (uid,)
        )

    await m.answer(
        f"❌ Foydalanuvchi <code>{uid}</code> dan "
        f"foydalanish ruxsati bekor qilindi.",
        parse_mode="HTML"
    )

    try:
        await bot.send_message(
            uid,
            "❌ Admin sizning botdan foydalanish ruxsatingizni bekor qildi."
        )
    except Exception:
        pass


# =========================
# ADMIN: QORI REJIMI
# =========================

def parse_audio(m: Message):
    if m.from_user.id not in ADMINS:
        return None

    if not (m.audio or m.document):
        return None

    cap = re.fullmatch(
        r"([A-Za-z]+)\s+(\d{1,3})",
        (m.caption or "").strip()
    )

    if cap:
        return (
            cap.group(1).lower(),
            int(cap.group(2))
        )

    if CUR.get("q"):
        f = m.audio or m.document

        num = (
            re.search(
                r"(?:сура|sura|surah)\s*[-№#:]?\s*(\d{1,3})",
                m.caption or "",
                re.I
            )
            or re.search(
                r"\d{1,3}",
                f.file_name or ""
            )
            or re.search(
                r"\d{1,3}",
                m.caption or ""
            )
        )

        if num:
            return (
                CUR["q"],
                int(num.group(1))
            )

    return None


@dp.message(
    Command("qori"),
    F.from_user.id.in_(ADMINS)
)
async def set_qori(m: Message):

    arg = (m.text or "").split(maxsplit=1)
    ids = [x["id"] for x in QORI]

    if len(arg) < 2:
        CUR.clear()

        await m.answer(
            "Rejim o'chirildi.\n\n"
            "Qori idlari: " + ", ".join(ids) +
            "\n\nYoqish: /qori alijon"
        )

        return

    qid = arg[1].strip().lower()

    if qid not in ids:
        await m.answer(
            "Bunday qori yo'q.\n"
            "Idlar: " + ", ".join(ids)
        )
        return

    CUR["q"] = qid

    await m.answer(
        f"Endi yuborgan audiolaringiz <b>{qid}</b> uchun saqlanadi.\n\n"
        "Fayl nomida sura raqami bo'lsin:\n"
        "001.mp3, 002.mp3 ... 114.mp3\n\n"
        "Tugagach: /qori",
        parse_mode="HTML"
    )


@dp.message(
    F.from_user.id.in_(ADMINS),
    F.audio | F.document,
    parse_audio
)
async def save_audio(m: Message):

    qid, n = parse_audio(m)

    q = next(
        (x for x in QORI if x["id"] == qid),
        None
    )

    if not q:
        await m.reply(
            "Bunday qori yo'q. Ro'yxat: " +
            ", ".join(x["id"] for x in QORI)
        )
        return

    if not 1 <= n <= 114:
        await m.reply(
            f"Sura raqami 1 dan 114 gacha bo'lsin (keldi: {n})."
        )
        return

    f = m.audio or m.document

    if f.file_size and f.file_size > 20 * 1024 * 1024:

        with db() as c:
            c.execute(
                "insert or replace into tgaudio(qid, n, file_id, kind) "
                "values(?,?,?,?)",
                (
                    qid,
                    n,
                    f.file_id,
                    "a" if m.audio else "d"
                )
            )

        try:
            await m.reply(
                f"Saqlandi (Telegram orqali, katta fayl): "
                f"{qid} / {n:03d}"
            )
        except Exception:
            pass

        return

    folder = os.path.join(
        AUDIO_DIR,
        qid
    )

    os.makedirs(
        folder,
        exist_ok=True
    )

    path = os.path.join(
        folder,
        f"{n:03d}.mp3"
    )

    try:
        await bot.download(
            f,
            destination=path
        )

    except Exception as e:
        await m.reply(
            f"{n:03d}: saqlanmadi: {e}"
        )
        return

    local = f"/audio/{qid}/{{nnn}}.mp3"

    if local not in q["urls"]:
        q["urls"].append(local)

    if not q["url"]:
        q["url"] = local

    try:
        await m.reply(
            f"Saqlandi: {qid} / {n:03d}"
        )
    except Exception:
        pass


# =========================
# ADMIN: QORI RASMI
# =========================

def parse_photo(m: Message):

    if m.from_user.id not in ADMINS:
        return None

    is_img = bool(m.photo) or (
        m.document
        and (m.document.mime_type or "").startswith("image/")
    )

    cap = (m.caption or "").strip().lower()

    if is_img and cap in [q["id"] for q in QORI]:
        return cap

    return None


@dp.message(
    F.from_user.id.in_(ADMINS),
    F.photo | F.document,
    parse_photo
)
async def save_photo(m: Message):

    qid = parse_photo(m)
    f = m.photo[-1] if m.photo else m.document

    os.makedirs(
        IMG_DIR,
        exist_ok=True
    )

    try:
        await bot.download(
            f,
            destination=os.path.join(
                IMG_DIR,
                f"{qid}.jpg"
            )
        )

    except Exception as e:
        await m.reply(
            f"Rasm saqlanmadi: {e}"
        )
        return

    await m.reply(
        f"Rasm saqlandi: {qid}"
    )


# =========================
# ADMIN: BROADCAST
# =========================

@dp.message(
    F.from_user.id.in_(ADMINS),
    ~F.text.startswith("/")
)
async def admin_msg(m: Message):

    pending[m.from_user.id] = (
        m.chat.id,
        m.message_id
    )

    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="✅ Hammaga yuborish",
            callback_data="send"
        ),
        InlineKeyboardButton(
            text="❌ Bekor qilish",
            callback_data="cancel"
        )
    ]])

    await m.reply(
        "Shu xabar barcha ruxsat berilgan foydalanuvchilarga yuborilsinmi?",
        reply_markup=kb
    )


@dp.callback_query(
    F.data == "cancel",
    F.from_user.id.in_(ADMINS)
)
async def cancel(cb: CallbackQuery):

    pending.pop(
        cb.from_user.id,
        None
    )

    await cb.message.edit_text(
        "Bekor qilindi."
    )

    await cb.answer()


@dp.callback_query(
    F.data == "send",
    F.from_user.id.in_(ADMINS)
)
async def send_all(cb: CallbackQuery):

    p = pending.pop(
        cb.from_user.id,
        None
    )

    if not p:
        await cb.answer(
            "Xabar topilmadi",
            show_alert=True
        )
        return

    await cb.message.edit_text(
        "Yuborilmoqda..."
    )

    with db() as c:
        uids = [
            r[0]
            for r in c.execute(
                "select uid from users"
            )
        ]

    ok = 0
    bad = 0

    for uid in uids:

        # Faqat ruxsat berilgan foydalanuvchilarga yuboriladi.
        if not is_allowed(uid):
            continue

        for _ in range(2):
            try:
                await bot.copy_message(
                    uid,
                    p[0],
                    p[1]
                )

                ok += 1
                break

            except TelegramRetryAfter as e:
                await asyncio.sleep(
                    e.retry_after
                )

            except TelegramForbiddenError:
                with db() as c:
                    c.execute(
                        "delete from users where uid=?",
                        (uid,)
                    )

                bad += 1
                break

            except Exception:
                bad += 1
                break

        await asyncio.sleep(0.05)

    await cb.message.edit_text(
        f"Tayyor.\n\n"
        f"✅ Yuborildi: {ok}\n"
        f"❌ Yetib bormadi: {bad}"
    )


# =========================
# MAIN
# =========================

async def main():

    global QORI
    global BOT_USER

    init_db()

    QORI = load_qorilar()

    app = web.Application()

    app.router.add_get(
        "/",
        index
    )

    app.router.add_get(
        "/api/qorilar",
        qorilar
    )

    os.makedirs(
        AUDIO_DIR,
        exist_ok=True
    )

    app.router.add_static(
        "/audio",
        AUDIO_DIR
    )

    os.makedirs(
        IMG_DIR,
        exist_ok=True
    )

    app.router.add_get(
        "/img/{name}",
        img
    )

    r = web.AppRunner(app)

    await r.setup()

    await web.TCPSite(
        r,
        "0.0.0.0",
        int(os.environ.get("PORT", 8080))
    ).start()

    asyncio.create_task(
        qori_loop()
    )

    BOT_USER = (
        await bot.get_me()
    ).username or ""

    await bot.set_chat_menu_button(
        menu_button=MenuButtonWebApp(
            text="Qur'on",
            web_app=WebAppInfo(url=URL)
        )
    )

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
