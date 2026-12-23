"""Ядро Re Clip: история буфера обмена и автозапуск. Без GTK, годится и для CLI."""

import json
import os
import sys
import time
from pathlib import Path

APP_ID = "io.redeck.ReClip"   # он же DESKTOP_ID в app.conf и имя иконки
CMD_NAME = "re-clip"          # ID в app.conf: команда в ~/.local/bin
DATA_DIR = Path.home() / ".local" / "share" / "re-clip"
HISTORY = DATA_DIR / "history.json"
AUTOSTART_FILE = Path.home() / ".config" / "autostart" / f"{APP_ID}.desktop"
MAX_ITEMS = 300        # сколько записей хранить (закреплённые не считаются)
MAX_LEN = 50000        # слишком длинные тексты не записываем
SECRET_HINTS = {"x-kde-passwordmanagerhint"}


class History:
    """Список записей {"t": текст, "pin": закреплено, "ts": время}, новые первыми.

    Перед каждым изменением файл перечитывается, чтобы окно, фоновый процесс
    и командная строка не затирали друг другу записи.
    """

    def __init__(self):
        self.items = []
        self.load()

    def load(self):
        try:
            data = json.loads(HISTORY.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.items = []
            return
        except Exception:
            # файл повреждён: не затираем его молча, откладываем в сторону
            try:
                os.replace(HISTORY, HISTORY.with_suffix(".bad"))
            except OSError:
                pass
            self.items = []
            return
        self.items = [i for i in data if isinstance(i, dict) and isinstance(i.get("t"), str)]

    def save(self):
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            os.chmod(DATA_DIR, 0o700)
            tmp = HISTORY.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.items, f, ensure_ascii=False)
            os.replace(tmp, HISTORY)
        except Exception as exc:
            print("Не удалось сохранить историю:", exc, file=sys.stderr)

    def add(self, text):
        self.load()
        for i, it in enumerate(self.items):
            if it["t"] == text:
                it["ts"] = time.time()
                self.items.insert(0, self.items.pop(i))
                self.save()
                return
        self.items.insert(0, {"t": text, "pin": False, "ts": time.time()})
        self._trim()
        self.save()

    def _trim(self):
        unpinned = [i for i in self.items if not i.get("pin")]
        extra = len(unpinned) - MAX_ITEMS
        if extra > 0:
            drop = {id(x) for x in unpinned[-extra:]}
            self.items = [i for i in self.items if id(i) not in drop]

    def view(self):
        """Для окна: сначала закреплённые, потом остальные."""
        pinned = [i for i in self.items if i.get("pin")]
        rest = [i for i in self.items if not i.get("pin")]
        return pinned + rest

    def toggle_pin(self, text):
        self.load()
        for it in self.items:
            if it["t"] == text:
                it["pin"] = not it.get("pin", False)
        self.save()

    def remove(self, text):
        self.load()
        self.items = [i for i in self.items if i["t"] != text]
        self.save()

    def clear_unpinned(self):
        self.load()
        self.items = [i for i in self.items if i.get("pin")]
        self.save()


# ---------- автозапуск ----------
def launch_command():
    """Чем запускать программу: командой из установщика, а если её нет, самим скриптом."""
    exe = Path.home() / ".local" / "bin" / CMD_NAME
    if exe.exists():
        return str(exe)
    script = Path(__file__).resolve().parent / "re_clip.py"
    return f"{sys.executable} {script}"


def autostart_enabled():
    try:
        lines = AUTOSTART_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    off = {"X-GNOME-Autostart-enabled=false", "Hidden=true"}
    return not any(line.strip() in off for line in lines)


def set_autostart(on):
    """Включает или выключает запуск при входе. Файл такой же, как делает install.sh."""
    if not on:
        try:
            AUTOSTART_FILE.unlink()
        except FileNotFoundError:
            pass
        return
    AUTOSTART_FILE.parent.mkdir(parents=True, exist_ok=True)
    AUTOSTART_FILE.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Re Clip\n"
        f"Exec={launch_command()} --background\n"
        f"Icon={APP_ID}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n",
        encoding="utf-8")
