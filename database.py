import aiosqlite
import json
from datetime import datetime, date, timedelta

DB_PATH = "habit_bot.db"

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA foreign_keys = ON")
        await db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            timezone TEXT DEFAULT 'Europe/Moscow',
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS habits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            name TEXT,
            type TEXT DEFAULT 'binary',
            target_value REAL DEFAULT 1,
            unit TEXT DEFAULT '',
            schedule_json TEXT,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS completions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            habit_id INTEGER REFERENCES habits(id) ON DELETE CASCADE,
            date TEXT,
            value REAL DEFAULT 1,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            habit_id INTEGER REFERENCES habits(id) ON DELETE CASCADE,
            time TEXT,
            days_json TEXT,
            timezone TEXT,
            active INTEGER DEFAULT 1
        );
        """)
        await db.commit()

async def get_user_tz(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT timezone FROM users WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            return row[0] if row else None

async def set_user_tz(user_id, tz):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO users (user_id, timezone, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET timezone = excluded.timezone",
            (user_id, tz, datetime.now().isoformat())
        )
        await db.commit()

async def add_habit(user_id, name, htype="binary", target=1, unit=""):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO habits (user_id, name, type, target_value, unit, schedule_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, name, htype, target, unit, '{"type":"daily"}', datetime.now().isoformat())
        )
        await db.commit()
        return cur.lastrowid

async def get_habits(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, name, type, target_value, unit, created_at FROM habits WHERE user_id = ? ORDER BY id",
            (user_id,)
        ) as cur:
            return await cur.fetchall()

async def get_habit(habit_id):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, name, type, target_value, unit, created_at FROM habits WHERE id = ?",
            (habit_id,)
        ) as cur:
            return await cur.fetchone()

async def get_habit_by_name(user_id, name):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, name, type, target_value, unit, created_at FROM habits WHERE user_id = ? AND name = ?",
            (user_id, name)
        ) as cur:
            return await cur.fetchone()

async def delete_habit(habit_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA foreign_keys = ON")
        await db.execute("DELETE FROM habits WHERE id = ?", (habit_id,))
        await db.commit()

async def add_completion(habit_id, value=1, tz_str="UTC"):
    tz = None
    try:
        import pytz
        tz = pytz.timezone(tz_str) if tz_str else pytz.UTC
    except Exception:
        import pytz
        tz = pytz.UTC
    today = datetime.now(tz).date().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO completions (habit_id, date, value, created_at) VALUES (?, ?, ?, ?)",
            (habit_id, today, value, datetime.now(tz).isoformat())
        )
        await db.commit()

async def get_today_progress(habit_id, tz_str="UTC"):
    try:
        import pytz
        tz = pytz.timezone(tz_str) if tz_str else pytz.UTC
    except Exception:
        import pytz
        tz = pytz.UTC
    today = datetime.now(tz).date().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT SUM(value) FROM completions WHERE habit_id = ? AND date = ?",
            (habit_id, today)
        ) as cur:
            row = await cur.fetchone()
            return row[0] or 0

async def get_total_stats(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("""
            SELECT h.name, SUM(c.value), h.target_value, h.unit
            FROM habits h
            LEFT JOIN completions c ON h.id = c.habit_id
            WHERE h.user_id = ?
            GROUP BY h.id
        """, (user_id,)) as cur:
            return await cur.fetchall()

async def get_habit_stats(habit_id, tz_str="UTC"):
    try:
        import pytz
        tz = pytz.timezone(tz_str) if tz_str else pytz.UTC
    except Exception:
        import pytz
        tz = pytz.UTC
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT created_at FROM habits WHERE id = ?", (habit_id,)) as cur:
            row = await cur.fetchone()
            if not row:
                return 0, 0, 0, 0
            created_date = datetime.fromisoformat(row[0]).date()

        async with db.execute(
            "SELECT DISTINCT date FROM completions WHERE habit_id = ? AND value > 0 ORDER BY date",
            (habit_id,)
        ) as cur:
            rows = await cur.fetchall()
            completed_dates = {datetime.fromisoformat(r[0]).date() for r in rows}

        today = datetime.now(tz).date()
        total_days = (today - created_date).days + 1
        completed_days = len(completed_dates)
        missed_days = max(0, total_days - completed_days)

        streak = 0
        check_date = today
        if check_date not in completed_dates:
            check_date -= timedelta(days=1)
        while check_date >= created_date and check_date in completed_dates:
            streak += 1
            check_date -= timedelta(days=1)

        record = 0
        current = 0
        check_date = created_date
        while check_date <= today:
            if check_date in completed_dates:
                current += 1
                record = max(record, current)
            else:
                current = 0
            check_date += timedelta(days=1)

        return streak, record, completed_days, missed_days

async def get_week_data(habit_id, start_date):
    end_date = start_date + timedelta(days=6)
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT date, SUM(value) FROM completions WHERE habit_id = ? AND date BETWEEN ? AND ? GROUP BY date",
            (habit_id, start_date.isoformat(), end_date.isoformat())
        ) as cur:
            rows = await cur.fetchall()
    return {row[0]: row[1] for row in rows}

async def get_month_completed_dates(habit_id, year, month):
    import calendar as cal
    days_in_month = cal.monthrange(year, month)[1]
    start = f"{year}-{month:02d}-01"
    end = f"{year}-{month:02d}-{days_in_month:02d}"
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT DISTINCT date FROM completions WHERE habit_id = ? AND date BETWEEN ? AND ? AND value > 0",
            (habit_id, start, end)
        ) as cur:
            rows = await cur.fetchall()
    return {datetime.fromisoformat(r[0]).date() for r in rows}

async def add_reminder(user_id, habit_id, time_str, days_json, timezone):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO reminders (user_id, habit_id, time, days_json, timezone) VALUES (?, ?, ?, ?, ?)",
            (user_id, habit_id, time_str, days_json, timezone)
        )
        await db.commit()

async def get_active_reminders():
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, user_id, habit_id, time, days_json, timezone FROM reminders WHERE active = 1"
        ) as cur:
            return await cur.fetchall()

async def get_user_reminders_with_habits(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("""
            SELECT r.id, h.name, r.time, r.days_json
            FROM reminders r
            JOIN habits h ON r.habit_id = h.id
            WHERE r.user_id = ?
            ORDER BY r.id
        """, (user_id,)) as cur:
            return await cur.fetchall()

async def delete_reminder(reminder_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))
        await db.commit()