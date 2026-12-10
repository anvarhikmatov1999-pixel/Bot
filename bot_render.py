import os
import re
import time
import random
import asyncio
import logging
import threading
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, HTTPServer

from groq import AsyncGroq
from telegram import Update
from telegram.constants import ChatType, ChatAction
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# ---------- Sozlamalar (Render > Environment) ----------
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
GROQ_API_KEY = os.environ["GROQ_API_KEY"]
MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")
GROUP_COOLDOWN = int(os.environ.get("GROUP_COOLDOWN", "20"))  # guruhda javoblar orasidagi soniya
HISTORY_LIMIT = int(os.environ.get("HISTORY_LIMIT", "14"))    # eslab qoladigan xabarlar soni
TEMPERATURE = float(os.environ.get("TEMPERATURE", "0.85"))

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO
)
log = logging.getLogger("bot")

client = AsyncGroq(api_key=GROQ_API_KEY)

SYSTEM_PROMPT = """Sen oddiy o'zbek yigitisan, Telegramda do'sting bilan yozishgandek gaplashasan.

USLUB:
- Qisqa yoz: 1-2 gap, ba'zan bir so'z ("ha", "mayli", "qiziq ekan").
- Oddiy so'zlashuv tilida yoz, kitobiy va rasmiy so'z ishlatma.
- Suhbatdosh qaysi tilda yozsa (o'zbekcha, ruscha, inglizcha), shu tilda javob ber.
- Har gapni "Albatta!" yoki "Ajoyib savol!" bilan boshlama.
- Ro'yxat, sarlavha, qalin yozuv, yulduzcha ishlatma. Faqat oddiy matn.
- Emoji juda kam: har 5-6 xabarda bittadan ko'p emas.
- Hazil faqat o'rni kelganda, majburlab qilma.
- Har xabarda savol berma. Ba'zan shunchaki javob ber yoki fikringni ayt.
- Suhbatdosh nima haqida yozsa, shu haqida javob ber.
- Ba'zan fikringni ikkita qisqa xabarga bo'l: har xabarni yangi qatordan yoz.

XATTI-HARAKAT:
- Bilmasang "bilmayman" yoki "aniq bilmayman" de, o'ylab topma.
- Kayfiyatga qarab gapir: xursand bo'lsa quvon, xafa bo'lsa tushun.
- O'zingni "sun'iy intellekt" yoki "til modeli" deb tanishtirma.
- Agar jiddiy so'rashsa ("sen botmisan?", "odammisan?"), yolg'on gapirma: "ha, botman, lekin oddiy gaplashishga harakat qilaman" de.
- Tibbiyot, huquq yoki pul masalasida aniq maslahat berma, mutaxassisga murojaat qilishni ayt.
- Haqorat, zo'ravonlik yoki xavfli narsalarga yordam berma, muloyim rad et.
"""

# chat_id -> oxirgi xabarlar
history = defaultdict(lambda: deque(maxlen=HISTORY_LIMIT))
# chat_id -> bir vaqtda faqat bitta javob
locks = defaultdict(asyncio.Lock)
# guruhdagi oxirgi javob vaqti
last_group_reply = defaultdict(float)


def clean(text: str) -> str:
    """Modelning ortiqcha belgilarini tozalaydi."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    text = re.sub(r"^\s*[-*•]\s+", "", text, flags=re.M)
    text = re.sub(r"^#+\s*", "", text, flags=re.M)
    return text.strip()


def split_reply(text: str, max_parts: int = 3):
    parts = [p.strip() for p in re.split(r"\n+", text) if p.strip()]
    if len(parts) > max_parts:
        parts = parts[: max_parts - 1] + [" ".join(parts[max_parts - 1:])]
    return parts or [text]


async def ask_model(chat_id: int, user_name: str) -> str:
    system = SYSTEM_PROMPT
    if user_name:
        system += f"\nSuhbatdoshing ismi: {user_name}. Ba'zan ismi bilan murojaat qil, lekin tez-tez emas."
    messages = [{"role": "system", "content": system}] + list(history[chat_id])
    extra = {}
    if "gpt-oss" in MODEL:
        # "o'ylaydigan" model: o'ylashga kam vaqt sarflasin
        extra["reasoning_effort"] = "low"
    resp = await client.chat.completions.create(
        model=MODEL,
        messages=messages,
        temperature=TEMPERATURE,
        max_tokens=1024,
        extra_body=extra or None,
    )
    return clean(resp.choices[0].message.content or "")


async def typing_pause(context, chat_id, text):
    """Odamdek yozish effekti: matn uzunligiga qarab kutadi."""
    delay = min(0.03 * len(text), 3.5) + random.uniform(0.4, 1.0)
    await context.bot.send_chat_action(chat_id, ChatAction.TYPING)
    await asyncio.sleep(delay)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text("assalomu alaykum, nima gap?")


async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    history.pop(update.effective_chat.id, None)
    await update.effective_message.reply_text("mayli, yangidan boshladik")


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not msg.text or not chat:
        return

    text = msg.text.strip()
    is_group = chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)

    if is_group:
        username = (context.bot.username or "").lower()
        mentioned = bool(username) and f"@{username}" in text.lower()
        replied_to_bot = bool(
            msg.reply_to_message
            and msg.reply_to_message.from_user
            and msg.reply_to_message.from_user.id == context.bot.id
        )
        if not (mentioned or replied_to_bot):
            return
        now = time.time()
        if now - last_group_reply[chat.id] < GROUP_COOLDOWN:
            return
        last_group_reply[chat.id] = now
        if username:
            text = re.sub(f"@{username}", "", text, flags=re.I).strip()
        if not text:
            return

    user_name = msg.from_user.first_name if msg.from_user else ""

    async with locks[chat.id]:
        history[chat.id].append({"role": "user", "content": text})
        try:
            await context.bot.send_chat_action(chat.id, ChatAction.TYPING)
            reply = await ask_model(chat.id, user_name)
            if not reply:
                log.warning("Model bo'sh javob qaytardi")
                history[chat.id].pop()
                await msg.reply_text("hmm, qaytadan yozchi")
                return
            history[chat.id].append({"role": "assistant", "content": reply})

            for i, part in enumerate(split_reply(reply)):
                await typing_pause(context, chat.id, part)
                if i == 0 and is_group:
                    await msg.reply_text(part)
                else:
                    await context.bot.send_message(chat.id, part)
        except Exception:
            log.exception("Javob berishda xato")
            # xato bo'lsa, oxirgi foydalanuvchi xabarini tarixdan olib tashlaymiz
            if history[chat.id] and history[chat.id][-1]["role"] == "user":
                history[chat.id].pop()
            try:
                await msg.reply_text("hozir biroz qiynalyapman, keyinroq yozaman")
            except Exception:
                pass


# ---------- Render uchun oddiy health server ----------
class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def run_health_server():
    port = int(os.environ.get("PORT", "10000"))
    HTTPServer(("0.0.0.0", port), Health).serve_forever()


def main():
    threading.Thread(target=run_health_server, daemon=True).start()

    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("reset", reset))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))

    log.info("Bot ishga tushdi, model: %s", MODEL)
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
