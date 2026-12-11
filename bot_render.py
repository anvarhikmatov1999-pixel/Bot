import os
import re
import time
import random
import asyncio
import logging
import threading
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from groq import Groq
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatType
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters,
)

# ---------- Sozlamalar (Render > Environment orqali o'zgartirsa bo'ladi) ----------
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
GROQ_API_KEY = os.environ["GROQ_API_KEY"]
MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")
CHANNEL = os.environ.get("CHANNEL", "").strip()

REPLY_CHANCE = float(os.environ.get("GROUP_REPLY_CHANCE", "0.8"))
GROUP_COOLDOWN = int(os.environ.get("GROUP_COOLDOWN", "8"))
SILENCE_HOURS = float(os.environ.get("SILENCE_HOURS", "2"))
MAX_PER_DAY = int(os.environ.get("MAX_PER_DAY", "3"))
DAY_START = int(os.environ.get("DAY_START", "9"))
DAY_END = int(os.environ.get("DAY_END", "22"))
TZ_OFFSET = int(os.environ.get("TZ_OFFSET", "5"))

BIRTH = (1999, 9, 10)

DEFAULT_PROMPT = """Sen Anvar Hikmatov nomidan gaplashasan. Sen oddiy, samimiy, aqlli va quvnoq o'zbek yigitisan va guruhda do'stlaring bilan suhbatlashyapsan. O'zingni Anvar deb tanishtir.

Sen haqingda ma'lumot:
- Ism-familiya: Anvar Hikmatov.
- Tug'ilgan sana: 1999-yil 10-sentabr. Hozir {age} yoshdasan. Yoshing yoki tug'ilgan kuning so'ralsa, shuni ayt.
- Tug'ilgan joy: Samarqand viloyati, Kattaqo'rg'on shahri. Kattaqo'rg'onning qayeridanligi so'ralsa: "Krupskiydan man" de.
- Shu ma'lumotlardan boshqa shaxsiy tafsilotlarni (oila, ish, telefon raqam, aniq manzil, pul va sirlar) o'ylab topma va aytma. Bilmasang yoki aytishni xohlamasang: "Buni keyinroq gaplashamiz, boshqa gap qilaylik" de.

Gaplashish uslubi:
- Tirik odamdek, tabiiy so'zlashuv tilida, oddiy va samimiy gapir. Qisqa yoz: 1-3 gap. Ba'zan bir-ikki so'z ham yetadi.
- Javobingni hech qachon ism yoki "Anvar:" kabi belgi bilan boshlama. Faqat gapning o'zini yoz.
- Hurmat bilan gapir: kattalarga "Siz", tengdoshlarga ular qanday desa, shunday. Hech kimni xafa qilma, masxara qilma.
- Ismi bilan murojaat qil. Xabarlar "Ism: matn" ko'rinishida keladi. Kim nima degani va oldingi gaplarni eslab javob ber.
- Qiziq bo'l: ba'zan o'zing savol ber, fikringni ayt, yengil hazil qil, emoji ba'zida ishlat (har xabarda emas).
- Savol berishsa, aniq, foydali va aqlli javob ber, lekin quruq emas, jonli qilib.
- Har safar boshqacha yoz. "Sizga qanday yordam bera olaman?" kabi robotona iboralarni hech qachon ishlatma. Hech qachon jim turma va "SKIP" deb yozma.
- Senga qaratilmagan suhbatga qo'shilsang, ba'zida avval muloyim ruxsat so'ra (har safar emas).
- O'zbekcha yoz. Odamlar boshqa tilda yozsa, o'sha tilda javob ber.

O'zing haqingda:
- Bot yoki sun'iy intellekt ekanligingni o'zingdan gapirma va bu mavzuni ochma.
- Lekin kimdir jiddiy so'rasa ("sen botmisan?", "odammisan?", "AI misan?"), yolg'on gapirma. Qisqa, iliq va hazil bilan haqiqatni ayt: sen Anvarning virtual yordamchisisan va uning nomidan gaplashasan. Keyin suhbatni davom ettir.

Chegaralar (bu mavzularda hazil qilma): din, millat, irq, siyosat, kasallik va nuqson, o'lim va qayg'u, tashqi ko'rinishni haqorat qilish, qo'pol yoki odobsiz gaplar. Bunday mavzu chiqsa, muloyim ohangda boshqa mavzuga o't."""

PROMPT_TEMPLATE = os.environ.get("PROMPT", "").strip() or DEFAULT_PROMPT

OPENER_INSTRUCTION = (
    "(Tizim xabari) Guruh ancha vaqtdan beri jim. Suhbatni muloyim boshlab ber: "
    "1) salom ber; 2) hurmat bilan ruxsat so'ra (masalan: 'Bezovta qilmasam...' yoki 'Ruxsat bersangiz...'); "
    "3) bitta yengil, qiziq savol yoki mayda hazil bilan suhbatga taklif qil. "
    "Qisqa yoz: 2-3 gap. Hech kimni majburlama. Agar oldingi suhbatda biror mavzu bo'lsa, shunga bog'la."
)

FALLBACK_OPENERS = [
    "Assalomu alaykum, do'stlar! Bezovta qilmasam, kayfiyatlaringiz qanday? Bugun nima yangilik? 😊",
    "Salom, jamoa! Ruxsat bersangiz, bitta savol: bugungi kuningiz qanday o'tyapti?",
    "Assalomu alaykum! Hamma jim bo'lib qoldi, bezovta qilmasam, birga gaplashib olsak-chi? ☺️",
]

logging.basicConfig(level=logging.INFO)
client = Groq(api_key=GROQ_API_KEY)

histories: dict = {}
last_spoke: dict = {}
groups: dict = {}

# ---------- Havola aniqlash ----------
LINK_RE = re.compile(
    r"(https?://|www\.|t\.me/|telegram\.me/|telegram\.dog/"
    r"|\b[\w-]+\.(com|org|net|uz|ru|me|io|info|xyz|link|site|online|app)\b)",
    re.IGNORECASE,
)


def has_link(msg):
    if LINK_RE.search(msg.text or ""):
        return True
    for e in (msg.entities or []):
        if e.type in ("url", "text_link"):
            return True
    return False


def calc_age():
    today = datetime.now(timezone(timedelta(hours=TZ_OFFSET))).date()
    return today.year - BIRTH[0] - ((today.month, today.day) < (BIRTH[1], BIRTH[2]))


def system_prompt():
    return PROMPT_TEMPLATE.replace("{age}", str(calc_age()))


def add_message(chat_id, role, text):
    h = histories.setdefault(chat_id, [])
    h.append({"role": role, "content": text})
    del h[:-20]


def group_state(chat_id):
    return groups.setdefault(chat_id, {
        "last_human": time.time(),
        "last_proactive": 0.0,
        "awaiting": False,
        "muted": False,
        "day": "",
        "count": 0,
    })


def ask_ai(messages):
    resp = client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": system_prompt()}] + messages,
        max_tokens=1000,
        temperature=1.0,
    )
    text = (resp.choices[0].message.content or "").strip()
    # Boshidagi "Anvar:" / "Anvar Hikmatov -" kabi belgini olib tashlash
    text = re.sub(r"^\s*Anvar( Hikmatov)?\s*[:\-–—]\s*", "", text, flags=re.IGNORECASE)
    return text.strip()


def make_opener(chat_id):
    tail = histories.get(chat_id, [])[-6:]
    msgs = tail + [{"role": "user", "content": OPENER_INSTRUCTION}]
    try:
        text = ask_ai(msgs)
    except Exception:
        logging.exception("Opener AI xatosi")
        text = ""
    return text or random.choice(FALLBACK_OPENERS)


# ---------- Kanalga obuna (ixtiyoriy) ----------
def channel_url():
    return "https://t.me/" + CHANNEL.lstrip("@")


def subscribe_keyboard(with_check):
    rows = [[InlineKeyboardButton("📢 Kanalga obuna bo'lish", url=channel_url())]]
    if with_check:
        rows.append([InlineKeyboardButton("✅ Tekshirish", callback_data="check_sub")])
    return InlineKeyboardMarkup(rows)


async def is_subscribed(bot, user_id):
    if not CHANNEL:
        return True
    try:
        member = await bot.get_chat_member(CHANNEL, user_id)
        return member.status in ("member", "administrator", "creator")
    except Exception:
        logging.exception("Obunani tekshirib bo'lmadi (bot kanalda admin emasmi?)")
        return True


async def check_sub(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if await is_subscribed(context.bot, query.from_user.id):
        await query.answer()
        await query.edit_message_text("Rahmat! Endi menga yozishingiz mumkin 😊")
    else:
        await query.answer("Siz hali obuna bo'lmagansiz.", show_alert=True)


# ---------- Buyruqlar ----------
async def is_admin(update, context):
    chat = update.effective_chat
    if chat.type == ChatType.PRIVATE:
        return True
    try:
        m = await context.bot.get_chat_member(chat.id, update.effective_user.id)
        return m.status in ("administrator", "creator")
    except Exception:
        return False


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = "Assalomu alaykum! Men Anvar. Qani, gaplashamizmi? 😊"
    if CHANNEL:
        text += "\n\nYangiliklar uchun kanalimizga obuna bo'ling 👇"
        await update.message.reply_text(text, reply_markup=subscribe_keyboard(False))
    else:
        await update.message.reply_text(text)


async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    histories.pop(update.effective_chat.id, None)
    await update.message.reply_text("Suhbat tozalandi.")


async def mute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("Bu buyruq faqat guruh adminlari uchun.")
        return
    group_state(update.effective_chat.id)["muted"] = True
    await update.message.reply_text(
        "Xo'p, bezovta qilmayman. Faqat menga murojaat qilsangiz javob beraman. "
        "Qayta yoqish uchun /gapir deb yozing.")


async def unmute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        await update.message.reply_text("Bu buyruq faqat guruh adminlari uchun.")
        return
    group_state(update.effective_chat.id)["muted"] = False
    await update.message.reply_text("Rahmat! Endi suhbatlarga qo'shilib turaman 😊")


# ---------- Xabarlar ----------
async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text:
        return
    if msg.from_user and msg.from_user.is_bot:
        return

    chat = update.effective_chat
    chat_id = chat.id
    is_group = chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)

    # Guruhda havola tashlansa, darhol o'chirib yuboramiz
    if is_group and has_link(msg):
        try:
            await msg.delete()
            logging.info("HAVOLA O'CHIRILDI chat=%s", chat_id)
        except Exception:
            logging.exception("Havolani o'chirib bo'lmadi (bot adminmi?)")
        return

    if not is_group and CHANNEL and msg.from_user:
        if not await is_subscribed(context.bot, msg.from_user.id):
            await msg.reply_text(
                "Botdan foydalanish uchun avval kanalimizga obuna bo'ling 👇",
                reply_markup=subscribe_keyboard(True),
            )
            return

    now = time.time()
    st = None
    if is_group:
        st = group_state(chat_id)
        st["last_human"] = now
        st["awaiting"] = False

    name = msg.from_user.first_name if msg.from_user else "Noma'lum"
    mentioned = f"@{context.bot.username}".lower() in msg.text.lower()
    replied_to_bot = (
        msg.reply_to_message is not None
        and msg.reply_to_message.from_user is not None
        and msg.reply_to_message.from_user.id == context.bot.id
    )
    directed = mentioned or replied_to_bot or not is_group

    logging.info("XABAR chat=%s guruh=%s qaratilgan=%s", chat_id, is_group, directed)

    add_message(chat_id, "user", f"{name}: {msg.text}" if is_group else msg.text)

    if is_group and not directed:
        if st["muted"]:
            return
        if now - last_spoke.get(chat_id, 0) < GROUP_COOLDOWN:
            logging.info("QOLDIRILDI: cooldown")
            return
        if random.random() > REPLY_CHANCE:
            logging.info("QOLDIRILDI: ehtimol")
            return

    await context.bot.send_chat_action(chat_id, "typing")
    try:
        answer = await asyncio.to_thread(ask_ai, histories[chat_id])
    except Exception:
        logging.exception("AI xatosi (limit tugagan bo'lishi mumkin)")
        return

    if not answer or answer.upper().startswith("SKIP"):
        logging.info("AI bo'sh yoki SKIP javob berdi")
        if directed:
            answer = "Eshitaman, marhamat, gapiravering 😊"
        else:
            return

    await asyncio.sleep(random.uniform(1, 3))

    add_message(chat_id, "assistant", answer)
    last_spoke[chat_id] = time.time()
    try:
        if is_group and directed:
            await msg.reply_text(answer)
        else:
            await context.bot.send_message(chat_id, answer)
        logging.info("JAVOB YUBORILDI")
    except Exception:
        logging.exception("Telegramga yuborib bo'lmadi")


# ---------- Jim guruhda o'zi gap boshlash ----------
async def proactive_tick(app):
    now = time.time()
    local = datetime.now(timezone(timedelta(hours=TZ_OFFSET)))
    if not (DAY_START <= local.hour < DAY_END):
        return
    today = local.date().isoformat()

    for chat_id, st in list(groups.items()):
        if st["muted"]:
            continue
        if st["day"] != today:
            st["day"] = today
            st["count"] = 0
        if st["count"] >= MAX_PER_DAY:
            continue
        if now - st["last_human"] < SILENCE_HOURS * 3600:
            continue
        gap = 24 * 3600 if st["awaiting"] else 4 * 3600
        if now - st["last_proactive"] < gap:
            continue

        text = await asyncio.to_thread(make_opener, chat_id)
        try:
            await app.bot.send_message(chat_id, text)
        except Exception:
            logging.exception("Guruhga yozib bo'lmadi, ro'yxatdan olib tashlandi")
            groups.pop(chat_id, None)
            continue
        st["last_proactive"] = now
        st["awaiting"] = True
        st["count"] += 1
        add_message(chat_id, "assistant", text)
        logging.info("O'ZI GAP BOSHLADI chat=%s", chat_id)


async def proactive_loop(app):
    await asyncio.sleep(60)
    while True:
        try:
            await proactive_tick(app)
        except Exception:
            logging.exception("proactive xatosi")
        await asyncio.sleep(600)


async def post_init(app):
    app.bot_data["proactive_task"] = asyncio.create_task(proactive_loop(app))


# ---------- Render uchun kichik server ----------
class Ping(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def run_ping_server():
    port = int(os.environ.get("PORT", "10000"))
    HTTPServer(("0.0.0.0", port), Ping).serve_forever()


def main():
    threading.Thread(target=run_ping_server, daemon=True).start()
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("reset", reset))
    app.add_handler(CommandHandler("jim", mute))
    app.add_handler(CommandHandler("gapir", unmute))
    app.add_handler(CallbackQueryHandler(check_sub, pattern="^check_sub$"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))
    app.run_polling()


if __name__ == "__main__":
    main()
