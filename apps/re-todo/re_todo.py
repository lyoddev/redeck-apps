#!/usr/bin/env python3
"""Re Todo: нативный локальный менеджер задач в духе Todorant (GTK3 + SQLite).

Без веба, без сервера, без аккаунта. Всё хранится в одном файле SQLite:
~/.local/share/re-todo/re_todo.db (путь можно сменить переменной RETODO_DB).
"""

import calendar
import json
import math
import os
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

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


# ───────────────────────────── интерфейс ─────────────────────────────
# Дизайн-система Todorant: цвета обеих тем, радиусы, кнопки и пикеры взяты из их стилей.

LIGHT = {
    "bg": "#fcfcfe", "surface": "#ffffff", "raised": "#ffffff", "text": "#060606", "muted": "#808080",
    "disabled": "#80808073", "divider": "#e3e4e6", "border": "#d7d8d9", "hover": "#0000000a",
    "pill": "#ff641a17", "segment": "#eeeef0", "segment_on": "#6e7185", "accent": "#ff641a",
    "accent_hover": "#ff7a3a", "blue": "#3366ff", "green": "#4bb34b", "red": "#e64646", "link": "#1e88e5",
    "grad_a": "#1148b9", "grad_b": "#5c9bff", "shadow": "#00000024",
}
DARK = {
    "bg": "#000000", "surface": "#141414", "raised": "#1c1c1e", "text": "#f9f9f9", "muted": "#8e8e93",
    "disabled": "#8e8e9373", "divider": "#eaedf121", "border": "#f3f3f640", "hover": "#ffffff0f",
    "pill": "#ff641a24", "segment": "#2f2f33", "segment_on": "#68686d", "accent": "#ff641a",
    "accent_hover": "#ff7a3a", "blue": "#3366ff", "green": "#4bb34b", "red": "#e64646", "link": "#64b5f6",
    "grad_a": "#1148b9", "grad_b": "#5c9bff", "shadow": "#00000099",
}
PAL = dict(DARK)
MONTHS_SHORT = ["Янв", "Фев", "Мар", "Апр", "Май", "Июн", "Июл", "Авг", "Сен", "Окт", "Ноя", "Дек"]


def hex_rgba(h):
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return r, g, b, (int(h[6:8], 16) / 255 if len(h) == 8 else 1.0)


def css_color(h):
    r, g, b, a = hex_rgba(h)
    return f"rgba({round(r * 255)},{round(g * 255)},{round(b * 255)},{a:.3f})"


CSS_TEMPLATE = """
* { font-size: 15px; }
window.background, window.background.dialog, dialog, messagedialog, .app-bg, messagedialog box
  { background-color: @bg@; color: @text@; }
label { color: @text@; }
label.muted { color: @muted@; }
label.accent { color: @accent@; }
label.danger { color: @red@; }
label.page-title { font-size: 26px; font-weight: 700; }
label.group-title { font-size: 13px; font-weight: 700; color: @muted@; }
label.empty { font-size: 18px; color: @muted@; }
label.card-text { font-size: 22px; font-weight: 500; }
label.weekday { font-size: 12px; color: @muted@; }
label.picker-title { font-weight: 600; }
label.picker-value { color: @muted@; }
label.picker-value.set { color: @text@; }
.picker-row.open label.picker-value { color: @accent@; }
label.sheet-head { font-weight: 600; font-size: 16px; }

headerbar { background-color: @surface@; background-image: none; border-bottom: 1px solid @divider@;
  box-shadow: none; color: @text@; min-height: 48px; }
headerbar label { color: @text@; font-weight: 700; }
headerbar .subtitle { font-weight: 400; color: @muted@; }
button.titlebutton { background-color: transparent; background-image: none; border: none; border-radius: 999px;
  padding: 4px; box-shadow: none; }
button.titlebutton:hover { background-color: @hover@; }

stacksidebar { background-color: @surface@; border-right: 1px solid @divider@; }
stacksidebar list { background-color: transparent; }
stacksidebar row { padding: 12px 14px; border-radius: 12px; margin: 3px 8px; }
stacksidebar row label { color: @muted@; font-weight: 600; }
stacksidebar row:hover { background-color: @hover@; }
stacksidebar row:selected { background-color: @pill@; }
stacksidebar row:selected label { color: @accent@; }

button { background-image: none; background-color: transparent; color: @text@; border: none; box-shadow: none;
  text-shadow: none; border-radius: 12px; padding: 8px 14px; min-height: 0; min-width: 0; }
button:hover { background-color: @hover@; }
button.btn { min-height: 44px; padding: 0 18px; }
button.btn label { font-weight: 600; }
button.btn-secondary { background-color: @segment@; }
button.btn-secondary:hover { background-color: @border@; }
button.btn-primary { background-image: linear-gradient(135deg, @grad_a@, @grad_b@); }
button.btn-primary:hover { background-image: linear-gradient(135deg, #1a58d6, #78acff); }
button.btn-primary label, button.btn-success label, button.btn-danger label { color: #ffffff; }
button.btn-success { background-color: @green@; }
button.btn-success:hover { background-color: #5cc45c; }
button.btn-danger { background-color: @red@; }
button.btn-text label { color: @link@; }
button.btn-small { min-height: 34px; padding: 0 12px; }
button.btn-small label { font-size: 14px; }
button.icon-btn { padding: 7px; min-width: 38px; min-height: 38px; border-radius: 999px; }
button.toggle.icon-btn, button.popup.icon-btn, menubutton button { background-image: none; background-color: transparent;
  border: none; box-shadow: none; border-radius: 999px; padding: 7px; min-width: 38px; min-height: 38px; }
button.toggle.icon-btn:hover, button.popup.icon-btn:hover, menubutton button:hover { background-color: @hover@; }
button.toggle.icon-btn:checked, button.popup.icon-btn:checked, menubutton button:checked { background-color: @pill@; }
button.fab { min-width: 60px; min-height: 60px; padding: 0; border-radius: 999px; background-color: @accent@;
  box-shadow: 0 6px 22px @shadow@; }
button.fab:hover { background-color: @accent_hover@; }

entry, searchentry, spinbutton { background-color: @segment@; color: @text@; border: 1px solid transparent;
  border-radius: 12px; min-height: 40px; padding: 0 12px; box-shadow: none; caret-color: @accent@; }
entry:focus, searchentry:focus, spinbutton:focus { border-color: @accent@; }
spinbutton text, spinbutton entry { background-color: transparent; border: none; min-height: 0; padding: 0; }
spinbutton button { border-radius: 8px; min-height: 28px; min-width: 28px; padding: 0; }
textview, textview text { background-color: @segment@; color: @text@; }
scrolledwindow.input { background-color: @segment@; border-radius: 12px; border: 1px solid transparent; }
combobox button, button.combo { background-color: @segment@; border-radius: 12px; min-height: 40px; padding: 0 12px; }
menu, .menu, .popup { background-color: @raised@; color: @text@; border: 1px solid @divider@; border-radius: 12px;
  padding: 4px; }
menuitem { color: @text@; padding: 8px 12px; border-radius: 8px; }
menuitem:hover { background-color: @hover@; }
menuitem label { color: @text@; }
popover.background { background-color: @raised@; border: 1px solid @divider@; border-radius: 14px;
  box-shadow: 0 10px 40px @shadow@; padding: 6px; }
popover.background button { border-radius: 10px; padding: 9px 14px; }
tooltip, tooltip.background { background-color: @raised@; color: @text@; border-radius: 8px;
  border: 1px solid @divider@; }
tooltip label { color: @text@; }

scrolledwindow, viewport { background-color: transparent; }
scrollbar slider { background-color: @border@; border-radius: 999px; min-width: 8px; min-height: 8px; }
scrollbar trough { background-color: transparent; }
separator { background-color: @divider@; }
check, radio { background-color: @segment@; border: 1px solid @border@; border-radius: 6px; min-width: 20px;
  min-height: 20px; }
check:checked, radio:checked { background-color: @accent@; border-color: @accent@; color: #ffffff; }
switch { background-color: @segment@; border: none; border-radius: 999px; min-width: 52px; min-height: 28px; }
switch:checked { background-color: @accent@; }
switch slider { background-color: #ffffff; border: none; border-radius: 999px; min-width: 24px; min-height: 24px;
  margin: 2px; box-shadow: 0 1px 3px @shadow@; }
progressbar trough { background-color: @segment@; border: none; min-height: 10px; border-radius: 999px; }
progressbar progress { background-color: @accent@; border-radius: 999px; min-height: 10px; }
progressbar text { color: @text@; font-size: 11px; }
colorbutton button { padding: 4px; min-width: 36px; }

.banner { background-color: @pill@; border: 1px solid @accent@; border-radius: 12px; padding: 12px 14px; }
.card { background-color: @raised@; border: 1px solid @divider@; border-radius: 18px; padding: 24px;
  box-shadow: 0 10px 40px @shadow@; }
.todo-row { border-bottom: 1px solid @divider@; padding: 8px 4px; }
.picker-row { border-bottom: 1px solid @divider@; }
button.picker-toggle { border-radius: 0; min-height: 48px; padding: 6px 12px; }
button.picker-day { border-radius: 999px; min-width: 38px; min-height: 38px; padding: 0; }
button.picker-month, button.picker-hour, button.picker-min { border-radius: 10px; min-height: 38px;
  padding: 0 4px; }
button.picker-day label, button.picker-month label, button.picker-hour label, button.picker-min label
  { font-weight: 500; }
button.picker-day:disabled label, button.picker-month:disabled label, button.picker-min:disabled label
  { color: @disabled@; }
button.today label { color: @accent@; font-weight: 700; }
button.selected { background-color: @accent@; }
button.selected:hover { background-color: @accent_hover@; }
button.selected label { color: #ffffff; font-weight: 700; }
.picker-sep { border-top: 1px solid @divider@; padding-top: 8px; margin-top: 4px; }
box.segmented { background-color: @segment@; border-radius: 12px; padding: 3px; }
box.segmented button { background-color: transparent; border-radius: 9px; min-height: 34px; padding: 0 16px; }
box.segmented button label { color: @muted@; font-weight: 600; }
box.segmented button:checked { background-color: @raised@; box-shadow: 0 1px 4px @shadow@; }
box.segmented button:checked label { color: @text@; }
"""


def build_css(pal):
    return re.sub(r"@(\w+)@", lambda m: css_color(pal[m.group(1)]), CSS_TEMPLATE)


_provider = None


def apply_theme(name):
    global _provider
    PAL.clear()
    PAL.update(DARK if name == "dark" else LIGHT)
    if _provider is None:
        _provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), _provider,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
    _provider.load_from_data(build_css(PAL).encode())
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", name == "dark")


# ───────────────────────────── иконки (рисуются cairo, без файлов) ─────────────────────────────

def draw_icon(cr, name, size, color):
    r, g, b, a = hex_rgba(color)
    cr.save()
    cr.scale(size / 24, size / 24)
    cr.set_source_rgba(r, g, b, a)
    cr.set_line_width(2.1)
    cr.set_line_cap(1)
    cr.set_line_join(1)
    tau = 2 * math.pi

    def poly(pts, close=False):
        cr.move_to(*pts[0])
        for p in pts[1:]:
            cr.line_to(*p)
        if close:
            cr.close_path()
        cr.stroke()

    def circle(x, y, rad, fill=False):
        cr.new_sub_path()
        cr.arc(x, y, rad, 0, tau)
        cr.fill() if fill else cr.stroke()

    if name == "check":
        poly([(5, 12.5), (10, 17.5), (19, 7)])
    elif name == "complete":
        circle(12, 12, 9.5)
        poly([(7.5, 12.5), (10.8, 15.8), (16.5, 8.8)])
    elif name == "skip":
        poly([(5, 6), (11, 12), (5, 18)])
        poly([(12.5, 6), (18.5, 12), (12.5, 18)])
    elif name == "edit":
        poly([(4, 20), (4.8, 15.5), (16, 4.3), (19.7, 8), (8.5, 19.2)], True)
        poly([(13.5, 6.8), (17.2, 10.5)])
    elif name == "delete":
        poly([(4, 7), (20, 7)])
        poly([(9, 7), (9, 4), (15, 4), (15, 7)])
        poly([(6, 7), (7, 20), (17, 20), (18, 7)])
        poly([(10, 11), (10, 16)])
        poly([(14, 11), (14, 16)])
    elif name == "split":
        poly([(12, 6), (12, 11), (6, 11), (6, 16)])
        poly([(12, 11), (18, 11), (18, 16)])
        circle(12, 4.2, 2)
        circle(6, 18, 2)
        circle(18, 18, 2)
    elif name == "today":
        poly([(12, 20), (12, 8.5)])
        poly([(6, 13.5), (12, 7.5), (18, 13.5)])
        poly([(6, 3.5), (18, 3.5)])
    elif name == "restore":
        a0, a1 = -0.5, 4.4
        cr.new_sub_path()
        cr.arc(12, 12, 7.5, a0, a1)
        cr.stroke()
        px, py = 12 + 7.5 * math.cos(a1), 12 + 7.5 * math.sin(a1)
        tx, ty = -math.sin(a1), math.cos(a1)
        nx, ny = -ty, tx
        poly([(px + 4.5 * (-tx) + 3.2 * nx, py + 4.5 * (-ty) + 3.2 * ny), (px, py),
              (px + 4.5 * (-tx) - 3.2 * nx, py + 4.5 * (-ty) - 3.2 * ny)])
    elif name == "up":
        poly([(6, 15), (12, 9), (18, 15)])
    elif name == "down":
        poly([(6, 9), (12, 15), (18, 9)])
    elif name == "left":
        poly([(15, 5), (8, 12), (15, 19)])
    elif name == "right":
        poly([(9, 5), (16, 12), (9, 19)])
    elif name == "plus":
        poly([(12, 4.5), (12, 19.5)])
        poly([(4.5, 12), (19.5, 12)])
    elif name == "close":
        poly([(6, 6), (18, 18)])
        poly([(18, 6), (6, 18)])
    elif name == "more":
        for x in (5, 12, 19):
            circle(x, 12, 1.9, True)
    elif name == "sun":
        circle(12, 12, 4)
        for i in range(8):
            ang = i * math.pi / 4
            poly([(12 + 7.2 * math.cos(ang), 12 + 7.2 * math.sin(ang)),
                  (12 + 9.6 * math.cos(ang), 12 + 9.6 * math.sin(ang))])
    elif name == "moon":
        cr.push_group()
        cr.set_source_rgba(r, g, b, a)
        circle(12, 12, 8.5, True)
        cr.set_operator(0)
        circle(16.8, 8.6, 7, True)
        cr.pop_group_to_source()
        cr.paint()
    cr.restore()


class Icon(Gtk.DrawingArea):
    def __init__(self, name, size=22, color="text"):
        super().__init__()
        self.name, self.size, self.color = name, size, color
        self.set_size_request(size, size)
        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.CENTER)
        self.connect("draw", self.on_draw)

    def on_draw(self, _w, cr):
        draw_icon(cr, self.name, self.size, PAL.get(self.color, self.color))
        return False


def icon_button(name, tip, cb=None, *args, color="muted", size=22, css="icon-btn"):
    b = Gtk.Button()
    b.add(Icon(name, size, color))
    b.get_style_context().add_class(css)
    if tip:
        b.set_tooltip_text(tip)
    if cb:
        b.connect("clicked", lambda *_: cb(*args))
    return b


def text_button(text, icon=None, kind="secondary", cb=None, *args, small=False, icon_color=None):
    b = Gtk.Button()
    box = Gtk.Box(spacing=8)
    box.set_halign(Gtk.Align.CENTER)
    if icon:
        white = kind in ("primary", "success", "danger")
        box.pack_start(Icon(icon, 20, icon_color or ("#ffffff" if white else "text")), False, False, 0)
    box.pack_start(Gtk.Label(label=text), False, False, 0)
    b.add(box)
    ctx = b.get_style_context()
    for c in ("btn", f"btn-{kind}") + (("btn-small",) if small else ()):
        ctx.add_class(c)
    if cb:
        b.connect("clicked", lambda *_: cb(*args))
    return b


def segmented(options, active, on_change):
    box = Gtk.Box(spacing=2)
    box.get_style_context().add_class("segmented")
    buttons, lock = {}, [False]

    def toggled(btn, oid):
        if lock[0]:
            return
        if not btn.get_active():
            if not any(b.get_active() for b in buttons.values()):
                lock[0] = True
                btn.set_active(True)
                lock[0] = False
            return
        lock[0] = True
        for k, other in buttons.items():
            if k != oid:
                other.set_active(False)
        lock[0] = False
        on_change(oid)

    for oid, text in options:
        b = Gtk.ToggleButton(label=text)
        b.set_active(oid == active)
        b.connect("toggled", toggled, oid)
        buttons[oid] = b
        box.pack_start(b, True, True, 0)

    def select(oid):
        lock[0] = True
        for k, b in buttons.items():
            b.set_active(k == oid)
        lock[0] = False
    box.select = select
    return box


def date_label(key, today):
    if len(key) == 10:
        d = date.fromisoformat(key)
        diff = (d - date.fromisoformat(today)).days
        base = f"{d.day} {MONTHS_GEN[d.month - 1]}"
        if diff == 0:
            return f"Сегодня · {base}"
        if diff == 1:
            return f"Завтра · {base}"
        return f"{WD[d.weekday()]}, {base} {d.year}"
    y, m = key.split("-")
    return f"{MONTHS[int(m) - 1]} {y} · весь месяц"


# ───────────────────────────── пикеры ─────────────────────────────

def rounded_rect(cr, x, y, w, h, r):
    r = min(r, w / 2, h / 2)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
    cr.close_path()


class DayBar(Gtk.DrawingArea):
    """Прогресс дня: до 15 задач сегментами, больше одной полосой."""

    def __init__(self, done, total):
        super().__init__()
        self.done, self.total = done, total
        self.set_size_request(-1, 12)
        self.set_valign(Gtk.Align.CENTER)
        self.connect("draw", self.on_draw)

    def on_draw(self, _w, cr):
        w, h = self.get_allocated_width(), self.get_allocated_height()
        on, off = hex_rgba(PAL["accent"]), hex_rgba(PAL["segment"])
        if self.total <= 15:
            gap = 4
            sw = (w - gap * (self.total - 1)) / self.total
            for i in range(self.total):
                rounded_rect(cr, i * (sw + gap), 0, sw, h, 5)
                cr.set_source_rgba(*(on if i < self.done else off))
                cr.fill()
        else:
            rounded_rect(cr, 0, 0, w, h, 6)
            cr.set_source_rgba(*off)
            cr.fill()
            if self.done:
                rounded_rect(cr, 0, 0, max(h, w * self.done / self.total), h, 6)
                cr.set_source_rgba(*on)
                cr.fill()
        return False


class PickerRow(Gtk.Box):
    """Строка «название — значение», по клику раскрывает панель (как в Todorant)."""

    def __init__(self, title, panel, on_open=None, on_clear=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.get_style_context().add_class("picker-row")
        self.on_open = on_open
        head = Gtk.Box()
        self.toggle = Gtk.Button()
        self.toggle.get_style_context().add_class("picker-toggle")
        inner = Gtk.Box(spacing=12)
        inner.pack_start(label(title, css="picker-title", wrap=False), False, False, 0)
        self.value = label("—", css="picker-value", wrap=False, xalign=1.0)
        inner.pack_start(self.value, True, True, 0)
        self.toggle.add(inner)
        self.toggle.connect("clicked", lambda *_: self.set_open(not self.opened))
        head.pack_start(self.toggle, True, True, 0)
        self.clear_btn = None
        if on_clear:
            self.clear_btn = icon_button("close", "Убрать", on_clear, size=16)
            head.pack_start(self.clear_btn, False, False, 4)
        self.pack_start(head, False, False, 0)
        self.rev = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN, transition_duration=180)
        wrap = Gtk.Box(margin_start=12, margin_end=12, margin_bottom=12, margin_top=4)
        wrap.pack_start(panel, True, True, 0)
        self.rev.add(wrap)
        self.pack_start(self.rev, False, False, 0)
        self.opened = False

    def set_value(self, text, is_set):
        self.value.set_text(text)
        ctx = self.value.get_style_context()
        ctx.add_class("set") if is_set else ctx.remove_class("set")
        if self.clear_btn:
            self.clear_btn.set_visible(is_set)
            self.clear_btn.set_no_show_all(not is_set)

    def set_open(self, flag):
        self.opened = flag
        self.rev.set_reveal_child(flag)
        ctx = self.get_style_context()
        ctx.add_class("open") if flag else ctx.remove_class("open")
        if flag and self.on_open:
            self.on_open(self)


class DatePicker(Gtk.Box):
    """Выбор дня или месяца. Прошлое выключено (нельзя ставить задачи на вчера и раньше)."""

    def __init__(self, value, today, first_dow, on_change):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.value, self.today, self.first_dow, self.on_change = value, today, first_dow, on_change
        self.mode = "month" if value and len(value) == 7 else "day"
        base = value if value and value[:7] >= today[:7] else today
        self.y, self.m = int(base[:4]), int(base[5:7])
        self.seg = segmented([("day", "День"), ("month", "Месяц")], self.mode, self.set_mode)
        self.pack_start(self.seg, False, False, 0)
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.pack_start(self.body, False, False, 0)
        self.render()

    def emit(self, value):
        self.value = value
        self.on_change(value)
        self.render()

    def set_mode(self, mode):
        self.mode = mode
        if self.value:
            if mode == "month":
                self.value = max(self.value[:7], self.today[:7])
            elif len(self.value) == 7:
                self.value = self.today if self.value == self.today[:7] else f"{self.value}-01"
            self.y, self.m = max((int(self.value[:4]), int(self.value[5:7])),
                                 (int(self.today[:4]), int(self.today[5:7])))
            self.on_change(self.value)
        self.render()

    def clear_value(self):
        self.value = None
        self.on_change(None)
        self.render()

    def force_day(self, value):
        self.value, self.mode = value, "day"
        self.y, self.m = int(value[:4]), int(value[5:7])
        self.seg.select("day")
        self.on_change(value)
        self.render()

    def head(self, text, on_prev, on_next, prev_disabled):
        box = Gtk.Box()
        prev = icon_button("left", "", on_prev, color="text", size=18)
        prev.set_sensitive(not prev_disabled)
        box.pack_start(prev, False, False, 0)
        box.pack_start(label(text, css="sheet-head", xalign=0.5, wrap=False), True, True, 0)
        box.pack_start(icon_button("right", "", on_next, color="text", size=18), False, False, 0)
        return box

    def shift_month(self, delta):
        idx = self.y * 12 + (self.m - 1) + delta
        self.y, self.m = idx // 12, idx % 12 + 1
        self.render()

    def shift_year(self, delta):
        self.y += delta
        self.render()

    def render(self):
        clear(self.body)
        today = self.today
        ty, tm = int(today[:4]), int(today[5:7])
        if self.mode == "day":
            chips = Gtk.Box(spacing=6)
            for text, days in (("Сегодня", 0), ("Завтра", 1), ("Через неделю", 7)):
                key = (date.fromisoformat(today) + timedelta(days=days)).isoformat()
                chips.pack_start(self.chip(text, key), False, False, 0)
            self.body.pack_start(chips, False, False, 0)
            self.body.pack_start(self.head(f"{MONTHS[self.m - 1]} {self.y}", lambda: self.shift_month(-1),
                                           lambda: self.shift_month(1), (self.y, self.m) <= (ty, tm)),
                                 False, False, 0)
            grid = Gtk.Grid(column_homogeneous=True, row_spacing=2, column_spacing=2)
            names = WD if self.first_dow == 1 else ["вс"] + WD[:6]
            for i, n in enumerate(names):
                grid.attach(label(n, css="weekday", xalign=0.5, wrap=False), i, 0, 1, 1)
            offset = (date(self.y, self.m, 1).weekday() + (0 if self.first_dow == 1 else 1)) % 7
            for d in range(1, calendar.monthrange(self.y, self.m)[1] + 1):
                key = f"{self.y:04d}-{self.m:02d}-{d:02d}"
                b = Gtk.Button(label=str(d), halign=Gtk.Align.CENTER)
                ctx = b.get_style_context()
                ctx.add_class("picker-day")
                if key == self.value:
                    ctx.add_class("selected")
                if key == today:
                    ctx.add_class("today")
                b.set_sensitive(key >= today)
                b.connect("clicked", lambda _b, k=key: self.emit(k))
                idx = offset + d - 1
                grid.attach(b, idx % 7, 1 + idx // 7, 1, 1)
            self.body.pack_start(grid, False, False, 0)
        else:
            self.body.pack_start(self.head(str(self.y), lambda: self.shift_year(-1), lambda: self.shift_year(1),
                                           self.y <= ty), False, False, 0)
            grid = Gtk.Grid(column_homogeneous=True, row_spacing=4, column_spacing=4)
            for i in range(12):
                key = f"{self.y:04d}-{i + 1:02d}"
                b = Gtk.Button(label=MONTHS_SHORT[i])
                ctx = b.get_style_context()
                ctx.add_class("picker-month")
                if key == self.value:
                    ctx.add_class("selected")
                if key == today[:7]:
                    ctx.add_class("today")
                b.set_sensitive(key >= today[:7])
                b.connect("clicked", lambda _b, k=key: self.emit(k))
                grid.attach(b, i % 4, i // 4, 1, 1)
            self.body.pack_start(grid, False, False, 0)
            self.body.pack_start(label("Задача «на месяц» без дня попадёт в планирование, как только месяц начнётся.",
                                       css="muted"), False, False, 4)
        self.body.show_all()

    def chip(self, text, key):
        b = text_button(text, kind="secondary", small=True)
        b.connect("clicked", lambda *_: (self.set_view(key), self.emit(key)))
        return b

    def set_view(self, key):
        self.mode = "day"
        self.y, self.m = int(key[:4]), int(key[5:7])


class TimePicker(Gtk.Box):
    def __init__(self, value, on_change):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.value, self.on_change = value, on_change
        self.render()

    def parts(self):
        if not self.value:
            return None, None
        return int(self.value[:2]), int(self.value[3:])

    def pick(self, h=None, m=None):
        ch, cm = self.parts()
        h = ch if h is None else h
        m = (cm or 0) if m is None else m
        self.value = f"{h:02d}:{m:02d}"
        self.on_change(self.value)
        self.render()

    def clear_value(self):
        self.value = None
        self.on_change(None)
        self.render()

    def render(self):
        clear(self)
        ch, cm = self.parts()
        hours = Gtk.Grid(column_homogeneous=True, row_spacing=4, column_spacing=4)
        for h in range(24):
            b = Gtk.Button(label=f"{h:02d}")
            ctx = b.get_style_context()
            ctx.add_class("picker-hour")
            if h == ch:
                ctx.add_class("selected")
            b.connect("clicked", lambda _b, hh=h: self.pick(h=hh))
            hours.attach(b, h % 6, h // 6, 1, 1)
        self.pack_start(hours, False, False, 0)
        mins_grid = Gtk.Grid(column_homogeneous=True, row_spacing=4, column_spacing=4)
        for i in range(12):
            b = Gtk.Button(label=f":{i * 5:02d}")
            ctx = b.get_style_context()
            ctx.add_class("picker-min")
            if ch is not None and i * 5 == cm:
                ctx.add_class("selected")
            b.set_sensitive(ch is not None)
            b.connect("clicked", lambda _b, mm=i * 5: self.pick(m=mm))
            mins_grid.attach(b, i % 6, i // 6, 1, 1)
        sep = Gtk.Box()
        sep.get_style_context().add_class("picker-sep")
        sep.pack_start(mins_grid, True, True, 0)
        self.pack_start(sep, False, False, 0)
        self.show_all()


# ───────────────────────────── общие помощники ─────────────────────────────

def label(text="", markup=False, css=None, wrap=True, xalign=0.0, selectable=False):
    lb = Gtk.Label(xalign=xalign)
    if markup:
        lb.set_markup(text)
    else:
        lb.set_text(text)
    lb.set_line_wrap(wrap)
    lb.set_selectable(selectable)
    if css:
        lb.get_style_context().add_class(css)
    return lb


def clear(box):
    for c in box.get_children():
        box.remove(c)
        c.destroy()


def style_dialog_buttons(dialog, ok_label, extra=()):
    area = dialog.get_action_area()
    area.set_border_width(14)
    area.set_spacing(8)
    for btn in area.get_children():
        ctx = btn.get_style_context()
        ctx.add_class("btn")
        ctx.add_class("btn-primary" if btn.get_label() == ok_label else "btn-secondary")


def ask(win, text, buttons, secondary=None):
    d = Gtk.MessageDialog(transient_for=win, modal=True, message_type=Gtk.MessageType.OTHER, text=text)
    if secondary:
        d.format_secondary_text(secondary)
    for lb, rid in buttons:
        d.add_button(lb, rid)
    style_dialog_buttons(d, buttons[-1][0])
    r = d.run()
    d.destroy()
    return r


def info(win, text, secondary=None):
    d = Gtk.MessageDialog(transient_for=win, modal=True, message_type=Gtk.MessageType.OTHER, text=text)
    if secondary:
        d.format_secondary_text(secondary)
    d.add_button("Закрыть", Gtk.ResponseType.CLOSE)
    style_dialog_buttons(d, "Закрыть")
    d.run()
    d.destroy()


def rgba_hex(rgba):
    return "#%02x%02x%02x" % tuple(int(round(c * 255)) for c in (rgba.red, rgba.green, rgba.blue))


# ───────────────────────────── форма задачи ─────────────────────────────

class TodoForm(Gtk.Dialog):
    """Форма задачи: add / edit / breakdown (разбить на подзадачи) / repeat (следующее повторение)."""

    TITLES = {"add": "Новая задача", "edit": "Править задачу",
              "breakdown": "Разбить на подзадачи", "repeat": "Следующее повторение"}

    def __init__(self, win, mode, todo=None):
        super().__init__(title=self.TITLES[mode], transient_for=win, modal=True)
        self.win, self.st, self.mode, self.todo = win, win.st, mode, todo
        self.data = None
        self.today = self.st.today()
        self.set_default_size(540, 720)
        self.add_button("Отмена", Gtk.ResponseType.CANCEL)
        if mode == "add":
            self.add_button("Сохранить и ещё", 2)
        self.add_button("Сохранить", Gtk.ResponseType.OK)
        style_dialog_buttons(self, "Сохранить")
        self.set_default_response(Gtk.ResponseType.OK)

        outer = self.get_content_area()
        sw = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        outer.pack_start(sw, True, True, 0)
        area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=16)
        sw.add(area)

        hint = "По одной подзадаче на строку" if mode == "breakdown" else "Что нужно сделать? Теги: #работа #дом"
        area.pack_start(label(hint, css="muted"), False, False, 0)
        self.buf = Gtk.TextBuffer()
        view = Gtk.TextView(buffer=self.buf, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                            left_margin=12, right_margin=12, top_margin=10, bottom_margin=10)
        tsw = Gtk.ScrolledWindow(min_content_height=96)
        tsw.get_style_context().add_class("input")
        tsw.add(view)
        area.pack_start(tsw, False, False, 0)

        initial = ""
        if todo and mode in ("edit", "repeat"):
            initial = todo["text"]
        elif todo and mode == "breakdown" and self.st.s("duplicateTagInBreakdown"):
            initial = "".join(f"#{t} " for t in tags_in(todo["text"]))
        self.buf.set_text(initial)

        tag_list = [r["tag"] for r in self.st.tags()][:10]
        if tag_list:
            flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=10,
                               row_spacing=4, column_spacing=4)
            for tg in tag_list:
                b = text_button(f"#{tg}", kind="secondary", small=True)
                b.connect("clicked", self.on_tag, tg)
                flow.add(b)
            area.pack_start(flow, False, False, 0)

        # дата и время: раскрывающиеся строки
        first_dow = int(self.st.s("firstDayOfWeek"))
        self.date_value = self.initial_key()
        self.date_picker = DatePicker(self.date_value, self.today, first_dow, self.on_date)
        self.date_row = PickerRow("Дата", self.date_picker, on_open=self.on_open,
                                  on_clear=lambda: self.date_picker.clear_value())
        self.time_value = todo["time"] if (todo and mode != "breakdown") else None
        self.time_picker = TimePicker(self.time_value, self.on_time)
        self.time_row = PickerRow("Время", self.time_picker, on_open=self.on_open,
                                  on_clear=lambda: self.time_picker.clear_value())
        self.on_date(self.date_value)
        self.on_time(self.time_value)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.pack_start(self.date_row, False, False, 0)
        box.pack_start(self.time_row, False, False, 0)
        area.pack_start(box, False, False, 4)

        self.frog = Gtk.CheckButton(label="🐸 Лягушка: самая неприятная задача, делать первой")
        self.frog.set_active(bool(todo and todo["frog"] and mode == "edit"))
        self.rep = Gtk.CheckButton(label="Повторяющаяся")
        self.rep.set_active(bool(todo and todo["repetitive"] and mode in ("edit", "repeat")))
        self.first = Gtk.CheckButton(label="Поставить первой в этот день")
        self.first.set_active(bool(self.st.s("newTodosGoFirst")))
        self.done = Gtk.CheckButton(label="Выполнена")
        self.done.set_active(bool(todo and todo["completed"] and mode == "edit"))
        if mode in ("add", "edit", "repeat"):
            area.pack_start(self.frog, False, False, 2)
            area.pack_start(self.rep, False, False, 2)
        if mode == "add":
            area.pack_start(self.first, False, False, 2)
        if mode in ("add", "edit"):
            area.pack_start(self.done, False, False, 2)
        self.err = label("", css="danger")
        area.pack_start(self.err, False, False, 0)
        self.show_all()
        if self.time_row.clear_btn and not self.time_value:
            self.time_row.clear_btn.hide()

    def initial_key(self):
        # править: дата задачи; иначе сегодня или пусто (дату надо выбрать самому)
        if self.todo and self.mode == "edit":
            return self.st.key(self.todo)
        return self.today if self.st.s("showTodayOnAddTodo") else None

    def on_open(self, row):
        for other in (self.date_row, self.time_row):
            if other is not row and other.opened:
                other.set_open(False)

    def on_date(self, value):
        self.date_value = value
        self.date_row.set_value(date_label(value, self.today) if value else "—", bool(value))

    def on_time(self, value):
        self.time_value = value
        self.time_row.set_value(value or "—", bool(value))
        if value and (self.date_value is None or len(self.date_value) == 7):
            self.date_picker.force_day(self.today)  # время бывает только у задачи с конкретным днём

    def on_tag(self, _b, tag):
        s, e = self.buf.get_bounds()
        text = self.buf.get_text(s, e, False)
        self.buf.insert(self.buf.get_end_iter(), ("" if not text or text.endswith((" ", "\n")) else " ") + f"#{tag} ")

    def validate(self):
        s, e = self.buf.get_bounds()
        text = self.buf.get_text(s, e, False).strip()
        lines = [x.strip() for x in text.splitlines() if x.strip()] if self.mode == "breakdown" else ([text] if text else [])
        if not lines:
            return "Напиши текст задачи"
        if any(len(x) > 1500 for x in lines):
            return "Текст задачи — не больше 1500 символов"
        v = self.date_value
        if not v:
            return "Выбери день или месяц: у каждой задачи должна быть дата"
        unchanged = bool(self.todo) and self.mode == "edit" and v == self.st.key(self.todo)
        if not unchanged and ((len(v) == 10 and v < self.today) or (len(v) == 7 and v < self.today[:7])):
            return "Нельзя поставить задачу на вчера или раньше"
        self.data = {
            "lines": lines, "frog": self.frog.get_active(), "repetitive": self.rep.get_active(),
            "time": self.time_value, "month": v[:7], "day": v[8:] if len(v) == 10 else None,
            "go_first": self.first.get_active(), "completed": self.done.get_active(),
        }
        return None

    def run_valid(self):
        while True:
            r = self.run()
            if r not in (Gtk.ResponseType.OK, 2):
                return r
            err = self.validate()
            if not err:
                return r
            self.err.set_text(err)


# ───────────────────────────── главное окно ─────────────────────────────

class ReTodoWindow(Gtk.ApplicationWindow):
    def __init__(self, app, store):
        super().__init__(application=app, title="Re Todo")
        self.st = store
        self.colors = {}
        self._refilling = False
        self.set_default_size(1040, 740)
        self.set_size_request(760, 520)
        self.get_style_context().add_class("app-bg")
        self._today = self.st.today()

        self.header = Gtk.HeaderBar(show_close_button=True, title="Re Todo")
        self.theme_icon = Icon("moon" if self.st.s("theme") == "dark" else "sun", 22, "text")
        tb = Gtk.Button()
        tb.add(self.theme_icon)
        tb.get_style_context().add_class("icon-btn")
        tb.set_tooltip_text("Сменить тему: тёмная / светлая")
        tb.connect("clicked", lambda *_: self.set_theme("light" if self.st.s("theme") == "dark" else "dark"))
        self.header.pack_end(tb)
        self.set_titlebar(self.header)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        side = Gtk.StackSidebar(stack=self.stack)
        side.set_size_request(200, -1)
        body = Gtk.Box()
        body.pack_start(side, False, False, 0)
        body.pack_start(self.stack, True, True, 0)

        overlay = Gtk.Overlay()
        overlay.add(body)
        fab = Gtk.Button(halign=Gtk.Align.END, valign=Gtk.Align.END, margin_end=28, margin_bottom=28)
        fab.add(Icon("plus", 30, "#ffffff"))
        fab.get_style_context().add_class("fab")
        fab.set_tooltip_text("Новая задача (Ctrl+N)")
        fab.connect("clicked", lambda *_: self.open_form("add"))
        overlay.add_overlay(fab)
        self.add(overlay)

        self.boxes = {}
        for name, title in [("current", "Сейчас"), ("planning", "Планирование"), ("done", "Готово"),
                            ("tags", "Теги и эпики"), ("report", "Отчёт"), ("settings", "Настройки")]:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=22, margin_bottom=110,
                          margin_start=24, margin_end=24)
            sw = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
            sw.add(box)
            sw.connect("size-allocate", self.on_alloc, box)
            self.stack.add_titled(sw, name, title)
            self.boxes[name] = (sw, box)

        self.build_planning_controls()
        self.build_done_controls()
        self.build_report_controls()

        for name, accel, cb in [("new", "<Ctrl>n", lambda *_: self.open_form("add")),
                                ("refresh", "F5", lambda *_: self.refresh()),
                                ("search", "<Ctrl>f", lambda *_: self.focus_search())]:
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)
            app.set_accels_for_action(f"win.{name}", [accel])

        self.stack.connect("notify::visible-child", lambda *_: self.refresh())
        GLib.timeout_add_seconds(30, self.tick)
        self.show_all()
        self.boxes["current"][0].set_no_show_all(True)
        self.refresh()

    # колонка по центру, как в Todorant (до 760px)
    def on_alloc(self, _sw, alloc, box):
        margin = max(24, (alloc.width - 760) // 2)
        if box.get_margin_start() != margin:
            GLib.idle_add(lambda: (box.set_margin_start(margin), box.set_margin_end(margin), False)[2])

    def set_theme(self, name):
        self.st.set("theme", name)
        apply_theme(name)
        self.theme_icon.name = "moon" if name == "dark" else "sun"
        self.theme_icon.queue_draw()
        self.refresh()

    def tick(self):
        if self.st.today() != self._today:
            self._today = self.st.today()
            self.refresh()
        return True

    def toast(self, msg):
        self.header.set_subtitle(msg)
        GLib.timeout_add(3500, self._clear_toast)

    def _clear_toast(self):
        self.header.set_subtitle(None)
        return False

    def focus_search(self):
        self.stack.set_visible_child_name("planning")
        self.search.grab_focus()

    def markup(self, text):
        out, pos = [], 0
        for m in TOKEN_RE.finditer(text):
            out.append(esc(text[pos:m.start()]))
            if m.group("url"):
                u = m.group("url").rstrip(".,;:!?)]}'\"")
                href = u if u.startswith("http") else "http://" + u
                out.append(f'<a href="{esc(href)}">{esc(shorten(u))}</a>' + esc(m.group("url")[len(u):]))
            else:
                tag = m.group("tag")
                color = self.colors.get(tag[1:], PAL["link"])
                out.append(f'<span foreground="{esc(color)}">{esc(tag)}</span>')
            pos = m.end()
        out.append(esc(text[pos:]))
        return "".join(out)

    def todo_markup(self, t, bang=False):
        pre = f"<span foreground='{PAL['red']}'><b>! </b></span>" if bang else ""
        if t["frog_fails"]:
            pre += f"<span foreground='{PAL['red']}'>{'●' * min(t['frog_fails'], 5)}</span> "
        pre += "🐸 " if t["frog"] else ""
        pre += f"<b>{esc(t['time'])}</b> " if t["time"] else ""
        pre += "🔁 " if t["repetitive"] else ""
        post = f"  <span foreground='{PAL['muted']}'>⏭</span>" if t["skipped"] else ""
        return pre + self.markup(t["text"]) + post

    # действия над задачами
    def open_form(self, mode, todo=None):
        while True:
            f = TodoForm(self, mode, todo)
            r = f.run_valid()
            data = f.data
            f.destroy()
            if r not in (Gtk.ResponseType.OK, 2):
                return
            self.apply_form(mode, todo, data)
            self.refresh()
            if r != 2:
                return

    def apply_form(self, mode, todo, d):
        st = self.st
        if mode == "add":
            tid = st.add(d["lines"][0], d["frog"], d["time"], d["month"], d["day"], d["repetitive"], d["go_first"])
            if d["completed"]:  # дело на пару минут: сделал и записал как выполненное
                st.complete(st.get(tid))
        elif mode == "breakdown":
            for line in d["lines"]:
                st.add(line, False, None, d["month"], d["day"])
            st.complete(todo)
            self.toast("🐸 Лягушка съедена: разбита на подзадачи" if todo["frog"] else "Задача разбита на подзадачи")
        elif mode == "repeat":
            st.add(d["lines"][0], d["frog"], d["time"], d["month"], d["day"], True)
            st.complete(todo)
        elif mode == "edit":
            t = st.get(todo["id"])
            changed = (t["month_and_year"], t["date"]) != (d["month"], d["day"])
            fails, frog = t["frog_fails"], d["frog"]
            if changed and not t["completed"] and fails > 2:
                if ask(self, "Эта задача откладывалась уже слишком много раз",
                       [("Отмена", Gtk.ResponseType.CANCEL), ("Разбить на подзадачи", Gtk.ResponseType.OK)],
                       "Если задача не двигается, значит она слишком большая. Разбей её на кусочки.") == Gtk.ResponseType.OK:
                    self.open_form("breakdown", t)
                return
            if changed and not t["completed"] and st.is_overdue(t["month_and_year"], t["date"]) and d["day"]:
                fails += 1
                if fails > 1:
                    frog = True
            old_key = st.key(t)
            st.update(t["id"], text=d["lines"][0], frog=int(frog), time=d["time"], repetitive=int(d["repetitive"]),
                      month_and_year=d["month"], date=d["day"], frog_fails=fails)
            st.ensure_tags(d["lines"][0])
            new_key = d["month"] if not d["day"] else f"{d['month']}-{d['day']}"
            st.normalize([old_key, new_key], bottom=[t["id"]] if changed else ())
            if d["completed"] and not t["completed"]:
                st.complete(st.get(t["id"]))
            elif not d["completed"] and t["completed"]:
                st.uncomplete(st.get(t["id"]))

    def complete_flow(self, t):
        if t["repetitive"]:
            r = ask(self, "Это повторяющаяся задача",
                    [("Отмена", Gtk.ResponseType.CANCEL), ("Просто выполнить", 1), ("Выполнить и запланировать следующую", 2)])
            if r == 2:
                self.open_form("repeat", t)
                return
            if r != 1:
                return
        was_frog = bool(t["frog"])
        self.st.complete(t)
        if was_frog:
            self.toast("🐸 Лягушка съедена! Остальное будет проще")
        elif self.st.has_frog_today():
            info(self, "🐸 На сегодня ещё есть лягушка",
                 "Сначала съешь самую неприятную задачу — потом всё остальное пойдёт легко.")
        self.refresh()

    def offer_breakdown(self, t):
        if ask(self, "Эта задача откладывалась уже слишком много раз",
               [("Отмена", Gtk.ResponseType.CANCEL), ("Разбить на подзадачи", Gtk.ResponseType.OK)],
               "Если задача не двигается, значит она слишком большая. Разбей её на кусочки.") == Gtk.ResponseType.OK:
            self.open_form("breakdown", t)

    def reschedule(self, t, days):
        if t["frog_fails"] >= 3:
            self.offer_breakdown(t)
            return
        target = (date.fromisoformat(self.st.today()) + timedelta(days=days)).isoformat()
        self.st.redistribute(t, target[:7], target[8:])
        self.refresh()

    def delete_flow(self, t):
        if self.st.s("askBeforeDelete"):
            text = t["text"] if len(t["text"]) < 50 else t["text"][:50] + "..."
            if ask(self, f"Удалить «{text}»?", [("Отмена", Gtk.ResponseType.CANCEL), ("Удалить", Gtk.ResponseType.OK)]) \
                    != Gtk.ResponseType.OK:
                return
        self.st.delete(t)
        self.refresh()

    def do(self, fn, *args):
        fn(*args)
        self.refresh()

    # ── страница «Сейчас»: одна задача, прогресс дня и эпики
    def epic_row(self, r):
        row = Gtk.Box(spacing=10)
        color = r["color"] or PAL["accent"]
        row.pack_start(label(f"<span foreground='{esc(color)}'><b>#{esc(r['tag'])}</b></span>", markup=True, wrap=False),
                       False, False, 0)
        row.pack_start(label(str(r["epic_points"]), css="muted", wrap=False), False, False, 0)
        goal = r["epic_goal"] or 1
        row.pack_start(Gtk.ProgressBar(fraction=min(1.0, r["epic_points"] / goal), valign=Gtk.Align.CENTER),
                       True, True, 0)
        row.pack_start(label(str(r["epic_goal"]), css="muted", wrap=False), False, False, 0)
        if r["epic_goal"] > 0 and r["epic_points"] >= r["epic_goal"]:
            row.pack_start(icon_button("complete", "Завершить эпик", self.finish_epic, r, color="green"),
                           False, False, 0)
        return row

    def day_progress(self, done, total):
        row = Gtk.Box(spacing=10)
        row.pack_start(label(str(done), css="muted", wrap=False), False, False, 0)
        row.pack_start(DayBar(done, total), True, True, 0)
        row.pack_start(label(str(total), css="muted", wrap=False), False, False, 0)
        return row

    def empty_state(self, emoji, title, text):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.pack_start(label(f"<span size='42000'>{emoji}</span>", markup=True, xalign=0.5), False, False, 0)
        box.pack_start(label(title, css="page-title", xalign=0.5), False, False, 0)
        box.pack_start(label(text, css="muted", xalign=0.5), False, False, 0)
        return box

    def build_current(self):
        sw, box = self.boxes["current"]
        clear(box)
        st, today = self.st, self.st.today()
        items = st.for_day(today, False)
        n_done = len(st.for_day(today, True))
        total = len(items) + n_done
        box.pack_start(label(title_for_key(today, today).capitalize(), css="page-title"), False, False, 0)
        for r in st.tags():
            if r["epic"]:
                box.pack_start(self.epic_row(r), False, False, 2)
        if total:
            box.pack_start(self.day_progress(n_done, total), False, False, 4)

        if not items:
            if total == 0:
                box.pack_start(self.empty_state("🐝", "Вперёд!", "На сегодня у вас нет задач. Хотите поработать: "
                               "добавьте новые задачи на сегодня или заберите задачи с других дней."), False, False, 40)
            else:
                box.pack_start(self.empty_state("🎉", "Поздравляем!", "🥳 Вы это сделали! Все задачи на сегодня "
                               "выполнены, идите отдохните, ну или потанцуйте немного 💃"), False, False, 40)
            box.show_all()
            return
        t = items[0]  # только одна задача: остальные не видны, прыгать между ними нельзя
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        card.get_style_context().add_class("card")
        card.pack_start(label(self.todo_markup(t), markup=True, css="card-text", selectable=True), False, False, 0)
        flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=6,
                           column_spacing=8, row_spacing=8)
        flow.add(text_button("Готово", "complete", "success", self.complete_flow, t))
        if st.can_skip(t):
            flow.add(text_button("Пропустить", "skip", "secondary", self.do, st.skip, t))
        flow.add(text_button("Разбить", "split", "secondary", self.open_form, "breakdown", t))
        flow.add(text_button("Править", "edit", "secondary", self.open_form, "edit", t))
        flow.add(text_button("Удалить", "delete", "secondary", self.delete_flow, t, icon_color="red"))
        card.pack_start(flow, False, False, 0)
        box.pack_start(card, False, False, 10)
        box.show_all()

    def more_menu(self, items):
        mb = Gtk.MenuButton()
        mb.add(Icon("more", 22, "muted"))
        mb.get_style_context().add_class("icon-btn")
        mb.set_tooltip_text("Ещё")
        pop = Gtk.Popover()
        vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for text, icon, cb in items:
            b = Gtk.Button()
            row = Gtk.Box(spacing=10)
            row.pack_start(Icon(icon, 20, "muted"), False, False, 0)
            row.pack_start(label(text, wrap=False), False, False, 0)
            b.add(row)
            b.connect("clicked", lambda _b, c=cb: (pop.popdown(), c()))
            vb.pack_start(b, False, False, 0)
        vb.show_all()
        pop.add(vb)
        mb.set_popover(pop)
        return mb

    def todo_row(self, t, kind, group_len=1):
        st = self.st
        row = Gtk.Box(spacing=2)
        row.get_style_context().add_class("todo-row")
        bang = kind == "planning" and not t["completed"] and st.is_overdue(t["month_and_year"], t["date"])
        row.pack_start(label(self.todo_markup(t, bang), markup=True), True, True, 6)
        if kind in ("planning", "rest"):
            row.pack_start(icon_button("complete", "Выполнить", self.complete_flow, t, color="green", size=24),
                           False, False, 0)
        if kind == "done":
            row.pack_start(icon_button("restore", "Вернуть в работу", self.do, st.uncomplete, t, size=24),
                           False, False, 0)
        row.pack_start(icon_button("edit", "Править", self.open_form, "edit", t, size=22), False, False, 0)
        row.pack_start(icon_button("delete", "Удалить", self.delete_flow, t, color="red", size=22), False, False, 0)
        if kind == "planning":
            items = []
            if bang and t["frog_fails"] < 3:
                items.append(("На сегодня", "today", lambda: self.reschedule(t, 0)))
                items.append(("На завтра", "right", lambda: self.reschedule(t, 1)))
            elif not bang and st.key(t) > st.today():
                items.append(("Перенести на сегодня", "today", lambda: self.do(st.move_to_today, t)))
            if group_len > 1:
                items.append(("Выше", "up", lambda: self.do(st.move_in_day, t, -1)))
                items.append(("Ниже", "down", lambda: self.do(st.move_in_day, t, 1)))
            items.append(("Разбить на подзадачи", "split", lambda: self.open_form("breakdown", t)))
            row.pack_start(self.more_menu(items), False, False, 0)
        return row

    # ── планирование и «готово»
    def tag_combo(self):
        c = Gtk.ComboBoxText()
        c.append("", "Все теги")
        c.set_active_id("")
        return c

    def refill_tag_combo(self, combo):
        self._refilling = True
        cur = combo.get_active_id() or ""
        combo.remove_all()
        combo.append("", "Все теги")
        for r in self.st.tags():
            combo.append(r["tag"], f"#{r['tag']}")
        combo.set_active_id(cur if any(r["tag"] == cur for r in self.st.tags()) else "")
        self._refilling = False

    def build_planning_controls(self):
        sw, box = self.boxes["planning"]
        box.pack_start(label("Планирование", css="page-title"), False, False, 0)
        bar = Gtk.Box(spacing=8)
        self.search = Gtk.SearchEntry(placeholder_text="Поиск по задачам")
        self.search.connect("search-changed", lambda *_: self.refresh())
        self.plan_tag = self.tag_combo()
        self.plan_tag.connect("changed", lambda *_: None if self._refilling else self.refresh())
        bar.pack_start(self.search, True, True, 0)
        bar.pack_start(self.plan_tag, False, False, 0)
        box.pack_start(bar, False, False, 0)
        self.plan_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.pack_start(self.plan_list, False, False, 0)

    def build_done_controls(self):
        sw, box = self.boxes["done"]
        box.pack_start(label("Выполненные", css="page-title"), False, False, 0)
        self.done_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.pack_start(self.done_list, False, False, 0)

    def fill_groups(self, container, completed, query="", tag=""):
        clear(container)
        st, today = self.st, self.st.today()
        if not completed and st.overdue_count():
            banner = label("Похоже, нужно заняться планированием! Перераспредели просроченные задачи ниже "
                           "(меню «⋯» справа или «Править»), чтобы разблокировать «Сейчас».")
            banner.get_style_context().add_class("banner")
            container.pack_start(banner, False, False, 6)
        groups = {}
        for t in st.live():
            if bool(t["completed"]) != completed:
                continue
            if query and query.lower() not in t["text"].lower():
                continue
            if tag and tag.lower() not in [x.lower() for x in tags_in(t["text"])]:
                continue
            groups.setdefault(st.key(t), []).append(t)
        if not groups:
            msg = "Ничего не найдено" if (query or tag) else ("Выполненных задач пока нет" if completed
                                                              else "Задач пока нет. Нажми «+» внизу справа")
            container.pack_start(label(msg, css="empty", xalign=0.5), False, False, 40)
        for key in sorted(groups, reverse=completed):
            items = sorted(groups[key], key=lambda t: (-t["frog"], t["ord"]))
            container.pack_start(label(f"{title_for_key(key, today)} · {len(items)}", css="group-title"),
                                 False, False, 10)
            for t in items:
                container.pack_start(self.todo_row(t, "done" if completed else "planning", len(items)), False, False, 0)
        container.show_all()

    # ── теги и эпики
    def build_tags(self):
        sw, box = self.boxes["tags"]
        clear(box)
        box.pack_start(label("Теги и эпики", css="page-title"), False, False, 0)
        box.pack_start(label("Теги — слова с решёткой в тексте задачи. Эпик — цель по тегу: каждая выполненная "
                             "задача с этим тегом добавляет очко.", css="muted"), False, False, 0)
        tags = self.st.tags()
        if not tags:
            box.pack_start(label("Тегов пока нет. Напиши #тег в задаче", css="empty", xalign=0.5), False, False, 40)
        for r in tags:
            box.pack_start(self.tag_row(r), False, False, 0)
        box.show_all()

    def tag_row(self, r):
        st = self.st
        row = Gtk.Box(spacing=8)
        row.get_style_context().add_class("todo-row")
        color = r["color"] or PAL["link"]
        row.pack_start(label(f"<span foreground='{esc(color)}'><b>#{esc(r['tag'])}</b></span>  "
                             f"<span foreground='{PAL['muted']}'>{r['uses']}</span>", markup=True, wrap=False),
                       False, False, 6)
        cb = Gtk.ColorButton()
        rgba = Gdk.RGBA()
        rgba.parse(color)
        cb.set_rgba(rgba)
        cb.set_tooltip_text("Цвет тега")
        cb.connect("color-set", lambda w, tid=r["id"]: (st.db.execute("UPDATE tags SET color=? WHERE id=?",
                                                                      (rgba_hex(w.get_rgba()), tid)), st.db.commit(),
                                                        self.refresh()))
        row.pack_start(cb, False, False, 0)
        epic = Gtk.CheckButton(label="Эпик")
        epic.set_active(bool(r["epic"]))
        epic.connect("toggled", self.on_epic, r)
        row.pack_start(epic, False, False, 0)
        if r["epic"]:
            spin = Gtk.SpinButton.new_with_range(1, 9999, 1)
            spin.set_value(r["epic_goal"] or 10)
            spin.set_tooltip_text("Цель (сколько задач)")
            spin.connect("value-changed", lambda w, tid=r["id"]: (
                st.db.execute("UPDATE tags SET epic_goal=? WHERE id=?", (int(w.get_value()), tid)), st.db.commit(),
                GLib.idle_add(self.refresh)))
            row.pack_start(spin, False, False, 0)
            pb = Gtk.ProgressBar(show_text=True, text=f"{r['epic_points']}/{r['epic_goal']}",
                                 fraction=min(1.0, r["epic_points"] / r["epic_goal"]) if r["epic_goal"] else 0,
                                 valign=Gtk.Align.CENTER)
            row.pack_start(pb, True, True, 0)
            if r["epic_goal"] and r["epic_points"] >= r["epic_goal"]:
                row.pack_start(text_button("Завершить", "complete", "success", self.finish_epic, r, small=True),
                               False, False, 0)
        else:
            row.pack_start(Gtk.Box(), True, True, 0)
        row.pack_start(icon_button("edit", "Переименовать", self.rename_tag, r), False, False, 0)
        row.pack_start(icon_button("delete", "Удалить тег из списка", self.delete_tag, r, color="red"), False, False, 0)
        return row

    def on_epic(self, w, r):
        goal = r["epic_goal"] or 10
        if w.get_active():
            self.st.db.execute("UPDATE tags SET epic=1, epic_goal=?, epic_completed=0 WHERE id=?", (goal, r["id"]))
        else:
            self.st.db.execute("UPDATE tags SET epic=0, epic_points=0, epic_goal=0 WHERE id=?", (r["id"],))
        self.st.db.commit()
        GLib.idle_add(self.refresh)

    def finish_epic(self, r):
        self.st.db.execute("UPDATE tags SET epic=0, epic_points=0, epic_goal=0, epic_completed=1 WHERE id=?", (r["id"],))
        self.st.db.commit()
        self.toast("🏆 Эпик завершён!")
        self.refresh()

    def delete_tag(self, r):
        self.st.db.execute("DELETE FROM tags WHERE id=?", (r["id"],))
        self.st.db.commit()
        self.refresh()

    def rename_tag(self, r):
        d = Gtk.Dialog(title="Переименовать тег", transient_for=self, modal=True)
        d.add_button("Отмена", Gtk.ResponseType.CANCEL)
        d.add_button("Переименовать", Gtk.ResponseType.OK)
        style_dialog_buttons(d, "Переименовать")
        entry = Gtk.Entry(text=r["tag"], activates_default=True)
        d.set_default_response(Gtk.ResponseType.OK)
        d.get_content_area().set_border_width(16)
        d.get_content_area().pack_start(entry, False, False, 0)
        d.show_all()
        resp = d.run()
        new = entry.get_text().strip().lstrip("#")
        d.destroy()
        if resp != Gtk.ResponseType.OK or new == r["tag"]:
            return
        if not re.fullmatch(r"\w+", new):
            info(self, "Тег может содержать только буквы, цифры и _")
        elif not self.st.rename_tag(r["tag"], new):
            info(self, f"Тег #{new} уже существует")
        self.refresh()

    # ── отчёт
    def build_report_controls(self):
        sw, box = self.boxes["report"]
        box.pack_start(label("Отчёт", css="page-title"), False, False, 0)
        bar = Gtk.Box(spacing=8)
        self.rep_tag = Gtk.Entry(placeholder_text="Фильтр по тегу (без #)")
        self.rep_tag.connect("changed", lambda *_: self.charts_redraw())
        self.rep_period = Gtk.ComboBoxText()
        for k, v in [("14", "14 дней"), ("30", "30 дней"), ("90", "90 дней"), ("365", "Год"), ("0", "Всё время")]:
            self.rep_period.append(k, v)
        self.rep_period.set_active_id("30")
        self.rep_period.connect("changed", lambda *_: self.charts_redraw())
        bar.pack_start(self.rep_tag, True, True, 0)
        bar.pack_start(self.rep_period, False, False, 0)
        box.pack_start(bar, False, False, 0)
        self.charts = []
        for title in ("Выполнено задач", "Съедено лягушек"):
            lb = label("", markup=True)
            area = Gtk.DrawingArea()
            area.set_size_request(-1, 170)
            area.connect("draw", self.draw_chart, len(self.charts))
            box.pack_start(lb, False, False, 6)
            box.pack_start(area, False, False, 0)
            self.charts.append({"title": title, "label": lb, "area": area, "days": [], "counts": {}})

    def charts_redraw(self):
        st = self.st
        today = date.fromisoformat(st.today())
        n = int(self.rep_period.get_active_id() or "30")
        start = None if n == 0 else (today - timedelta(days=n - 1)).isoformat()
        done, frogs = st.report(self.rep_tag.get_text().strip(), start)
        first = date.fromisoformat(min(done)) if done else today
        begin = today - timedelta(days=n - 1) if n else max(first, today - timedelta(days=1099))
        days = [(begin + timedelta(days=i)).isoformat() for i in range((today - begin).days + 1)]
        for c, counts in zip(self.charts, (done, frogs)):
            c["days"], c["counts"] = days, counts
            c["label"].set_markup(f"{esc(c['title'])}: <b>{sum(counts.values())}</b>")
            c["area"].queue_draw()

    def draw_chart(self, area, cr, idx):
        c = self.charts[idx]
        days, counts = c["days"], c["counts"]
        w, h = area.get_allocated_width(), area.get_allocated_height()
        if not days:
            return False
        left, bottom, top = 30, 18, 6
        ph, pw = h - bottom - top, w - left - 6
        mx = max([1] + [counts.get(d, 0) for d in days])
        cr.set_font_size(10)
        cr.set_source_rgba(*hex_rgba(PAL["muted"]))
        cr.move_to(2, top + 9)
        cr.show_text(str(mx))
        cr.move_to(2, top + ph)
        cr.show_text("0")
        cr.move_to(left, h - 4)
        cr.show_text(days[0][5:])
        cr.move_to(w - 40, h - 4)
        cr.show_text(days[-1][5:])
        cr.set_source_rgba(*hex_rgba(PAL["border"]))
        cr.set_line_width(1)
        cr.move_to(left, top + ph + 0.5)
        cr.line_to(w - 6, top + ph + 0.5)
        cr.stroke()
        bw = pw / len(days)
        cr.set_source_rgba(*hex_rgba(PAL["accent"] if idx == 0 else PAL["green"]))
        for i, d in enumerate(days):
            n = counts.get(d, 0)
            if n:
                bh = n / mx * ph
                cr.rectangle(left + i * bw + bw * 0.12, top + ph - bh, max(1.0, bw * 0.76), bh)
                cr.fill()
        return False

    # ── настройки
    def setting_row(self, title, widget, hint=None):
        row = Gtk.Box(spacing=12)
        row.get_style_context().add_class("todo-row")
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        col.pack_start(label(title), False, False, 0)
        if hint:
            col.pack_start(label(hint, css="muted"), False, False, 0)
        row.pack_start(col, True, True, 6)
        widget.set_valign(Gtk.Align.CENTER)
        row.pack_start(widget, False, False, 0)
        return row

    def build_settings(self):
        sw, box = self.boxes["settings"]
        clear(box)
        st = self.st
        box.pack_start(label("Настройки", css="page-title"), False, False, 0)

        box.pack_start(self.setting_row("Тема", segmented(
            [("dark", "Тёмная"), ("light", "Светлая")], st.s("theme"),
            lambda v: self.set_theme(v) if v != st.s("theme") else None)), False, False, 0)
        box.pack_start(self.setting_row("Неделя начинается с", segmented(
            [("1", "Пн"), ("0", "Вс")], str(st.s("firstDayOfWeek")),
            lambda v: st.set("firstDayOfWeek", int(v)))), False, False, 0)

        start = Gtk.Entry(text=st.s("startTimeOfDay"), max_length=5, width_chars=7)

        def on_start(w, *_):
            tm = w.get_text().strip()
            if mins(tm) is not None and mins(tm) < 24 * 60 and f"{mins(tm) // 60:02d}:{mins(tm) % 60:02d}" != st.s("startTimeOfDay"):
                st.set("startTimeOfDay", f"{mins(tm) // 60:02d}:{mins(tm) % 60:02d}")
                self.refresh()
        start.connect("activate", on_start)
        start.connect("focus-out-event", lambda w, e: (on_start(w), False)[1])
        box.pack_start(self.setting_row("Начало дня", start, "До этого времени ещё «вчера». Формат ЧЧ:ММ, Enter"),
                       False, False, 0)
        switches = [
            ("preserveOrderByTime", "Задачи со временем по порядку времени", None),
            ("showTodayOnAddTodo", "В новой задаче по умолчанию сегодня", None),
            ("newTodosGoFirst", "Новые задачи ставить первыми", None),
            ("askBeforeDelete", "Спрашивать перед удалением", None),
            ("duplicateTagInBreakdown", "Копировать теги при разбиении задачи", None),
        ]
        for key, text, hint in switches:
            sw_ = Gtk.Switch(active=bool(st.s(key)))
            sw_.connect("notify::active", lambda w, _p, k=key: st.set(k, w.get_active()))
            box.pack_start(self.setting_row(text, sw_, hint), False, False, 0)

        box.pack_start(label("Данные", css="group-title"), False, False, 14)
        box.pack_start(label(f"Всё хранится локально в файле:\n{DB_PATH}", css="muted", selectable=True), False, False, 0)
        row = Gtk.Box(spacing=8)
        row.pack_start(text_button("Экспорт в JSON", "up", "secondary", self.export_flow), False, False, 0)
        row.pack_start(text_button("Импорт из JSON", "down", "secondary", self.import_flow), False, False, 0)
        box.pack_start(row, False, False, 6)
        box.show_all()

    def export_flow(self):
        d = Gtk.FileChooserDialog(title="Экспорт", transient_for=self, action=Gtk.FileChooserAction.SAVE)
        d.add_button("Отмена", Gtk.ResponseType.CANCEL)
        d.add_button("Сохранить", Gtk.ResponseType.OK)
        style_dialog_buttons(d, "Сохранить")
        d.set_do_overwrite_confirmation(True)
        d.set_current_name(f"re-todo-{date.today().isoformat()}.json")
        if d.run() == Gtk.ResponseType.OK:
            self.st.export_json(d.get_filename())
            self.toast("Резервная копия сохранена")
        d.destroy()

    def import_flow(self):
        d = Gtk.FileChooserDialog(title="Импорт", transient_for=self, action=Gtk.FileChooserAction.OPEN)
        d.add_button("Отмена", Gtk.ResponseType.CANCEL)
        d.add_button("Открыть", Gtk.ResponseType.OK)
        style_dialog_buttons(d, "Открыть")
        path = d.get_filename() if d.run() == Gtk.ResponseType.OK else None
        d.destroy()
        if not path:
            return
        if ask(self, "Заменить все текущие данные данными из файла?",
               [("Отмена", Gtk.ResponseType.CANCEL), ("Заменить", Gtk.ResponseType.OK)]) != Gtk.ResponseType.OK:
            return
        try:
            self.st.import_json(path)
        except (OSError, ValueError, sqlite3.Error) as e:
            info(self, "Не удалось импортировать", str(e))
            return
        self.refresh()
        self.toast("Данные импортированы")

    # ── обновление
    def refresh(self):
        st = self.st
        self.colors = st.tag_colors()
        over = st.overdue_count()
        if over and self.stack.get_visible_child_name() == "current":
            self.stack.set_visible_child_name("planning")  # сработает notify и обновит страницу
            return
        self.boxes["current"][0].set_visible(not over)  # просрочка: «Сейчас» скрыто, пока не распланируешь
        page = self.stack.get_visible_child_name()
        self.stack.child_set_property(self.boxes["planning"][0], "title",
                                      f"Планирование · {over}" if over else "Планирование")
        if page == "current":
            self.build_current()
        elif page == "planning":
            self.refill_tag_combo(self.plan_tag)
            self.fill_groups(self.plan_list, False, self.search.get_text().strip(), self.plan_tag.get_active_id() or "")
        elif page == "done":
            self.fill_groups(self.done_list, True)
        elif page == "tags":
            self.build_tags()
        elif page == "report":
            self.charts_redraw()
        elif page == "settings":
            self.build_settings()


class ReTodoApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)
        self.win = None
        self.store = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.store = Store(DB_PATH)
        apply_theme(self.store.s("theme"))
        quit_act = Gio.SimpleAction.new("quit", None)
        quit_act.connect("activate", lambda *_: self.quit())
        self.add_action(quit_act)
        self.set_accels_for_action("app.quit", ["<Ctrl>q"])

    def do_activate(self):
        if not self.win:
            self.win = ReTodoWindow(self, self.store)
        self.win.present()


def main():
    GLib.set_prgname("re-todo")
    GLib.set_application_name("Re Todo")
    return ReTodoApp().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
