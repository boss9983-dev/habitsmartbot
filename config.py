import os

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
DEFAULT_TZ = "Europe/Moscow"
DB_PATH = "habit_bot.db"

if not TELEGRAM_TOKEN:
    raise RuntimeError("TELEGRAM_TOKEN не задан в переменных окружения")