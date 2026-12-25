"""Окно Re Scan (GTK3): системная тема, один экземпляр, трей, открытие файлов из файлового менеджера."""
import os
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator  # noqa: E402
except (ValueError, ImportError):
    try:
        gi.require_version("AppIndicator3", "0.1")
        from gi.repository import AppIndicator3 as AppIndicator  # noqa: E402
    except (ValueError, ImportError):
        AppIndicator = None

from scan_core import IMG_EXT, OcrError, is_image, recognize, uris_to_paths  # noqa: E402

APP_ID = "io.redeck.ReScan"
DATA_DIR = Path.home() / ".local/share/ocr-app"
DB_PATH = DATA_DIR / "history.db"
HINT = "Перетащи картинку сюда,\nвставь из буфера (Ctrl+V)\nили открой файл (Ctrl+O)"
CSS = b".dropping { border: 2px solid @theme_selected_bg_color; }"


def db():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.execute(
        "CREATE TABLE IF NOT EXISTS scans ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, source TEXT, text TEXT)"
    )
    return con


def icon_button(icon, tip, cb):
    b = Gtk.Button(tooltip_text=tip)
    b.add(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
    b.connect("clicked", cb)
    return b


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Re Scan")
        self.set_default_size(900, 600)
        self.set_size_request(520, 380)
        self.set_icon_name("io.redeck.ReScan")
        self.busy = False
        self.pending = []
        self.current_text = ""

        accel = Gtk.AccelGroup()
        self.add_accel_group(accel)
        ctrl = Gdk.ModifierType.CONTROL_MASK

        # --- заголовок с кнопками
        bar = Gtk.HeaderBar(show_close_button=True, title="Re Scan")
        self.set_titlebar(bar)

        b_open = Gtk.Button(label="Открыть", tooltip_text="Открыть файлы (Ctrl+O)")
        b_open.set_image(Gtk.Image.new_from_icon_name("document-open-symbolic", Gtk.IconSize.BUTTON))
        b_open.set_always_show_image(True)
        b_open.connect("clicked", self.on_open)
        b_open.add_accelerator("clicked", accel, Gdk.KEY_o, ctrl, Gtk.AccelFlags.VISIBLE)
        bar.pack_start(b_open)

        b_paste = icon_button("edit-paste-symbolic", "Вставить из буфера (Ctrl+V)", self.on_paste)
        b_paste.add_accelerator("clicked", accel, Gdk.KEY_v, ctrl, Gtk.AccelFlags.VISIBLE)
        bar.pack_start(b_paste)

        b_copy = icon_button("edit-copy-symbolic", "Скопировать весь текст (Ctrl+Shift+C)", self.on_copy)
        b_copy.add_accelerator("clicked", accel, Gdk.KEY_c, ctrl | Gdk.ModifierType.SHIFT_MASK,
                               Gtk.AccelFlags.VISIBLE)
        bar.pack_end(b_copy)

        b_save = icon_button("document-save-symbolic", "Сохранить в .txt (Ctrl+S)", self.on_save)
        b_save.add_accelerator("clicked", accel, Gdk.KEY_s, ctrl, Gtk.AccelFlags.VISIBLE)
        bar.pack_end(b_save)
        bar.show_all()

        # --- основная часть: история слева, текст справа
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(root)

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, position=260)
        root.pack_start(paned, True, True, 0)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=8)
        left.set_size_request(170, -1)
        paned.pack1(left, False, False)

        title = Gtk.Label(xalign=0)
        title.set_markup("<b>История</b>")
        left.pack_start(title, False, False, 0)

        self.store = Gtk.ListStore(int, str)
        self.tree = Gtk.TreeView(model=self.store, headers_visible=False)
        self.tree.append_column(
            Gtk.TreeViewColumn("", Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END, xpad=6, ypad=5), text=1)
        )
        self.tree.get_selection().connect("changed", self.on_select)
        hist_scroll = Gtk.ScrolledWindow(shadow_type=Gtk.ShadowType.IN, hscrollbar_policy=Gtk.PolicyType.NEVER)
        hist_scroll.add(self.tree)
        left.pack_start(hist_scroll, True, True, 0)

        row = Gtk.Box(spacing=6, homogeneous=True)
        b_del = Gtk.Button(label="Удалить")
        b_del.connect("clicked", self.on_delete)
        b_clear = Gtk.Button(label="Очистить")
        b_clear.connect("clicked", self.on_clear)
        row.pack_start(b_del, True, True, 0)
        row.pack_start(b_clear, True, True, 0)
        left.pack_start(row, False, False, 0)

        self.view = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.WORD,
                                 left_margin=12, right_margin=12, top_margin=10, bottom_margin=10)
        self.text_scroll = Gtk.ScrolledWindow(shadow_type=Gtk.ShadowType.IN)
        self.text_scroll.add(self.view)

        self.hint = Gtk.Label(label=HINT, justify=Gtk.Justification.CENTER, wrap=True, max_width_chars=34,
                              halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, no_show_all=True)
        self.hint.get_style_context().add_class("dim-label")

        overlay = Gtk.Overlay(margin=8)
        overlay.add(self.text_scroll)
        overlay.add_overlay(self.hint)
        overlay.set_overlay_pass_through(self.hint, True)
        paned.pack2(overlay, True, False)

        self.status = Gtk.Label(label="Готов", xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                margin_start=10, margin_end=10, margin_bottom=6)
        self.status.get_style_context().add_class("dim-label")
        root.pack_start(self.status, False, False, 0)

        # --- перетаскивание файлов: принимаем в любое место окна
        for w in (self, self.view, self.tree):
            self.setup_dnd(w)

        self.connect("delete-event", self.on_delete_event)
        self.connect("key-press-event", self.on_key)

        self.load_history()
        self.show_text("")
        root.show_all()

    # ---------- закрытие и клавиши
    def on_delete_event(self, *_):
        if self.get_application().has_tray:
            self.hide()
            return True
        return False

    def on_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            self.close()
            return True
        if ev.state & Gdk.ModifierType.CONTROL_MASK and ev.keyval in (Gdk.KEY_q, Gdk.KEY_Q):
            self.get_application().quit_app()
            return True
        return False

    # ---------- история
    def load_history(self):
        self.store.clear()
        with db() as con:
            rows = con.execute("SELECT id, created, source FROM scans ORDER BY id DESC").fetchall()
        for sid, created, source in rows:
            self.store.append([sid, "%s  %s" % (created, source)])

    def selected_id(self):
        model, it = self.tree.get_selection().get_selected()
        return model[it][0] if it else None

    def on_select(self, _sel):
        sid = self.selected_id()
        if sid is None:
            self.show_text("")
            return
        with db() as con:
            row = con.execute("SELECT text FROM scans WHERE id=?", (sid,)).fetchone()
        self.show_text(row[0] if row else "", from_scan=True)

    def show_text(self, text, from_scan=False):
        self.current_text = text if from_scan else ""
        buf = self.view.get_buffer()
        if from_scan:
            buf.set_text(text if text else "(текст не найден)")
            self.hint.hide()
        else:
            buf.set_text("")
            self.hint.show()

    def on_delete(self, _b):
        sid = self.selected_id()
        if sid is None:
            return
        with db() as con:
            con.execute("DELETE FROM scans WHERE id=?", (sid,))
        self.load_history()
        self.show_text("")

    def on_clear(self, _b):
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                text="Удалить всю историю?")
        dlg.add_button("Отмена", Gtk.ResponseType.CANCEL)
        yes = dlg.add_button("Удалить", Gtk.ResponseType.YES)
        yes.get_style_context().add_class("destructive-action")
        ok = dlg.run() == Gtk.ResponseType.YES
        dlg.destroy()
        if ok:
            with db() as con:
                con.execute("DELETE FROM scans")
            self.load_history()
            self.show_text("")

    # ---------- ввод картинок
    def setup_dnd(self, w):
        # Принимаем перетаскивание вручную, чтобы текстовое поле и список не перехватывали его у окна
        w.drag_dest_set(0, [Gtk.TargetEntry.new("text/uri-list", 0, 0)], Gdk.DragAction.COPY)
        w.connect("drag-motion", self.on_drag_motion)
        w.connect("drag-leave", self.on_drag_leave)
        w.connect("drag-drop", self.on_drag_drop)
        w.connect("drag-data-received", self.on_drop)

    def on_drag_motion(self, _w, ctx, _x, _y, time_):
        self.text_scroll.get_style_context().add_class("dropping")
        Gdk.drag_status(ctx, Gdk.DragAction.COPY, time_)
        return True

    def on_drag_leave(self, _w, _ctx, _time):
        self.text_scroll.get_style_context().remove_class("dropping")

    def on_drag_drop(self, w, ctx, _x, _y, time_):
        w.drag_get_data(ctx, Gdk.Atom.intern("text/uri-list", False), time_)
        return True

    def on_drop(self, w, ctx, _x, _y, data, _info, time_):
        w.stop_emission_by_name("drag-data-received")
        self.text_scroll.get_style_context().remove_class("dropping")
        paths = uris_to_paths(data.get_uris())
        Gtk.drag_finish(ctx, True, False, time_)
        if paths:
            self.open_paths(paths)
        else:
            self.set_status("Это не картинка. Нужны png, jpg, webp, bmp, tiff")

    def on_paste(self, _b):
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        pix = cb.wait_for_image()
        if pix is not None:
            tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
            tmp.close()
            pix.savev(tmp.name, "png", [], [])
            self.process([(tmp.name, "из буфера", True)])
            return
        paths = uris_to_paths(cb.wait_for_uris())
        if paths:
            self.open_paths(paths)
        else:
            self.set_status("В буфере обмена нет картинки")

    def on_open(self, _b):
        dlg = Gtk.FileChooserDialog(title="Выбери картинки", transient_for=self, action=Gtk.FileChooserAction.OPEN)
        dlg.add_buttons("Отмена", Gtk.ResponseType.CANCEL, "Открыть", Gtk.ResponseType.OK)
        dlg.set_select_multiple(True)
        flt = Gtk.FileFilter()
        flt.set_name("Картинки")
        for ext in IMG_EXT:
            flt.add_pattern("*" + ext)
            flt.add_pattern("*" + ext.upper())
        dlg.add_filter(flt)
        files = dlg.get_filenames() if dlg.run() == Gtk.ResponseType.OK else []
        dlg.destroy()
        if files:
            self.open_paths(files)

    def open_paths(self, paths):
        self.process([(p, Path(p).name, False) for p in paths])

    # ---------- распознавание
    def set_status(self, text):
        self.status.set_text(text)
        return False

    def process(self, items):
        self.pending.extend(items)
        if not self.busy:
            self.busy = True
            threading.Thread(target=self.worker, daemon=True).start()

    def worker(self):
        while True:
            try:
                path, label, is_tmp = self.pending.pop(0)
            except IndexError:
                break
            more = len(self.pending)
            GLib.idle_add(self.set_status, "Распознаю %s…%s" % (label, " (ещё %d)" % more if more else ""))
            text, error = "", ""
            try:
                text = recognize(path)
            except OcrError as e:
                error = str(e)
            finally:
                if is_tmp:
                    try:
                        os.unlink(path)
                    except OSError:
                        pass
            if error:
                GLib.idle_add(self.set_status, "Ошибка: " + error)
                continue
            created = time.strftime("%d.%m %H:%M")
            with db() as con:
                cur = con.execute("INSERT INTO scans (created, source, text) VALUES (?,?,?)",
                                  (created, label, text))
                sid = cur.lastrowid
            GLib.idle_add(self.on_done, sid, "%s  %s" % (created, label), bool(text))
        GLib.idle_add(self.finish)

    def on_done(self, sid, label, has_text):
        it = self.store.prepend([sid, label])
        self.tree.get_selection().select_iter(it)
        self.tree.scroll_to_cell(self.store.get_path(it))
        self.set_status("Готово" if has_text else "Текст не найден на картинке")
        return False

    def finish(self):
        self.busy = False
        if self.pending:  # пока шёл последний файл, добавили новые
            self.busy = True
            threading.Thread(target=self.worker, daemon=True).start()
        return False

    # ---------- копирование и сохранение
    def on_copy(self, _b):
        if not self.current_text:
            self.set_status("Нечего копировать")
            return
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        cb.set_text(self.current_text, -1)
        cb.store()
        self.set_status("Текст скопирован")

    def on_save(self, _b):
        if not self.current_text:
            self.set_status("Нечего сохранять")
            return
        dlg = Gtk.FileChooserDialog(title="Сохранить текст", transient_for=self, action=Gtk.FileChooserAction.SAVE)
        dlg.add_buttons("Отмена", Gtk.ResponseType.CANCEL, "Сохранить", Gtk.ResponseType.OK)
        dlg.set_do_overwrite_confirmation(True)
        dlg.set_current_name("текст.txt")
        if dlg.run() == Gtk.ResponseType.OK:
            Path(dlg.get_filename()).write_text(self.current_text, encoding="utf-8")
            self.set_status("Сохранено")
        dlg.destroy()


class ScanApp(Gtk.Application):
    """Один экземпляр на всех: повторный запуск и «Открыть с помощью» просто передают файлы уже работающему окну."""

    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.win = None
        self.has_tray = False
        self.indicator = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        prov = Gtk.CssProvider()
        try:
            prov.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), prov,
                                                     Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        except GLib.Error:
            pass
        self.setup_tray()

    def setup_tray(self):
        if AppIndicator is None:
            return
        try:
            ind = AppIndicator.Indicator.new("io.redeck.ReScan", "io.redeck.ReScan", AppIndicator.IndicatorCategory.APPLICATION_STATUS)
            ind.set_status(AppIndicator.IndicatorStatus.ACTIVE)
            menu = Gtk.Menu()
            for label, cb in (("Открыть", lambda *_: self.show_window()), ("Выйти", lambda *_: self.quit_app())):
                item = Gtk.MenuItem(label=label)
                item.connect("activate", cb)
                menu.append(item)
            menu.show_all()
            ind.set_menu(menu)
        except Exception:  # noqa: BLE001 - без трея просто работаем как обычное окно
            return
        self.indicator = ind
        self.has_tray = True
        self.hold()

    def show_window(self):
        if self.win is None:
            self.win = Window(self)
        self.win.present()

    def quit_app(self):
        self.quit()

    def do_command_line(self, cmdline):
        background = False
        files = []
        cwd = cmdline.get_cwd() or os.getcwd()
        for a in cmdline.get_arguments()[1:]:
            if a == "--background":
                background = True
            elif not a.startswith("-"):
                files.append(a if os.path.isabs(a) else os.path.join(cwd, a))
        files = [f for f in files if is_image(f) and os.path.isfile(f)]

        if background and not files:
            if self.win is None:
                self.win = Window(self)
            if not self.has_tray:  # прятаться некуда, значит автозапуск не нужен
                self.quit()
            return 0
        if self.win is None:
            self.win = Window(self)
        self.win.present()
        if files:
            self.win.open_paths(files)
        return 0


def run():
    GLib.set_prgname("io.redeck.ReScan")
    return ScanApp().run(sys.argv)
