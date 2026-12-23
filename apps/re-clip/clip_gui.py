"""Окно и фоновая работа Re Clip (GTK3, X11, системная тема)."""

import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

try:  # значок в трее: нужен пакет gir1.2-ayatanaappindicator3-0.1
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator  # noqa: E402
except (ValueError, ImportError):
    AppIndicator = None

import clip_core as core  # noqa: E402


class ClipWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Re Clip")
        self.app = app
        self.set_default_size(520, 580)
        self.set_position(Gtk.WindowPosition.MOUSE)
        self.set_keep_above(True)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(10)
        self.add(box)

        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text("Поиск по истории")
        self.search.connect("search-changed", self.on_search_changed)
        self.search.connect("activate", lambda *_: self.copy_selected())
        self.search.connect("key-press-event", self.on_search_key)
        box.pack_start(self.search, False, False, 0)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_shadow_type(Gtk.ShadowType.IN)
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.set_activate_on_single_click(False)  # копируем по Enter или двойному клику
        self.listbox.set_filter_func(self.filter_row)
        self.listbox.connect("row-activated", lambda _lb, row: self.copy_row(row))
        placeholder = Gtk.Label(label="Пока пусто: скопируй что-нибудь")
        placeholder.get_style_context().add_class("dim-label")
        placeholder.show()
        self.listbox.set_placeholder(placeholder)
        scroller.add(self.listbox)
        box.pack_start(scroller, True, True, 0)

        hint = Gtk.Label(label="Enter: копировать   Ctrl+P: закрепить   Ctrl+D: удалить   "
                               "Esc: закрыть", xalign=0)
        hint.get_style_context().add_class("dim-label")
        box.pack_start(hint, False, False, 0)

        bar = Gtk.Box(spacing=8)
        self.pause_btn = Gtk.ToggleButton(label="Пауза записи")
        self.pause_btn.set_tooltip_text("Пока включено, новые копии в историю не попадают")
        self.pause_btn.connect("toggled", self.on_pause)
        clear_btn = Gtk.Button(label="Очистить")
        clear_btn.connect("clicked", self.on_clear)
        self.autostart_btn = Gtk.CheckButton(label="Запускать при входе")
        self.autostart_btn.set_tooltip_text(
            "Фоновая запись истории стартует сама после входа в систему")
        self.autostart_btn.connect("toggled", self.on_autostart)
        self.count = Gtk.Label(label="")
        self.count.get_style_context().add_class("dim-label")
        bar.pack_start(self.pause_btn, False, False, 0)
        bar.pack_start(clear_btn, False, False, 0)
        bar.pack_start(self.autostart_btn, False, False, 0)
        bar.pack_end(self.count, False, False, 0)
        box.pack_start(bar, False, False, 0)

        self.connect("delete-event", lambda *_: (self.hide() or True))
        self.connect("key-press-event", self.on_key)

    # --- список ---
    def refresh(self, keep_index=None):
        for child in self.listbox.get_children():
            self.listbox.remove(child)
        for item in self.app.hist.view():
            self.listbox.add(self.make_row(item))
        self.listbox.show_all()
        self.listbox.invalidate_filter()
        rows = self.visible_rows()
        if rows:
            idx = 0 if keep_index is None else min(keep_index, len(rows) - 1)
            self.listbox.select_row(rows[idx])
        self.count.set_text(f"Записей: {len(self.app.hist.items)}")

    def make_row(self, item):
        row = Gtk.ListBoxRow()
        row.text = item["t"]
        text = item["t"].strip()
        shown = (text[:300] + "…") if len(text) > 300 else text
        hbox = Gtk.Box(spacing=8)
        hbox.set_margin_top(5)
        hbox.set_margin_bottom(5)
        hbox.set_margin_start(6)
        hbox.set_margin_end(6)
        label = Gtk.Label(label=shown, xalign=0, hexpand=True)
        label.set_line_wrap(True)
        label.set_lines(3)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        label.set_max_width_chars(60)
        label.set_tooltip_text(text[:1000])
        hbox.pack_start(label, True, True, 0)
        if item.get("pin"):
            pin = Gtk.Label(label="закреплено")
            pin.get_style_context().add_class("dim-label")
            hbox.pack_end(pin, False, False, 0)
        row.add(hbox)
        return row

    def filter_row(self, row):
        q = self.search.get_text().strip().lower()
        return (not q) or (q in row.text.lower())

    def visible_rows(self):
        return [r for r in self.listbox.get_children() if r.get_child_visible()]

    def selected_row(self):
        row = self.listbox.get_selected_row()
        if row is not None and row.get_child_visible():
            return row
        rows = self.visible_rows()
        return rows[0] if rows else None

    def selected_index(self):
        row = self.selected_row()
        rows = self.visible_rows()
        return rows.index(row) if row in rows else 0

    def move(self, delta):
        rows = self.visible_rows()
        if not rows:
            return
        cur = self.listbox.get_selected_row()
        idx = rows.index(cur) if cur in rows else -1
        idx = max(0, min(len(rows) - 1, idx + delta))
        self.listbox.select_row(rows[idx])

    # --- действия ---
    def copy_row(self, row):
        if row is None:
            return
        self.app.set_clipboard(row.text)
        self.hide()

    def copy_selected(self):
        self.copy_row(self.selected_row())

    def pin_selected(self):
        row = self.selected_row()
        if row is not None:
            idx = self.selected_index()
            self.app.hist.toggle_pin(row.text)
            self.refresh(keep_index=idx)

    def delete_selected(self):
        row = self.selected_row()
        if row is not None:
            idx = self.selected_index()
            self.app.hist.remove(row.text)
            self.refresh(keep_index=idx)

    # --- события ---
    def on_search_changed(self, *_):
        self.listbox.invalidate_filter()
        rows = self.visible_rows()
        if rows:
            self.listbox.select_row(rows[0])

    def on_search_key(self, _widget, event):
        if event.keyval == Gdk.KEY_Down:
            self.move(1)
            return True
        if event.keyval == Gdk.KEY_Up:
            self.move(-1)
            return True
        return False

    def on_key(self, _widget, event):
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if event.keyval == Gdk.KEY_Escape or (ctrl and event.keyval in (Gdk.KEY_w, Gdk.KEY_W)):
            self.hide()
            return True
        if ctrl and event.keyval in (Gdk.KEY_p, Gdk.KEY_P):
            self.pin_selected()
            return True
        if ctrl and event.keyval in (Gdk.KEY_d, Gdk.KEY_D):
            self.delete_selected()
            return True
        return False

    def on_pause(self, button):
        if not self.app.syncing:
            self.app.set_paused(button.get_active())

    def on_autostart(self, button):
        self.app.set_autostart(button.get_active())

    def on_clear(self, _button):
        dlg = Gtk.MessageDialog(transient_for=self, modal=True,
                                message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.YES_NO,
                                text="Очистить историю?")
        dlg.format_secondary_text("Закреплённые записи останутся.")
        answer = dlg.run()
        dlg.destroy()
        if answer == Gtk.ResponseType.YES:
            self.app.hist.clear_unpinned()
            self.refresh()


class ReClip(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=core.APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.hist = None
        self.win = None
        self.clip = None
        self.paused = False
        self.syncing = False
        self.pause_item = None
        self.autostart_item = None
        self.indicator = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        Gtk.Window.set_default_icon_name(core.APP_ID)
        self.hist = core.History()
        self.clip = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        self.clip.connect("owner-change", self.on_owner_change)
        self.setup_tray()
        self.hold()

    def setup_tray(self):
        if AppIndicator is None:
            print("Значка в трее не будет: нет gir1.2-ayatanaappindicator3-0.1. "
                  "Окно открывается командой re-clip.", file=sys.stderr)
            return
        try:
            self.indicator = AppIndicator.Indicator.new(
                core.APP_ID, core.APP_ID, AppIndicator.IndicatorCategory.APPLICATION_STATUS)
            self.indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)
            self.indicator.set_title("Re Clip")
            menu = Gtk.Menu()
            show = Gtk.MenuItem(label="Показать историю")
            show.connect("activate", lambda *_: self.show_window())
            self.pause_item = Gtk.CheckMenuItem(label="Пауза записи")
            self.pause_item.connect(
                "toggled", lambda it: None if self.syncing else self.set_paused(it.get_active()))
            self.autostart_item = Gtk.CheckMenuItem(label="Запускать при входе")
            self.autostart_item.set_active(core.autostart_enabled())
            self.autostart_item.connect(
                "toggled", lambda it: self.set_autostart(it.get_active()))
            quit_item = Gtk.MenuItem(label="Выход")
            quit_item.connect("activate", lambda *_: self.quit())
            for item in (show, self.pause_item, self.autostart_item,
                         Gtk.SeparatorMenuItem(), quit_item):
                menu.append(item)
            menu.show_all()
            self.indicator.set_menu(menu)
            self.indicator.set_secondary_activate_target(show)
        except Exception as exc:
            print("Значок в трее недоступен:", exc, file=sys.stderr)
            self.indicator = None

    # --- настройки ---
    def set_paused(self, value):
        self.paused = bool(value)
        self.syncing = True
        try:
            if self.pause_item is not None:
                self.pause_item.set_active(self.paused)
            if self.win is not None:
                self.win.pause_btn.set_active(self.paused)
        finally:
            self.syncing = False

    def sync_autostart(self):
        """Приводит галочки в окне и в меню в соответствие с файлом автозапуска."""
        self.syncing = True
        try:
            on = core.autostart_enabled()
            if self.autostart_item is not None:
                self.autostart_item.set_active(on)
            if self.win is not None:
                self.win.autostart_btn.set_active(on)
        finally:
            self.syncing = False

    def set_autostart(self, on):
        if self.syncing:
            return
        try:
            core.set_autostart(on)
        except OSError as exc:
            print("Не удалось изменить автозапуск:", exc, file=sys.stderr)
            if self.win is not None and self.win.get_visible():
                dlg = Gtk.MessageDialog(transient_for=self.win, modal=True,
                                        message_type=Gtk.MessageType.ERROR,
                                        buttons=Gtk.ButtonsType.OK,
                                        text="Не получилось изменить автозапуск")
                dlg.format_secondary_text(str(exc))
                dlg.run()
                dlg.destroy()
        self.sync_autostart()

    # --- запуск и команды ---
    def do_command_line(self, cmdline):
        args = cmdline.get_arguments()[1:]
        if "--quit" in args:
            self.quit()
            return 0
        if "--background" not in args:
            self.show_window()
        return 0

    def show_window(self):
        if self.win is None:
            self.win = ClipWindow(self)
        self.hist.load()  # вдруг что-то добавили из командной строки
        self.win.search.set_text("")
        self.win.refresh()
        self.win.pause_btn.set_active(self.paused)
        self.sync_autostart()
        self.win.show_all()
        self.win.present()
        self.win.search.grab_focus()

    def set_clipboard(self, text):
        self.clip.set_text(text, -1)

    # --- слежение за буфером ---
    def on_owner_change(self, clip, _event):
        if self.paused:
            return
        clip.request_targets(self.on_targets)

    def on_targets(self, clip, atoms, _data=None):
        names = {a.name().lower() for a in atoms} if atoms else set()
        if names & core.SECRET_HINTS:
            return  # менеджер паролей просит не записывать
        clip.request_text(self.on_text)

    def on_text(self, _clip, text, _data=None):
        if not text or not text.strip() or len(text) > core.MAX_LEN:
            return
        self.hist.add(text)
        if self.win is not None and self.win.get_visible():
            self.win.refresh(keep_index=self.win.selected_index())


def run_gui(argv):
    GLib.set_prgname(core.CMD_NAME)
    GLib.set_application_name("Re Clip")
    return ReClip().run(argv)
