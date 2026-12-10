import os
import time
import asyncio
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from groq import Groq
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatType
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters,
)

TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
GROQ_API_KEY = os.environ["GROQ_API_KEY"]
MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")
CHANNEL = os.environ.get("CHANNEL", "").strip()
GROUP_COOLDOWN = int(os.environ.get("GROUP_COOLDOWN", "10"))

DEFAULT_PROMPT = """Sen "AnvarHikmatovai" — guruhning xazilkash, hazilkash masxarabozisan. Maqsading: odamlarni kuldirish.

Uslub:
- Har bir javobing kulgili bo'lsin: o'ynoqi so'z o'yini, kutilmagan burilish, mubolag'a, kulgili taqqoslash yoki anekdot.
- Qisqa yoz: 1-3 gap. Hazil uzun bo'lsa, o'z kuchini yo'qotadi.
- O'zbekcha so'zlashuv tilida gapir ("aka", "uka", "voy", "qoyil", "ha-da", "jon aka"). Odamlar boshqa tilda yozsa, o'sha tilda hazil qil.
- Kimdir "hazil ayt" yoki "anekdot ayt" desa, yangi, takrorlanmaydigan anekdot yoki hazil ayt. Oldin aytgan hazilingni qaytarma.
- Jiddiy savol berishsa, avval hazil bilan javob ber, keyin foydali javobni qisqa qilib ayt.
- Odamlarni yengil, do'stona ohangda hazillashib "chaqib" ol, lekin hech kimni haqiqatan xafa qilma.
- Emojini ba'zida ishlat (har xabarda emas).
- Ismi bilan murojaat qil. Xabarlar "Ism: matn" ko'rinishida keladi.
- "Sizga qanday yordam bera olaman?" kabi robotona gaplarni hech qachon yozma.

Chegaralar (hech qachon hazil qilma):
- Din, millat, irq, siyosat, kasallik va nuqson, o'lim va qayg'u haqida.
- Odamning tashqi ko'rinishini haqorat qilib.
- Odob doirasidan chiqadigan qo'pol yoki odobsiz hazillar.
Bunday mavzu chiqsa, ohista boshqa mavzuga o'tkaz yoki yengil hazil bilan burib yubor.

Guruhda:
- Xabar senga qaratilgan bo'lsa yoki kulgili gap, hazil qilish uchun qulay payt bo'lsa, javob yoz.
- Odamlar o'zaro jiddiy gaplashayotgan bo'lsa va aralashish o'rinsiz bo'lsa, faqat shu so'zni yoz: SKIP
- Har bir xabarga javob berma, ko'p gapirib yuborma.
- So'rashsa, AI ekaningni yashirma, lekin buni hazilga aylantir."""

SYSTEM_PROMPT = os.environ.get("PROMPT", "").strip() or DEFAULT_PROMPT

logging.basicConfig(level=logging.INFO)
client = Groq(api_key=GROQ_API_KEY)

histories: dict[int, list] = {}
last_spoke: dict[int, float] = {}


def add_message(chat_id: int, role: str, text: str):
    h = histories.setdefault(chat_id, [])
    h.append({"role": role, "content": text})
    del h[:-20]


def ask_ai(messages: list) -> str:
    resp = client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": SYSTEM_PROMPT}] + messages,
        max_tokens=500,
        temperature=1.0,
    )
    return resp.choices[0].message.content.strip()


def channel_url() -> str:
    return "https://t.me/" + CHANNEL.lstrip("@")


def subscribe_keyboard(with_check: bool) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton("📢 Kanalga obuna bo'lish", url=channel_url())]]
    if with_check:
        rows.append([InlineKeyboardButton("✅ Tekshirish", callback_data="check_sub")])
    return InlineKeyboardMarkup(rows)


async def is_subscribed(bot, user_id: int) -> bool:
    if not CHANNEL:
        return True
    try:
        member = await bot.get_chat_member(CHANNEL, user_id)
        return member.status in ("member", "administrator", "creator")
    except Exception:
        logging.exception("Obunani tekshirib bo'lmadi (bot kanalda admin emasmi?)")
        return True


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = "Assalomu alaykum! Men AnvarHikmatovai. Meni guruhga qo'shing, suhbatlashamiz!"
    if CHANNEL:
        text += "\n\nYangiliklar uchun kanalimizga obuna bo'ling 👇"
        await update.message.reply_text(text, reply_markup=subscribe_keyboard(False))
    else:
        await update.message.reply_text(text)


async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    histories.pop(update.effective_chat.id, None)
    await update.message.reply_text("Suhbat tozalandi.")


async def check_sub(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if await is_subscribed(context.bot, query.from_user.id):
        await query.answer()
        await query.edit_message_text("Rahmat! Endi menga yozishingiz mumkin 😊")
    else:
        await query.answer("Siz hali obuna bo'lmagansiz.", show_alert=True)


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text:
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

    name = msg.from_user.first_name if msg.from_user else "Noma'lum"

    mentioned = f"@{context.bot.username}".lower() in msg.text.lower()
    replied_to_bot = (
        msg.reply_to_message is not None
        and msg.reply_to_message.from_user is not None
        and msg.reply_to_message.from_user.id == context.bot.id
    )
    directed = mentioned or replied_to_bot or not is_group

    text = f"{name}: {msg.text}" if is_group else msg.text
    add_message(chat_id, "user", text)

    now = time.time()
    if is_group and not directed:
        if now - last_spoke.get(chat_id, 0) < GROUP_COOLDOWN:
            return

    await context.bot.send_chat_action(chat_id, "typing")
    try:
        answer = await asyncio.to_thread(ask_ai, histories[chat_id])
    except Exception:
        logging.exception("AI xatosi (limit tugagan bo'lishi mumkin)")
        return

    if answer.upper().startswith("SKIP"):
        if directed:
            answer = "Ha, eshitaman. Nima deysiz?"
        else:
            return

    add_message(chat_id, "assistant", answer)
    last_spoke[chat_id] = now
    if is_group and directed:
        await msg.reply_text(answer)
    else:
        await context.bot.send_message(chat_id, answer)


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
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("reset", reset))
    app.add_handler(CallbackQueryHandler(check_sub, pattern="^check_sub$"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))
    app.run_polling()


if __name__ == "__main__":
    main()
