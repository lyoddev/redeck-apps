"""Окно Re Shrink (GTK3, системная тема). Вся работа с ffmpeg в shrink_core."""

import os
import shutil
import subprocess
import threading
from pathlib import Path

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

import shrink_core as core  # noqa: E402

APP_ID = "dev.redeck.szhimatel"
ICON_NAME = APP_ID  # иконка ставится под именем DESKTOP_ID


def call_ui(fn, *args):
    """Выполнить fn в главном потоке GTK (один раз)."""
    def run():
        fn(*args)
        return False
    GLib.idle_add(run)


class Row(Gtk.ListBoxRow):
    def __init__(self, path):
        super().__init__()
        self.path = path
        self.status = "wait"  # wait / run / done / error / cancel
        self.out_path = None
        self.removed = False
        try:
            self.src_size = os.path.getsize(path)
        except OSError:
            self.src_size = 0

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(10)
        box.set_margin_end(6)

        top = Gtk.Box(spacing=8)
        self.name = Gtk.Label(label=Path(path).name, xalign=0, hexpand=True)
        self.name.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.info = Gtk.Label(xalign=1)
        self.info.get_style_context().add_class("dim-label")
        self.remove_btn = Gtk.Button.new_from_icon_name(
            "window-close-symbolic", Gtk.IconSize.BUTTON)
        self.remove_btn.set_relief(Gtk.ReliefStyle.NONE)
        self.remove_btn.set_tooltip_text("Убрать из списка")
        top.pack_start(self.name, True, True, 0)
        top.pack_start(self.info, False, False, 0)
        top.pack_start(self.remove_btn, False, False, 0)

        self.bar = Gtk.ProgressBar()
        box.pack_start(top, False, False, 0)
        box.pack_start(self.bar, False, False, 0)
        self.add(box)
        self.set_status("wait", "ждёт очереди")

    def set_status(self, status, text):
        self.status = status
        self.info.set_text(f"{core.human(self.src_size)}, {text}")
        self.remove_btn.set_sensitive(status != "run")


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Re Shrink")
        self.set_default_size(700, 560)
        settings = core.load_settings()
        self.out_dir = settings["out_dir"]  # None = рядом с оригиналом
        self.cancel = None
        self.busy = False

        header = Gtk.HeaderBar(show_close_button=True, title="Re Shrink")
        add_btn = Gtk.Button(label="Добавить")
        add_btn.set_tooltip_text("Выбрать видео (Ctrl+O)")
        add_btn.connect("clicked", lambda *_: self.choose_files())
        header.pack_start(add_btn)
        self.set_titlebar(header)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for side in ("top", "bottom", "start", "end"):
            getattr(root, f"set_margin_{side}")(12)
        self.add(root)

        # список; пока пустой, показывает подсказку
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        hint = Gtk.Label(label="Перетащи видео или папку сюда")
        hint.get_style_context().add_class("dim-label")
        hint.show()
        self.list.set_placeholder(hint)
        scroll = Gtk.ScrolledWindow(hexpand=True, vexpand=True)
        scroll.set_shadow_type(Gtk.ShadowType.IN)
        scroll.add(self.list)
        root.pack_start(scroll, True, True, 0)

        # настройки
        opts = Gtk.Box(spacing=8)
        self.preset = Gtk.ComboBoxText()
        for name, desc, *_ in core.PRESETS:
            self.preset.append_text(f"{name}, {desc}")
        self.preset.set_active(settings["preset"])
        self.codec = Gtk.ComboBoxText()
        for name, _, _, desc in core.CODECS:
            self.codec.append_text(f"{name}, {desc}")
        self.codec.set_active(settings["codec"])
        self.preset.connect("changed", lambda *_: self.save_settings())
        self.codec.connect("changed", lambda *_: self.save_settings())
        opts.pack_start(Gtk.Label(label="Качество"), False, False, 0)
        opts.pack_start(self.preset, True, True, 0)
        opts.pack_start(Gtk.Label(label="Кодек"), False, False, 0)
        opts.pack_start(self.codec, True, True, 0)
        root.pack_start(opts, False, False, 0)

        # папка
        folder = Gtk.Box(spacing=8)
        self.folder_label = Gtk.Label(xalign=0, hexpand=True)
        self.folder_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.folder_btn = Gtk.Button(label="Папка…")
        self.folder_btn.connect("clicked", lambda *_: self.choose_folder())
        self.reset_btn = Gtk.Button(label="Рядом с оригиналом")
        self.reset_btn.connect("clicked", lambda *_: self.reset_folder())
        folder.pack_start(self.folder_label, True, True, 0)
        folder.pack_start(self.folder_btn, False, False, 0)
        folder.pack_start(self.reset_btn, False, False, 0)
        root.pack_start(folder, False, False, 0)
        self._update_folder_label()

        # низ
        bottom = Gtk.Box(spacing=8)
        clear = Gtk.Button(label="Очистить")
        clear.connect("clicked", lambda *_: self.clear_list())
        open_b = Gtk.Button(label="Открыть папку")
        open_b.connect("clicked", lambda *_: self.open_folder())
        self.go = Gtk.Button(label="Сжать")
        self.go.get_style_context().add_class("suggested-action")
        self.go.connect("clicked", lambda *_: self.toggle())
        bottom.pack_start(clear, False, False, 0)
        bottom.pack_start(open_b, False, False, 0)
        bottom.pack_end(self.go, False, False, 0)
        root.pack_start(bottom, False, False, 0)
        self.clear_btn = clear

        # действия и горячие клавиши
        for name, fn in (("add", self.choose_files), ("toggle", self.toggle),
                         ("remove", self.remove_selected)):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", lambda *_, f=fn: f())
            self.add_action(act)

        # перетаскивание на всё окно
        self.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
        self.drag_dest_add_uri_targets()
        self.connect("drag-data-received", self.on_drop)
        self.connect("delete-event", self.on_close)

    # --- ввод файлов ---
    def on_drop(self, _w, _ctx, _x, _y, data, _info, _time):
        paths = [Gio.File.new_for_uri(u).get_path() for u in data.get_uris()]
        self.add_files([p for p in paths if p])

    def choose_files(self):
        dlg = Gtk.FileChooserDialog(
            title="Выбери видео", parent=self,
            action=Gtk.FileChooserAction.OPEN)
        dlg.add_buttons("Отмена", Gtk.ResponseType.CANCEL,
                        "Добавить", Gtk.ResponseType.OK)
        dlg.set_select_multiple(True)
        flt = Gtk.FileFilter()
        flt.set_name("Видео")
        flt.add_mime_type("video/*")
        dlg.add_filter(flt)
        all_f = Gtk.FileFilter()
        all_f.set_name("Все файлы")
        all_f.add_pattern("*")
        dlg.add_filter(all_f)
        if dlg.run() == Gtk.ResponseType.OK:
            self.add_files(dlg.get_filenames())
        dlg.destroy()

    def add_files(self, paths):
        existing = {r.path for r in self.rows()}
        for f in core.collect_videos(paths):
            if f in existing:
                continue
            existing.add(f)
            row = Row(f)
            row.remove_btn.connect("clicked", lambda _b, r=row: self.remove_row(r))
            self.list.add(row)
            row.show_all()

    def rows(self):
        return [r for r in self.list.get_children() if isinstance(r, Row)]

    def remove_row(self, row):
        if row.status == "run":
            return
        row.removed = True
        self.list.remove(row)

    def remove_selected(self):
        row = self.list.get_selected_row()
        if row:
            self.remove_row(row)

    def clear_list(self):
        if self.busy:
            return
        for r in self.rows():
            self.remove_row(r)

    # --- папка ---
    def save_settings(self):
        core.save_settings(self.preset.get_active(), self.codec.get_active(),
                           self.out_dir)

    def _update_folder_label(self):
        self.folder_label.set_text(
            "Сохраняю рядом с оригиналом" if not self.out_dir
            else f"Сохраняю в: {self.out_dir}")

    def choose_folder(self):
        dlg = Gtk.FileChooserDialog(
            title="Куда сохранять", parent=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER)
        dlg.add_buttons("Отмена", Gtk.ResponseType.CANCEL,
                        "Выбрать", Gtk.ResponseType.OK)
        if dlg.run() == Gtk.ResponseType.OK:
            self.out_dir = dlg.get_filename()
            self._update_folder_label()
            self.save_settings()
        dlg.destroy()

    def reset_folder(self):
        self.out_dir = None
        self._update_folder_label()
        self.save_settings()

    def open_folder(self):
        target = self.out_dir
        if not target:
            done = [r for r in self.rows() if r.out_path and r.status == "done"]
            target = str(Path(done[-1].out_path).parent) if done else str(Path.home())
        Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(target).get_uri(), None)

    # --- сжатие ---
    def toggle(self):
        if self.busy:
            self.cancel.set()
            return
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.message("Нет ffmpeg", "Поставь: sudo apt install ffmpeg")
            return
        pending = [r for r in self.rows() if r.status in ("wait", "error", "cancel")]
        if not pending:
            self.message("Пусто", "Добавь видео, потом жми «Сжать».")
            return
        for r in pending:
            r.set_status("wait", "ждёт очереди")
            r.bar.set_fraction(0)
        self.cancel = threading.Event()
        self.set_busy(True)
        args = (pending, self.preset.get_active(), self.codec.get_active(),
                self.out_dir, self.cancel)
        threading.Thread(target=self.worker, args=args, daemon=True).start()

    def worker(self, rows, preset, codec, out_dir, cancel):
        for row in rows:
            if cancel.is_set():
                break
            if row.removed:
                continue
            folder = out_dir or str(Path(row.path).parent)
            out = core.unique_path(folder, Path(row.path).stem)
            call_ui(self.row_start, row, out)
            status, err = core.compress(
                row.path, out, preset, codec,
                on_progress=lambda f, r=row: call_ui(self.row_progress, r, f),
                cancel=cancel)
            call_ui(self.row_done, row, status, err)
        call_ui(self.all_done, cancel.is_set())

    def row_start(self, row, out):
        row.out_path = out
        row.set_status("run", "сжимаю")

    def row_progress(self, row, frac):
        if row.status == "run":
            row.bar.set_fraction(frac)
            row.set_status("run", f"{frac * 100:.0f}%")

    def row_done(self, row, status, err):
        if status == "ok":
            new = os.path.getsize(row.out_path)
            diff = (1 - new / row.src_size) * 100 if row.src_size else 0
            text = f"{core.human(new)} (−{diff:.0f}%)" if diff > 0 \
                else f"{core.human(new)}, больше оригинала"
            row.set_status("done", "готово: " + text)
            row.bar.set_fraction(1)
        elif status == "cancel":
            row.set_status("cancel", "остановлено")
            row.bar.set_fraction(0)
        else:
            row.set_status("error", "ошибка")
            row.info.set_tooltip_text(err or "ffmpeg завершился с ошибкой")
            row.bar.set_fraction(0)

    def all_done(self, was_cancelled):
        self.set_busy(False)
        if not was_cancelled and shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "-i", ICON_NAME, "Re Shrink", "Всё готово"])
        if not self.get_visible():  # окно закрыли во время работы
            self.destroy()

    def set_busy(self, busy):
        self.busy = busy
        self.go.set_label("Остановить" if busy else "Сжать")
        ctx = self.go.get_style_context()
        ctx.remove_class("suggested-action" if busy else "destructive-action")
        ctx.add_class("destructive-action" if busy else "suggested-action")
        for w in (self.preset, self.codec, self.folder_btn, self.reset_btn,
                  self.clear_btn):
            w.set_sensitive(not busy)

    def message(self, title, text):
        dlg = Gtk.MessageDialog(parent=self, message_type=Gtk.MessageType.INFO,
                                buttons=Gtk.ButtonsType.OK, text=title)
        dlg.format_secondary_text(text)
        dlg.run()
        dlg.destroy()

    def on_close(self, *_):
        if self.busy:
            # сжатие идёт: прячем окно, процесс доделает и закроется сам
            self.hide()
            return True
        return False


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_OPEN)
        self.win = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        Gtk.Window.set_default_icon_name(ICON_NAME)
        self.set_accels_for_action("win.add", ["<Primary>o"])
        self.set_accels_for_action("win.toggle", ["<Primary>Return"])
        self.set_accels_for_action("win.remove", ["Delete"])
        quit_act = Gio.SimpleAction.new("quit", None)
        quit_act.connect("activate", lambda *_: self.quit())
        self.add_action(quit_act)
        self.set_accels_for_action("app.quit", ["<Primary>q"])

    def get_win(self):
        if self.win is None:
            self.win = Window(self)
            self.win.connect("destroy", lambda *_: setattr(self, "win", None))
            self.win.show_all()
        return self.win

    def do_activate(self):
        self.get_win().present()

    def do_open(self, files, _n, _hint):
        win = self.get_win()
        win.add_files([f.get_path() for f in files if f.get_path()])
        win.present()


def run_gui(argv):
    return App().run(argv)
