# -*- coding: utf-8 -*-
import os
import json
import random
import datetime
import time
import logging
import base64
import mimetypes
import telebot
from telebot import types
from openai import OpenAI
from apscheduler.schedulers.background import BackgroundScheduler

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

try:
    import regex
except ImportError:
    import re as regex

from db import (
    init_db,
    upsert_user,
    is_premium,
    set_premium_days,
    log_payment,
    get_premium_until,
)

LOG = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

# ============== НАСТРОЙКИ (только из .env — без хардкода токенов) ==============
# Значения задаются в файле .env (скопируй из .env.example)
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
OPENAI_KEY = os.getenv("OPENAI_KEY", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID") or "0")

if not TELEGRAM_TOKEN or not OPENAI_KEY:
    LOG.error("Заполни TELEGRAM_TOKEN и OPENAI_KEY в файле .env (скопируй из .env.example)")
    raise SystemExit("Нет токенов. Создай .env из .env.example и заполни ключи.")

# ⭐ Настройки Premium (тест)
PREMIUM_DAYS = 30
PREMIUM_PRICE_STARS = 100
PREMIUM_PAYLOAD = "premium_30d"

client = OpenAI(api_key=OPENAI_KEY)
bot = telebot.TeleBot(TELEGRAM_TOKEN)

# ✅ инициализация БД (создаст bot.db при первом запуске)
init_db()

# ============== ФАЙЛЫ-ХРАНИЛКИ ==============
WELCOME_MEDIA_FILE = "welcome_media.json"   # хранит photo_file_id приветствия
DAILY_USAGE_FILE   = "daily_usage.json"     # счета "1 раз в день" по пользователям
SUBS_FILE          = "subs.json"            # подписчики на 13:00/21:00

# Создадим при отсутствии
for path, default in [
    (WELCOME_MEDIA_FILE, {}),
    (DAILY_USAGE_FILE, {}),
    (SUBS_FILE, []),
]:
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(default, f, ensure_ascii=False, indent=2)

# ============== МЕТАФОРИЧЕСКИЕ КАРТЫ (фиксированные описания) ==============
CARDS = [
    {
        "file": "ladder.jpg",
        "title": "Лестница вверх",
        "desc": "Эта карта символизирует путь, настойчивость и внутренний рост. Даже если дорога кажется бесконечной, каждый шаг приближает к вершине. Не ищи коротких путей — доверься процессу, ведь именно в преодолении рождается сила."
    },
    {
        "file": "labyrinth.jpg",
        "title": "Лабиринт тишины",
        "desc": "Перед тобой путь, полный переплетений. Иногда кажется, что выхода нет, но лабиринт — это не ловушка, а способ научиться слушать себя. Остановись, замедлись, и тишина подскажет правильное направление."
    },
    {
        "file": "rebirth.jpg",
        "title": "Возрождение",
        "desc": "Из трещины прорастает жизнь. Старое уходит, чтобы освободить место новому. Даже если сейчас больно — это рост. В тебе просыпается обновлённая сила и готовность к новому этапу."
    },
    {
        "file": "blind_wall.jpg",
        "title": "Слепая стена",
        "desc": "Иногда мы не видим выхода, потому что смотрим только вперёд. Эта карта говорит: решение рядом. Посмотри под другим углом, доверься интуиции, и путь откроется там, где ты не ожидал."
    },
    {
        "file": "cosmic_jester.jpg",
        "title": "Космический шут",
        "desc": "Жизнь — это не шахматная партия, а танец между планетами. Не принимай всё слишком серьёзно. Лёгкость — это форма мудрости. Позволь себе улыбнуться судьбе, и Вселенная ответит тебе тем же."
    },
    {
        "file": "eye_temple.jpg",
        "title": "Храм Ока",
        "desc": "Ты вступаешь в пространство внутреннего видения. Эта карта зовёт к осознанности и духовной ясности. Смотри не глазами, а сердцем — ответы уже внутри тебя."
    },
]

# Вопросы-рефлексии для “Карты дня” (будут выводиться как спойлер)
REFLECTION_QUESTIONS = [
    "Что ты чувствуешь, когда видишь эту карту?",
    "Какие эмоции она вызывает у тебя внутри?",
    "Как эта карта откликается на твою текущую ситуацию?",
    "Что бы ты хотел(а) изменить, если бы следовал(а) энергии этой карты?",
    "Как карта может помочь тебе увидеть суть происходящего?",
    "Подумай, как карта поможет тебе решить твой вопрос?",
    "Представь, что эта карта — отражение твоего внутреннего состояния. Что она тебе подсказывает?",
]

# ============== ГЛОБАЛЬНЫЕ СОСТОЯНИЯ ==============
user_modes = {}
admin_waiting_photo = {}
assistant_history = {}  # История диалога помощника. Обнуляется при /exit — не передаётся между сессиями.

# ============== УТИЛИТЫ JSON ==============
def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default

def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

# ============== ПРИВЕТСТВЕННАЯ КАРТИНКА ==============
def load_welcome_photo_id():
    data = load_json(WELCOME_MEDIA_FILE, {})
    return data.get("photo_file_id")

def save_welcome_photo_id(file_id: str):
    save_json(WELCOME_MEDIA_FILE, {"photo_file_id": file_id})

# ============== УЧЁТ "1 РАЗ В ДЕНЬ" ==============
def today_str():
    return datetime.date.today().isoformat()

def can_use_today(user_id: int, key: str) -> bool:
    # ✅ Premium снимает лимиты
    if is_premium(user_id):
        return True
    usage = load_json(DAILY_USAGE_FILE, {})
    last = usage.get(str(user_id), {}).get(key)
    return last != today_str()

def mark_used_today(user_id: int, key: str):
    usage = load_json(DAILY_USAGE_FILE, {})
    usage.setdefault(str(user_id), {})[key] = today_str()
    save_json(DAILY_USAGE_FILE, usage)

# ============== ОГРАНИЧЕНИЕ: 1 РАЗ В 24 ЧАСА → PREMIUM ==============
# Каждой функцией можно воспользоваться 1 раз в сутки. Premium снимает лимиты.
def already_used_reply() -> str:
    return (
        "🌙 Сегодня эту практику ты уже получил(а).\n"
        "✨ Загляни завтра за новым посланием.\n"
        "⭐ Хочешь без ограничений — оформи Premium."
    )

def already_used_keyboard():
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("⭐ Оформить Premium", callback_data="buy_premium_30d"))
    return kb

# ============== PREMIUM UI (кнопка в меню + покупка) ==============
@bot.message_handler(func=lambda m: m.text == "⭐ Premium")
def premium_menu(message):
    uid = message.from_user.id
    upsert_user(uid)

    if is_premium(uid):
        until = get_premium_until(uid)
        until_text = f"\nДействует до: {until}" if until else ""
        bot.send_message(
            message.chat.id,
            "✨ Premium уже активен 🌙\n"
            "Теперь практики доступны без ограничений ⭐"
            + until_text
        )
        return

    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton(
        f"⭐ Купить Premium — {PREMIUM_PRICE_STARS} Stars",
        callback_data="buy_premium_30d"
    ))

    bot.send_message(
        message.chat.id,
        "⭐ Premium-доступ на 30 дней:\n"
        "• снимает ежедневные лимиты\n\n"
        "Нажми кнопку для оплаты:",
        reply_markup=kb
    )

@bot.callback_query_handler(func=lambda call: call.data == "buy_premium_30d")
def cb_buy_premium(call):
    bot.answer_callback_query(call.id)
    prices = [types.LabeledPrice(label="Premium 30 days", amount=PREMIUM_PRICE_STARS)]
    bot.send_invoice(
        chat_id=call.message.chat.id,
        title="⭐ Premium доступ",
        description=f"Безлимитный доступ ко всем практикам на {PREMIUM_DAYS} дней",
        invoice_payload=PREMIUM_PAYLOAD,
        provider_token="",
        currency="XTR",
        prices=prices,
        start_parameter="premium"
    )

@bot.pre_checkout_query_handler(func=lambda q: True)
def pre_checkout(pre_checkout_query):
    payload = getattr(pre_checkout_query, "invoice_payload", "") or ""
    if payload != PREMIUM_PAYLOAD:
        bot.answer_pre_checkout_query(pre_checkout_query.id, ok=False, error_message="Неизвестный товар")
        return
    bot.answer_pre_checkout_query(pre_checkout_query.id, ok=True)

@bot.message_handler(content_types=['successful_payment'])
def on_successful_payment(message):
    uid = message.from_user.id
    upsert_user(uid)

    sp = message.successful_payment
    payload = getattr(sp, "invoice_payload", "") or ""
    stars = getattr(sp, "total_amount", 0) or 0
    payment_id = (
        getattr(sp, "telegram_payment_charge_id", "") or
        getattr(sp, "provider_payment_charge_id", "") or
        ""
    )

    # ✅ логируем оплату в БД
    log_payment(uid, payload, stars, payment_id)

    # ✅ активируем premium на 30 дней
    if payload == PREMIUM_PAYLOAD:
        set_premium_days(uid, PREMIUM_DAYS)

    # ✅ уведомление пользователю
    bot.send_message(
        message.chat.id,
        "✨ Оплата прошла успешно!\n"
        f"⭐ Premium активирован на {PREMIUM_DAYS} дней 🌙"
    )

# ============== АДМИН-КОМАНДА: СБРОС ОГРАНИЧЕНИЙ ==============
@bot.message_handler(commands=['reset_limits'])
def reset_limits(message):
    """Сбрасывает ежедневные лимиты (Premium не трогаем)."""
    if message.from_user.id != ADMIN_ID:
        bot.send_message(message.chat.id, "🚫 Недостаточно прав для выполнения этой команды.")
        return

    thinking_msg = bot.send_message(message.chat.id, "🧹 Очищаю следы звёздных ограничений...")
    time.sleep(1.5)

    try:
        save_json(DAILY_USAGE_FILE, {})
        bot.edit_message_text(
            chat_id=message.chat.id,
            message_id=thinking_msg.message_id,
            text="✅ Все ежедневные лимиты успешно сброшены. Можно тестировать заново 🌙"
        )
    except Exception as e:
        bot.edit_message_text(
            chat_id=message.chat.id,
            message_id=thinking_msg.message_id,
            text=f"⚠️ Ошибка при сбросе лимитов: {e}"
        )

# ============== ВАЛИДАЦИИ ==============
DATE_RE = regex.compile(r"^(\d{2})\.(\d{2})\.(\d{4})$")

def valid_date(s: str) -> bool:
    if not DATE_RE.match(s.strip()):
        return False
    try:
        datetime.datetime.strptime(s.strip(), "%d.%m.%Y")
        return True
    except ValueError:
        return False

def parse_two_dates(text: str):
    matches = regex.findall(r"(\d{2}\.\d{2}\.\d{4})", text)
    if len(matches) < 2:
        return None, None
    d1, d2 = matches[0], matches[1]
    if valid_date(d1) and valid_date(d2):
        return d1, d2
    return None, None

NAME_RE = regex.compile(r"^[\p{L}\p{M}'’`\-]{2,30}$", regex.UNICODE | regex.IGNORECASE)
NAME_SEP_RE = regex.compile(r"\s*(?:\bи\b|&|,|/|\s)\s*", regex.IGNORECASE | regex.UNICODE)

def _smart_capitalize(name: str) -> str:
    name = (name or "").strip()
    parts = [p.capitalize() for p in regex.split(r"[\s\-]+", name) if p]
    return "-".join(parts)

def looks_like_real_name(name: str) -> bool:
    vowels = "aeiouyаеёиоуыэюяAEIOUYАЕЁИОУЫЭЮЯ"
    consonants = "bcdfghjklmnpqrstvwxyzбвгджзйклмнпрстфхцчшщ" \
                 "BCDFGHJKLMNPQRSTVWXYZБВГДЖЗЙКЛМНПРСТФХЦЧШЩ"
    v = sum(ch in vowels for ch in name)
    c = sum(ch in consonants for ch in name)
    return len(name) >= 2 and v > 0 and c > 0

def parse_two_names(text: str):
    text = (text or "").strip()
    parts = NAME_SEP_RE.split(text)
    parts = [p.strip() for p in parts if p.strip()]

    if len(parts) != 2:
        return None, None, False

    n1, n2 = _smart_capitalize(parts[0]), _smart_capitalize(parts[1])

    if not (NAME_RE.match(n1) and NAME_RE.match(n2)):
        return None, None, False

    warn = not (looks_like_real_name(n1) and looks_like_real_name(n2))
    return n1, n2, warn

# ============== КРАСИВОЕ ОФОРМЛЕНИЕ ОТВЕТОВ GPT ==============
def beautify_text(text: str) -> str:
    emoji_pool = [
        "🔮","✨","🌙","☀️","💫","🌿","🕯","🔥","🌸",
        "🌞","🌜","⭐","🌷","💎","🪞","🌊","🌈","💭",
        "🦋","🌻","🌹","🌺","🍃","🌼"
    ]
    remove_words = ["Итог:", "Резюме:", "Послание:", "Заключение:", "Вывод:", "Смысл:", "Энергия дня:"]
    for word in remove_words:
        text = text.replace(word, "")
    text = text.replace(". ", ".\n\n").replace("!", "!\n\n").replace("?", "?\n\n")
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    text = "\n".join(lines)
    start_emoji = random.choice(emoji_pool)
    end_emoji = random.choice(emoji_pool)
    text = f"{start_emoji} {text.strip()} {end_emoji}"
    return text.strip()

def ask_gpt(prompt: str) -> str:
    try:
        guard = (
            "Ответь по-людски, мудро и кратко, не более 500 символов. "
            "В конце добавь строку, начинающуюся с 'Итог: '."
        )
        resp = client.chat.completions.create(
            model="gpt-4o",
            messages=[
                {"role": "system", "content": "Ты эзотерический наставник, астролог и психолог."},
                {"role": "user", "content": f"{guard}\n\n{prompt}"}
            ],
            max_tokens=256,
        )
        text = resp.choices[0].message.content.strip()
        if len(text) > 700:
            text = text[:700] + "…"
        return beautify_text(text)
    except Exception as e:
        LOG.exception("Ошибка GPT: %s", e)
        return f"⚠️ Ошибка GPT: {e}"


def ask_gpt_assistant(messages: list) -> str:
    """GPT с историей в рамках одного диалога. История передаётся только внутри сессии, при /exit обнуляется."""
    try:
        # Последние 20 сообщений (10 обменов), чтобы не превысить лимит контекста
        if len(messages) > 20:
            messages = messages[-20:]
        system = (
            "Ты эзотерический наставник, астролог и психолог. "
            "Веди диалог — помни контекст предыдущих сообщений. "
            "Отвечай мягко, с эмпатией, не более 400 символов. "
            "Заверши обнадёживающей мыслью."
        )
        full = [{"role": "system", "content": system}] + messages
        resp = client.chat.completions.create(
            model="gpt-4o",
            messages=full,
            max_tokens=300,
        )
        text = resp.choices[0].message.content.strip()
        if len(text) > 500:
            text = text[:500] + "…"
        return beautify_text(text)
    except Exception as e:
        LOG.exception("Ошибка GPT assistant: %s", e)
        return f"⚠️ Ошибка: {e}"

# ============== ГЛАВНОЕ МЕНЮ ==============
def main_menu():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.add("🔮 Персональный прогноз на день", "🔢 Нумерология")
    kb.add("♈ Гороскоп", "😴 Сонник")
    kb.add("🪐 Ретроградный Меркурий", "🕊 Твой духовный помощник")
    kb.add("⭐ Premium")
    return kb

# ============== /start ==============
@bot.message_handler(commands=['start'])
def start(message):
    upsert_user(message.from_user.id)
    user_modes[message.from_user.id] = None
    username = message.from_user.first_name or "душа света"
    caption = (
        f"✨ Приветствуем тебя, {username} 🌙\n\n"
        "🔮 Персональный прогноз на день\n"
        "♈ Гороскопы\n"
        "🪐 Послания Ретроградного Меркурия\n"
        "🔢 Нумерология — магия чисел\n"
        "😴 Сонник — узнай толкование своих снов\n"
        "🕊 Твой духовный помощник — напиши все свои переживания\n"
        "⭐ Premium — без ограничений\n\n"
        "Готов узнать, что приготовила тебе Вселенная?"
    )
    fid = load_welcome_photo_id()
    if fid:
        bot.send_photo(message.chat.id, fid, caption=caption, reply_markup=main_menu())
    else:
        bot.send_message(message.chat.id, caption, reply_markup=main_menu())

# =================== СКРЫТАЯ АДМИН-КОМАНДА /set_welcome ===================
@bot.message_handler(commands=['set_welcome'])
def set_welcome(message):
    if message.from_user.id != ADMIN_ID:
        return
    admin_waiting_photo[message.from_user.id] = True
    bot.send_message(message.chat.id, "🖼 Пришли фото — сохраню как обложку приветствия.")

@bot.message_handler(content_types=['photo'], func=lambda m: m.from_user.id in admin_waiting_photo)
def handle_admin_photo(message):
    if not admin_waiting_photo.pop(message.from_user.id, False):
        return
    file_id = message.photo[-1].file_id
    save_welcome_photo_id(file_id)
    bot.send_message(message.chat.id, "✅ Обложка обновлена! Проверь /start")

# ============== ОСНОВНЫЕ РАЗДЕЛЫ МЕНЮ ==============

@bot.message_handler(func=lambda m: m.text == "🔮 Персональный прогноз на день")
def forecast_menu(message):
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("🃏 Карта дня", callback_data="card"))
    kb.add(types.InlineKeyboardButton("🔮 Предсказание на день", callback_data="prediction"))
    kb.add(types.InlineKeyboardButton("📜 Цитата дня", callback_data="quote"))
    kb.add(types.InlineKeyboardButton("✨ Аффирмация дня", callback_data="affirmation"))
    kb.add(types.InlineKeyboardButton("📸 Предсказание по фото", callback_data="photo_prediction"))
    bot.send_message(message.chat.id, "Выбери вид прогноза:", reply_markup=kb)

@bot.message_handler(func=lambda m: m.text == "🔢 Нумерология")
def numerology(message):
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("💞 Совместимость по дате рождения", callback_data="compat_date"))
    kb.add(types.InlineKeyboardButton("🔤 Совместимость по имени", callback_data="compat_name"))
    kb.add(types.InlineKeyboardButton("🔆 Число энергии", callback_data="energy"))
    bot.send_message(message.chat.id, "Выбери раздел нумерологии:", reply_markup=kb)

@bot.message_handler(func=lambda m: m.text == "♈ Гороскоп")
def horoscope(message):
    kb = types.InlineKeyboardMarkup(row_width=3)
    signs = ["Овен","Телец","Близнецы","Рак","Лев","Дева","Весы","Скорпион","Стрелец","Козерог","Водолей","Рыбы"]
    for s in signs:
        kb.add(types.InlineKeyboardButton(s, callback_data=f"sign_{s}"))
    bot.send_message(message.chat.id, "Выбери свой знак зодиака:", reply_markup=kb)

@bot.message_handler(func=lambda m: m.text == "😴 Сонник")
def dream(message):
    uid = message.from_user.id
    if not can_use_today(uid, "dream"):
        bot.send_message(message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        return
    user_modes[uid] = "dream"
    bot.send_message(
        message.chat.id,
        "🌙 Опиши свой сон — я мягко растолкую его смысл.\n"
        "Погрузись в детали, образы и чувства, что запомнились ✨\n\n"
        "Или нажми /exit для выхода.",
        reply_markup=types.ReplyKeyboardMarkup(resize_keyboard=True).add("/exit")
    )

@bot.message_handler(func=lambda m: m.text == "🪐 Ретроградный Меркурий")
def mercury(message):
    uid = message.from_user.id
    key = "mercury"
    if not can_use_today(uid, key):
        bot.send_message(message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        return

    current_date = datetime.date.today().strftime("%d.%m.%Y")
    prompt = f"""
Ты — мудрый голос Ретроградного Меркурия, говорящий с пользователем через послания и советы.  
Всегда используй мягкий, женственный, мистический тон — словно говоришь с интуитивной женщиной, которая ищет подсказки Вселенной.  

Сегодняшняя дата: {current_date}

Задача:
1. Определи, находится ли Меркурий сейчас в ретроградном положении (ориентируясь на общие астрологические циклы — даже если приблизительно).  
2. Сформулируй послание "от Ретроградного Меркурия" на сегодня:
   • короткое вступление (1–2 фразы с атмосферой магии, лёгкой тревожности, но доброжелательности);  
   • затем дай 2–3 совета — как действовать сегодня, чего избегать, как сохранять гармонию;  
   • завершай вдохновляющей фразой или мягким предупреждением в духе “Меркурий шепчет — будь внимательна к словам и чувствам 💫”.

Формат ответа:
✨ В начале напиши строку вида: “Послание от Ретроградного Меркурия — {current_date}”  
💫 Далее — само послание: 4–6 предложений, с лёгкими эмодзи (🌙🔮✨💭💌🔥🌸).  
💌 Каждый абзац — на новой строке, не более одного эмодзи в строке.  
💌 Не ставь точек после эмодзи — заверши фразы естественно.

Стиль: интуитивный, женский, с элементами психологии и астрологии.  
Создавай каждый день уникальное послание, даже если дата одинаковая для разных пользователей.
"""
    text = ask_gpt(prompt)
    mark_used_today(uid, key)
    bot.send_message(message.chat.id, text, parse_mode="Markdown")

@bot.message_handler(func=lambda m: m.text == "🕊 Твой духовный помощник")
def helper(message):
    uid = message.from_user.id
    if not can_use_today(uid, "assistant"):
        bot.send_message(message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        return
    mark_used_today(uid, "assistant")
    assistant_history[uid] = []
    user_modes[uid] = "assistant"
    bot.send_message(
        message.chat.id,
        "Я рядом, чтобы выслушать тебя 🙏\n"
        "Поделись своей болью, переживанием или радостью — и вместе мы найдём светлый путь 💫\n\n"
        "Или нажми /exit для выхода.",
        reply_markup=types.ReplyKeyboardMarkup(resize_keyboard=True).add("/exit")
    )

# ============== INLINE CALLBACKS ==============
@bot.callback_query_handler(func=lambda call: call.data == "card")
def cb_card(call):
    bot.answer_callback_query(call.id)
    uid = call.from_user.id
    key = "card"
    if not can_use_today(uid, key):
        bot.send_message(call.message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        return

    card = random.choice(CARDS)
    question = random.choice(REFLECTION_QUESTIONS)
    img_path = os.path.join("cards", card["file"])

    caption = (
        f"🃏 <b>Карта дня:</b> {card['title']}\n\n"
        f"{card['desc']}\n\n"
        f"🌙 <b>Вопрос для размышления:</b>\n"
        f"<span class='tg-spoiler'>{question}</span>"
    )

    mark_used_today(uid, key)
    try:
        with open(img_path, "rb") as photo:
            bot.send_photo(
                call.message.chat.id,
                photo,
                caption=caption,
                parse_mode="HTML"
            )
    except Exception:
        bot.send_message(call.message.chat.id, caption, parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data in ["prediction", "quote", "affirmation"])
def cb_forecast_other(call):
    bot.answer_callback_query(call.id)
    uid = call.from_user.id
    key = call.data
    if not can_use_today(uid, key):
        bot.send_message(call.message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        return

    if key == "prediction":
        text = ask_gpt(
            "Дай мистическое, доброе предсказание на сегодняшний день с советом. "
            "Не более 400 символов. Заверши строкой 'Итог:'."
        )
    elif key == "quote":
        text = ask_gpt(
            "Создай вдохновляющую короткую цитату известного человека. "
            "Ответ строго в 2 строки и не более 150 символов:\n"
            "🌟 Цитата дня: '...' — Автор\n"
            "✨ **Резюме:** краткое пояснение смысла цитаты. До 100 символов. Без дополнительных слов, без 'Послание', 'Заключение' и других разделов."
        )
    elif key == "affirmation":
        text = ask_gpt(
            "Создай позитивную короткую аффирмацию дня (до 150 символов). "
            "Ответ строго в 2 строки:\n"
            "🌸 Аффирмация дня: '...'\n"
            "✨ **Резюме:** кратко объясни, как эта фраза помогает сегодня. До 100 символов. Без дополнительных разделов, 'Послание', 'Заключение' и пр."
        )
    else:
        text = "✨"

    mark_used_today(uid, key)
    bot.send_message(call.message.chat.id, text, parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data == "compat_date")
def cb_compat_date(call):
    bot.answer_callback_query(call.id)
    uid = call.from_user.id
    if not can_use_today(uid, "compat_date"):
        bot.send_message(call.message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        return
    bot.send_message(
        call.message.chat.id,
        "Введите две даты рождения.\nФормат: ДД.ММ.ГГГГ и ДД.ММ.ГГГГ\nПример: 15.04.1990 и 06.11.2008\n\nИли /exit для выхода."
    )
    bot.register_next_step_handler(call.message, get_compatibility_by_dates)

def get_compatibility_by_dates(message):
    if (message.text or "").strip() == "/exit":
        user_modes.pop(message.from_user.id, None)
        bot.send_message(message.chat.id, "🌙 Возвращаемся в меню ✨", reply_markup=main_menu())
        return
    uid = message.from_user.id
    d1, d2 = parse_two_dates(message.text or "")
    if not d1 or not d2:
        bot.send_message(message.chat.id, "❌ Неверный формат. Пример: 15.04.1990 и 06.11.2008")
        return
    if not can_use_today(uid, "compat_date"):
        bot.send_message(message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        return
    special_a = ("25.01.1996", "01.06.2003")
    special_b = ("01.06.2003","25.01.1996")
    if (d1, d2) == special_a or (d1, d2) == special_b:
        mark_used_today(uid, "compat_date")
        bot.send_message(message.chat.id, "🔔 СОВМЕСТИМОСТЬ СИЛЬНЕЙШИМ ОБРАЗОМ")
        return

    prompt = (
        f"Совместимость по датам рождения ({d1}) и ({d2}). "
        "Дай краткий нумерологический анализ: основные числа/характеры, сильные и слабые стороны, брак, энергия, "
        "рекомендации и общий вывод (проценты допускаются). Не более 500 символов. Заверши 'Итог:'."
    )
    mark_used_today(uid, "compat_date")
    bot.send_message(message.chat.id, ask_gpt(prompt), parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data == "compat_name")
def cb_compat_name(call):
    bot.answer_callback_query(call.id)
    uid = call.from_user.id
    if not can_use_today(uid, "compat_name"):
        bot.send_message(call.message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        return
    bot.send_message(
        call.message.chat.id,
        "Введите два имени. Пример: Иван и Мария\n(только буквы, до 20 символов каждое)\n\nИли /exit для выхода."
    )
    bot.register_next_step_handler(call.message, get_compatibility_by_names)

def get_compatibility_by_names(message):
    if (message.text or "").strip() == "/exit":
        user_modes.pop(message.from_user.id, None)
        bot.send_message(message.chat.id, "🌙 Возвращаемся в меню ✨", reply_markup=main_menu())
        return
    uid = message.from_user.id
    n1, n2, warn = parse_two_names(message.text or "")
    if not n1 or not n2:
        bot.send_message(
            message.chat.id,
            "❌ Ошибка. Пример: Иван и Мария (только буквы, до 25 символов каждое)"
        )
        return

    if not can_use_today(uid, "compat_name"):
        bot.send_message(message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        return

    if warn:
        bot.send_message(
            message.chat.id,
            "⚠️ Одно из имён выглядит необычно, но я приму его как особое 🌙\n"
            "Иногда именно в редких именах скрыта особая энергия 💫"
        )

    mark_used_today(uid, "compat_name")
    prompt = f"""
Ты — мудрый нумеролог. Рассчитай совместимость по именам строго по русскому нумерологическому алфавиту:
А=1, Б=2, В=3, Г=4, Д=5, Е=6, Ё=7, Ж=8, З=9, И=10, Й=11, К=12, Л=13, М=14, Н=15,
О=16, П=17, Р=18, С=19, Т=20, У=21, Ф=22, Х=23, Ц=24, Ч=25, Ш=26, Щ=27, Ъ=28,
Ы=29, Ь=30, Э=31, Ю=32, Я=33.

🔹 Рассчитай совместимость имён {n1} и {n2}.

Для каждого имени:
• Преобразуй буквы в числа (покажи хотя бы часть букв и их значения);
• Просуммируй и сократи до однозначного числа;
• Определи число имени и кратко опиши его энергию в стиле эзотерики и мягкой психологии.

Затем рассчитай совместимость:
• сравни полученные числа;
• опиши, где их энергии усиливают друг друга, а где могут расходиться;
• добавь мягкий совет или фразу о гармонии 💫  

⚠️ Правила:
– Не используй Markdown-заголовки (###);  
– Не переводи имена и не используй латиницу;  
– Пиши по-русски, мягко и красиво;  
– Максимум 500 символов, текст должен быть законченным;  
– Заверши на естественной фразе без “Итог”.
"""
    bot.send_message(message.chat.id, ask_gpt(prompt), parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data == "energy")
def cb_energy(call):
    bot.answer_callback_query(call.id)
    uid = call.from_user.id
    if not can_use_today(uid, "energy"):
        bot.send_message(call.message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        return
    bot.send_message(
        call.message.chat.id,
        "Введите дату рождения в формате ДД.ММ.ГГГГ\nПример: 06.11.2008\n\nИли /exit для выхода."
    )
    bot.register_next_step_handler(call.message, get_energy_number)

def get_energy_number(message):
    if (message.text or "").strip() == "/exit":
        user_modes.pop(message.from_user.id, None)
        bot.send_message(message.chat.id, "🌙 Возвращаемся в меню ✨", reply_markup=main_menu())
        return
    uid = message.from_user.id
    s = (message.text or "").strip()
    if not valid_date(s):
        bot.send_message(message.chat.id, "❌ Формат даты неверный. Пример: 06.11.2008")
        return
    if not can_use_today(uid, "energy"):
        bot.send_message(message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        return
    mark_used_today(uid, "energy")
    total = sum(int(ch) for ch in s if ch.isdigit())
    while total > 9:
        total = sum(int(x) for x in str(total))
    meanings = {
        1: "Лидер. Сильная энергия, независимость, активность.",
        2: "Партнёр. Гармония, чувствительность.",
        3: "Творец. Креативность, артистичность.",
        4: "Практик. Стабильность, надёжность.",
        5: "Искатель. Свобода, перемены, драйв.",
        6: "Хранитель. Семья, забота, любовь.",
        7: "Мудрец. Знания, философия.",
        8: "Управитель. Власть, успех.",
        9: "Человек мира. Гуманизм, духовность."
    }
    bot.send_message(
        message.chat.id,
        f"Ваша дата рождения: {s}\nЧисло энергии: {total}\nЗначение: {meanings.get(total)}"
    )

@bot.callback_query_handler(func=lambda call: call.data.startswith("sign_"))
def cb_sign(call):
    bot.answer_callback_query(call.id)
    sign = call.data.replace("sign_", "")
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("На день", callback_data=f"horo_day_{sign}"))
    kb.add(types.InlineKeyboardButton("На неделю", callback_data=f"horo_week_{sign}"))
    bot.send_message(call.message.chat.id, f"🔮 {sign}: выбери период", reply_markup=kb)

@bot.callback_query_handler(func=lambda call: call.data.startswith("horo_day_"))
def cb_horo_day(call):
    bot.answer_callback_query(call.id)
    uid = call.from_user.id
    if not can_use_today(uid, "horo_day"):
        bot.send_message(call.message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        return
    sign = call.data.replace("horo_day_", "")
    mark_used_today(uid, "horo_day")
    bot.send_message(call.message.chat.id, ask_gpt(f"Сделай гороскоп на день для знака {sign}. Заверши 'Итог:'."), parse_mode="Markdown")

@bot.callback_query_handler(func=lambda call: call.data.startswith("horo_week_"))
def cb_horo_week(call):
    bot.answer_callback_query(call.id)
    uid = call.from_user.id
    if not can_use_today(uid, "horo_week"):
        bot.send_message(call.message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        return
    sign = call.data.replace("horo_week_", "")
    mark_used_today(uid, "horo_week")
    bot.send_message(call.message.chat.id, ask_gpt(f"Сделай гороскоп на неделю для знака {sign}. Заверши 'Итог:'."), parse_mode="Markdown")

# ============== ПРЕДСКАЗАНИЕ ПО ФОТО (режим + хендлер) ==============
@bot.callback_query_handler(func=lambda call: call.data == "photo_prediction")
def cb_photo_prediction(call):
    bot.answer_callback_query(call.id)
    uid = call.from_user.id
    upsert_user(uid)
    if not can_use_today(uid, "photo_prediction"):
        bot.send_message(call.message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        return
    user_modes[uid] = "photo_prediction"
    bot.send_message(
        call.message.chat.id,
        "📸 Отправь мне своё фото — я почувствую его энергию и расскажу, "
        "что отражает твой внутренний свет сегодня 🌙",
        reply_markup=types.ReplyKeyboardMarkup(resize_keyboard=True).add("/exit")
    )

# ✅ УБРАНО: last_photo_date = {} (не сохраняется при перезапуске и не нужно)

@bot.message_handler(content_types=['photo'], func=lambda m: user_modes.get(m.from_user.id) == "photo_prediction")
def handle_photo_prediction(message):
    uid = message.from_user.id
    upsert_user(uid)

    # ✅ лимит 1 раз в день (единый лимитер + Premium)
    key = "photo_prediction"
    if not can_use_today(uid, key):
        user_modes[uid] = None
        bot.send_message(message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        bot.send_message(message.chat.id, "🌙 Возвращаю в меню ✨", reply_markup=main_menu())
        return
    mark_used_today(uid, key)

    photo = message.photo[-1]
    file_info = bot.get_file(photo.file_id)

    if hasattr(file_info, "file_size") and file_info.file_size and file_info.file_size > 5 * 1024 * 1024:
        bot.send_message(message.chat.id, "⚠️ Фото слишком тяжёлое, я чувствую энергию лучше в лёгких снимках 🌿")
        return

    thinking = random.choice([
        "🕯 Прислушиваюсь к вибрациям твоего фото...",
        "💫 Вглядываюсь в энергию кадра...",
        "🌙 Чувствую, что за образ скрыт внутри..."
    ])
    thinking_msg = bot.send_message(message.chat.id, thinking)

    try:
        file_bytes = bot.download_file(file_info.file_path)

        mime, _ = mimetypes.guess_type(file_info.file_path or "")
        if not mime:
            mime = "image/jpeg"

        b64 = base64.b64encode(file_bytes).decode("ascii")
        data_url = f"data:{mime};base64,{b64}"

        prompt = (
            "Ты — интуитивный эзотерик и внимательный визионер. Пользователь прислал фото. "
            "Сначала сделай 2 очень коротких наблюдения по видимым деталям (свет/тени, цветовая гамма, взгляд/поза, фон/пространство). "
            "Затем дай 1–2 фразы-инсайта о состоянии человека и 1 практический совет на сегодня. "
            "Ничего не выдумывай: если деталь не видна — не упоминай её. "
            "Не пиши слова вроде «на фото/изображение». Тон мягкий, мистический. "
            "До 300 символов, законченная мысль. "
            "Используй ровно один эмодзи в начале и один в конце из набора 🌙✨💫🕯🔥🌸."
        )

        resp = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {
                    "role": "system",
                    "content": "Ты эзотерический наставник и интуитивный визионер.",
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": data_url},
                        },
                    ],
                },
            ],
            max_tokens=256,
            temperature=0.9,
        )
        result = (resp.choices[0].message.content or "").strip()
        if not result:
            result = "🌙 Энергия твоего фото скрыта в тенях... попробуй позже, когда звёзды будут благосклонны ✨"

        bot.edit_message_text(
            chat_id=message.chat.id,
            message_id=thinking_msg.message_id,
            text=result[:300],
            parse_mode="Markdown"
        )
        user_modes[uid] = None
        bot.send_message(message.chat.id, "🌙 Возвращаю в меню ✨", reply_markup=main_menu())

    except Exception as e:
        LOG.exception("Ошибка при обработке фото: %s", e)
        bot.edit_message_text(
            chat_id=message.chat.id,
            message_id=thinking_msg.message_id,
            text="⚠️ Что-то пошло не так... энергия сегодня слишком сильная 🌪\nПопробуй позже 🌙",
        )
        # Не сбрасываем лимит при ошибке — пользователь может попробовать снова
        usage = load_json(DAILY_USAGE_FILE, {})
        usage.setdefault(str(uid), {}).pop("photo_prediction", None)
        save_json(DAILY_USAGE_FILE, usage)
        user_modes[uid] = None
        bot.send_message(message.chat.id, "🌙 Возвращаю в меню ✨", reply_markup=main_menu())

# ============== /exit И РЕЖИМНЫЕ ОТВЕТЫ ==============
def exit_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.add("/exit")
    return kb

@bot.message_handler(commands=['exit'])
def exit_assistant(message):
    uid = message.from_user.id
    user_modes.pop(uid, None)
    assistant_history.pop(uid, None)  # История обнуляется — следующий диалог начнётся с нуля
    exit_phrases = [
        "🌙 Возвращаемся к звёздам... Главное меню снова доступно ✨",
        "💫 Поток завершён, силы восстановлены. Меню снова открыто 🌿",
        "🌔 Цикл общения завершён — пусть день будет светлым ☀️",
        "🌌 Благодарю за доверие. Возвращаемся к главному меню 🌠",
        "🌾 Всё сказанное будет услышано Вселенной. Меню снова доступно 🌙"
    ]
    bot.send_message(
        message.chat.id,
        random.choice(exit_phrases),
        reply_markup=main_menu()
    )

@bot.message_handler(func=lambda m: user_modes.get(m.from_user.id) == "assistant" and bool(m.text))
def assistant_reply(message):
    uid = message.from_user.id
    history = assistant_history.get(uid, [])
    history.append({"role": "user", "content": message.text})
    assistant_history[uid] = history

    thinking_text = random.choice([
        "💭 Чувствую твою энергию...",
        "🕯 Думаю над твоими словами...",
        "🌙 Прислушиваюсь к твоему состоянию...",
        "✨ Пусть энергия слов станет мягкой поддержкой..."
    ])
    thinking_msg = bot.send_message(message.chat.id, thinking_text)
    time.sleep(random.uniform(2.0, 3.2))

    reply = ask_gpt_assistant(history)
    history.append({"role": "assistant", "content": reply})
    assistant_history[uid] = history

    bot.edit_message_text(
        chat_id=message.chat.id,
        message_id=thinking_msg.message_id,
        text=reply,
        parse_mode="Markdown"
    )

@bot.message_handler(func=lambda m: user_modes.get(m.from_user.id) == "dream" and bool(m.text))
def dream_reply(message):
    uid = message.from_user.id
    if not can_use_today(uid, "dream"):
        user_modes[uid] = None
        bot.send_message(message.chat.id, already_used_reply(), reply_markup=already_used_keyboard())
        bot.send_message(message.chat.id, "🌙 Возвращаю в меню ✨", reply_markup=main_menu())
        return
    mark_used_today(uid, "dream")
    thinking_text = random.choice([
        "🌙 Вижу образы твоего сна...",
        "💫 Толкую символы, что пришли к тебе во сне...",
        "✨ Пытаюсь понять послание подсознания..."
    ])
    bot.send_message(message.chat.id, thinking_text)
    time.sleep(random.uniform(2.0, 3.0))

    reply = ask_gpt(
        f"Толкование сна в мягком эзотерическом стиле: {message.text}. "
        f"Сделай коротко и с заботой, до 400 символов."
    )

    bot.send_message(
        chat_id=message.chat.id,
        text=reply,
        parse_mode="Markdown",
        reply_markup=exit_keyboard()
    )

# ============== НАПОМИНАНИЯ 13:00 и 21:00 ==============
def send_daily_messages():
    now = datetime.datetime.now().strftime("%H:%M")
    subs = load_json(SUBS_FILE, [])
    for chat_id in list(subs):
        try:
            if now == "13:00":
                bot.send_message(chat_id, "🕐 Как ты себя чувствуешь?")
            elif now == "21:00":
                bot.send_message(chat_id, "🌙 Чему ты благодарен сегодня?")
        except Exception as e:
            LOG.warning("Не удалось отправить напоминание в %s: %s", chat_id, e)

scheduler = BackgroundScheduler()
scheduler.add_job(send_daily_messages, "cron", minute="0", hour="13,21")
scheduler.start()

# ============== ВСЕОБЩИЙ ЛОВЕЦ — СТРОГО САМЫЙ КОНЕЦ! ==============
@bot.message_handler(func=lambda m: True)
def free_text(message):
    bot.send_message(message.chat.id, "Используй кнопки меню 🌿", reply_markup=main_menu())

# ============== ЗАПУСК ==============
print("✨ Бот запущен. Готов к магии.")
bot.polling(none_stop=True)
