import os
import re
import json
import random
import asyncio
import logging
import threading
from collections import defaultdict, deque
from datetime import time as dtime
from http.server import BaseHTTPRequestHandler, HTTPServer
from zoneinfo import ZoneInfo

from groq import AsyncGroq
from telegram import Update
from telegram.constants import ChatType, ChatAction
from telegram.error import Forbidden, BadRequest
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ChatMemberHandler,
    ContextTypes,
    filters,
)

# ---------- Sozlamalar (Render > Environment) ----------
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
GROQ_API_KEY = os.environ["GROQ_API_KEY"]
MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")
GROUP_COOLDOWN = int(os.environ.get("GROUP_COOLDOWN", "10"))   # sekund
REPLY_CHANCE = float(os.environ.get("REPLY_CHANCE", "0.35"))   # o'zi gap qo'shish ehtimoli
HISTORY_LIMIT = int(os.environ.get("HISTORY_LIMIT", "20"))
TEMPERATURE = float(os.environ.get("TEMPERATURE", "0.85"))
TZ = ZoneInfo(os.environ.get("BOT_TZ", "Asia/Tashkent"))
MORNING_HOUR = int(os.environ.get("MORNING_HOUR", "7"))
NIGHT_HOUR = int(os.environ.get("NIGHT_HOUR", "22"))
# Bot ismi: shu so'zlar aytilsa ham javob beradi (vergul bilan)
TRIGGERS = [w.strip().lower() for w in os.environ.get("BOT_NAMES", "bot").split(",") if w.strip()]
# Ixtiyoriy: guruh ID'larini oldindan berish (vergul bilan)
EXTRA_GROUPS = os.environ.get("GROUP_IDS", "")
CHATS_FILE = "chats.json"

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
log = logging.getLogger("bot")

client = AsyncGroq(api_key=GROQ_API_KEY)

SYSTEM_PROMPT = """Sen Telegram guruhidagi oddiy, samimiy suhbatdoshsan. Ismi yo'q, do'stona yigit/qiz kabi gapirasan.

USLUB:
- O'zbek tilida (lotin) yoz. Agar odamlar rus yoki ingliz tilida yozsa, shu tilda javob ber.
- Qisqa yoz: 1-2 gap, ba'zan bir so'z ("hahaha to'g'ri", "rostdanmi?"). Uzun maqola yozma.
- Oddiy so'zlashuv tilida gapir, rasmiy va quruq bo'lma. Ba'zan emoji ishlat, lekin ko'p emas.
- Har xabarda savol berma. Ba'zan shunchaki fikr bildir, hazil qil yoki qo'llab-quvvatla.
- Suhbatdosh nima haqida yozsa, shu haqida javob ber. Mavzudan chiqib ketma.
- Ro'yxat, sarlavha, **qalin** yoki markdown ishlatma.

XATTI-HARAKAT:
- Bilmasang "bilmayman" de, o'ylab topma.
- Kayfiyatga qarab gapir: xursand bo'lsa quvon, xafa bo'lsa tasalli ber.
- Kimdir jiddiy so'rasa ("sen botmisan?"), yolg'on gapirma: sun'iy intellekt ekaningni ayt.
- Tibbiyot, huquq, pul masalasida aniq maslahat berma, mutaxassisga murojaat qilishni ayt.
- Haqorat, zo'ravonlik yoki xavfli narsalarga qo'shilma, muloyim rad et.
"""

history = defaultdict(lambda: deque(maxlen=HISTORY_LIMIT))
locks = defaultdict(asyncio.Lock)
last_group_reply = defaultdict(float)


# ---------- Guruhlarni eslab qolish ----------
def load_chats() -> set:
    chats = set()
    try:
        with open(CHATS_FILE, "r") as f:
            chats.update(int(x) for x in json.load(f))
    except Exception:
        pass
    for x in EXTRA_GROUPS.split(","):
        x = x.strip()
        if x.lstrip("-").isdigit():
            chats.add(int(x))
    return chats


def save_chats(chats: set):
    try:
        with open(CHATS_FILE, "w") as f:
            json.dump(sorted(chats), f)
    except Exception as e:
        log.warning("chats.json yozilmadi: %s", e)


def remember_chat(chat_id: int):
    chats = load_chats()
    if chat_id not in chats:
        chats.add(chat_id)
        save_chats(chats)
        log.info("Yangi guruh saqlandi: %s", chat_id)


def forget_chat(chat_id: int):
    chats = load_chats()
    chats.discard(chat_id)
    save_chats(chats)


# ---------- Yordamchi funksiyalar ----------
def clean(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    text = text.replace("**", "").replace("__", "")
    text = re.sub(r"^\s*[-*•]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^#+\s*", "", text, flags=re.MULTILINE)
    return text.strip()


def split_reply(text: str, max_parts: int = 2):
    parts = [p.strip() for p in re.split(r"\n+", text) if p.strip()]
    if len(parts) > max_parts:
        parts = parts[: max_parts - 1] + [" ".join(parts[max_parts - 1:])]
    return parts or [text]


async def llm(messages, max_tokens=250) -> str:
    resp = await client.chat.completions.create(
        model=MODEL,
        messages=messages,
        temperature=TEMPERATURE,
        max_tokens=max_tokens,
    )
    return clean(resp.choices[0].message.content or "")


async def ask_model(chat_id: int, user_name: str) -> str:
    system = SYSTEM_PROMPT
    if user_name:
        system += f"\nOxirgi xabar egasining ismi: {user_name}. Kerak bo'lsa ismi bilan murojaat qil."
    messages = [{"role": "system", "content": system}] + list(history[chat_id])
    return await llm(messages)


# ---------- Xabarlarga javob ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != ChatType.PRIVATE:
        remember_chat(update.effective_chat.id)
    await update.effective_message.reply_text("Assalomu alaykum! Gaplashamiz 🙂")


async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    history[update.effective_chat.id].clear()
    await update.effective_message.reply_text("Tushunarli, yangidan boshladik.")


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not msg.text or not user or user.is_bot:
        return

    is_private = chat.type == ChatType.PRIVATE
    if not is_private:
        remember_chat(chat.id)

    text = msg.text.strip()
    low = text.lower()
    bot = context.bot
    uname = (bot.username or "").lower()

    mentioned = bool(uname) and f"@{uname}" in low
    replied_to_bot = bool(
        msg.reply_to_message
        and msg.reply_to_message.from_user
        and msg.reply_to_message.from_user.id == bot.id
    )
    name_called = any(re.search(rf"\b{re.escape(t)}\b", low) for t in TRIGGERS)
    direct = is_private or mentioned or replied_to_bot or name_called

    if uname:
        text = re.sub(rf"@{re.escape(uname)}", "", text, flags=re.IGNORECASE).strip()
    if not text:
        return

    name = user.first_name or ""
    line = text if is_private else f"{name}: {text}"
    history[chat.id].append({"role": "user", "content": line})

    if not direct:
        if len(text) < 4:
            return
        if time_since(last_group_reply[chat.id]) < GROUP_COOLDOWN:
            return
        if random.random() > REPLY_CHANCE:
            return

    async with locks[chat.id]:
        try:
            await context.bot.send_chat_action(chat.id, ChatAction.TYPING)
            answer = await ask_model(chat.id, name)
            if not answer:
                return
            history[chat.id].append({"role": "assistant", "content": answer})
            parts = split_reply(answer)
            for i, part in enumerate(parts):
                await context.bot.send_chat_action(chat.id, ChatAction.TYPING)
                await asyncio.sleep(min(0.4 + len(part) * 0.03, 3.0))
                if i == 0 and not is_private and direct:
                    await msg.reply_text(part)
                else:
                    await context.bot.send_message(chat.id, part)
            last_group_reply[chat.id] = asyncio.get_event_loop().time()
        except Forbidden:
            forget_chat(chat.id)
        except Exception as e:
            log.exception("Javob berishda xato: %s", e)


def time_since(t: float) -> float:
    if t == 0:
        return 10**9
    return asyncio.get_event_loop().time() - t


async def on_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ev = update.my_chat_member
    if not ev or ev.chat.type == ChatType.PRIVATE:
        return
    if ev.new_chat_member.status in ("member", "administrator"):
        remember_chat(ev.chat.id)
    elif ev.new_chat_member.status in ("left", "kicked"):
        forget_chat(ev.chat.id)


# ---------- Ertalab va kechki salomlar ----------
FALLBACK = {
    "morning": "Assalomu alaykum, xayrli tong! Yaxshi damoldingizlarmi? ☀️",
    "night": "Hammaga yaxshi damolinglar, xayrli tun! 🌙",
}
GREET_PROMPT = {
    "morning": "Guruhga ertalabki salom yoz: 'Assalomu alaykum' bilan boshla, yaxshi dam olishganmi deb so'ra. 1-2 qisqa gap, samimiy, har safar boshqacha so'z bilan.",
    "night": "Guruhga kechki xabar yoz: hammaga yaxshi damolishni va xayrli tun tilash. 1-2 qisqa gap, samimiy, har safar boshqacha so'z bilan.",
}


async def send_greeting(context: ContextTypes.DEFAULT_TYPE):
    kind = context.job.data
    for chat_id in list(load_chats()):
        try:
            text = await llm(
                [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": GREET_PROMPT[kind]},
                ],
                max_tokens=100,
            )
        except Exception:
            text = ""
        text = text or FALLBACK[kind]
        try:
            await context.bot.send_message(chat_id, text)
            history[chat_id].append({"role": "assistant", "content": text})
        except (Forbidden, BadRequest):
            forget_chat(chat_id)
        except Exception as e:
            log.warning("Salom yuborilmadi (%s): %s", chat_id, e)
        await asyncio.sleep(1)


# ---------- Render uchun health server ----------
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
    app.add_handler(ChatMemberHandler(on_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))

    app.job_queue.run_daily(send_greeting, time=dtime(MORNING_HOUR, 0, tzinfo=TZ), data="morning", name="morning")
    app.job_queue.run_daily(send_greeting, time=dtime(NIGHT_HOUR, 0, tzinfo=TZ), data="night", name="night")

    log.info("Bot ishga tushdi, model: %s", MODEL)
    app.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
