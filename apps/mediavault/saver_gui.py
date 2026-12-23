"""Окно Re Saver (GTK3, системная тема). Вся работа с yt-dlp в saver_core."""

import os
import shutil
import subprocess
import threading

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango  # noqa: E402

import saver_core as core  # noqa: E402
from saver_core import State, TERMINAL  # noqa: E402

APP_ID = "io.github.mediavault.MediaVault"  # совпадает с DESKTOP_ID в app.conf
ICON_NAME = APP_ID
PREVIEW_W = 176
ROW_THUMB_W = 96


def call_ui(fn, *args):
    """Выполнить fn в главном потоке GTK (один раз)."""
    def run():
        fn(*args)
        return False
    GLib.idle_add(run)


def make_pixbuf(data, width):
    """Байты картинки в Pixbuf нужной ширины (или None, если формат не поддерживается)."""
    try:
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))
        return GdkPixbuf.Pixbuf.new_from_stream_at_scale(stream, width, -1, True, None)
    except GLib.Error:
        return None


def scaled(pixbuf, width):
    if pixbuf is None or pixbuf.get_width() == width:
        return pixbuf
    height = max(1, round(pixbuf.get_height() * width / pixbuf.get_width()))
    return pixbuf.scale_simple(width, height, GdkPixbuf.InterpType.BILINEAR)


def open_folder(path):
    try:
        Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(path).get_uri(), None)
        return True
    except GLib.Error:
        return False


def notify(text):
    if shutil.which("notify-send"):
        subprocess.Popen(["notify-send", "-i", ICON_NAME, "Re Saver", text])


def choose_folder(parent, start_dir, on_chosen):
    dlg = Gtk.FileChooserDialog(
        title="Куда сохранять", parent=parent,
        action=Gtk.FileChooserAction.SELECT_FOLDER)
    dlg.add_buttons("Отмена", Gtk.ResponseType.CANCEL, "Выбрать", Gtk.ResponseType.OK)
    if start_dir and os.path.isdir(start_dir):
        dlg.set_current_folder(start_dir)
    if dlg.run() == Gtk.ResponseType.OK and dlg.get_filename():
        on_chosen(dlg.get_filename())
    dlg.destroy()


def icon_button(icon, tooltip, handler):
    btn = Gtk.Button.new_from_icon_name(icon, Gtk.IconSize.BUTTON)
    btn.set_relief(Gtk.ReliefStyle.NONE)
    btn.set_tooltip_text(tooltip)
    btn.set_valign(Gtk.Align.CENTER)
    btn.set_no_show_all(True)  # видимость задаёт refresh()
    btn.connect("clicked", handler)
    return btn


# ==========================================================================
# Строка очереди
# ==========================================================================


class QueueRow(Gtk.ListBoxRow):
    def __init__(self, item, queue, on_open_folder):
        super().__init__()
        self.item = item
        self._queue = queue
        self._on_open_folder = on_open_folder
        self._pulse_id = 0
        self.set_activatable(False)

        box = Gtk.Box(spacing=12)
        for side in ("top", "bottom"):
            getattr(box, f"set_margin_{side}")(8)
        box.set_margin_start(10)
        box.set_margin_end(6)
        self.add(box)

        self._pic = Gtk.Image()
        self._pic.set_valign(Gtk.Align.CENTER)
        if item.thumbnail is not None:
            self._pic.set_size_request(ROW_THUMB_W, 54)
            self._pic.set_from_pixbuf(scaled(item.thumbnail, ROW_THUMB_W))
        else:  # обложки нет: не держим пустое место
            self._pic.set_no_show_all(True)
        box.pack_start(self._pic, False, False, 0)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        info.set_valign(Gtk.Align.CENTER)
        box.pack_start(info, True, True, 0)

        title = Gtk.Label(label=item.title, xalign=0)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        info.pack_start(title, False, False, 0)

        sub = Gtk.Label(label=f"{item.channel}, {item.preset.label}", xalign=0)
        sub.set_ellipsize(Pango.EllipsizeMode.END)
        sub.get_style_context().add_class("dim-label")
        info.pack_start(sub, False, False, 0)

        self._bar = Gtk.ProgressBar()
        self._bar.set_no_show_all(True)
        info.pack_start(self._bar, False, False, 0)

        self._status = Gtk.Label(xalign=0)
        self._status.set_ellipsize(Pango.EllipsizeMode.END)
        self._status.get_style_context().add_class("dim-label")
        info.pack_start(self._status, False, False, 0)

        actions = Gtk.Box(spacing=2)
        actions.set_valign(Gtk.Align.CENTER)
        box.pack_start(actions, False, False, 0)
        self._btn_toggle = icon_button("media-playback-pause-symbolic", "Пауза", self._on_toggle)
        self._btn_cancel = icon_button("process-stop-symbolic", "Отменить", self._on_cancel)
        self._btn_folder = icon_button("folder-open-symbolic", "Показать в папке", self._on_folder)
        self._btn_remove = icon_button("window-close-symbolic", "Убрать из списка", self._on_remove)
        for b in (self._btn_toggle, self._btn_cancel, self._btn_folder, self._btn_remove):
            actions.pack_start(b, False, False, 0)

        self.show_all()
        self.refresh()

    # ---------------------------------------------------------------- кнопки
    def _on_toggle(self, _b):
        if self.item.state in (State.WAITING, State.DOWNLOADING):
            self._queue.pause(self.item)
        else:  # пауза / ошибка / отмена: продолжить или повторить
            self._queue.resume(self.item)

    def _on_cancel(self, _b):
        self._queue.cancel(self.item)

    def _on_folder(self, _b):
        it = self.item
        self._on_open_folder(os.path.dirname(it.path) if it.path else it.dest_dir)

    def _on_remove(self, _b):
        self._queue.remove(self.item)

    # ---------------------------------------------------------------- вид
    def _status_text(self):
        it = self.item
        pct = f"{int(it.fraction * 100)}%"
        if it.state == State.WAITING:
            return "В очереди"
        if it.state == State.DOWNLOADING:
            if it.stopping == "pause":
                return "Останавливаю…"
            if it.stopping == "cancel":
                return "Отменяю…"
            parts = [pct]
            if it.speed:
                parts.append(core.format_speed(it.speed))
            if it.eta is not None:
                parts.append("осталось " + core.format_eta(it.eta))
            return ", ".join(parts)
        if it.state == State.PROCESSING:
            return it.process_label or "Обработка…"
        if it.state == State.PAUSED:
            return f"Приостановлено, {pct}" if it.touched else "Ожидает запуска"
        if it.state == State.DONE:
            try:
                return "Готово, " + core.format_size(os.path.getsize(it.path))
            except OSError:
                return "Готово"
        if it.state == State.ERROR:
            return it.error
        return "Отменено"

    def _pulse(self):
        if self.item.state != State.PROCESSING:
            self._pulse_id = 0
            return False
        self._bar.pulse()
        return True

    def refresh(self):
        it, st = self.item, self.item.state
        self._status.set_text(self._status_text())
        self._status.set_tooltip_text(it.error if st == State.ERROR else None)

        self._bar.set_visible(st not in TERMINAL)
        if st == State.PROCESSING:
            if not self._pulse_id:
                self._pulse_id = GLib.timeout_add(120, self._pulse)
        else:
            self._bar.set_fraction(it.fraction)

        self._btn_toggle.set_visible(st in (State.WAITING, State.DOWNLOADING, State.PAUSED,
                                            State.ERROR, State.CANCELLED))
        self._btn_toggle.set_sensitive(not it.stopping)
        if st in (State.WAITING, State.DOWNLOADING):
            icon, tip = "media-playback-pause-symbolic", "Пауза"
        elif st == State.PAUSED:
            icon, tip = "media-playback-start-symbolic", ("Продолжить" if it.touched else "Старт")
        else:
            icon, tip = "view-refresh-symbolic", "Повторить"
        img = Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON)
        img.show()
        self._btn_toggle.set_image(img)
        self._btn_toggle.set_tooltip_text(tip)

        self._btn_cancel.set_visible(st in (State.WAITING, State.DOWNLOADING, State.PAUSED))
        self._btn_cancel.set_sensitive(it.stopping != "cancel")
        self._btn_folder.set_visible(st == State.DONE)
        self._btn_remove.set_visible(st in TERMINAL)


# ==========================================================================
# Настройки
# ==========================================================================


class SettingsDialog(Gtk.Dialog):
    def __init__(self, parent, settings, on_folder_changed):
        super().__init__(title="Настройки", transient_for=parent, modal=True)
        self.set_resizable(False)
        self._s = settings
        self._on_folder_changed = on_folder_changed
        self.add_button("Закрыть", Gtk.ResponseType.CLOSE)

        grid = Gtk.Grid(column_spacing=12, row_spacing=10)
        grid.set_border_width(12)
        self.get_content_area().add(grid)

        # папка
        grid.attach(Gtk.Label(label="Папка загрузок", xalign=0), 0, 0, 1, 1)
        self._folder = Gtk.Label(label=settings.download_dir, xalign=0, hexpand=True)
        self._folder.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self._folder.set_max_width_chars(40)
        grid.attach(self._folder, 1, 0, 1, 1)
        pick = Gtk.Button(label="Изменить…")
        pick.connect("clicked", self._pick_folder)
        grid.attach(pick, 2, 0, 1, 1)

        # формат по умолчанию
        grid.attach(Gtk.Label(label="Формат по умолчанию", xalign=0), 0, 1, 1, 1)
        self._ids = [p.id for p in core.DEFAULT_CHOICES]
        fmt = Gtk.ComboBoxText()
        for p in core.DEFAULT_CHOICES:
            fmt.append_text(p.label)
        if settings.default_format in self._ids:
            fmt.set_active(self._ids.index(settings.default_format))
        fmt.connect("changed", self._on_format)
        grid.attach(fmt, 1, 1, 2, 1)

        # галочки
        auto = Gtk.CheckButton(label="Начинать загрузку сразу после добавления")
        auto.set_active(settings.autostart)
        auto.connect("toggled", lambda b: self._set("autostart", b.get_active()))
        grid.attach(auto, 0, 2, 3, 1)
        upd = Gtk.CheckButton(label="Обновлять yt-dlp при запуске (не чаще раза в 12 часов)")
        upd.set_active(settings.auto_update)
        upd.connect("toggled", lambda b: self._set("auto_update", b.get_active()))
        grid.attach(upd, 0, 3, 3, 1)

        # yt-dlp
        grid.attach(Gtk.Label(label="Версия yt-dlp", xalign=0), 0, 4, 1, 1)
        self._version = Gtk.Label(label="…", xalign=0)
        grid.attach(self._version, 1, 4, 1, 1)
        ubox = Gtk.Box(spacing=6)
        self._spinner = Gtk.Spinner()
        self._update_btn = Gtk.Button(label="Обновить сейчас")
        self._update_btn.connect("clicked", self._on_update)
        ubox.pack_start(self._spinner, False, False, 0)
        ubox.pack_start(self._update_btn, False, False, 0)
        grid.attach(ubox, 2, 4, 1, 1)

        self.show_all()
        threading.Thread(target=self._load_version, daemon=True).start()

    def _load_version(self):
        version = core.installed_version()
        call_ui(self._version.set_text, version or "не установлен")

    def _set(self, key, value):
        setattr(self._s, key, value)
        self._s.save()

    def _pick_folder(self, _b):
        def chosen(path):
            self._set("download_dir", path)
            self._folder.set_text(path)
            self._on_folder_changed()
        choose_folder(self, self._s.download_dir, chosen)

    def _on_format(self, combo):
        idx = combo.get_active()
        if 0 <= idx < len(self._ids):
            self._set("default_format", self._ids[idx])

    def _on_update(self, _b):
        self._update_btn.set_sensitive(False)
        self._spinner.start()
        core.update_in_background(lambda r: call_ui(self._on_update_done, r))

    def _on_update_done(self, result):
        if not self.get_realized():  # диалог уже закрыли
            return
        self._spinner.stop()
        self._update_btn.set_sensitive(True)
        self._version.set_text(result.new or result.old or self._version.get_text())
        self._version.set_tooltip_text(result.message)
        parent = self.get_transient_for()
        if parent is not None:
            parent.set_status(result.message, 8)


# ==========================================================================
# Главное окно
# ==========================================================================


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Re Saver")
        self.set_default_size(720, 680)
        self.settings = core.Settings.load()
        self._token = 0         # номер запроса: устаревшие ответы игнорируем
        self._info = None       # core.MediaInfo текущего превью
        self._thumb = None      # Pixbuf текущего превью
        self._preset_ids = []
        self._rows = {}
        self._status_token = 0

        self.queue = core.DownloadQueue(
            self._on_item_added, self._on_item_changed, self._on_item_removed,
            dispatch=call_ui)
        self._build_ui()

        # действия и горячие клавиши
        for name, fn in (("focus-url", lambda: self.url_entry.grab_focus()),
                         ("add", self._on_add), ("prefs", self._on_prefs)):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", lambda *_, f=fn: f())
            self.add_action(act)

        # ссылку можно перетащить на окно
        self.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
        self.drag_dest_add_uri_targets()
        self.drag_dest_add_text_targets()
        self.connect("drag-data-received", self._on_drop)
        self.connect("delete-event", self._on_close)

        self._check_ffmpeg()
        if self.settings.auto_update:
            core.auto_update(self.settings, lambda r: call_ui(self._on_auto_update_done, r))

    # ================================================================ интерфейс
    def _build_ui(self):
        header = Gtk.HeaderBar(show_close_button=True, title="Re Saver")
        prefs = Gtk.Button.new_from_icon_name("preferences-system-symbolic", Gtk.IconSize.BUTTON)
        prefs.set_tooltip_text("Настройки (Ctrl+,)")
        prefs.connect("clicked", lambda *_: self._on_prefs())
        header.pack_end(prefs)
        self.set_titlebar(header)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for side in ("top", "bottom", "start", "end"):
            getattr(root, f"set_margin_{side}")(12)
        self.add(root)

        # нет ffmpeg
        self.banner = Gtk.InfoBar()
        self.banner.set_message_type(Gtk.MessageType.WARNING)
        banner_text = Gtk.Label(
            label="ffmpeg не найден. Установите его: sudo apt install ffmpeg", xalign=0)
        banner_text.show()
        self.banner.get_content_area().add(banner_text)
        self.banner.add_button("Проверить снова", Gtk.ResponseType.OK)
        self.banner.connect("response", lambda *_: self._check_ffmpeg())
        self.banner.set_no_show_all(True)
        self.banner.hide()
        root.pack_start(self.banner, False, False, 0)

        # ссылка
        row = Gtk.Box(spacing=8)
        self.url_entry = Gtk.Entry(hexpand=True)
        self.url_entry.set_placeholder_text("Вставь ссылку на видео или аудио")
        self.url_entry.connect("activate", self._on_find)
        self.find_btn = Gtk.Button(label="Найти")
        self.find_btn.connect("clicked", self._on_find)
        row.pack_start(self.url_entry, True, True, 0)
        row.pack_start(self.find_btn, False, False, 0)
        root.pack_start(row, False, False, 0)

        # превью
        self.preview = Gtk.Stack()
        self.preview.set_no_show_all(True)  # блок скрыт, пока не введена ссылка
        for name, page in (("loading", self._build_loading()),
                           ("error", self._build_error()),
                           ("ready", self._build_ready())):
            page.show_all()  # иначе стек не сможет выбрать страницу
            self.preview.add_named(page, name)
        root.pack_start(self.preview, False, False, 0)

        # очередь
        head = Gtk.Box(spacing=8)
        title = Gtk.Label(xalign=0, hexpand=True)
        title.set_markup("<b>Загрузки</b>")
        clear = Gtk.Button(label="Очистить завершённые")
        clear.set_relief(Gtk.ReliefStyle.NONE)
        clear.connect("clicked", lambda *_: self.queue.clear_finished())
        head.pack_start(title, True, True, 0)
        head.pack_start(clear, False, False, 0)
        root.pack_start(head, False, False, 0)

        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        hint = Gtk.Label(label="Пока пусто")
        hint.get_style_context().add_class("dim-label")
        hint.show()
        self.listbox.set_placeholder(hint)
        scroll = Gtk.ScrolledWindow(hexpand=True, vexpand=True)
        scroll.set_shadow_type(Gtk.ShadowType.IN)
        scroll.add(self.listbox)
        root.pack_start(scroll, True, True, 0)

        # строка состояния
        self.status = Gtk.Label(xalign=0)
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        self.status.get_style_context().add_class("dim-label")
        root.pack_start(self.status, False, False, 0)

    def _build_loading(self):
        box = Gtk.Box(spacing=10, halign=Gtk.Align.CENTER)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        self.spinner = Gtk.Spinner()
        box.pack_start(self.spinner, False, False, 0)
        box.pack_start(Gtk.Label(label="Получаю информацию…"), False, False, 0)
        return box

    def _build_error(self):
        box = Gtk.Box(spacing=10, halign=Gtk.Align.CENTER)
        box.set_margin_top(14)
        box.set_margin_bottom(14)
        box.pack_start(Gtk.Image.new_from_icon_name("dialog-warning-symbolic",
                                                    Gtk.IconSize.LARGE_TOOLBAR), False, False, 0)
        self.error_label = Gtk.Label(wrap=True, selectable=True, xalign=0)
        self.error_label.set_max_width_chars(70)
        box.pack_start(self.error_label, False, False, 0)
        return box

    def _build_ready(self):
        ready = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)

        top = Gtk.Box(spacing=12)
        self.preview_pic = Gtk.Image()
        self.preview_pic.set_size_request(PREVIEW_W, 99)
        self.preview_pic.set_valign(Gtk.Align.START)
        top.pack_start(self.preview_pic, False, False, 0)
        meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        meta.set_valign(Gtk.Align.START)
        self.title_label = Gtk.Label(xalign=0, wrap=True, lines=2, selectable=True)
        self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.channel_label = Gtk.Label(xalign=0)
        self.channel_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.channel_label.get_style_context().add_class("dim-label")
        meta.pack_start(self.title_label, False, False, 0)
        meta.pack_start(self.channel_label, False, False, 0)
        top.pack_start(meta, True, True, 0)
        ready.pack_start(top, False, False, 0)

        q = Gtk.Box(spacing=8)
        q.pack_start(Gtk.Label(label="Качество"), False, False, 0)
        self.quality = Gtk.ComboBoxText(hexpand=True)
        q.pack_start(self.quality, True, True, 0)
        ready.pack_start(q, False, False, 0)

        f = Gtk.Box(spacing=8)
        f.pack_start(Gtk.Label(label="Папка"), False, False, 0)
        self.folder_label = Gtk.Label(xalign=0, hexpand=True)
        self.folder_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        pick = Gtk.Button(label="Изменить…")
        pick.connect("clicked", lambda *_: self._on_choose_folder())
        f.pack_start(self.folder_label, True, True, 0)
        f.pack_start(pick, False, False, 0)
        ready.pack_start(f, False, False, 0)

        self.add_btn = Gtk.Button(label="Добавить в очередь")
        self.add_btn.set_tooltip_text("Ctrl+Enter")
        self.add_btn.get_style_context().add_class("suggested-action")
        self.add_btn.set_halign(Gtk.Align.END)
        self.add_btn.connect("clicked", lambda *_: self._on_add())
        ready.pack_start(self.add_btn, False, False, 0)
        return ready

    # ================================================================ утилиты
    def set_status(self, text, seconds=5):
        self.status.set_text(text)
        self._status_token += 1
        token = self._status_token

        def clear():
            if token == self._status_token:
                self.status.set_text("")
            return False
        if seconds:
            GLib.timeout_add_seconds(seconds, clear)

    def _check_ffmpeg(self):
        self.banner.set_visible(not core.ffmpeg_available())

    def _show_preview(self, page):
        self.preview.show()
        self.preview.set_visible_child_name(page)

    # ================================================================ поиск ссылки
    def start_find(self, url):
        self.url_entry.set_text(url)
        self._on_find()

    def _on_drop(self, _w, _ctx, _x, _y, data, _info, _time):
        text = (data.get_text() or "").strip()
        if not text and data.get_uris():
            text = data.get_uris()[0]
        text = text.splitlines()[0].strip() if text else ""
        if core.URL_RE.match(text):
            self.start_find(text)

    def _on_find(self, *_args):
        url = self.url_entry.get_text().strip()
        if not url:
            self.set_status("Вставь ссылку")
            return
        if not core.URL_RE.match(url):
            url = "https://" + url

        self._token += 1
        token = self._token
        self._info = None
        self._thumb = None
        self.preview_pic.clear()
        self.preview_pic.show()
        self.add_btn.set_sensitive(False)
        self.find_btn.set_sensitive(False)
        self._show_preview("loading")
        self.spinner.start()

        threading.Thread(target=self._fetch_worker, args=(token, url), daemon=True).start()

    def _fetch_worker(self, token, url):
        """Рабочий поток: метаданные, затем обложка. UI трогаем только через call_ui."""
        try:
            info = core.fetch_info(url)
        except core.DownloaderError as exc:
            call_ui(self._on_fetch_error, token, str(exc))
            return
        except Exception:  # noqa: BLE001
            call_ui(self._on_fetch_error, token,
                    "Не удалось получить данные. Проверь ссылку и соединение.")
            return
        call_ui(self._on_fetch_done, token, info)
        call_ui(self._on_thumb, token, core.fetch_thumbnail(info.thumbnail_urls))

    def _on_fetch_error(self, token, message):
        if token != self._token:
            return
        self.spinner.stop()
        self.find_btn.set_sensitive(True)
        self.error_label.set_text(message)
        self.preview.set_visible_child_name("error")

    def _on_fetch_done(self, token, info):
        if token != self._token:
            return
        self._info = info
        self.spinner.stop()
        self.find_btn.set_sensitive(True)
        self.title_label.set_text(info.title)
        duration = core.format_duration(info.duration)
        self.channel_label.set_text(
            f"{info.channel}, {duration}" if duration else info.channel)
        self._populate_quality(info.presets)
        self.folder_label.set_text(self.settings.download_dir)
        self.add_btn.set_sensitive(True)
        self.preview.set_visible_child_name("ready")

    def _on_thumb(self, token, data):
        if token != self._token:
            return
        pix = make_pixbuf(data, PREVIEW_W) if data else None
        if pix:
            self._thumb = pix
            self.preview_pic.set_from_pixbuf(pix)
        else:
            self.preview_pic.hide()  # обложки нет: убираем пустое место

    # ================================================================ качество и папка
    def _populate_quality(self, presets):
        self.quality.remove_all()
        self._preset_ids = [p.id for p in presets]
        for p in presets:
            self.quality.append_text(p.label)
        chosen = core.pick_default(presets, self.settings.default_format)
        if chosen in self._preset_ids:
            self.quality.set_active(self._preset_ids.index(chosen))

    def _selected_preset(self):
        idx = self.quality.get_active()
        if 0 <= idx < len(self._preset_ids):
            return core.PRESETS[self._preset_ids[idx]]
        return None

    def _on_choose_folder(self):
        def chosen(path):
            self.settings.download_dir = path  # запоминаем последнюю выбранную папку
            self.settings.save()
            self.folder_label.set_text(path)
        choose_folder(self, self.settings.download_dir, chosen)

    # ================================================================ добавление в очередь
    def _on_add(self):
        if not self._info or not self.add_btn.get_sensitive():
            return
        if not core.ffmpeg_available():
            self._check_ffmpeg()
            self.set_status("Без ffmpeg скачивание невозможно")
            return
        preset = self._selected_preset()
        if preset is None:
            self.set_status("Выбери качество")
            return

        dest = self.settings.download_dir
        try:
            os.makedirs(dest, exist_ok=True)
            if not os.access(dest, os.W_OK):
                raise OSError
        except OSError:
            self.set_status("Нет доступа к выбранной папке, выбери другую")
            return

        info = self._info
        self.queue.add(info.url, info.title, info.channel, preset, dest,
                       self._thumb, self.settings.autostart)
        self.set_status("Добавлено в очередь")

        # Готовим окно к следующей ссылке
        self._token += 1
        self._info = None
        self._thumb = None
        self.url_entry.set_text("")
        self.preview.hide()
        self.url_entry.grab_focus()

    # ================================================================ события очереди
    def _on_item_added(self, item):
        row = QueueRow(item, self.queue, self._open_folder)
        self._rows[item.uid] = row
        self.listbox.add(row)

    def _on_item_changed(self, item, old):
        row = self._rows.get(item.uid)
        if row:
            row.refresh()
        if item.state != old:
            if item.state == State.DONE:
                self.set_status(f"Готово: {item.title}", 8)
                if not self.is_active():
                    notify(f"Готово: {item.title}")
            elif item.state == State.ERROR:
                self.set_status(item.error, 10)
                if not self.is_active():
                    notify(f"Не вышло: {item.title}")
        # окно закрыли во время загрузки: когда всё кончилось, выходим
        if not self.get_visible() and not self.queue.has_active():
            self.destroy()

    def _on_item_removed(self, item):
        row = self._rows.pop(item.uid, None)
        if row:
            self.listbox.remove(row)

    def _open_folder(self, path):
        if not open_folder(path):
            self.set_status("Не удалось открыть папку")

    # ================================================================ настройки и обновление
    def _on_prefs(self):
        dlg = SettingsDialog(self, self.settings,
                             lambda: self.folder_label.set_text(self.settings.download_dir))
        dlg.run()
        dlg.destroy()

    def _on_auto_update_done(self, result):
        if result.status == "updated":  # тихое обновление: сообщаем только об успехе
            self.set_status(result.message, 8)

    # ================================================================ закрытие окна
    def _on_close(self, *_):
        if self.queue.has_active():
            # загрузки идут: прячем окно, они доделаются и приложение закроется само
            self.hide()
            return True
        self.queue.shutdown()
        return False

    def confirm_quit(self):
        """Ctrl+Q при активных загрузках: спрашиваем."""
        if not self.queue.has_active():
            return True
        dlg = Gtk.MessageDialog(
            parent=self, message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE, text="Выйти из приложения?")
        dlg.format_secondary_text(
            "Активные загрузки будут приостановлены, очередь не сохраняется.")
        dlg.add_buttons("Остаться", Gtk.ResponseType.CANCEL, "Выйти", Gtk.ResponseType.OK)
        ok = dlg.run() == Gtk.ResponseType.OK
        dlg.destroy()
        return ok


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.win = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        Gtk.Window.set_default_icon_name(ICON_NAME)
        self.set_accels_for_action("win.focus-url", ["<Primary>l"])
        self.set_accels_for_action("win.add", ["<Primary>Return"])
        self.set_accels_for_action("win.prefs", ["<Primary>comma"])
        quit_act = Gio.SimpleAction.new("quit", None)
        quit_act.connect("activate", self.on_quit)
        self.add_action(quit_act)
        self.set_accels_for_action("app.quit", ["<Primary>q"])

    def on_quit(self, *_):
        if self.win is None or self.win.confirm_quit():
            self.quit()

    def get_win(self):
        if self.win is None:
            self.win = Window(self)
            self.win.connect("destroy", lambda *_: setattr(self, "win", None))
            self.win.show_all()
        return self.win

    def do_command_line(self, cmdline):
        urls = [a for a in cmdline.get_arguments()[1:] if core.URL_RE.match(a)]
        win = self.get_win()
        win.present()
        if urls:
            win.start_find(urls[0])
        else:
            win.url_entry.grab_focus()
        return 0

    def do_shutdown(self):
        if self.win is not None:
            self.win.queue.shutdown()  # не оставляем yt-dlp сиротой
        Gtk.Application.do_shutdown(self)


def run_gui(argv):
    GLib.set_prgname(APP_ID)  # имя окна для дока совпадает с ярлыком
    return App().run(argv)
