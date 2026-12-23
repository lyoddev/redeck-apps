"""Re Mind: трей, окно, настройки и всплывающее окошко (GTK3)."""

import json
import math
import os
import random
import socket
import subprocess
import sys
import time
from pathlib import Path

# Под Wayland окно нельзя поставить в угол, поэтому сначала пробуем X11.
os.environ.setdefault("GDK_BACKEND", "x11,wayland")

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator
except (ValueError, ImportError):
    try:
        gi.require_version("AppIndicator3", "0.1")
        from gi.repository import AppIndicator3 as AppIndicator
    except (ValueError, ImportError):
        AppIndicator = None

import mind_core as core_mod  # noqa: E402

APP_ID = "dev.redeck.napominalka"
NAG_SEC = 300
APPS_DIR = Path.home() / ".local" / "share" / "applications"


def button(text, handler):
    b = Gtk.Button(label=text)
    b.connect("clicked", lambda *_: handler())
    return b


def label(text="", wrap=False, dim=False):
    lb = Gtk.Label(label=text, xalign=0)
    if wrap:
        lb.set_line_wrap(True)
        lb.set_max_width_chars(36)
    if dim:
        lb.get_style_context().add_class("dim-label")
    return lb


def box(vertical=False, spacing=8, border=0):
    o = Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL
    b = Gtk.Box(orientation=o, spacing=spacing)
    b.set_border_width(border)
    return b


def clear(container):
    for child in container.get_children():
        child.destroy()


def beep():
    for cmd in (["canberra-gtk-play", "-i", "message"],
                ["paplay", "/usr/share/sounds/freedesktop/stereo/message.oga"]):
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except FileNotFoundError:
            continue


class Popup(Gtk.Window):
    """Окошко в правом нижнем углу. Фокус не забирает."""

    def __init__(self):
        super().__init__(title="Re Mind")
        self.set_decorated(False)
        self.set_keep_above(True)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)
        self.stick()
        self.set_size_request(360, -1)
        self.connect("delete-event", lambda *_: True)
        self.connect("size-allocate", lambda *_: self.place())
        frame = Gtk.Frame()
        self.body = box(True, 12, 14)
        frame.add(self.body)
        self.add(frame)

    def place(self):
        display = Gdk.Display.get_default()
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        area = monitor.get_workarea()
        w, h = self.get_size()
        self.move(area.x + area.width - w - 16, area.y + area.height - h - 16)

    def fill(self, rows):
        clear(self.body)
        for row in rows:
            self.body.pack_start(row, False, False, 0)
        self.body.show_all()
        self.resize(360, 1)
        self.show_all()
        self.place()


class MainWindow(Gtk.Window):
    def __init__(self, app):
        super().__init__(title="Re Mind")
        self.app = app
        self.rows = {}
        self.pause_btn = None
        self.set_default_size(420, 360)
        self.connect("delete-event", lambda *_: self.hide() or True)
        self.connect("key-press-event", self.on_key)
        outer = box(True, 12, 12)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.list = box(True, 14)
        scroll.add(self.list)
        outer.pack_start(scroll, True, True, 0)
        bar = box()
        bar.pack_start(button("Сделал всё", lambda: app.act("done")), False, False, 0)
        self.pause_btn = button("", app.toggle_pause)
        bar.pack_start(self.pause_btn, False, False, 0)
        bar.pack_end(button("Настройки…", app.open_settings), False, False, 0)
        outer.pack_start(bar, False, False, 0)
        self.add(outer)

    def on_key(self, _, event):
        ctrl = event.state & Gdk.ModifierType.CONTROL_MASK
        if event.keyval == Gdk.KEY_Escape or (ctrl and event.keyval == Gdk.KEY_w):
            self.hide()
        elif ctrl and event.keyval == Gdk.KEY_q:
            self.app.quit()
        elif ctrl and event.keyval == Gdk.KEY_comma:
            self.app.open_settings()
        else:
            return False
        return True

    def rebuild(self):
        clear(self.list)
        self.rows = {}
        active = self.app.core.active()
        if not active:
            self.list.pack_start(label("Нет включённых напоминаний"), False, False, 0)
        for r in active:
            row = box(True, 4)
            head = box()
            left = label(dim=True)
            head.pack_start(label(r["title"]), True, True, 0)
            head.pack_start(left, False, False, 0)
            head.pack_start(button("Сделал", lambda i=r["id"]: self.app.act("done", [i])),
                            False, False, 0)
            bar = Gtk.ProgressBar()
            row.pack_start(head, False, False, 0)
            row.pack_start(bar, False, False, 0)
            self.list.pack_start(row, False, False, 0)
            self.rows[r["id"]] = (left, bar)
        self.list.show_all()

    def refresh(self):
        for r in self.app.core.active():
            left_label, bar = self.rows[r["id"]]
            left = self.app.core.left(r)
            left_label.set_text(core_mod.fmt_left(left))
            bar.set_fraction(max(0.0, min(1.0, 1 - left / (r["every_min"] * 60))))


class Settings(Gtk.Window):
    def __init__(self, app):
        super().__init__(title="Re Mind: настройки")
        self.app = app
        self.items = []
        self.set_default_size(520, 480)
        self.set_transient_for(app.window)
        self.connect("key-press-event",
                     lambda _, e: self.destroy() if e.keyval == Gdk.KEY_Escape else False)
        cfg = app.core.cfg

        outer = box(True, 10, 12)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.list = box(True, 8)
        scroll.add(self.list)
        outer.pack_start(scroll, True, True, 0)
        for r in cfg["reminders"]:
            self.add_item(r)

        add = button("Добавить", lambda: self.add_item(
            {"title": "", "every_min": 60, "enabled": True, "phrases": []}))
        add.set_halign(Gtk.Align.START)
        outer.pack_start(add, False, False, 0)

        line = box()
        line.pack_start(label("Откладывать на, мин"), False, False, 0)
        self.snooze = Gtk.SpinButton.new_with_range(1, 120, 1)
        self.snooze.set_value(cfg["snooze_min"])
        line.pack_start(self.snooze, False, False, 0)
        outer.pack_start(line, False, False, 0)

        self.sound = Gtk.CheckButton(label="Звук")
        self.sound.set_active(cfg["sound"])
        self.auto = Gtk.CheckButton(label="Запускать при входе в систему")
        self.auto.set_active(cfg["autostart"])
        outer.pack_start(self.sound, False, False, 0)
        outer.pack_start(self.auto, False, False, 0)

        bar = box()
        bar.pack_end(button("Сохранить", self.save), False, False, 0)
        bar.pack_end(button("Отмена", self.destroy), False, False, 0)
        outer.pack_start(bar, False, False, 0)
        self.add(outer)
        self.show_all()

    def add_item(self, r):
        frame = Gtk.Frame()
        inner = box(True, 6, 8)
        top = box()
        title = Gtk.Entry(text=r["title"], placeholder_text="Название")
        spin = Gtk.SpinButton.new_with_range(1, 720, 1)
        spin.set_value(r["every_min"])
        on = Gtk.CheckButton(label="Включено")
        on.set_active(r.get("enabled", True))
        phrases = Gtk.Entry(text=" | ".join(r.get("phrases", [])),
                            placeholder_text="Фразы через |")
        item = {"id": r.get("id") or f"r{time.time_ns()}", "frame": frame,
                "title": title, "spin": spin, "on": on, "phrases": phrases}
        top.pack_start(title, True, True, 0)
        top.pack_start(spin, False, False, 0)
        top.pack_start(label("мин"), False, False, 0)
        top.pack_start(on, False, False, 0)
        top.pack_start(button("Удалить", lambda: self.remove_item(item)), False, False, 0)
        inner.pack_start(top, False, False, 0)
        inner.pack_start(phrases, False, False, 0)
        frame.add(inner)
        self.items.append(item)
        self.list.pack_start(frame, False, False, 0)
        frame.show_all()

    def remove_item(self, item):
        self.items.remove(item)
        item["frame"].destroy()

    def save(self):
        self.snooze.update()
        reminders = []
        for it in self.items:
            it["spin"].update()
            title = it["title"].get_text().strip()
            if not title:
                continue
            reminders.append({
                "id": it["id"], "title": title,
                "every_min": it["spin"].get_value_as_int(),
                "enabled": it["on"].get_active(),
                "phrases": [p.strip() for p in it["phrases"].get_text().split("|") if p.strip()],
            })
        core = self.app.core
        core.cfg.update(reminders=reminders, snooze_min=self.snooze.get_value_as_int(),
                        sound=self.sound.get_active(), autostart=self.auto.get_active())
        core.save_config()
        core.sync_state()
        core_mod.apply_autostart(core.cfg["autostart"])
        self.app.rebuild()
        self.destroy()


class App:
    def __init__(self, server, background):
        self.core = core_mod.Core()
        self.core.save_config()
        if self.core.cfg["autostart"]:
            core_mod.apply_autostart(True)
        self.phrases = {}
        self.shown = []
        self.last_nag = 0
        self.settings = None
        self.window = MainWindow(self)
        self.popup = Popup()
        self.note = None
        self.make_tray()
        self.server = server
        GLib.io_add_watch(server.fileno(), GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN,
                          self.on_command)
        self.rebuild()
        GLib.timeout_add_seconds(1, self.tick)
        if not background:
            self.show()

    def make_tray(self):
        menu = Gtk.Menu()
        self.status_item = Gtk.MenuItem(label="")
        self.status_item.set_sensitive(False)
        self.pause_item = Gtk.MenuItem(label="")
        self.pause_item.connect("activate", lambda *_: self.toggle_pause())
        items = [self.status_item]
        for text, handler in (("Открыть", self.show), ("Настройки…", self.open_settings)):
            item = Gtk.MenuItem(label=text)
            item.connect("activate", lambda _, h=handler: h())
            items.append(item)
        quit_item = Gtk.MenuItem(label="Выход")
        quit_item.connect("activate", lambda *_: self.quit())
        items += [self.pause_item, Gtk.SeparatorMenuItem(), quit_item]
        for item in items:
            menu.append(item)
        menu.show_all()
        self.menu = menu
        self.indicator = None
        if AppIndicator:
            self.indicator = AppIndicator.Indicator.new(
                APP_ID, "appointment-soon-symbolic",
                AppIndicator.IndicatorCategory.APPLICATION_STATUS)
            self.indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)
            self.indicator.set_menu(menu)
        else:
            print("Нет AppIndicator, значка в трее не будет", file=sys.stderr)

    def show(self):
        self.window.show_all()
        self.window.present()
        self.tick()

    def open_settings(self):
        if self.settings:
            self.settings.present()
            return
        self.settings = Settings(self)
        self.settings.connect("destroy", lambda *_: setattr(self, "settings", None))

    def quit(self):
        Gtk.main_quit()

    def rebuild(self):
        self.window.rebuild()
        self.shown = []
        self.tick()

    def act(self, name, ids=None):
        getattr(self.core, name)(ids)
        self.tick()

    def toggle_pause(self):
        self.core.pause(0 if self.core.pause_left() else 60)
        self.tick()

    def popup_row(self, rem):
        options = rem.get("phrases") or [rem["title"]]
        if rem["id"] not in self.phrases:
            self.phrases[rem["id"]] = random.choice(options)
        row = box(True, 4)
        row.pack_start(label(rem["title"]), False, False, 0)
        row.pack_start(label(self.phrases[rem["id"]], wrap=True, dim=True), False, False, 0)
        buttons = box()
        buttons.pack_start(button("Сделал", lambda: self.act("done", [rem["id"]])),
                           False, False, 0)
        buttons.pack_start(button(f"Через {self.core.cfg['snooze_min']} мин",
                                  lambda: self.act("snooze", [rem["id"]])), False, False, 0)
        row.pack_start(buttons, False, False, 0)
        return row

    def sync_popup(self):
        due = self.core.due()
        ids = [r["id"] for r in due]
        now = time.time()
        for rid in list(self.phrases):
            if rid not in ids:
                del self.phrases[rid]
        if not ids:
            self.popup.hide()
        elif ids != self.shown:
            rows = [self.popup_row(r) for r in due]
            if len(due) > 1:
                rows.append(button("Сделал всё", lambda: self.act("done", ids)))
            self.popup.fill(rows)
            if set(ids) - set(self.shown) and self.core.cfg["sound"]:
                beep()
            self.last_nag = now
        elif now - self.last_nag > NAG_SEC:
            self.last_nag = now
            self.popup.present()
            if self.core.cfg["sound"]:
                beep()
        self.shown = ids

    def notify(self, text):
        """Разовое окошко для цепочек: re-mind --notify "готово"."""
        if self.note:
            self.note.destroy()
        self.note = Popup()
        ok = button("Закрыть", self.note.destroy)
        ok.set_halign(Gtk.Align.START)
        self.note.fill([label(text, wrap=True), ok])
        self.note.connect("destroy", lambda w: setattr(self, "note", None)
                          if self.note is w else None)
        if self.core.cfg["sound"]:
            beep()

    def tick(self):
        core = self.core
        self.sync_popup()
        pause = core.pause_left()
        pause_text = "Снять паузу" if pause else "Пауза на 1 час"
        self.pause_item.set_label(pause_text)
        self.window.pause_btn.set_label(pause_text)
        if self.window.get_visible():
            self.window.refresh()
        active = core.active()
        if pause:
            status = "Пауза, ещё " + core_mod.fmt_min(math.ceil(pause / 60))
        elif core.due():
            status = "Пора: " + ", ".join(r["title"] for r in core.due())
        elif active:
            r = min(active, key=core.left)
            status = f"{r['title']} {core_mod.fmt_left(core.left(r))}"
        else:
            status = "Нет напоминаний"
        self.status_item.set_label(status)
        return True

    def on_command(self, *_):
        conn, _addr = self.server.accept()
        with conn:
            conn.settimeout(1)
            try:
                with conn.makefile("rb") as f:
                    name, arg = json.loads(f.readline())
                if name == "show":
                    self.show()
                    reply = (0, "")
                elif name == "ping":
                    reply = (0, "")
                elif name == "quit":
                    GLib.idle_add(self.quit)
                    reply = (0, "")
                elif name == "notify":
                    self.notify(arg)
                    reply = (0, "")
                else:
                    reply = self.core.command(name, arg)
                    self.tick()
                conn.sendall(json.dumps(reply).encode() + b"\n")
            except (OSError, ValueError) as e:
                print("Команда не выполнена:", e, file=sys.stderr)
        return True


def remove_old_launcher():
    """Старая версия сама создавала ярлык, из-за этого в меню было бы два."""
    old = APPS_DIR / "napominalka.desktop"
    if old.exists() and (APPS_DIR / f"{APP_ID}.desktop").exists():
        old.unlink()
        (Path.home() / ".local/share/icons/hicolor/scalable/apps/napominalka-tray.svg"
         ).unlink(missing_ok=True)


def run(background=False):
    GLib.set_prgname(APP_ID)
    GLib.set_application_name("Re Mind")
    if not Gtk.init_check()[0]:
        print("Нет графического сеанса", file=sys.stderr)
        return 1
    Gtk.Window.set_default_icon_name("napominalka")
    path = core_mod.SOCK_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)  # сюда попадаем, только если никто не отвечает
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen()
    remove_old_launcher()
    keep = App(server, background)  # noqa: F841
    try:
        Gtk.main()
    finally:
        server.close()
        path.unlink(missing_ok=True)
    return 0
