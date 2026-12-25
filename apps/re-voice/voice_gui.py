"""Окно и фоновая работа Re Voice (GTK3, X11, системная тема)."""

import sys
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

try:  # значок в трее: нужен пакет gir1.2-ayatanaappindicator3-0.1
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator  # noqa: E402
except (ValueError, ImportError):
    AppIndicator = None

from pynput import keyboard  # noqa: E402

import voice_core as core  # noqa: E402

KEY_NAMES = {
    "Key.ctrl_r": "Правый Ctrl", "Key.ctrl_l": "Левый Ctrl",
    "Key.alt_r": "Правый Alt", "Key.alt_l": "Левый Alt", "Key.alt_gr": "Alt Gr",
    "Key.shift_r": "Правый Shift", "Key.shift_l": "Левый Shift",
    "Key.cmd": "Super", "Key.cmd_r": "Правый Super",
    "Key.pause": "Pause", "Key.scroll_lock": "Scroll Lock", "Key.menu": "Menu",
    "Key.caps_lock": "Caps Lock", "Key.insert": "Insert",
}

# цвет точки статуса на значке трея
DOTS = {"loading": "#8B8FA3", "ready": "#3ECF8E", "rec": "#E5484D",
        "busy": "#F5A524", "error": "#E5484D"}


def key_to_str(k):
    if isinstance(k, keyboard.Key):
        return "Key." + k.name
    if isinstance(k, keyboard.KeyCode):
        if k.char:
            return "char:" + k.char.lower()
        return f"vk:{k.vk}"
    return str(k)


def key_label(s):
    if s in KEY_NAMES:
        return KEY_NAMES[s]
    if s.startswith("Key."):
        return s[4:].upper()
    if s.startswith("char:"):
        return s[5:].upper()
    return "клавиша " + s


def ui(fn, *args):
    """Выполнить в главном потоке (из потоков pynput и распознавания)."""
    GLib.idle_add(lambda: (fn(*args), False)[1])


def tray_svg(dot):
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="20 20 110 110" width="128" height="128">'
        '<rect x="61" y="34" width="28" height="50" rx="14" fill="#FFFFFF"/>'
        '<g fill="none" stroke="#FFFFFF" stroke-width="7" stroke-linecap="round">'
        '<path d="M51 72 A24 24 0 0 0 99 72"/><path d="M75 96 V112"/><path d="M61 114 H89"/>'
        '<path d="M24 64 V84"/><path d="M37 54 V94"/><path d="M113 54 V94"/><path d="M126 64 V84"/>'
        '</g>'
        '<circle cx="112" cy="112" r="19" fill="#14151C"/>'
        f'<circle cx="112" cy="112" r="14" fill="{dot}"/></svg>')


def write_tray_icons():
    d = core.CACHE_DIR / "tray"
    d.mkdir(parents=True, exist_ok=True)
    for name, dot in DOTS.items():
        f = d / f"re-voice-{name}.svg"
        text = tray_svg(dot)
        try:
            if not f.exists() or f.read_text() != text:
                f.write_text(text)
        except OSError as exc:
            print("Не записать значок трея:", exc, file=sys.stderr)
    return d


CSS = b"""
#re-voice-overlay { background-color: transparent; }
#re-voice-overlay-label { background-color: rgba(20, 21, 28, 0.92); border-radius: 18px;
    padding: 10px 24px; font-size: 16px; font-weight: 600; color: #e8e9f0; }
#re-voice-overlay-label.ok { color: #3ecf8e; }
#re-voice-overlay-label.warn { color: #f5a524; }
#re-voice-overlay-label.err { color: #ff6b70; }
"""


class Overlay(Gtk.Window):
    """Плашка внизу экрана. Не забирает фокус, чтобы текст вставился куда надо."""

    def __init__(self):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.set_name("re-voice-overlay")
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)
        self.set_app_paintable(True)
        self.set_decorated(False)
        self.set_accept_focus(False)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.label = Gtk.Label()
        self.label.set_name("re-voice-overlay-label")
        self.add(self.label)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def show_text(self, text, kind="info"):
        ctx = self.label.get_style_context()
        for k in ("ok", "warn", "err"):
            ctx.remove_class(k)
        if kind != "info":
            ctx.add_class(kind)
        self.label.set_text(text)
        self.resize(1, 1)
        width = self.get_preferred_width()[1]
        display = Gdk.Display.get_default()
        mon = display.get_primary_monitor() or display.get_monitor(0)
        geo = mon.get_geometry()
        self.move(geo.x + (geo.width - width) // 2, geo.y + geo.height - 130)
        self.show_all()
        gw = self.get_window()
        if gw is not None:
            gw.set_pass_through(True)   # клики проходят насквозь


class SettingsWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Re Voice")
        self.app = app
        self.set_default_size(460, -1)
        self.set_position(Gtk.WindowPosition.CENTER)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_border_width(16)
        self.add(box)

        self.status = Gtk.Label(xalign=0)
        self.status.get_style_context().add_class("dim-label")
        box.pack_start(self.status, False, False, 0)

        self.key_label = Gtk.Label(label=key_label(app.cfg["hotkey"]), xalign=0)
        self.key_btn = Gtk.Button(label="Изменить")
        self.key_btn.connect("clicked", self.begin_capture)
        row = Gtk.Box(spacing=8)
        row.pack_start(Gtk.Label(label="Клавиша для диктовки (держать):", xalign=0),
                       False, False, 0)
        row.pack_start(self.key_label, False, False, 0)
        row.pack_end(self.key_btn, False, False, 0)
        box.pack_start(row, False, False, 0)

        self.term = Gtk.ComboBoxText()
        self.term.append("ctrl+v", "Ctrl+V (как везде)")
        self.term.append("ctrl+shift+v", "Ctrl+Shift+V (в терминалах по умолчанию)")
        self.term.set_active_id(app.cfg["terminal_paste"])
        self.term.connect("changed", self.on_term)
        row = Gtk.Box(spacing=8)
        row.pack_start(Gtk.Label(label="Вставка в терминале:", xalign=0), False, False, 0)
        row.pack_start(self.term, True, True, 0)
        box.pack_start(row, False, False, 0)

        self.restore = Gtk.CheckButton(label="Возвращать прежний буфер обмена после вставки")
        self.restore.set_active(app.cfg["restore_clipboard"])
        self.restore.connect("toggled", self.on_restore)
        box.pack_start(self.restore, False, False, 0)

        self.auto = Gtk.CheckButton(label="Запускать при входе")
        self.auto.set_active(core.autostart_enabled())
        self.auto.connect("toggled", lambda b: app.set_autostart(b.get_active()))
        box.pack_start(self.auto, False, False, 0)

        hint = Gtk.Label(
            label="Язык определяется сам. Совсем короткие нажатия клавиши игнорируются, "
                  "а если нажать другую клавишу вместе с этой, запись отменится "
                  "(чтобы не мешать шорткатам).", xalign=0)
        hint.set_line_wrap(True)
        hint.get_style_context().add_class("dim-label")
        box.pack_start(hint, False, False, 0)

        timings = Gtk.Button(label="Замеры скорости…")
        timings.connect("clicked", lambda *_: app.show_timings())
        bar = Gtk.Box()
        bar.pack_start(timings, False, False, 0)
        box.pack_start(bar, False, False, 0)

        self.connect("delete-event", lambda *_: (self.hide() or True))
        self.connect("key-press-event", self.on_key)

    def on_key(self, _w, event):
        if event.keyval == Gdk.KEY_Escape and not self.app.capturing:
            self.hide()
            return True
        return False

    def set_status(self, text):
        self.status.set_text(text)

    def begin_capture(self, _btn):
        self.key_btn.set_label("Нажми клавишу… (Esc отмена)")
        self.app.capturing = True

    def on_captured(self, s):
        self.key_btn.set_label("Изменить")
        if s == "Key.esc":
            return
        self.app.cfg["hotkey"] = s
        self.app.save()
        self.key_label.set_text(key_label(s))

    def on_term(self, combo):
        self.app.cfg["terminal_paste"] = combo.get_active_id()
        self.app.save()

    def on_restore(self, button):
        self.app.cfg["restore_clipboard"] = button.get_active()
        self.app.save()


class TimingsWindow(Gtk.Window):
    """Замеры скорости: можно скопировать и показать, где тормозит."""

    def __init__(self, app):
        super().__init__(title="Re Voice: замеры скорости")
        self.app = app
        self.set_default_size(900, 460)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(10)
        self.add(box)
        scroller = Gtk.ScrolledWindow()
        self.view = Gtk.TextView()
        self.view.set_editable(False)
        self.view.set_monospace(True)
        self.view.set_wrap_mode(Gtk.WrapMode.NONE)
        scroller.add(self.view)
        box.pack_start(scroller, True, True, 0)
        bar = Gtk.Box(spacing=8)
        refresh = Gtk.Button(label="Обновить")
        refresh.connect("clicked", lambda *_: self.refresh())
        copy = Gtk.Button(label="Копировать")
        copy.connect("clicked", self.copy)
        bar.pack_start(refresh, False, False, 0)
        bar.pack_start(copy, False, False, 0)
        box.pack_start(bar, False, False, 0)
        self.connect("delete-event", lambda *_: (self.hide() or True))
        self.connect("show", lambda *_: self.refresh())

    def refresh(self):
        self.view.get_buffer().set_text(self.app.timings_report())

    def copy(self, _btn):
        buf = self.view.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text, -1)


class ReVoice(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=core.APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.cfg = None
        self.engine = None
        self.rec = None
        self.overlay = None
        self.settings = None
        self.timings_win = None
        self.listener = None
        self.indicator = None
        self.status_item = None
        self.autostart_item = None
        self.dictation = None
        self.state = "loading"
        self.status_text = "Загружаю модель…"
        self.model_ready = False
        self.recording = False
        self.busy = False
        self.held = False
        self.capturing = False
        self.syncing = False
        self.t0 = 0.0
        self.tick_id = 0
        self.hide_id = 0

    # --- запуск ---
    def do_startup(self):
        Gtk.Application.do_startup(self)
        Gtk.Window.set_default_icon_name(core.APP_ID)
        self.cfg = core.load_config()
        core.save_config(self.cfg)
        if self.cfg["autostart"]:
            core.set_autostart(True)   # заодно обновляет путь после переустановки
        self.engine = core.Engine(self.cfg["cpu_threads"])
        self.rec = core.Recorder()
        self.overlay = Overlay()
        self.setup_tray()
        self.listener = keyboard.Listener(on_press=self.on_press, on_release=self.on_release)
        self.listener.start()
        threading.Thread(target=self.load_model, daemon=True).start()
        self.hold()

    def do_shutdown(self):
        try:
            if self.listener is not None:
                self.listener.stop()
            if self.recording:
                self.rec.stop()
        finally:
            Gtk.Application.do_shutdown(self)

    def do_command_line(self, cmdline):
        args = cmdline.get_arguments()[1:]
        if "--quit" in args:
            self.quit()
            return 0
        if "--background" not in args:
            self.show_settings()
        return 0

    def setup_tray(self):
        if AppIndicator is None:
            print("Значка в трее не будет: нет gir1.2-ayatanaappindicator3-0.1. "
                  "Окно открывается командой re-voice.", file=sys.stderr)
            return
        try:
            icons = write_tray_icons()
            self.indicator = AppIndicator.Indicator.new_with_path(
                core.APP_ID, "re-voice-loading",
                AppIndicator.IndicatorCategory.APPLICATION_STATUS, str(icons))
            self.indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)
            self.indicator.set_title("Re Voice")
            menu = Gtk.Menu()
            self.status_item = Gtk.MenuItem(label=self.status_text)
            self.status_item.set_sensitive(False)
            settings = Gtk.MenuItem(label="Настройки…")
            settings.connect("activate", lambda *_: self.show_settings())
            timings = Gtk.MenuItem(label="Замеры скорости…")
            timings.connect("activate", lambda *_: self.show_timings())
            self.autostart_item = Gtk.CheckMenuItem(label="Запускать при входе")
            self.autostart_item.set_active(core.autostart_enabled())
            self.autostart_item.connect(
                "toggled", lambda it: self.set_autostart(it.get_active()))
            quit_item = Gtk.MenuItem(label="Выход")
            quit_item.connect("activate", lambda *_: self.quit())
            for item in (self.status_item, Gtk.SeparatorMenuItem(), settings, timings,
                         self.autostart_item, Gtk.SeparatorMenuItem(), quit_item):
                menu.append(item)
            menu.show_all()
            self.indicator.set_menu(menu)
            self.indicator.set_secondary_activate_target(settings)
        except Exception as exc:
            print("Значок в трее недоступен:", exc, file=sys.stderr)
            self.indicator = None

    # --- окна ---
    def show_settings(self):
        if self.settings is None:
            self.settings = SettingsWindow(self)
            self.settings.set_status(self.status_text)
        self.settings.auto.set_active(core.autostart_enabled())
        self.settings.show_all()
        self.settings.present()

    def show_timings(self):
        if self.timings_win is None:
            self.timings_win = TimingsWindow(self)
        self.timings_win.show_all()
        self.timings_win.present()

    def save(self):
        core.save_config(self.cfg)

    def set_autostart(self, on):
        if self.syncing:
            return
        try:
            core.set_autostart(on)
            self.cfg["autostart"] = on
            self.save()
        except OSError as exc:
            print("Не удалось изменить автозапуск:", exc, file=sys.stderr)
            self.flash("Не получилось изменить автозапуск", "err", 3000)
        self.syncing = True
        try:
            real = core.autostart_enabled()
            if self.autostart_item is not None:
                self.autostart_item.set_active(real)
            if self.settings is not None:
                self.settings.auto.set_active(real)
        finally:
            self.syncing = False

    # --- состояние ---
    def set_state(self, state, text):
        self.state = state
        self.status_text = text
        if self.indicator is not None:
            self.indicator.set_icon_full(f"re-voice-{state}", "Re Voice: " + text)
        if self.status_item is not None:
            self.status_item.set_label(text)
        if self.settings is not None:
            self.settings.set_status(text)

    def flash(self, text, kind="info", ms=1800):
        self.overlay.show_text(text, kind)
        if self.hide_id:
            GLib.source_remove(self.hide_id)
        self.hide_id = GLib.timeout_add(ms, self._hide_overlay)

    def _hide_overlay(self):
        self.hide_id = 0
        self.overlay.hide()
        return False

    def hide_now(self):
        if self.hide_id:
            GLib.source_remove(self.hide_id)
            self.hide_id = 0
        self.overlay.hide()

    # --- модель ---
    def load_model(self):
        def progress(p):
            ui(self.set_state, "loading", f"Скачиваю модель: {p}%")
        try:
            self.engine.load(progress)
            ui(self.on_model_loaded)
        except Exception as e:
            ui(self.on_model_failed, str(e))

    def on_model_loaded(self):
        self.model_ready = True
        self.set_state("ready", "Готово. Держи клавишу и говори")
        self.flash("Готово, можно диктовать", "ok", 2000)

    def on_model_failed(self, err):
        self.set_state("error", "Ошибка загрузки модели")
        self.flash("Не загрузилась модель (в первый раз нужен интернет)", "err", 6000)
        print("Ошибка загрузки модели:", err, file=sys.stderr)

    # --- клавиши (поток pynput) ---
    def on_press(self, key):
        s = key_to_str(key)
        if self.capturing:
            self.capturing = False
            if self.settings is not None:
                ui(self.settings.on_captured, s)
            return
        if s == self.cfg["hotkey"]:
            if not self.held:
                self.held = True
                ui(self.start_rec)
        elif self.held:
            # нажали что-то ещё вместе с нашей клавишей: это шорткат, а не диктовка
            ui(self.cancel_rec)

    def on_release(self, key):
        if key_to_str(key) == self.cfg["hotkey"] and self.held:
            self.held = False
            ui(self.stop_rec)

    # --- запись ---
    def start_rec(self):
        if self.busy or self.recording:
            return
        if not self.model_ready:
            self.flash("Модель ещё грузится, подожди…", "warn")
            return
        try:
            self.rec.start()
        except Exception as e:
            self.flash("Не могу открыть микрофон", "err", 3000)
            print("Микрофон:", e, file=sys.stderr)
            return
        self.recording = True
        self.t0 = time.time()
        self.dictation = core.Dictation(self.rec, self.engine, self.on_text,
                                        lambda e: ui(self.on_failed, e))
        self.dictation.start()
        if self.hide_id:
            GLib.source_remove(self.hide_id)
            self.hide_id = 0
        self.set_state("rec", "Слушаю…")
        self.tick()
        self.tick_id = GLib.timeout_add(150, self.tick)

    def tick(self):
        if not self.recording:
            self.tick_id = 0
            return False
        self.overlay.show_text(f"Слушаю…  {time.time() - self.t0:.1f} с", "err")
        return True

    def _stop_tick(self):
        if self.tick_id:
            GLib.source_remove(self.tick_id)
            self.tick_id = 0

    def cancel_rec(self):
        if not self.recording:
            return
        self.recording = False
        self._stop_tick()
        self.rec.stop()
        if self.dictation:
            self.dictation.cancel()
            self.dictation = None
        self.hide_now()
        self.set_state("ready", "Готово. Держи клавишу и говори")

    def stop_rec(self):
        if not self.recording:
            return
        self.recording = False
        self._stop_tick()
        total = self.rec.stop()
        d, self.dictation = self.dictation, None
        if total / core.SR < core.MIN_SECONDS:
            if d:
                d.cancel()
            self.hide_now()
            self.set_state("ready", "Готово. Держи клавишу и говори")
            return
        self.busy = True
        self.set_state("busy", "Распознаю…")
        self.overlay.show_text("Распознаю…", "warn")
        d.finish()

    # --- готовый текст (вызывается из потока Dictation) ---
    def on_text(self, text, stats=None):
        try:
            t = time.time()
            if text:
                core.paste_text(text, self.cfg["terminal_paste"], self.cfg["restore_clipboard"])
            if stats:
                self.record_timing(stats, time.time() - t)
            ui(self.on_finished)
        except Exception as e:
            ui(self.on_failed, str(e))

    def on_finished(self):
        self.busy = False
        self.hide_now()
        self.set_state("ready", "Готово. Держи клавишу и говори")

    def on_failed(self, err):
        self.busy = False
        self.set_state("ready", "Готово. Держи клавишу и говори")
        self.flash("Что-то пошло не так, смотри терминал", "err", 3000)
        print("Ошибка:", err, file=sys.stderr)

    # --- замеры ---
    def record_timing(self, stats, paste_sec):
        t_rel = stats["t_release"]
        if not t_rel:
            return
        total = time.time() - t_rel
        ready = stats["t_ready"] - t_rel
        parts = []
        for dur, took, after in stats["chunks"]:
            parts.append(f"{dur:.1f} с за {took:.2f} с" + (" (после отпускания)" if after else ""))
        core.append_timing(
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} | речь {stats['speech']:.1f} с | "
            f"после отпускания ждали {total:.2f} с (текст готов за {ready:.2f} с, "
            f"вставка {paste_sec:.2f} с) | куски: {'; '.join(parts) or 'нет'} | "
            f"потоков {self.engine.threads}")

    def timings_report(self):
        import os
        import re
        fixed = ("ещё не измерена" if self.engine.fixed_cost is None
                 else f"{self.engine.fixed_cost:.2f} с")
        lines = [
            "Re Voice, замеры скорости",
            f"Модель: Parakeet TDT v3 int8, потоков: {self.engine.threads} из {os.cpu_count()}",
            f"Питание: {core.power_info()}",
            f"Цена секунды тишины (прогрев): {fixed}",
            "",
            "Последние диктовки (новые внизу):",
        ]
        rows = core.read_timings(15)
        lines += rows or ["пока пусто: продиктуй что-нибудь"]
        waits = [float(m.group(1)) for r in rows
                 for m in [re.search(r"ждали ([0-9.]+) с", r)] if m]
        if waits:
            lines += ["", f"Среднее ожидание после отпускания: {sum(waits) / len(waits):.2f} с "
                          f"(по {len(waits)} диктовкам, максимум {max(waits):.2f} с)"]
        return "\n".join(lines)


def run_gui(argv):
    GLib.set_prgname(core.CMD_NAME)
    GLib.set_application_name("Re Voice")
    return ReVoice().run(argv)
