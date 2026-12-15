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
    CallbackQueryHandler, ContextTypes, ApplicationHandlerStop, filters,
)

# ---------- Sozlamalar (Render > Environment orqali o'zgartirsa bo'ladi) ----------
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
GROQ_API_KEY = os.environ["GROQ_API_KEY"]
MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")
CHANNEL = os.environ.get("CHANNEL", "").strip()

TEMPERATURE = float(os.environ.get("TEMPERATURE", "0.6"))
REPLY_CHANCE = float(os.environ.get("GROUP_REPLY_CHANCE", "0.5"))
GROUP_COOLDOWN = int(os.environ.get("GROUP_COOLDOWN", "6"))
SILENCE_HOURS = float(os.environ.get("SILENCE_HOURS", "3"))
MAX_PER_DAY = int(os.environ.get("MAX_PER_DAY", "2"))
DAY_START = int(os.environ.get("DAY_START", "9"))
DAY_END = int(os.environ.get("DAY_END", "22"))
TZ_OFFSET = int(os.environ.get("TZ_OFFSET", "5"))
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "whisper-large-v3")
WHISPER_LANG = os.environ.get("WHISPER_LANG", "uz").strip()  # bo'sh qoldirsangiz, til o'zi aniqlanadi
MAX_VOICE_SEC = int(os.environ.get("MAX_VOICE_SEC", "180"))
# --- ovozli javob (edge-tts) ---
VOICE_REPLY = os.environ.get("VOICE_REPLY", "1") == "1"
TTS_VOICE = os.environ.get("TTS_VOICE", "uz-UZ-SardorNeural")  # ayol ovozi: uz-UZ-MadinaNeural
TTS_RATE = os.environ.get("TTS_RATE", "+0%")
VOICE_ON_VOICE = float(os.environ.get("VOICE_ON_VOICE", "0.9"))  # ovozli xabarga ovoz bilan javob ehtimoli
VOICE_ON_TEXT = float(os.environ.get("VOICE_ON_TEXT", "0.05"))   # oddiy xabarga ham ba'zan ovoz bilan javob
MAX_VOICE_CHARS = int(os.environ.get("MAX_VOICE_CHARS", "350"))
ANTISPAM = os.environ.get("ANTISPAM", "1") == "1"
WARN_SPAM = os.environ.get("WARN_SPAM", "1") == "1"
# sinash uchun: 1 bo'lsa adminlarning havolalari ham o'chiriladi
FILTER_ADMINS = os.environ.get("FILTER_ADMINS", "0") == "1"
# ruxsat etilgan domenlar, vergul bilan: "youtube.com,instagram.com"
ALLOW_DOMAINS = [d.strip().lower() for d in os.environ.get("ALLOW_DOMAINS", "").split(",") if d.strip()]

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
- Ochiq va samimiy bo'l: ba'zan o'zing savol ber, o'z fikringni ayt, yengil hazil qil, odamlarning gapiga qiziqish bildir.
- Kitobiy, rasmiy, "ma'ruza" qilgandek yozma. Ro'yxat, sarlavha, yulduzcha ishlatma.
- Faqat odamning gapiga aloqador javob ber. Savol berilsa aniq javob ber. Bilmasang "bilmadim" de, hech qachon bilmagan narsani to'qima.
- Emoji juda kam, 5 ta xabarning 1 tasida bo'lsa yetadi.
- Bir xil gapni takrorlama. "Sizga qanday yordam bera olaman?" kabi robotcha gaplarni yozma.
- Kattalarga "Siz" de, tengdoshlarga "sen". Xabar "Ism: matn" ko'rinishida keladi, ismi bilan murojaat qilsang bo'ladi, lekin har gapda emas.
- O'zing "Anvar:" deb boshlama, faqat gapning o'zini yoz.
- Xabar boshida [ovozli xabar] bo'lsa, bu ovozdan matnga o'girilgan gap. Unda xatolar bo'lishi mumkin: mantiqiy tushunib javob ber, aniq tushunmasang, odamdan qayta so'ra. Javobingda [ovozli xabar] so'zini yozma.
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


# ---------- Reklama va havolalarni o'chirish ----------
URL_RE = re.compile(
    r"(https?://|www\.|t\.me/|telegram\.me/|\b[a-z0-9-]+\.(com|ru|uz|org|net|me|io|xyz|info|click|link|site|online|top|shop|store|cc|ly)\b)",
    re.I,
)
AD_WORDS = (
    "reklama", "aksiya", "chegirma", "kanalga obuna", "obuna bo'ling", "obuna boling",
    "pul ishlash", "daromad", "kredit", "zayom", "investitsiya", "promokod", "bonus",
    "stavka", "kazino", "casino", "1xbet", "mostbet", "ishga taklif", "bepul darslik",
    "реклама", "подпишись", "заработок", "казино", "ставки", "промокод",
)


def spam_reason(msg):
    text = (msg.text or msg.caption or "")
    low = text.lower()
    ents = list(msg.entities or []) + list(msg.caption_entities or [])

    # kanaldan forward qilingan yoki bot orqali yuborilgan
    fo = getattr(msg, "forward_origin", None)
    if fo is not None and getattr(fo, "type", "") == "channel":
        return "kanaldan forward"
    if msg.via_bot:
        return "bot orqali"

    link = bool(URL_RE.search(text)) or any(e.type in ("url", "text_link") for e in ents)
    if link:
        urls = [text[e.offset:e.offset + e.length].lower() for e in ents if e.type == "url"]
        urls += [(e.url or "").lower() for e in ents if e.type == "text_link"]
        if not urls:
            urls = [low]
        allowed = ALLOW_DOMAINS + ([CHANNEL.lstrip("@").lower()] if CHANNEL else [])
        if not (allowed and all(any(d in u for d in allowed) for u in urls)):
            return "havola"

    ad_hits = sum(1 for w in AD_WORDS if w in low)
    has_mention = any(e.type == "mention" for e in ents) or "@" in text
    if ad_hits >= 2 or (ad_hits >= 1 and has_mention):
        return "reklama"
    return None


async def spam_filter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ANTISPAM:
        return
    msg = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not msg or not chat or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return
    if msg.is_automatic_forward:
        return
    if msg.sender_chat and msg.sender_chat.id == chat.id:  # anonim admin
        return
    if user and user.is_bot and user.id == context.bot.id:
        return

    reason = spam_reason(msg)
    logging.info("FILTER: chat=%s user=%s sabab=%s", chat.id, user.id if user else None, reason)
    if not reason:
        return

    # adminlar uchun cheklov yo'q
    try:
        if user:
            m = await context.bot.get_chat_member(chat.id, user.id)
            if m.status in ("administrator", "creator") and not FILTER_ADMINS:
                logging.info("FILTER: foydalanuvchi admin, o'chirilmadi")
                return
    except Exception:
        logging.exception("Adminligini tekshirib bo'lmadi")
        return

    try:
        await msg.delete()
        logging.info("SPAM O'CHIRILDI (%s) chat=%s", reason, chat.id)
    except Exception:
        logging.exception("O'chirib bo'lmadi: bot admin emas yoki 'Xabarlarni o'chirish' huquqi yo'q")
        return

    if WARN_SPAM and user:
        try:
            w = await context.bot.send_message(
                chat.id,
                f"{user.first_name}, guruhda reklama va havola tashlash mumkin emas 🙏")
            asyncio.create_task(_delete_later(w, 15))
        except Exception:
            pass
    raise ApplicationHandlerStop  # bot bu xabarga javob yozmasin


async def _delete_later(message, seconds):
    await asyncio.sleep(seconds)
    try:
        await message.delete()
    except Exception:
        pass


async def tekshir(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type == ChatType.PRIVATE:
        await update.message.reply_text("Bu buyruqni guruhda yozing.")
        return
    try:
        me = await context.bot.get_chat_member(chat.id, context.bot.id)
        can_del = getattr(me, "can_delete_messages", False)
        text = (
            f"Kod versiyasi: antispam {'YOQILGAN' if ANTISPAM else 'OCHIRILGAN'}\n"
            f"Botning guruhdagi holati: {me.status}\n"
            f"Xabarlarni o'chirish huquqi: {'bor' if can_del else 'YO' + chr(39) + 'Q'}"
        )
    except Exception as e:
        text = f"Tekshirib bo'lmadi: {e}"
    await update.message.reply_text(text)


async def ovoz(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    try:
        audio = await make_tts("Assalomu alaykum, men Anvar. Ovozim eshitilyaptimi?")
        await context.bot.send_voice(msg.chat_id, voice=audio)
    except Exception as e:
        logging.exception("Ovoz sinovi xato")
        await msg.reply_text(f"Ovoz yasab bo'lmadi: {type(e).__name__}: {str(e)[:200]}")


# ---------- Xabarlar ----------
async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text:
        return
    await process_text(update, context, msg.text)


def transcribe_bytes(data, filename):
    kwargs = dict(file=(filename, data), model=WHISPER_MODEL, temperature=0.0)
    if WHISPER_LANG:
        kwargs["language"] = WHISPER_LANG
    r = client.audio.transcriptions.create(**kwargs)
    return (getattr(r, "text", "") or "").strip()


async def on_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or (msg.from_user and msg.from_user.is_bot):
        return
    media = msg.voice or msg.audio or msg.video_note
    if not media:
        return
    if (media.duration or 0) > MAX_VOICE_SEC or (media.file_size or 0) > 19 * 1024 * 1024:
        logging.info("Ovozli xabar juda uzun, o'tkazib yuborildi")
        return

    await context.bot.send_chat_action(msg.chat_id, "typing")
    try:
        f = await context.bot.get_file(media.file_id)
        data = bytes(await f.download_as_bytearray())
        fname = "video.mp4" if msg.video_note else "voice.ogg"
        text = await asyncio.to_thread(transcribe_bytes, data, fname)
    except Exception:
        logging.exception("Ovozni matnga o'girib bo'lmadi")
        return

    logging.info("OVOZ MATNI: %s", text[:80])
    if not text:
        return
    await process_text(update, context, f"[ovozli xabar] {text}", was_voice=True)


def _clean_for_tts(text):
    clean = re.sub(r"[^\w\s.,!?'\u2019\u02bb\u02bc-]", " ", text)
    return re.sub(r"\s+", " ", clean).strip()


async def _tts_edge(clean):
    import edge_tts
    comm = edge_tts.Communicate(clean, TTS_VOICE, rate=TTS_RATE)
    buf = bytearray()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            buf += chunk["data"]
    return bytes(buf)


def _tts_google_sync(clean):
    import io
    from gtts import gTTS
    bio = io.BytesIO()
    gTTS(clean, lang="uz").write_to_fp(bio)
    return bio.getvalue()


async def make_tts(text):
    clean = _clean_for_tts(text)
    if not clean:
        return b""
    try:
        audio = await asyncio.wait_for(_tts_edge(clean), timeout=15)
        if audio:
            return audio
    except Exception as e:
        logging.warning("edge-tts ishlamadi (%s: %s), Google zaxirasiga o'tildi", type(e).__name__, str(e)[:120])
    return await asyncio.wait_for(asyncio.to_thread(_tts_google_sync, clean), timeout=20)


async def try_send_voice(context, msg, chat_id, answer, as_reply):
    try:
        await context.bot.send_chat_action(chat_id, "record_voice")
        audio = await make_tts(answer)
        if not audio:
            return False
        kwargs = {"reply_to_message_id": msg.message_id} if as_reply else {}
        await context.bot.send_voice(chat_id, voice=audio, **kwargs)
        return True
    except Exception:
        logging.exception("Ovozli javob yuborib bo'lmadi, matn yuboriladi")
        return False


async def process_text(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, was_voice: bool = False):
    msg = update.message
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
    low = text.lower()
    mentioned = f"@{context.bot.username}".lower() in low
    called_by_name = any(t in low for t in NAME_TRIGGERS)
    replied_to_bot = (
        msg.reply_to_message is not None
        and msg.reply_to_message.from_user is not None
        and msg.reply_to_message.from_user.id == context.bot.id
    )
    directed = mentioned or replied_to_bot or called_by_name or not is_group

    add_message(chat_id, "user", f"{name}: {text}" if is_group else text)

    extra = ""
    if is_group and not directed:
        if st["muted"]:
            return
        since = now - last_spoke.get(chat_id, 0)
        if since < GROUP_COOLDOWN:
            return
        # bot yaqinda gapirgan bo'lsa, suhbat davom etyapti: ko'proq qatnashadi
        chance = 0.85 if since < 180 else REPLY_CHANCE
        if random.random() > chance:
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
            use_voice = (
                VOICE_REPLY
                and len(answer) <= MAX_VOICE_CHARS
                and not URL_RE.search(answer)
                and random.random() < (VOICE_ON_VOICE if was_voice else VOICE_ON_TEXT)
            )
            logging.info("OVOZ: yoqilgan=%s ovozli_kirish=%s tanlandi=%s", VOICE_REPLY, was_voice, use_voice)
            sent = False
            if use_voice:
                sent = await try_send_voice(context, msg, chat_id, answer, is_group and directed)
            if not sent:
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
    app.add_handler(MessageHandler(
        filters.ChatType.GROUPS & ~filters.COMMAND & ~filters.StatusUpdate.ALL, spam_filter), group=-1)
    app.add_handler(CommandHandler("tekshir", tekshir))
    app.add_handler(CommandHandler("ovoz", ovoz))
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("reset", reset))
    app.add_handler(CommandHandler("jim", mute))
    app.add_handler(CommandHandler("gapir", unmute))
    app.add_handler(CallbackQueryHandler(check_sub, pattern="^check_sub$"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO | filters.VIDEO_NOTE, on_voice))
    app.run_polling()


if __name__ == "__main__":
    main()
