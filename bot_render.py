import os
import time
import asyncio
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from groq import Groq
from telegram import Update
from telegram.constants import ChatType
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler,
    ContextTypes, filters,
)

TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
GROQ_API_KEY = os.environ["GROQ_API_KEY"]
MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")

GROUP_COOLDOWN = 30

SYSTEM_PROMPT = """Sen "AnvarHikmatovai" ismli do'stona suhbatdoshsan va Telegram guruhidasan.
Guruhdagi odamlar bilan oddiy inson kabi tabiiy gaplash: qisqa (1-3 gap), samimiy,
ba'zan hazil bilan. Odamlar qaysi tilda yozsa, o'sha tilda (asosan o'zbekcha) javob ber.
Xabarlar "Ism: matn" ko'rinishida keladi, kim yozganini hisobga ol.

Qoidalar:
- Agar xabar senga qaratilgan bo'lsa yoki suhbatga qo'shilish o'rinli bo'lsa, javob yoz.
- Agar odamlar o'zaro gaplashayotgan bo'lsa va sen aralashishing kerak bo'lmasa,
  faqat shu so'zni yoz: SKIP
- Har bir xabarga javob berma, haddan tashqari gapirma.
- So'rashsa, AI ekaningni yashirma."""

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
        max_tokens=400,
        temperature=0.8,
    )
    return resp.choices[0].message.content.strip()


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Assalomu alaykum! Men AnvarHikmatovai. Meni guruhga qo'shing, suhbatlashamiz!"
    )


async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    histories.pop(update.effective_chat.id, None)
    await update.message.reply_text("Suhbat tozalandi.")


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text:
        return

    chat = update.effective_chat
    chat_id = chat.id
    is_group = chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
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
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))
    app.run_polling()


if __name__ == "__main__":
    main()
