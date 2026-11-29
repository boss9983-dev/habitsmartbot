import asyncio
import os
import io
import json
import calendar
import logging
from threading import Thread
from datetime import datetime, timedelta, date
import pytz
from flask import Flask
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import (
    ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup,
    InlineKeyboardButton, BufferedInputFile, CallbackQuery
)
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from apscheduler.schedulers.asyncio import AsyncIOScheduler

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

from config import TELEGRAM_TOKEN, DEFAULT_TZ
from database import (
    init_db, add_habit, get_habits, get_habit, get_habit_by_name,
    add_completion, get_today_progress, delete_habit,
    get_user_tz, set_user_tz, add_reminder, get_active_reminders,
    get_user_reminders_with_habits, delete_reminder,
    get_total_stats, get_habit_stats, get_week_data, get_month_completed_dates
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)

# ---------- Flask healthcheck ----------
web = Flask(__name__)

@web.route("/")
def home():
    return "Bot is running"

@web.route("/health")
def health():
    return "OK"

def run_flask():
    port = int(os.environ.get("PORT", 5000))
    web.run(host="0.0.0.0", port=port)

# ---------- Bot ----------
bot = Bot(token=TELEGRAM_TOKEN)
dp = Dispatcher(storage=MemoryStorage())
scheduler = AsyncIOScheduler()

# --- Клавиатуры ---
def get_main_kb():
    kb = [
        [KeyboardButton(text="➕ Добавить привычку"), KeyboardButton(text="✅ Отметить")],
        [KeyboardButton(text="⏰ Напоминания"), KeyboardButton(text="📊 Статистика")],
        [KeyboardButton(text="⚙️ Настройки"), KeyboardButton(text="🗑 Удалить привычку")]
    ]
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)

def get_start_kb():
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="⏰ Настроить время")]], resize_keyboard=True)

def get_stats_kb():
    return ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="📈 Графики"), KeyboardButton(text="🗂 Общая сводка")],
        [KeyboardButton(text="Назад")]
    ], resize_keyboard=True)

def get_graphs_kb(habits):
    buttons = [[KeyboardButton(text=f"📊 {h[1]}")] for h in habits]
    buttons.append([KeyboardButton(text="Назад")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)

def get_week_nav_kb(week_offset):
    buttons = []
    if week_offset < 52:
        buttons.append(KeyboardButton(text="⬅️ Прошлая неделя"))
    if week_offset > 0:
        buttons.append(KeyboardButton(text="Следующая неделя ➡️"))
    buttons.append(KeyboardButton(text="Назад"))
    return ReplyKeyboardMarkup(keyboard=[buttons], resize_keyboard=True)

# --- Состояния (FSM) ---
class InitForm(StatesGroup):
    timezone = State()

class WizardForm(StatesGroup):
    name = State()
    htype = State()
    target = State()
    unit = State()
    ask_reminder = State()
    rem_habit = State()
    rem_type = State()
    rem_time = State()
    rem_interval_start = State()
    rem_interval_end = State()
    rem_interval_step = State()
    rem_days = State()

class TrackForm(StatesGroup):
    waiting_habit = State()
    waiting_amount = State()
    waiting_custom_qty = State()

class SettingsForm(StatesGroup):
    waiting_tz = State()

class DeleteHabitForm(StatesGroup):
    waiting_habit = State()

class ManageReminders(StatesGroup):
    waiting_delete = State()

class GraphForm(StatesGroup):
    week_view = State()

# ================= НАЗАД =================
@dp.message(F.text == "Назад")
async def back_handler(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Главное меню 👇", reply_markup=get_main_kb())

# ================= СТАРТ =================
@dp.message(Command("start"))
async def start(message: types.Message, state: FSMContext):
    tz = await get_user_tz(message.from_user.id)
    if not tz:
        await message.answer(
            "👋 Привет! Я твой личный трекер привычек.\n"
            "Я помогу тебе выработать полезные привычки, буду напоминать о них и показывать твой прогресс.\n\n"
            "Давай для начала настроим время ⏰",
            reply_markup=get_start_kb()
        )
        await state.set_state(InitForm.timezone)
    else:
        await message.answer("Главное меню 👇", reply_markup=get_main_kb())

@dp.message(InitForm.timezone)
async def init_tz(message: types.Message, state: FSMContext):
    await _handle_tz_input(message, state, is_init=True)

@dp.message(SettingsForm.waiting_tz)
async def tz_set(message: types.Message, state: FSMContext):
    await _handle_tz_input(message, state, is_init=False)

async def _handle_tz_input(message: types.Message, state: FSMContext, is_init: bool):
    text = message.text.strip().lower()
    try:
        user_time = datetime.strptime(text, "%H:%M").time()
        now_utc = datetime.now(pytz.UTC)
        diff_minutes = (user_time.hour * 60 + user_time.minute) - (now_utc.hour * 60 + now_utc.minute)
        # нормализуем в диапазон [-720, 720]
        if diff_minutes > 720:
            diff_minutes -= 1440
        elif diff_minutes < -720:
            diff_minutes += 1440
        diff_hours = round(diff_minutes / 60)
        tz_map = {
            -8: "America/Los_Angeles", -5: "America/New_York", -3: "America/Sao_Paulo",
            0: "UTC", 1: "Europe/Berlin", 2: "Europe/Kiev", 3: "Europe/Moscow",
            4: "Asia/Baku", 5: "Asia/Yekaterinburg", 6: "Asia/Almaty",
            7: "Asia/Krasnoyarsk", 8: "Asia/Shanghai", 9: "Asia/Tokyo", 10: "Australia/Sydney"
        }
        selected_tz = tz_map.get(diff_hours, "Europe/Moscow")
        await set_user_tz(message.from_user.id, selected_tz)
        await state.clear()
        prefix = "✅ Отлично! Я определил твой часовой пояс" if is_init else "✅ Часовой пояс изменен на"
        suffix = "\nТеперь тебе доступно главное меню 👇" if is_init else "."
        await message.answer(f"{prefix}: **{selected_tz}**{suffix}", reply_markup=get_main_kb())
        return
    except ValueError:
        pass
    tz_input = text
    if "москв" in tz_input:
        tz_input = "Europe/Moscow"
    elif "алмат" in tz_input:
        tz_input = "Asia/Almaty"
    elif "киев" in tz_input:
        tz_input = "Europe/Kiev"
    try:
        pytz.timezone(tz_input)
        await set_user_tz(message.from_user.id, tz_input)
        await state.clear()
        await message.answer(f"✅ Часовой пояс: {tz_input}", reply_markup=get_main_kb())
    except pytz.UnknownTimeZoneError:
        await message.answer("❌ Неизвестный пояс. Введи техническое название (например, `Europe/Moscow`) или просто текущее время (например, `12:45`):")

# ================= ДОБАВЛЕНИЕ ПРИВЫЧКИ =================
@dp.message(F.text == "➕ Добавить привычку")
async def wiz_start(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Шаг 1/4. Введи название привычки:", reply_markup=types.ReplyKeyboardRemove())
    await state.set_state(WizardForm.name)

@dp.message(WizardForm.name)
async def wiz_name(message: types.Message, state: FSMContext):
    await state.update_data(name=message.text.strip())
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="Да/Нет (Обычная)")],
        [KeyboardButton(text="Счетчик (Количественная)")],
        [KeyboardButton(text="Назад")]
    ], resize_keyboard=True)
    await message.answer("Шаг 2/4. Выбери тип привычки:", reply_markup=kb)
    await state.set_state(WizardForm.htype)

@dp.message(WizardForm.htype)
async def wiz_type(message: types.Message, state: FSMContext):
    if "Обычная" in message.text:
        await state.update_data(htype="binary", target=1, unit="")
        await ask_for_reminder(message, state)
    elif "Счетчик" in message.text:
        await message.answer("Шаг 3/4. Введи дневную цель (например, 2):", reply_markup=types.ReplyKeyboardRemove())
        await state.set_state(WizardForm.target)
    elif message.text == "Назад":
        await back_handler(message, state)
    else:
        await message.answer("Выбери из кнопок ниже 👇")

@dp.message(WizardForm.target)
async def wiz_target(message: types.Message, state: FSMContext):
    try:
        target = float(message.text.strip().replace(",", "."))
        if target <= 0:
            raise ValueError
        await state.update_data(htype="quantitative", target=target)
        await message.answer("Шаг 4/4. Введи единицу измерения (например, литры, стр, раз):")
        await state.set_state(WizardForm.unit)
    except ValueError:
        await message.answer("Введи положительное число.")

@dp.message(WizardForm.unit)
async def wiz_unit(message: types.Message, state: FSMContext):
    await state.update_data(unit=message.text.strip())
    await ask_for_reminder(message, state)

async def ask_for_reminder(message: types.Message, state: FSMContext):
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="✅ Да, добавить")],
        [KeyboardButton(text="❌ Нет, пропустить")]
    ], resize_keyboard=True)
    await message.answer("Хочешь установить напоминание для этой привычки?", reply_markup=kb)
    await state.set_state(WizardForm.ask_reminder)

@dp.message(WizardForm.ask_reminder)
async def wiz_ask_rem(message: types.Message, state: FSMContext):
    data = await state.get_data()
    if "Да" in message.text:
        habit_id = await add_habit(
            message.from_user.id, data['name'], data['htype'], data['target'], data['unit']
        )
        await state.update_data(rem_habit_id=habit_id)
        kb = ReplyKeyboardMarkup(keyboard=[
            [KeyboardButton(text="Один раз в день")],
            [KeyboardButton(text="Несколько раз в день")],
            [KeyboardButton(text="Интервал (с ... до ...)")],
            [KeyboardButton(text="Назад")]
        ], resize_keyboard=True)
        await message.answer("Как часто напоминать?", reply_markup=kb)
        await state.set_state(WizardForm.rem_type)
    else:
        await add_habit(message.from_user.id, data['name'], data['htype'], data['target'], data['unit'])
        await state.clear()
        await message.answer(f"✅ Привычка «{data['name']}» создана!", reply_markup=get_main_kb())

# ================= НАПОМИНАНИЯ =================
@dp.message(F.text == "⏰ Напоминания")
async def reminders_menu(message: types.Message, state: FSMContext):
    await state.clear()
    reminders = await get_user_reminders_with_habits(message.from_user.id)
    text = "⏰ Твои напоминания:\n"
    if reminders:
        for r in reminders:
            days_data = json.loads(r[3])
            if days_data.get("type") == "daily":
                days_text = "Ежедневно"
            elif days_data.get("type") == "weekdays":
                days_text = "По дням недели"
            elif days_data.get("type") == "range_interval":
                days_text = f"Каждые {days_data['step']} мин. ({days_data['start']}–{days_data['end']})"
            else:
                days_text = "Особое расписание"
            time_part = "" if days_data.get("type") == "range_interval" else f" в {r[2]}"
            text += f"• {r[1]} — {days_text}{time_part}\n"
    else:
        text += "Пока нет.\n"
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="➕ Добавить напоминание")],
        [KeyboardButton(text="🗑 Удалить напоминание")],
        [KeyboardButton(text="Назад")]
    ], resize_keyboard=True)
    await message.answer(text, reply_markup=kb)

@dp.message(F.text == "➕ Добавить напоминание")
async def add_rem_start(message: types.Message, state: FSMContext):
    habits = await get_habits(message.from_user.id)
    if not habits:
        return await message.answer("Сначала добавь хотя бы одну привычку.", reply_markup=get_main_kb())
    buttons = [[KeyboardButton(text=h[1])] for h in habits]
    buttons.append([KeyboardButton(text="Назад")])
    await message.answer("К какой привычке добавить напоминание?", reply_markup=ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True))
    await state.set_state(WizardForm.rem_habit)

@dp.message(WizardForm.rem_habit)
async def add_rem_habit(message: types.Message, state: FSMContext):
    if message.text == "Назад":
        return await back_handler(message, state)
    habit = await get_habit_by_name(message.from_user.id, message.text)
    if not habit:
        return await message.answer("Выбери из списка.")
    await state.update_data(rem_habit_id=habit[0])
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="Один раз в день")],
        [KeyboardButton(text="Несколько раз в день")],
        [KeyboardButton(text="Интервал (с ... до ...)")],
        [KeyboardButton(text="Назад")]
    ], resize_keyboard=True)
    await message.answer("Как часто напоминать?", reply_markup=kb)
    await state.set_state(WizardForm.rem_type)

@dp.message(WizardForm.rem_type)
async def wiz_rem_type(message: types.Message, state: FSMContext):
    if message.text == "Один раз в день":
        await message.answer("Введи время в формате ЧЧ:ММ (например, 08:30):", reply_markup=types.ReplyKeyboardRemove())
        await state.set_state(WizardForm.rem_time)
    elif message.text == "Несколько раз в день":
        await message.answer("Введи времена через запятую (например, 08:00, 13:00, 20:00):", reply_markup=types.ReplyKeyboardRemove())
        await state.set_state(WizardForm.rem_time)
    elif message.text == "Интервал (с ... до ...)":
        await message.answer("Введи время начала (ЧЧ:ММ), например `09:00`:", reply_markup=types.ReplyKeyboardRemove())
        await state.set_state(WizardForm.rem_interval_start)
    elif message.text == "Назад":
        await back_handler(message, state)
    else:
        await message.answer("Выбери из кнопок.")

@dp.message(WizardForm.rem_time)
async def wiz_rem_time(message: types.Message, state: FSMContext):
    times_input = message.text.strip()
    try:
        times = [t.strip() for t in times_input.split(',')]
        for t in times:
            datetime.strptime(t, "%H:%M")
        await state.update_data(rem_times=times)
        kb = ReplyKeyboardMarkup(keyboard=[
            [KeyboardButton(text="Каждый день")],
            [KeyboardButton(text="По будням (Пн-Пт)")],
            [KeyboardButton(text="По выходным")],
            [KeyboardButton(text="Назад")]
        ], resize_keyboard=True)
        await message.answer("Выбери дни для напоминания:", reply_markup=kb)
        await state.set_state(WizardForm.rem_days)
    except ValueError:
        await message.answer("Неверный формат. Введи ЧЧ:ММ (через запятую, если несколько):")

@dp.message(WizardForm.rem_interval_start)
async def wiz_rem_start(message: types.Message, state: FSMContext):
    try:
        datetime.strptime(message.text.strip(), "%H:%M")
        await state.update_data(rem_start=message.text.strip())
        await message.answer("Введи время окончания (ЧЧ:ММ), например `21:00`:", reply_markup=types.ReplyKeyboardRemove())
        await state.set_state(WizardForm.rem_interval_end)
    except ValueError:
        await message.answer("Неверный формат. Введи ЧЧ:ММ (например, 09:00):")

@dp.message(WizardForm.rem_interval_end)
async def wiz_rem_end(message: types.Message, state: FSMContext):
    try:
        datetime.strptime(message.text.strip(), "%H:%M")
        await state.update_data(rem_end=message.text.strip())
        await message.answer("Введи шаг в минутах (например, 60 для каждого часа):", reply_markup=types.ReplyKeyboardRemove())
        await state.set_state(WizardForm.rem_interval_step)
    except ValueError:
        await message.answer("Неверный формат. Введи ЧЧ:ММ (например, 21:00):")

@dp.message(WizardForm.rem_interval_step)
async def wiz_rem_step(message: types.Message, state: FSMContext):
    try:
        step = int(message.text.strip())
        if step <= 0:
            raise ValueError
        await state.update_data(rem_step=step)
        kb = ReplyKeyboardMarkup(keyboard=[
            [KeyboardButton(text="Каждый день")],
            [KeyboardButton(text="По будням (Пн-Пт)")],
            [KeyboardButton(text="По выходным")],
            [KeyboardButton(text="Назад")]
        ], resize_keyboard=True)
        await message.answer("Выбери дни для напоминания:", reply_markup=kb)
        await state.set_state(WizardForm.rem_days)
    except ValueError:
        await message.answer("Введи целое число больше нуля.")

@dp.message(WizardForm.rem_days)
async def wiz_rem_days(message: types.Message, state: FSMContext):
    days_map = {
        "Каждый день": '{"type": "daily"}',
        "По будням (Пн-Пт)": '{"type": "weekdays", "days": [0,1,2,3,4]}',
        "По выходным": '{"type": "weekdays", "days": [5,6]}'
    }
    if message.text not in days_map:
        await message.answer("Выбери из кнопок 👇")
        return
    data = await state.get_data()
    habit_id = data.get('rem_habit_id')
    if not habit_id:
        await state.clear()
        return await message.answer("Ошибка. Начни заново.", reply_markup=get_main_kb())
    tz = await get_user_tz(message.from_user.id) or DEFAULT_TZ
    if 'rem_times' in data:
        for t in data['rem_times']:
            await add_reminder(message.from_user.id, habit_id, t, days_map[message.text], tz)
    elif 'rem_start' in data and 'rem_end' in data and 'rem_step' in data:
        # валидация перехода через полночь
        start_h, start_m = map(int, data['rem_start'].split(':'))
        end_h, end_m = map(int, data['rem_end'].split(':'))
        if end_h * 60 + end_m <= start_h * 60 + start_m:
            await state.clear()
            return await message.answer(
                "❌ Время окончания должно быть больше времени начала (без перехода через полночь).",
                reply_markup=get_main_kb()
            )
        interval_json = json.dumps({
            "type": "range_interval",
            "start": data['rem_start'],
            "end": data['rem_end'],
            "step": data['rem_step'],
            "days_json": json.loads(days_map[message.text])
        })
        await add_reminder(message.from_user.id, habit_id, "00:00", interval_json, tz)
    await load_scheduler()
    await state.clear()
    await message.answer("✅ Напоминание создано!", reply_markup=get_main_kb())

# ================= ОТМЕТКА =================
@dp.message(F.text == "✅ Отметить")
async def track_menu(message: types.Message, state: FSMContext):
    habits = await get_habits(message.from_user.id)
    if not habits:
        return await message.answer("Нет привычек. Добавь сначала.", reply_markup=get_main_kb())
    buttons = [[KeyboardButton(text=h[1])] for h in habits]
    buttons.append([KeyboardButton(text="Назад")])
    await message.answer("Что выполняем?", reply_markup=ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True))
    await state.set_state(TrackForm.waiting_habit)

@dp.message(TrackForm.waiting_habit)
async def track_habit_chosen(message: types.Message, state: FSMContext):
    if message.text == "Назад":
        return await back_handler(message, state)
    habit = await get_habit_by_name(message.from_user.id, message.text)
    if not habit:
        return await message.answer("Выбери из списка.")
    tz = await get_user_tz(message.from_user.id) or DEFAULT_TZ
    if habit[2] == "binary":
        await add_completion(habit[0], 1, tz)
        await state.clear()
        await message.answer(f"✅ «{habit[1]}» выполнено!", reply_markup=get_main_kb())
    else:
        today = await get_today_progress(habit[0], tz)
        await state.update_data(habit_id=habit[0], habit_name=habit[1], target=habit[3], unit=habit[4], tz=tz)
        buttons = [
            [KeyboardButton(text="+1"), KeyboardButton(text="+2"), KeyboardButton(text="+5")],
            [KeyboardButton(text="+10"), KeyboardButton(text="Свое значение")],
            [KeyboardButton(text="Назад")]
        ]
        await message.answer(
            f"Сколько добавить к «{habit[1]}»?\nТекущий прогресс: {today}/{habit[3]} {habit[4]}\nВыбери кнопку или введи число:",
            reply_markup=ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)
        )
        await state.set_state(TrackForm.waiting_amount)

@dp.message(TrackForm.waiting_amount)
async def track_amount(message: types.Message, state: FSMContext):
    if message.text == "Назад":
        return await back_handler(message, state)
    data = await state.get_data()
    if message.text == "Свое значение":
        await message.answer("Введи число:", reply_markup=types.ReplyKeyboardRemove())
        # остаёмся в waiting_amount, но пользователь введёт число — его поймает этот же хендлер
        return
    try:
        if message.text.startswith("+"):
            val = float(message.text[1:].replace(",", "."))
        else:
            val = float(message.text.replace(",", "."))
        if val <= 0:
            raise ValueError
        tz = data.get('tz', DEFAULT_TZ)
        await add_completion(data['habit_id'], val, tz)
        today = await get_today_progress(data['habit_id'], tz)
        await state.clear()
        status = "🎉 Цель достигнута!" if today >= data['target'] else "💪 Продолжай!"
        await message.answer(
            f"✅ Добавлено {val} {data['unit']}.\nСегодня: {today}/{data['target']} {data['unit']}. {status}",
            reply_markup=get_main_kb()
        )
    except ValueError:
        await message.answer("Пожалуйста, введи число (например, 1.5):")

# ================= УДАЛЕНИЕ ПРИВЫЧКИ =================
@dp.message(F.text == "🗑 Удалить привычку")
async def del_habit_menu(message: types.Message, state: FSMContext):
    habits = await get_habits(message.from_user.id)
    if not habits:
        return await message.answer("Нет привычек.", reply_markup=get_main_kb())
    buttons = [[KeyboardButton(text=f"❌ {h[1]}")] for h in habits]
    buttons.append([KeyboardButton(text="Назад")])
    await message.answer("Выбери привычку для удаления:", reply_markup=ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True))
    await state.set_state(DeleteHabitForm.waiting_habit)

@dp.message(DeleteHabitForm.waiting_habit)
async def del_habit_exec(message: types.Message, state: FSMContext):
    if message.text == "Назад":
        return await back_handler(message, state)
    name = message.text.replace("❌ ", "")
    habit = await get_habit_by_name(message.from_user.id, name)
    if habit:
        await delete_habit(habit[0])
        await load_scheduler()
        await state.clear()
        await message.answer(f"🗑 Привычка «{name}» и все её напоминания удалены.", reply_markup=get_main_kb())
    else:
        await message.answer("Выбери из списка.")

# ================= УДАЛЕНИЕ НАПОМИНАНИЯ =================
@dp.message(F.text == "🗑 Удалить напоминание")
async def del_reminder_menu(message: types.Message, state: FSMContext):
    reminders = await get_user_reminders_with_habits(message.from_user.id)
    if not reminders:
        return await message.answer("Нет напоминаний для удаления.", reply_markup=get_main_kb())
    buttons = []
    for i, r in enumerate(reminders):
        buttons.append([KeyboardButton(text=f"❌ {i+1}. {r[1]} ({r[2]})")])
    buttons.append([KeyboardButton(text="Назад")])
    await state.update_data(reminders_list=reminders)
    await message.answer("Выбери напоминание для удаления:", reply_markup=ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True))
    await state.set_state(ManageReminders.waiting_delete)

@dp.message(ManageReminders.waiting_delete)
async def del_reminder_exec(message: types.Message, state: FSMContext):
    if message.text == "Назад":
        return await back_handler(message, state)
    try:
        parts = message.text.split(".")
        idx = int(parts[0].replace("❌ ", "")) - 1
        data = await state.get_data()
        reminders = data.get('reminders_list', [])
        if 0 <= idx < len(reminders):
            rem_id = reminders[idx][0]
            await delete_reminder(rem_id)
            await load_scheduler()
            await state.clear()
            await message.answer("🗑 Напоминание удалено.", reply_markup=get_main_kb())
        else:
            await message.answer("Неверный номер.")
    except (ValueError, IndexError, KeyError):
        await message.answer("Выбери напоминание из списка.")

# ================= СТАТИСТИКА =================
@dp.message(F.text == "📊 Статистика")
async def stats_menu(message: types.Message, state: FSMContext):
    await state.clear()
    habits = await get_habits(message.from_user.id)
    if not habits:
        return await message.answer("У тебя пока нет привычек. Добавь хотя бы одну!", reply_markup=get_main_kb())

    tz = await get_user_tz(message.from_user.id) or DEFAULT_TZ
    text = "📊 **Твоя статистика**\n\n"
    for h in habits:
        streak, record, completed, missed = await get_habit_stats(h[0], tz)
        text += f"🔥 **{h[1]}**\n"
        text += f"├ 🔥 Серия: **{streak}** дней (рекорд: {record})\n"
        text += f"├ ✅ Выполнено: **{completed}** дней\n"
        text += f"└ ❌ Пропущено: **{missed}** дней\n\n"
    text += "*Статистика считается с момента создания привычки.*"
    await message.answer(text, reply_markup=get_stats_kb(), parse_mode="Markdown")

@dp.message(F.text == "🗂 Общая сводка")
async def total_stats(message: types.Message, state: FSMContext):
    stats = await get_total_stats(message.from_user.id)
    if not stats:
        return await message.answer("Нет данных.", reply_markup=get_stats_kb())
    text = "🗂 **Общая сводка**\n\n"
    for name, total, target, unit in stats:
        total = total or 0
        if target > 1:
            text += f"• {name}: **{total}** {unit}\n"
        else:
            text += f"• {name}: **{total}** раз(а)\n"
    await message.answer(text, parse_mode="Markdown", reply_markup=get_stats_kb())

@dp.message(F.text == "📈 Графики")
async def graphs_menu(message: types.Message, state: FSMContext):
    habits = await get_habits(message.from_user.id)
    if not habits:
        return await message.answer("Нет привычек.", reply_markup=get_main_kb())
    await message.answer("Выбери привычку для графика:", reply_markup=get_graphs_kb(habits))
    await state.set_state(GraphForm.week_view)

@dp.message(GraphForm.week_view)
async def graph_chosen(message: types.Message, state: FSMContext):
    if message.text == "Назад":
        await state.clear()
        return await stats_menu(message, state)

    name = message.text.replace("📊 ", "").strip()
    habit = await get_habit_by_name(message.from_user.id, name)
    if not habit:
        return await message.answer("Выбери привычку из списка.")

    if habit[2] == "binary":
        await state.clear()
        await send_heatmap(message, habit)
    else:
        await state.update_data(graph_habit_id=habit[0], graph_week_offset=0)
        await send_week_bar(message, habit, week_offset=0)

async def send_week_bar(message: types.Message, habit, week_offset: int):
    today = date.today()
    start_of_week = today - timedelta(days=today.weekday()) - timedelta(weeks=week_offset)
    end_of_week = start_of_week + timedelta(days=6)

    week_data = await get_week_data(habit[0], start_of_week)

    days = [start_of_week + timedelta(days=i) for i in range(7)]
    labels = [d.strftime("%d.%m") for d in days]
    values = [week_data.get(d.isoformat(), 0) for d in days]

    plt.figure(figsize=(7, 4))
    bars = plt.bar(labels, values, color='#4CAF50')
    plt.title(f"{habit[1]}\n{start_of_week.strftime('%d.%m')} – {end_of_week.strftime('%d.%m.%Y')}", fontsize=11)
    plt.ylabel(f"Кол-во ({habit[4] or 'раз'})")
    plt.grid(axis='y', alpha=0.3)
    for bar, val in zip(bars, values):
        if val > 0:
            plt.text(bar.get_x() + bar.get_width()/2, bar.get_height(), f'{val:g}', ha='center', va='bottom', fontsize=9)
    plt.tight_layout()

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=100)
    buf.seek(0)
    plt.close()

    caption = f"📈 **{habit[1]}**\nНеделя: {start_of_week.strftime('%d.%m')} – {end_of_week.strftime('%d.%m.%Y')}"
    await message.answer_photo(
        BufferedInputFile(buf.read(), filename="week.png"),
        caption=caption,
        reply_markup=get_week_nav_kb(week_offset),
        parse_mode="Markdown"
    )

async def send_heatmap(message: types.Message, habit):
    today = date.today()
    year, month = today.year, today.month
    days_in_month = calendar.monthrange(year, month)[1]
    first_weekday = date(year, month, 1).weekday()

    completed = await get_month_completed_dates(habit[0], year, month)

    weeks = (days_in_month + first_weekday - 1) // 7 + 1
    matrix = np.full((7, weeks), np.nan)
    for day in range(1, days_in_month + 1):
        d = date(year, month, day)
        weekday = d.weekday()
        week = (day + first_weekday - 1) // 7
        matrix[weekday][week] = 1 if d in completed else 0

    fig, ax = plt.subplots(figsize=(8, 3))
    cmap = plt.cm.Greens.copy()
    cmap.set_bad('#f0f0f0')
    ax.imshow(matrix, cmap=cmap, aspect='auto', vmin=0, vmax=1)
    ax.set_yticks(np.arange(7))
    ax.set_yticklabels(['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'])
    ax.set_xticks(np.arange(weeks))
    ax.set_xticklabels([f"Нед {i+1}" for i in range(weeks)])
    ax.set_title(f"{habit[1]} — {calendar.month_name[month]} {year}", fontsize=11)
    ax.set_xticks(np.arange(-.5, weeks, 1), minor=True)
    ax.set_yticks(np.arange(-.5, 7, 1), minor=True)
    ax.grid(which="minor", color="white", linestyle='-', linewidth=2)
    ax.tick_params(which="minor", length=0)
    plt.tight_layout()

    buf = io.BytesIO()
    plt.savefig(buf, format='png', dpi=100)
    buf.seek(0)
    plt.close()

    await message.answer_photo(
        BufferedInputFile(buf.read(), filename="heatmap.png"),
        caption=f"🗓 **{habit[1]}** — {calendar.month_name[month]} {year}\n🟩 выполнено, ⬜ пропущено",
        parse_mode="Markdown",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="Назад")]], resize_keyboard=True)
    )

@dp.message(F.text == "⬅️ Прошлая неделя")
async def week_prev(message: types.Message, state: FSMContext):
    data = await state.get_data()
    habit_id = data.get('graph_habit_id')
    offset = data.get('graph_week_offset', 0) + 1
    if not habit_id:
        return await message.answer("Ошибка. Начни заново.")
    habit = await get_habit(habit_id)
    await state.update_data(graph_week_offset=offset)
    await send_week_bar(message, habit, week_offset=offset)

@dp.message(F.text == "Следующая неделя ➡️")
async def week_next(message: types.Message, state: FSMContext):
    data = await state.get_data()
    habit_id = data.get('graph_habit_id')
    offset = max(0, data.get('graph_week_offset', 0) - 1)
    if not habit_id:
        return await message.answer("Ошибка. Начни заново.")
    habit = await get_habit(habit_id)
    await state.update_data(graph_week_offset=offset)
    await send_week_bar(message, habit, week_offset=offset)

# ================= НАСТРОЙКИ =================
@dp.message(F.text == "⚙️ Настройки")
async def settings_menu(message: types.Message, state: FSMContext):
    tz = await get_user_tz(message.from_user.id)
    kb = ReplyKeyboardMarkup(keyboard=[
        [KeyboardButton(text="Изменить часовой пояс")],
        [KeyboardButton(text="Назад")]
    ], resize_keyboard=True)
    await message.answer(f"⚙️ Настройки\nТвой часовой пояс: {tz}", reply_markup=kb)

@dp.message(F.text == "Изменить часовой пояс")
async def tz_start(message: types.Message, state: FSMContext):
    await message.answer(
        "Введи новый город (например, `Москва`) **ИЛИ** просто напиши текущее время (например, `14:30`):",
        reply_markup=types.ReplyKeyboardRemove()
    )
    await state.set_state(SettingsForm.waiting_tz)

# ================= ПЛАНИРОВЩИК =================
async def send_reminder(user_id, habit_id, habit_name, is_repeat=False):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Отметить", callback_data=f"rem_done_{habit_id}")],
        [InlineKeyboardButton(text="⏰ Напомнить через 10 мин", callback_data=f"rem_snooze_{user_id}_{habit_id}")]
    ])
    prefix = "Напоминание (повтор): " if is_repeat else "Напоминание: "
    try:
        await bot.send_message(user_id, f"🔔 {prefix}Пора выполнить «{habit_name}»!", reply_markup=kb)
    except Exception as e:
        log.warning(f"send_reminder failed for user {user_id}: {e}")

@dp.callback_query(F.data.startswith("rem_done_"))
async def rem_done_handler(callback: CallbackQuery, state: FSMContext):
    habit_id = int(callback.data.split("_")[2])
    habit = await get_habit(habit_id)
    if not habit:
        return await callback.answer("Привычка удалена", show_alert=True)
    tz = await get_user_tz(callback.from_user.id) or DEFAULT_TZ
    if habit[2] == "quantitative":
        today = await get_today_progress(habit_id, tz)
        await state.update_data(habit_id=habit[0], habit_name=habit[1], target=habit[3], unit=habit[4], tz=tz)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="+1", callback_data=f"rem_qty_{habit_id}_1"),
             InlineKeyboardButton(text="+2", callback_data=f"rem_qty_{habit_id}_2"),
             InlineKeyboardButton(text="+5", callback_data=f"rem_qty_{habit_id}_5")],
            [InlineKeyboardButton(text="+10", callback_data=f"rem_qty_{habit_id}_10"),
             InlineKeyboardButton(text="Свое", callback_data=f"rem_custom_{habit_id}")]
        ])
        await callback.message.edit_text(
            f"Сколько добавить к «{habit[1]}»?\nТекущий прогресс: {today}/{habit[3]} {habit[4]}",
            reply_markup=kb
        )
    else:
        await add_completion(habit_id, 1, tz)
        await callback.message.edit_text(f"✅ «{habit[1]}» выполнено! Молодец 💪")
    await callback.answer()

@dp.callback_query(F.data.startswith("rem_qty_"))
async def rem_qty_handler(callback: CallbackQuery):
    _, _, habit_id, val = callback.data.split("_")
    habit_id, val = int(habit_id), float(val)
    habit = await get_habit(habit_id)
    if not habit:
        return await callback.answer("Привычка удалена", show_alert=True)
    tz = await get_user_tz(callback.from_user.id) or DEFAULT_TZ
    await add_completion(habit_id, val, tz)
    today = await get_today_progress(habit_id, tz)
    status = "🎉 Цель достигнута!" if today >= habit[3] else "💪 Продолжай!"
    await callback.message.edit_text(
        f"✅ Добавлено {val} {habit[4]}.\nСегодня: {today}/{habit[3]} {habit[4]}. {status}"
    )
    await callback.answer()

@dp.callback_query(F.data.startswith("rem_custom_"))
async def rem_custom_handler(callback: CallbackQuery, state: FSMContext):
    habit_id = int(callback.data.split("_")[2])
    habit = await get_habit(habit_id)
    if not habit:
        return await callback.answer("Привычка удалена", show_alert=True)
    await state.update_data(
        rem_custom_habit_id=habit_id, habit_name=habit[1],
        target=habit[3], unit=habit[4],
        tz=await get_user_tz(callback.from_user.id) or DEFAULT_TZ
    )
    await state.set_state(TrackForm.waiting_custom_qty)
    await callback.message.edit_text("Введи количество числом в чат:")
    await callback.answer()

@dp.message(TrackForm.waiting_custom_qty)
async def handle_custom_qty(message: types.Message, state: FSMContext):
    data = await state.get_data()
    habit_id = data.get('rem_custom_habit_id')
    if not habit_id:
        await state.clear()
        return await message.answer("Ошибка. Начни заново.", reply_markup=get_main_kb())
    try:
        val = float(message.text.replace(",", "."))
        if val <= 0:
            raise ValueError
    except ValueError:
        return await message.answer("Ошибка. Введи число (например, 1.5):")
    habit = await get_habit(habit_id)
    if not habit:
        await state.clear()
        return await message.answer("Привычка удалена.", reply_markup=get_main_kb())
    tz = data.get('tz', DEFAULT_TZ)
    await add_completion(habit_id, val, tz)
    today = await get_today_progress(habit_id, tz)
    await state.clear()
    await message.answer(
        f"✅ Добавлено {val} {habit[4]}.\nСегодня: {today}/{habit[3]} {habit[4]}.",
        reply_markup=get_main_kb()
    )

@dp.callback_query(F.data.startswith("rem_snooze_"))
async def rem_snooze(callback: CallbackQuery):
    _, _, user_id, habit_id = callback.data.split("_")
    user_id, habit_id = int(user_id), int(habit_id)
    await callback.message.edit_text("Ок, напомню через 10 минут.")
    tz = pytz.timezone(await get_user_tz(user_id) or DEFAULT_TZ)
    run_date = datetime.now(tz) + timedelta(minutes=10)
    habit = await get_habit(habit_id)
    if habit:
        scheduler.add_job(
            send_reminder, 'date', run_date=run_date,
            args=[user_id, habit_id, habit[1], True],
            id=f"snooze_{user_id}_{habit_id}",
            replace_existing=True
        )
    await callback.answer()

async def load_scheduler():
    scheduler.remove_all_jobs()
    reminders = await get_active_reminders()
    for r in reminders:
        rem_id, user_id, habit_id, time_str, days_json, tz_str = r
        habits = await get_habits(user_id)
        h_name = next((h[1] for h in habits if h[0] == habit_id), "Привычка")
        try:
            tz = pytz.timezone(tz_str) if tz_str else pytz.timezone(DEFAULT_TZ)
        except Exception:
            tz = pytz.timezone(DEFAULT_TZ)
        try:
            days_data = json.loads(days_json)
        except json.JSONDecodeError:
            continue
        if days_data.get("type") == "range_interval":
            start_str = days_data.get("start", "08:00")
            end_str = days_data.get("end", "22:00")
            step = days_data.get("step", 60)
            inner_days = days_data.get("days_json", {"type": "daily"})
            start_h, start_m = map(int, start_str.split(':'))
            end_h, end_m = map(int, end_str.split(':'))
            day_of_week = None
            if inner_days.get("type") == "weekdays":
                day_of_week = ",".join(str(d) for d in inner_days["days"])
            current_h, current_m = start_h, start_m
            while (current_h < end_h) or (current_h == end_h and current_m <= end_m):
                scheduler.add_job(
                    send_reminder, 'cron',
                    hour=current_h, minute=current_m,
                    day_of_week=day_of_week, timezone=tz,
                    args=[user_id, habit_id, h_name, False]
                )
                current_m += step
                while current_m >= 60:
                    current_m -= 60
                    current_h += 1
        elif days_data.get("type") == "daily" or days_data.get("type") == "weekdays":
            hour, minute = map(int, time_str.split(':'))
            day_of_week = None
            if days_data.get("type") == "weekdays":
                day_of_week = ",".join(str(d) for d in days_data["days"])
            scheduler.add_job(
                send_reminder, 'cron',
                hour=hour, minute=minute,
                day_of_week=day_of_week, timezone=tz,
                args=[user_id, habit_id, h_name, False]
            )

async def main():
    await init_db()
    await load_scheduler()
    scheduler.start()
    await dp.start_polling(bot)

if __name__ == "__main__":
    Thread(target=run_flask, daemon=True).start()
    asyncio.run(main())