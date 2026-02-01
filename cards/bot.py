# -*- coding: utf-8 -*-
import os
import json
import re
import random
import datetime
import telebot
from telebot import types
from openai import OpenAI
from apscheduler.schedulers.background import BackgroundScheduler

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ============== НАСТРОЙКИ (из .env — без хардкода токенов) ==============
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
OPENAI_KEY = os.getenv("OPENAI_KEY", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID") or "0")

if not TELEGRAM_TOKEN or not OPENAI_KEY:
    raise SystemExit("Создай .env из .env.example и заполни TELEGRAM_TOKEN, OPENAI_KEY, ADMIN_ID")

client = OpenAI(api_key=OPENAI_KEY)
bot = telebot.TeleBot(TELEGRAM_TOKEN)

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


            


# ============== ГЛОБАЛЬНЫЕ СОСТОЯНИЯ ==============
user_modes = {}          # {user_id: "assistant" | None}
waiting_for_photo = False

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
    usage = load_json(DAILY_USAGE_FILE, {})
    last = usage.get(str(user_id), {}).get(key)
    return last != today_str()

def mark_used_today(user_id: int, key: str):
    usage = load_json(DAILY_USAGE_FILE, {})
    usage.setdefault(str(user_id), {})[key] = today_str()
    save_json(DAILY_USAGE_FILE, usage)
# ============== АДМИН-КОМАНДА: СБРОС ОГРАНИЧЕНИЙ ==============
@bot.message_handler(commands=['reset_limits'])
def reset_limits(message):
    if message.from_user.id != ADMIN_ID:
        bot.send_message(message.chat.id, "⛔️ Недостаточно прав для выполнения этой команды.")
        return

    # очистим файл учёта ограничений
    try:
        save_json(DAILY_USAGE_FILE, {})
        bot.send_message(message.chat.id, "✅ Все лимиты успешно сброшены. Можно тестировать заново 🌙")
    except Exception as e:
        bot.send_message(message.chat.id, f"⚠️ Ошибка при сбросе: {e}")


def already_used_reply():
    return (
        "Сегодня эту практику ты уже получил(а) 🌙\n"
        "Загляни завтра за новым посланием ✨\n"
        "Хочешь без ограничений — оформим расширенный доступ 🔑"
    )


def already_used_reply():
    return (
        "Сегодня эту практику ты уже получил(а) 🌙\n"
        "Загляни завтра за новым посланием ✨\n"
        "Хочешь без ограничений — оформим расширенный доступ 🔑"
    )

# ============== ВАЛИДАЦИИ ==============
DATE_RE = re.compile(r"^\d{2}\.\d{2}\.\d{4}$")
NAME_RE = re.compile(r"^[A-Za-zА-Яа-яЁё\-]+$")  # буквы RU/EN и дефис
NAME_SEP_RE = re.compile(r"\s*(?:и|&|,|/)\s*", re.IGNORECASE)

def valid_date(s: str) -> bool:
    if not DATE_RE.match(s.strip()):
        return False
    try:
        datetime.datetime.strptime(s.strip(), "%d.%m.%Y")
        return True
    except ValueError:
        return False

def parse_two_dates(text: str):
    # вытащим все ДД.ММ.ГГГГ
    matches = re.findall(r"\d{2}\.\d{2}\.\d{4}", text)
    if len(matches) < 2:
        return None, None
    d1, d2 = matches[0], matches[1]
    if valid_date(d1) and valid_date(d2):
        return d1, d2
    return None, None

def parse_two_names(text: str):
    parts = NAME_SEP_RE.split(text.strip())
    if len(parts) != 2:
        return None, None
    n1, n2 = parts[0].strip(), parts[1].strip()
    if (
        1 <= len(n1) <= 20 and 1 <= len(n2) <= 20
        and NAME_RE.match(n1) and NAME_RE.match(n2)
    ):
        return n1, n2
    return None, None

# ============== КРАСИВОЕ ОФОРМЛЕНИЕ ОТВЕТОВ GPT ==============
def beautify_text(text: str) -> str:
    endings = [
        "**✨ Итог:**",
    "**⭐ Резюме:**",
    "**🌞 Заключение:**",
    "**🔮 Вывод:**",
    "**🕯 Смысл:**",
    "**🌿 Послание:**",
    "**🔥 Энергия дня:**"
    ]
    ending_choice = random.choice(endings)

    emoji_pool = [
        "🔮","✨","🌙","☀️","💫","🌿","🕯","🔥","🌸",
        "🌞","🌜","⭐","🌷","💎","🪞","🌊","🌈","💭",
        "🦋","🌻","🌹","🌺","🍃","🌼"
    ]

    # если в тексте есть "Итог:", заменим на рандомную метку
    text = text.replace("Итог:", ending_choice)

    # аккуратные переносы
    text = text.replace(". ", ".\n\n").replace("!", "!\n\n").replace("?", "?\n\n")

    # эмодзи к абзацам
    lines = text.split("\n")
    beautified = []
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if random.random() < 0.6:
            beautified.append(f"{random.choice(emoji_pool)} {s}")
        else:
            beautified.append(s)
    # --- фильтр: одно эмодзи на строку ---
    emoji_pattern = re.compile(r"[🔮✨🌙☀️💫🌿🕯🔥🌸🌞🌜⭐🌷💎🪞🌊🌈💭🦋🌻🌹🌺🍃🌼💌🪐]")
    cleaned_lines = []

    for line in beautified:
        # найдём все эмодзи в строке
        emojis = emoji_pattern.findall(line)
        if len(emojis) > 1:
            first_emoji = emojis[0]
            # удаляем все остальные, оставляем только первый
            line = emoji_pattern.sub("", line)
            # вставляем первое эмодзи в начало строки
            line = f"{first_emoji} " + line.strip()
        cleaned_lines.append(line.strip())

    text = "\n".join(cleaned_lines)

    # ведущий эмодзи
    text = f"{random.choice(emoji_pool)} {text}"

        # === Автоматически делаем ключевые слова жирными ===
    keywords = ["Энергия дня:", "Смысл:", "Вывод:", "Резюме:", "Итог:"]
    for word in keywords:
        text = text.replace(word, f"**{word}**")

    return text.strip()

def ask_gpt(prompt: str) -> str:
    """Короткий, тёплый ответ + ≤500 символов с финальной строкой 'Итог:' (потом заменим стилем)"""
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
        # safety-ограничение
        if len(text) > 700:
            text = text[:700] + "…"
        return beautify_text(text)
    except Exception as e:
        return f"⚠️ Ошибка GPT: {e}"

# ============== ГЛАВНОЕ МЕНЮ ==============
def main_menu():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.add("🔮 Персональный прогноз на день", "🔢 Нумерология")
    kb.add("♈ Гороскоп", "😴 Сонник")
    kb.add("🪐 Ретроградный Меркурий", "🕊 Твой духовный помощник")
    return kb

# ============== /start ==============
@bot.message_handler(commands=['start'])
def start(message):
    user_modes[message.from_user.id] = None
    caption = (
    f"✨ Приветствуем тебя, {message.from_user.first_name or 'душа света'} 🌙\n\n"
    "🔮 Персональный прогноз на день\n"
    "♈ Гороскопы\n"
    "🪐 Послания Ретроградного Меркурия\n"
    "🔢 Нумерология — магия чисел\n"
    "😴 Сонник — узнай толкования своих снов\n"
    "🕊 Твой духовный помощник — напиши все свои переживания\n\n"
    "💫 Готов узнать, что приготовила тебе Вселенная?"
)

    fid = load_welcome_photo_id()
    if fid:
        bot.send_photo(message.chat.id, fid, caption=caption, reply_markup=main_menu())
    else:
        bot.send_message(message.chat.id, caption, reply_markup=main_menu())

# ============== СКРЫТАЯ АДМИН-КОМАНДА /set_welcome ==============
@bot.message_handler(commands=['set_welcome'])
def set_welcome(message):
    global waiting_for_photo
    if message.from_user.id != ADMIN_ID:
        return
    waiting_for_photo = True
    bot.send_message(message.chat.id, "📸 Пришли фото — сохраню как обложку приветствия.")

@bot.message_handler(content_types=['photo'])
def handle_photo(message):
    global waiting_for_photo
    if message.from_user.id != ADMIN_ID or not waiting_for_photo:
        return
    file_id = message.photo[-1].file_id
    save_welcome_photo_id(file_id)
    waiting_for_photo = False
    bot.send_message(message.chat.id, "✅ Обложка обновлена! Проверь /start")

# ============== ПЕРСОНАЛЬНЫЙ ПРОГНОЗ (подменю + лимиты) ==============
@bot.message_handler(func=lambda m: m.text == "🔮 Персональный прогноз на день")
def forecast_menu(message):
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("🃏 Карта дня", callback_data="card"))
    kb.add(types.InlineKeyboardButton("🔮 Предсказание на день", callback_data="prediction"))
    kb.add(types.InlineKeyboardButton("📜 Цитата дня", callback_data="quote"))
    kb.add(types.InlineKeyboardButton("✨ Аффирмация дня", callback_data="affirmation"))
    bot.send_message(message.chat.id, "Выбери вид прогноза:", reply_markup=kb)

@bot.callback_query_handler(func=lambda call: call.data in ["card", "prediction", "quote", "affirmation"])
def cb_forecast(call):
    uid = call.from_user.id
    key = call.data

    if not can_use_today(uid, key):
        bot.send_message(call.message.chat.id, already_used_reply())
        return

    # === КАРТА ДНЯ ===
    if key == "card":
        card = random.choice(CARDS)
        img_path = os.path.join("cards", card["file"])

        caption = (
            f"🃏 Карта дня: *{card['title']}*\n\n"
            f"{card['desc']}"
        )
        



        mark_used_today(uid, key)

        try:
            with open(img_path, "rb") as photo:
                bot.send_photo(
                    call.message.chat.id,
                    photo,
                    caption=caption,
                    parse_mode="Markdown"
                )
        except Exception:
            bot.send_message(call.message.chat.id, caption)
        return  # важно: выходим после обработки карты

    # === ОСТАЛЬНЫЕ ВАРИАНТЫ ===
    if key == "prediction":
        text = ask_gpt("Дай мистическое, доброе предсказание на сегодняшний день с советом.")
    elif key == "quote":
        text = ask_gpt("Подбери вдохновляющую цитату дня и коротко поясни, как её прожить.")
    elif key == "affirmation":
        text = ask_gpt("Сформулируй позитивную аффирмацию дня и подскажи, как её повторять.")
    else:
        text = "✨"

    mark_used_today(uid, key)
    bot.send_message(
        call.message.chat.id,
        text,
        parse_mode="Markdown"
    )


# ============== НУМЕРОЛОГИЯ (подменю + валидации) ==============
@bot.message_handler(func=lambda m: m.text == "🔢 Нумерология")
def numerology(message):
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("💞 Совместимость по дате рождения", callback_data="compat_date"))
    kb.add(types.InlineKeyboardButton("🔤 Совместимость по имени", callback_data="compat_name"))
    kb.add(types.InlineKeyboardButton("🔆 Число энергии", callback_data="energy"))
    bot.send_message(message.chat.id, "Выбери раздел нумерологии:", reply_markup=kb)

# --- Совместимость по дате рождения ---
@bot.callback_query_handler(func=lambda call: call.data == "compat_date")
def cb_compat_date(call):
    bot.send_message(call.message.chat.id, "Введите даты рождения мужчины и женщины.\nФормат: ДД.ММ.ГГГГ и ДД.ММ.ГГГГ")
    bot.register_next_step_handler(call.message, get_compatibility_by_dates)

def get_compatibility_by_dates(message):
    d1, d2 = parse_two_dates(message.text or "")
    if not d1 or not d2:
        bot.send_message(message.chat.id, "❌ Неверный формат. Пример: 15.04.1990 и 06.11.2008")
        return
    # Пасхалка, как просили ранее
    special_a = ("25.01.1996","01.06.2003")
    special_b = ("01.06.2003","25.01.1996")
    if (d1, d2) == special_a or (d1, d2) == special_b:
        bot.send_message(message.chat.id, "🔔 СОВМЕСТИМОСТЬ СИЛЬНЕЙШИМ ОБРАЗОМ")
        return

    prompt = (
        f"Совместимость мужчины ({d1}) и женщины ({d2}). "
        "Дай краткий нумерологический анализ: основные числа/характеры, сильные и слабые стороны, брак, энергия, "
        "рекомендации и общий вывод (проценты допускаются). Не более 500 символов. Заверши 'Итог:'."
    )
    bot.send_message(message.chat.id, ask_gpt(prompt))

# --- Совместимость по имени ---
@bot.callback_query_handler(func=lambda call: call.data == "compat_name")
def cb_compat_name(call):
    bot.send_message(call.message.chat.id, "Введите два имени. Пример: Иван и Мария\n(только буквы, до 20 символов каждое)")
    bot.register_next_step_handler(call.message, get_compatibility_by_names)

def get_compatibility_by_names(message):
    n1, n2 = parse_two_names(message.text or "")
    if not n1 or not n2:
        bot.send_message(message.chat.id, "❌ Ошибка. Пример: Иван и Мария (только буквы, до 20 символов каждое)")
        return
    prompt = (
        f"Совместимость по именам: {n1} и {n2}. "
        "Рассчитай числа имён (А=1, Б=2… Я=33 → до одной цифры), коротко опиши их значение и совместимость "
        "(сильные/слабые стороны, рекомендации, итог). ≤500 символов. Заверши 'Итог:'."
    )
    bot.send_message(message.chat.id, ask_gpt(prompt))

# --- Число энергии ---
@bot.callback_query_handler(func=lambda call: call.data == "energy")
def cb_energy(call):
    bot.send_message(call.message.chat.id, "Введите дату рождения в формате ДД.ММ.ГГГГ\nПример: 06.11.2008")
    bot.register_next_step_handler(call.message, get_energy_number)

def get_energy_number(message):
    s = (message.text or "").strip()
    if not valid_date(s):
        bot.send_message(message.chat.id, "❌ Формат даты неверный. Пример: 06.11.2008")
        return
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

# ============== ГОРСКОП (знаки + день/неделя) ==============
@bot.message_handler(func=lambda m: m.text == "♈ Гороскоп")
def horoscope(message):
    kb = types.InlineKeyboardMarkup(row_width=3)
    signs = ["Овен","Телец","Близнецы","Рак","Лев","Дева","Весы","Скорпион","Стрелец","Козерог","Водолей","Рыбы"]
    for s in signs:
        kb.add(types.InlineKeyboardButton(s, callback_data=f"sign_{s}"))
    bot.send_message(message.chat.id, "Выбери свой знак зодиака:", reply_markup=kb)

@bot.callback_query_handler(func=lambda call: call.data.startswith("sign_"))
def cb_sign(call):
    sign = call.data.replace("sign_", "")
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("На день", callback_data=f"horo_day_{sign}"))
    kb.add(types.InlineKeyboardButton("На неделю", callback_data=f"horo_week_{sign}"))
    bot.send_message(call.message.chat.id, f"🔮 {sign}: выбери период", reply_markup=kb)

@bot.callback_query_handler(func=lambda call: call.data.startswith("horo_day_"))
def cb_horo_day(call):
    sign = call.data.replace("horo_day_", "")
    bot.send_message(call.message.chat.id, ask_gpt(f"Сделай гороскоп на день для знака {sign}. Заверши 'Итог:'."))

@bot.callback_query_handler(func=lambda call: call.data.startswith("horo_week_"))
def cb_horo_week(call):
    sign = call.data.replace("horo_week_", "")
    bot.send_message(call.message.chat.id, ask_gpt(f"Сделай гороскоп на неделю для знака {sign}. Заверши 'Итог:'."))

# ============== СОННИК ==============
@bot.message_handler(func=lambda m: m.text == "😴 Сонник")
def dream(message):
    bot.send_message(message.chat.id, "Опиши свой сон — дам мягкое эзотерическое толкование.")
    bot.register_next_step_handler(message, dream_interpret)

def dream_interpret(message):
    bot.send_message(message.chat.id, ask_gpt(f"Толкование сна кратко и с заботой: {message.text}. Заверши 'Итог:'."))

# ============== 🪐 РЕТРОГРАДНЫЙ МЕРКУРИЙ (с ограничением 1 раз в день) ==============
@bot.message_handler(func=lambda m: m.text == "🪐 Ретроградный Меркурий")
def mercury(message):
    uid = message.from_user.id
    key = "mercury"
    if not can_use_today(uid, key):
        bot.send_message(message.chat.id, already_used_reply())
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



# ============== ДУХОВНЫЙ ПОМОЩНИК (свободный ввод) ==============
@bot.message_handler(func=lambda m: m.text == "🕊 Твой духовный помощник")
def helper(message):
    user_modes[message.from_user.id] = "assistant"
    bot.send_message(
        message.chat.id,
        "Я рядом, чтобы выслушать тебя 🙏\n"
        "Поделись своей болью или переживанием — и вместе мы найдём светлый путь.\n\n"
        "Чтобы выйти из режима — /exit"
    )

@bot.message_handler(commands=['exit'])
def exit_assistant(message):
    user_modes[message.from_user.id] = None
    bot.send_message(message.chat.id, "Режим духовного помощника завершён. Возвращаю меню 🌿", reply_markup=main_menu())

# ============== СВОБОДНЫЙ ТЕКСТ — ТОЛЬКО В РЕЖИМЕ ПОМОЩНИКА ==============
import time
import random

@bot.message_handler(func=lambda m: True)
def free_text(message):
    uid = message.from_user.id
    mode = user_modes.get(uid)

    # --- если пользователь в режиме помощника ---
    if mode == "assistant":
        # разные варианты "ожидания", чтобы казалось живым
        thinking_phrases = [
            "🕯 Думаю над твоими словами...",
            "💭 Прислушиваюсь к твоей энергии...",
            "🌙 Слушаю тебя внимательно...",
            "✨ Вдыхаю тишину, чтобы понять глубже...",
            "🌿 Чувствую, что ты сейчас проходишь важный этап...",
            "🔮 Соединяюсь с потоком, чтобы ответить сердцем..."
        ]
        thinking_text = random.choice(thinking_phrases)

        # отправляем "ожидание"
        thinking_msg = bot.send_message(message.chat.id, thinking_text)

        # короткая пауза 2–3 секунды (ощущение присутствия)
        time.sleep(random.uniform(2.0, 3.2))

        # ответ от GPT
        reply = ask_gpt(
            f"Пользователь пишет: {message.text}. Ответь мягко, поддерживающе, с теплотой. Заверши 'Итог:'."
        )

        # заменяем сообщение на итоговый ответ
        bot.edit_message_text(
            chat_id=message.chat.id,
            message_id=thinking_msg.message_id,
            text=reply
        )
        return

    # --- если пользователь не в режиме помощника ---
    bot.send_message(
        message.chat.id,
        "Используй кнопки меню 🌿",
        reply_markup=main_menu()
    )


# ============== НАПОМИНАНИЯ 13:00 и 21:00 ==============
def send_daily_messages():
    now = datetime.datetime.now().strftime("%H:%M")
    subs = load_json(SUBS_FILE, [])
    if now == "13:00":
        for chat in subs:
            bot.send_message(chat, "🕐 Как ты себя чувствуешь?")
    if now == "21:00":
        for chat in subs:
            bot.send_message(chat, "🌙 Чему ты благодарен сегодня?")

scheduler = BackgroundScheduler()
scheduler.add_job(send_daily_messages, "cron", minute="0", hour="13,21")
scheduler.start()

# ============== ЗАПУСК ==============
print("✨ Бот запущен. Готов к магии.")
bot.polling(none_stop=True)
