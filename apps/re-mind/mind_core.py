"""Re Mind: настройки, таймеры и команды. Без окон и без GTK."""

import copy
import json
import math
import os
import socket
import sys
import time
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "napominalka"
CONFIG_PATH = CONFIG_DIR / "config.json"
STATE_PATH = CONFIG_DIR / "state.json"
AUTOSTART_PATH = Path.home() / ".config" / "autostart" / "io.redeck.ReMind.desktop"
SOCK_PATH = Path(os.environ.get("XDG_RUNTIME_DIR") or CONFIG_DIR) / "napominalka.sock"
MAIN = Path(__file__).resolve().parent / "re_mind.py"
PAUSE_KEY = "_paused_until"

DEFAULTS = {
    "snooze_min": 15,
    "sound": True,
    "autostart": None,
    "reminders": [
        {"id": "stretch", "title": "Размяться", "every_min": 100, "enabled": True,
         "phrases": ["Встань и потянись", "Разомни шею и плечи",
                     "Пройдись хотя бы минуту"]},
        {"id": "water", "title": "Выпить воды", "every_min": 100, "enabled": True,
         "phrases": ["Выпей стакан воды", "Вода рядом? Самое время"]},
        {"id": "eyes", "title": "Глаза", "every_min": 20, "enabled": True,
         "phrases": ["Посмотри вдаль секунд 20", "Отведи взгляд от экрана и поморгай"]},
    ],
}


def load_json(path, default):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default


def write_text(path, text):
    """Запись через временный файл: при обрыве не останется огрызка."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def fmt_min(minutes):
    h, m = divmod(int(minutes), 60)
    if h and m:
        return f"{h} ч {m} мин"
    return f"{h} ч" if h else f"{m} мин"


def fmt_left(sec):
    return "пора" if sec <= 0 else "через " + fmt_min(math.ceil(sec / 60))


def apply_autostart(enabled):
    if not enabled:
        AUTOSTART_PATH.unlink(missing_ok=True)
        return
    text = ("[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Re Mind\n"
            f'Exec="{sys.executable}" "{MAIN}" --background\n'
            "Icon=io.redeck.ReMind\n"
            "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n"
            "X-GNOME-Autostart-Delay=5\n")
    write_text(AUTOSTART_PATH, text)


class Core:
    def __init__(self):
        self.cfg = copy.deepcopy(DEFAULTS)
        self.cfg.update(load_json(CONFIG_PATH, {}))
        if self.cfg["autostart"] is None:
            self.cfg["autostart"] = AUTOSTART_PATH.exists()
        self.state = load_json(STATE_PATH, {})
        self.sync_state()

    def save_config(self):
        write_text(CONFIG_PATH, json.dumps(self.cfg, ensure_ascii=False, indent=1))

    def save_state(self):
        write_text(STATE_PATH, json.dumps(self.state, ensure_ascii=False, indent=1))

    def active(self):
        return [r for r in self.cfg["reminders"] if r.get("enabled", True)]

    def sync_state(self):
        """У каждого включённого напоминания есть срок не дальше его интервала."""
        now = time.time()
        for r in self.active():
            limit = now + r["every_min"] * 60
            self.state[r["id"]] = min(self.state.get(r["id"], limit), limit)
        self.save_state()

    def left(self, rem):
        return self.state.get(rem["id"], 0) - time.time()

    def pause_left(self):
        return max(0, self.state.get(PAUSE_KEY, 0) - time.time())

    def due(self):
        if self.pause_left():
            return []
        return [r for r in self.active() if self.left(r) <= 0]

    def find(self, key):
        """Напоминание по id или названию."""
        for r in self.active():
            if key.casefold() in (r["id"].casefold(), r["title"].casefold()):
                return r
        return None

    def done(self, ids=None):
        for r in self.active():
            if ids is None or r["id"] in ids:
                self.state[r["id"]] = time.time() + r["every_min"] * 60
        self.save_state()

    def snooze(self, ids=None):
        for r in self.active():
            if ids is None or r["id"] in ids:
                self.state[r["id"]] = time.time() + self.cfg["snooze_min"] * 60
        self.save_state()

    def pause(self, minutes):
        self.state[PAUSE_KEY] = time.time() + minutes * 60 if minutes else 0
        self.save_state()

    def status(self):
        lines = []
        if self.pause_left():
            lines.append("пауза, ещё " + fmt_min(math.ceil(self.pause_left() / 60)))
        for r in self.active():
            lines.append(f"{r['id']}\t{r['title']}\t{fmt_left(self.left(r))}")
        return "\n".join(lines) or "нет включённых напоминаний"

    def command(self, name, arg=None):
        """Общая часть команд. Возвращает (код выхода, текст)."""
        if name in ("done", "snooze"):
            ids = None
            if arg:
                rem = self.find(arg)
                if not rem:
                    return 1, f"нет такого напоминания: {arg}"
                ids = [rem["id"]]
            getattr(self, name)(ids)
        elif name == "pause":
            self.pause(int(arg))
        elif name != "status":
            return 1, f"неизвестная команда: {name}"
        return 0, self.status()


def send(name, arg=None):
    """Передать команду работающей программе. None, если она не запущена."""
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(3)
        try:
            s.connect(str(SOCK_PATH))
        except (FileNotFoundError, ConnectionRefusedError):
            return None
        s.sendall(json.dumps([name, arg]).encode() + b"\n")
        with s.makefile("rb") as f:
            line = f.readline()
    if not line:
        return 1, "программа не ответила"
    return tuple(json.loads(line))
