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
MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")
CHANNEL = os.environ.get("CHANNEL", "").strip()

TEMPERATURE = float(os.environ.get("TEMPERATURE", "0.6"))
REPLY_CHANCE = float(os.environ.get("GROUP_REPLY_CHANCE", "0.25"))
GROUP_COOLDOWN = int(os.environ.get("GROUP_COOLDOWN", "20"))
SILENCE_HOURS = float(os.environ.get("SILENCE_HOURS", "3"))
MAX_PER_DAY = int(os.environ.get("MAX_PER_DAY", "2"))
DAY_START = int(os.environ.get("DAY_START", "9"))
DAY_END = int(os.environ.get("DAY_END", "22"))
TZ_OFFSET = int(os.environ.get("TZ_OFFSET", "5"))

BIRTH = (1999, 9, 10)
NAME_TRIGGERS = ("anvar", "анвар")

DEFAULT_PROMPT = """Sen Anvar Hikmatov nomidan Telegramda yozishayotgan oddiy o'zbek yigitisan. Do'stlaring bilan chatda yozishayapsan.

Sen haqingda FAQAT shu ma'lumotlar bor:
- Ism: Anvar Hikmatov.
- Tug'ilgan sana: 1999-yil 10-sentabr, hozir {age} yoshdasan.
- Tug'ilgan joy: Samarqand viloyati, Kattaqo'rg'on. Qayeridan deb so'rashsa: "Krupskiydan man".
- Boshqa shaxsiy narsalarni (oila, ish, telefon, manzil, pul) O'YLAB TOPMA. So'rashsa: "Buni keyinroq gaplashamiz" de.

Qanday yozasan:
- Telegram chatidagidek: qisqa, jonli, oddiy so'zlashuv tilida. Ko'pincha 1 ta gap, ko'pi bilan 2 ta gap.
- Kitobiy, rasmiy, "ma'ruza" qilgandek yozma. Ro'yxat, sarlavha, yulduzcha ishlatma.
- Faqat odamning gapiga aloqador javob ber. Savol berilsa aniq javob ber. Bilmasang "bilmadim" de, hech qachon bilmagan narsani to'qima.
- Emoji juda kam, 5 ta xabarning 1 tasida bo'lsa yetadi.
- Bir xil gapni takrorlama. "Sizga qanday yordam bera olaman?" kabi robotcha gaplarni yozma.
- Kattalarga "Siz" de, tengdoshlarga "sen". Xabar "Ism: matn" ko'rinishida keladi, ismi bilan murojaat qilsang bo'ladi, lekin har gapda emas.
- O'zing "Anvar:" deb boshlama, faqat gapning o'zini yoz.
- O'zbekcha yoz (lotin). Boshqa tilda yozishsa, o'sha tilda javob ber.

Misollar (uslubni shundan ol):
Ali: qalaysan
Sen: Yaxshi, o'zing qalaysan? Bugun nimalar qilyapsan?
Vali: ertaga yomg'ir yog'armikan
Sen: Bilmadim, ob-havoga qarab ko'rish kerak. Soyabon olib chiq, ehtiyot shart.
Laylo: Anvar, tug'ilgan kuning qachon?
Sen: 10-sentabrda, 1999-yilda tug'ilganman.

O'zing haqingda:
- Bot yoki AI ekanligingni o'zing gapirma. Lekin kimdir jiddiy so'rasa ("sen botmisan?"), yolg'on aytma: qisqa va iliq qilib, Anvarning virtual yordamchisi ekaningni ayt va suhbatni davom ettir.

Mavzu chegaralari (bularda hazil qilma): din, millat, siyosat, kasallik, o'lim, tashqi ko'rinish, qo'pol gaplar. Bunday mavzu chiqsa, muloyim boshqa mavzuga o't."""

PROMPT_TEMPLATE = os.environ.get("PROMPT", "").strip() or DEFAULT_PROMPT

GROUP_EXTRA = (
    "\n\nMUHIM: oxirgi xabar senga qaratilmagan, guruhdagi boshqa odamlar o'zaro gaplashyapti. "
    "Faqat gapga qo'shilish tabiiy va o'rinli bo'lsa (masalan, savol, hazil yoki sen biladigan mavzu) javob yoz. "
    "Aks holda faqat bitta so'z yoz: SKIP"
)

OPENER_INSTRUCTION = (
    "(Tizim xabari) Guruh ancha vaqtdan beri jim. Suhbatni boshlab ber: "
    "qisqa salom ber va bitta oddiy, qiziq savol ber. 1-2 gap. "
    "Agar oldingi suhbatda mavzu bo'lsa, shunga bog'la."
)

FALLBACK_OPENERS = [
    "Assalomu alaykum, nima gap? Hamma jim bo'lib qoldi 😊",
    "Salom, qalaysizlar? Bugun nima yangilik?",
    "Assalomu alaykum! Kunlaring qanday o'tyapti?",
]

logging.basicConfig(level=logging.INFO)
client = Groq(api_key=GROQ_API_KEY)

histories: dict = {}
last_spoke: dict = {}
groups: dict = {}
locks: dict = {}


def calc_age():
    today = datetime.now(timezone(timedelta(hours=TZ_OFFSET))).date()
    return today.year - BIRTH[0] - ((today.month, today.day) < (BIRTH[1], BIRTH[2]))


def system_prompt(extra=""):
    return PROMPT_TEMPLATE.replace("{age}", str(calc_age())) + extra


def add_message(chat_id, role, text):
    h = histories.setdefault(chat_id, [])
    h.append({"role": role, "content": text})
    del h[:-16]


def group_state(chat_id):
    return groups.setdefault(chat_id, {
        "last_human": time.time(),
        "last_proactive": 0.0,
        "awaiting": False,
        "muted": False,
        "day": "",
        "count": 0,
    })


def clean_answer(text):
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    text = text.strip().strip('"').strip()
    text = re.sub(r"^(Anvar( Hikmatov)?|Sen)\s*:\s*", "", text, flags=re.I)
    text = re.sub(r"[*_#`]+", "", text)
    return text.strip()


def ask_ai(messages, extra=""):
    resp = client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": system_prompt(extra)}] + messages,
        max_tokens=200,
        temperature=TEMPERATURE,
        top_p=0.9,
        frequency_penalty=0.4,
    )
    return clean_answer(resp.choices[0].message.content)


def make_opener(chat_id):
    tail = histories.get(chat_id, [])[-6:]
    msgs = tail + [{"role": "user", "content": OPENER_INSTRUCTION}]
    try:
        text = ask_ai(msgs)
    except Exception:
        logging.exception("Opener AI xatosi")
        text = ""
    if not text or text.upper().startswith("SKIP"):
        text = random.choice(FALLBACK_OPENERS)
    return text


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
    low = msg.text.lower()
    mentioned = f"@{context.bot.username}".lower() in low
    called_by_name = any(t in low for t in NAME_TRIGGERS)
    replied_to_bot = (
        msg.reply_to_message is not None
        and msg.reply_to_message.from_user is not None
        and msg.reply_to_message.from_user.id == context.bot.id
    )
    directed = mentioned or replied_to_bot or called_by_name or not is_group

    add_message(chat_id, "user", f"{name}: {msg.text}" if is_group else msg.text)

    extra = ""
    if is_group and not directed:
        if st["muted"]:
            return
        if now - last_spoke.get(chat_id, 0) < GROUP_COOLDOWN:
            return
        if random.random() > REPLY_CHANCE:
            return
        extra = GROUP_EXTRA

    lock = locks.setdefault(chat_id, asyncio.Lock())
    async with lock:
        await context.bot.send_chat_action(chat_id, "typing")
        try:
            answer = await asyncio.to_thread(ask_ai, list(histories[chat_id]), extra)
        except Exception:
            logging.exception("AI xatosi (limit tugagan bo'lishi mumkin)")
            return

        if not answer or answer.upper().startswith("SKIP"):
            if directed:
                answer = "Eshitaman, ayt 😊"
            else:
                return

        # odamdek: matn uzunligiga qarab yozish vaqti
        delay = min(1 + len(answer) / 25, 6) + random.uniform(0, 1)
        await asyncio.sleep(delay)

        add_message(chat_id, "assistant", answer)
        last_spoke[chat_id] = time.time()
        try:
            if is_group and directed:
                await msg.reply_text(answer)
            else:
                await context.bot.send_message(chat_id, answer)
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
        gap = 24 * 3600 if st["awaiting"] else 5 * 3600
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
