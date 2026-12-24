"""Re Todo: данные и логика (SQLite), без окон."""

import json
import os
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path


from gi.repository import GLib  # noqa: E402

APP_ID = "io.redeck.ReTodo"
DB_PATH = Path(os.environ.get("RETODO_DB") or Path(GLib.get_user_data_dir()) / "re-todo" / "re_todo.db")

WD = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
MONTHS = ["Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август",
          "Сентябрь", "Октябрь", "Ноябрь", "Декабрь"]
MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
              "сентября", "октября", "ноября", "декабря"]

DEFAULT_SETTINGS = {
    "startTimeOfDay": "00:00",       # «день» начинается в это время (для ночных сов)
    "preserveOrderByTime": False,    # задачи со временем идут по возрастанию времени
    "showMoreByDefault": False,      # в форме сразу показывать все поля
    "askBeforeDelete": True,
    "newTodosGoFirst": False,        # новые задачи ставить первыми
    "showTodayOnAddTodo": True,      # в новой задаче по умолчанию сегодня
    "duplicateTagInBreakdown": False,  # при разбиении копировать теги
    "theme": "dark",                 # dark / light
    "firstDayOfWeek": 1,             # 1 = понедельник, 0 = воскресенье
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS todos(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL,
  completed INTEGER NOT NULL DEFAULT 0,
  completed_on TEXT,
  frog INTEGER NOT NULL DEFAULT 0,
  time TEXT,
  month_and_year TEXT NOT NULL,
  date TEXT,
  ord INTEGER NOT NULL DEFAULT 0,
  skipped INTEGER NOT NULL DEFAULT 0,
  repetitive INTEGER NOT NULL DEFAULT 0,
  frog_fails INTEGER NOT NULL DEFAULT 0,
  deleted INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS tags(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tag TEXT UNIQUE NOT NULL,
  color TEXT,
  epic INTEGER NOT NULL DEFAULT 0,
  epic_goal INTEGER NOT NULL DEFAULT 0,
  epic_points INTEGER NOT NULL DEFAULT 0,
  epic_completed INTEGER NOT NULL DEFAULT 0,
  uses INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""

TAG_RE = re.compile(r"(?<![\w@/#])#(\w+)")
TOKEN_RE = re.compile(r"(?P<url>(?:https?://|www\.)[^\s<>\"]+)|(?<![\w@/#])(?P<tag>#\w+)")
esc = GLib.markup_escape_text


def mins(t):
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", t or "")
    return int(m[1]) * 60 + int(m[2]) if m else None


def tags_in(text):
    seen = []
    for t in TAG_RE.findall(text or ""):
        if t not in seen:
            seen.append(t)
    return seen


def shorten(url):
    u = re.sub(r"^https?://", "", url).rstrip("/")
    host, _, rest = u.partition("/")
    return host + ("/..." if rest else "")


def title_for_key(key, today):
    if len(key) == 10:
        d = date.fromisoformat(key)
        s = f"{WD[d.weekday()]}, {d.day} {MONTHS_GEN[d.month - 1]} {d.year}"
        diff = (d - date.fromisoformat(today)).days
        extra = {0: " · сегодня", 1: " · завтра", -1: " · вчера"}.get(diff, "")
        return s + extra
    y, m = key.split("-")
    return f"{MONTHS[int(m) - 1]} {y}"


# ───────────────────────────── данные и логика ─────────────────────────────

class Store:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.settings = dict(DEFAULT_SETTINGS)
        for r in self.db.execute("SELECT key, value FROM settings"):
            try:
                self.settings[r["key"]] = json.loads(r["value"])
            except ValueError:
                pass

    # настройки
    def s(self, key):
        return self.settings.get(key, DEFAULT_SETTINGS.get(key))

    def set(self, key, value):
        self.settings[key] = value
        self.db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", (key, json.dumps(value)))
        self.db.commit()

    # дни
    def today(self):
        n = datetime.now()
        if n.hour * 60 + n.minute < (mins(self.s("startTimeOfDay")) or 0):
            n -= timedelta(days=1)
        return n.strftime("%Y-%m-%d")

    @staticmethod
    def key(t):
        return f"{t['month_and_year']}-{t['date']}" if t["date"] else t["month_and_year"]

    def is_overdue(self, month, day):
        today = self.today()
        # месячная задача без дня просрочена уже в текущем месяце: её надо разложить по дням
        return (f"{month}-{day}" < today) if day else (month <= today[:7])

    def overdue_count(self):
        return sum(1 for t in self.live() if not t["completed"] and self.is_overdue(t["month_and_year"], t["date"]))

    # выборки
    def live(self):
        return self.db.execute("SELECT * FROM todos WHERE deleted=0").fetchall()

    def get(self, tid):
        return self.db.execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone()

    @staticmethod
    def _in_day(t, key):
        if t["month_and_year"] != key[:7]:
            return False
        return t["date"] == key[8:] if len(key) == 10 else not t["date"]

    def day_todos(self, key, completed=None):
        rows = [t for t in self.live() if self._in_day(t, key)
                and (completed is None or bool(t["completed"]) == completed)]
        return sorted(rows, key=lambda t: t["ord"])

    def for_day(self, key, completed):
        return sorted(self.day_todos(key, completed), key=lambda t: (-t["frog"], t["ord"]))

    def can_skip(self, t):
        return not t["frog"] and not t["time"] and len(self.day_todos(self.key(t), bool(t["completed"]))) > 1

    def has_frog_today(self):
        return any(t["frog"] for t in self.for_day(self.today(), False))

    # порядок
    def normalize(self, keys, top=(), bottom=()):
        for key in set(keys):
            for completed in (True, False):
                rank = lambda t: 0 if t["id"] in top else (2 if t["id"] in bottom else 1)  # noqa: E731
                items = sorted(self.day_todos(key, completed), key=lambda t: (rank(t), t["ord"]))
                if not completed and self.s("preserveOrderByTime"):
                    slots = [i for i, t in enumerate(items) if mins(t["time"]) is not None]
                    timed = sorted((items[i] for i in slots), key=lambda t: mins(t["time"]))
                    for i, t in zip(slots, timed):
                        items[i] = t
                for i, t in enumerate(items):
                    if t["ord"] != i:
                        self.db.execute("UPDATE todos SET ord=? WHERE id=?", (i, t["id"]))
        self.db.commit()

    # создание и изменение
    def add(self, text, frog=False, time=None, month=None, day=None, repetitive=False, go_first=False):
        month = month or self.today()[:7]
        cur = self.db.execute(
            "INSERT INTO todos(text, frog, time, month_and_year, date, repetitive, ord) VALUES(?,?,?,?,?,?,?)",
            (text, int(frog), time, month, day, int(repetitive), 0))
        tid = cur.lastrowid
        self.db.commit()
        key = f"{month}-{day}" if day else month
        self.normalize([key], top=[tid] if go_first else (), bottom=[] if go_first else [tid])
        self.ensure_tags(text, bump=True)
        return tid

    def update(self, tid, **fields):
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE todos SET {sets} WHERE id=?", (*fields.values(), tid))
        self.db.commit()

    def delete(self, t):
        self.update(t["id"], deleted=1)
        self.normalize([self.key(t)])

    def complete(self, t):
        self.epic_progress(t["text"])
        self.update(t["id"], completed=1, completed_on=self.today())
        self.normalize([self.key(t)])

    def uncomplete(self, t):
        self.update(t["id"], completed=0, completed_on=None)
        self.normalize([self.key(t)], bottom=[t["id"]])

    def skip(self, t):
        """Пропустить: задача уходит вниз, на её место встаёт следующая непропущенная."""
        key = self.key(t)
        lst = self.day_todos(key, bool(t["completed"]))
        i = next(i for i, x in enumerate(lst) if x["id"] == t["id"])
        j = next((j for j in range(i + 1, len(lst)) if not lst[j]["skipped"]), None)
        if j is not None:
            self.update(lst[j]["id"], ord=lst[i]["ord"])
            self.update(t["id"], ord=lst[j]["ord"], skipped=1)
        else:
            for k, x in enumerate(lst):
                if k > i:
                    self.update(x["id"], ord=x["ord"] - 1)
            self.update(t["id"], ord=len(lst) - 1, skipped=1)
        self.normalize([key])

    def move_to_today(self, t):
        today = self.today()
        self.update(t["id"], date=today[8:], month_and_year=today[:7])
        self.normalize([self.key(t), today], bottom=[t["id"]])

    def redistribute(self, t, month, day):
        """Как перетаскивание в планировании Todorant: в прошлое нельзя, после трёх перераспределений тоже.
        Перенос просроченной задачи на день даёт +1 к счётчику, на втором она становится лягушкой."""
        if t["frog_fails"] >= 3 or self.is_overdue(month, day):
            return False
        fields = {"month_and_year": month, "date": day}
        if not t["completed"] and t["date"] and self.is_overdue(t["month_and_year"], t["date"]):
            fields["frog_fails"] = t["frog_fails"] + 1
            if t["frog_fails"] >= 1:
                fields["frog"] = 1
        old_key = self.key(t)
        self.update(t["id"], **fields)
        self.normalize([old_key, f"{month}-{day}" if day else month], bottom=[t["id"]])
        return True

    def move_in_day(self, t, delta):
        lst = self.for_day(self.key(t), bool(t["completed"]))
        i = next(i for i, x in enumerate(lst) if x["id"] == t["id"])
        j = i + delta
        if 0 <= j < len(lst):
            a, b = lst[i], lst[j]
            self.update(a["id"], ord=b["ord"])
            self.update(b["id"], ord=a["ord"])
            self.normalize([self.key(t)])

    # теги и эпики
    def ensure_tags(self, text, bump=False):
        for tag in tags_in(text):
            self.db.execute("INSERT OR IGNORE INTO tags(tag) VALUES(?)", (tag,))
            if bump:
                self.db.execute("UPDATE tags SET uses = uses + 1 WHERE tag=?", (tag,))
        self.db.commit()

    def tags(self):
        return self.db.execute("SELECT * FROM tags ORDER BY epic DESC, uses DESC, tag").fetchall()

    def tag_colors(self):
        return {r["tag"]: r["color"] for r in self.tags() if r["color"]}

    def epic_progress(self, text):
        used = set(tags_in(text))
        for r in self.db.execute("SELECT * FROM tags WHERE epic=1"):
            if r["tag"] in used and r["epic_goal"] > 0 and r["epic_points"] < r["epic_goal"]:
                self.db.execute("UPDATE tags SET epic_points = epic_points + 1 WHERE id=?", (r["id"],))
        self.db.commit()

    def rename_tag(self, old, new):
        if self.db.execute("SELECT 1 FROM tags WHERE tag=?", (new,)).fetchone():
            return False
        pat = re.compile(rf"(^|\s)#{re.escape(old)}(?=\s|$)")
        for t in self.live():
            if pat.search(t["text"]):
                self.update(t["id"], text=pat.sub(rf"\1#{new}", t["text"]))
        self.db.execute("UPDATE tags SET tag=? WHERE tag=?", (new, old))
        self.db.commit()
        return True

    # отчёт
    def report(self, tag="", start=None):
        done, frogs = {}, {}
        needle = f"#{tag.lower().lstrip('#')}" if tag else ""
        for t in self.live():
            d = t["completed_on"]
            if not t["completed"] or not d or (start and d < start):
                continue
            if needle and needle not in t["text"].lower():
                continue
            done[d] = done.get(d, 0) + 1
            if t["frog"]:
                frogs[d] = frogs.get(d, 0) + 1
        return done, frogs

    # резервные копии
    def export_json(self, path):
        data = {
            "app": "re-todo", "version": 1,
            "todos": [dict(r) for r in self.db.execute("SELECT * FROM todos")],
            "tags": [dict(r) for r in self.db.execute("SELECT * FROM tags")],
            "settings": self.settings,
        }
        Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def import_json(self, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data.get("app") != "re-todo":
            raise ValueError("Это не резервная копия Re Todo")
        self.db.execute("DELETE FROM todos")
        self.db.execute("DELETE FROM tags")
        for table in ("todos", "tags"):
            for row in data.get(table, []):
                cols = ", ".join(row)
                self.db.execute(f"INSERT INTO {table}({cols}) VALUES({', '.join('?' * len(row))})", tuple(row.values()))
        self.db.commit()
        for k, v in data.get("settings", {}).items():
            self.set(k, v)
