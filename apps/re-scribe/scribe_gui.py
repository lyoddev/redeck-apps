#!/usr/bin/env python3
"""Окно Re Scribe (GTK3). Вся работа идёт в scribe_core, здесь только интерфейс.

Одно окно на всё: второй запуск (в том числе «Открыть с помощью») отдаёт файлы
уже работающему окну. Внешний вид берётся из системной темы.
"""

import json
import shutil
import subprocess
import sys
import threading
import traceback
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as Indicator  # noqa: E402
except (ValueError, ImportError):
    Indicator = None

import scribe_core as core  # noqa: E402

APP_ID = "io.redeck.ReScribe"  # как у ярлыка: io.redeck. + NAME без пробелов
WM_CLASS = APP_ID  # класс окна = id = имя ярлыка (DESKTOP_ID и WMCLASS в app.conf)
CONFIG_DIR = Path.home() / ".config" / "slushai"
CONFIG_PATH = CONFIG_DIR / "config.json"
HISTORY_PATH = CONFIG_DIR / "history.json"
HISTORY_KEYS = ("path", "name", "status", "text", "error", "lang", "translation", "tr_error", "tr_dst")
DEFAULTS = {"language": "ru", "model": "small", "newline_segments": False, "target": "auto"}
STATE_CLASSES = {"done": "success", "error": "error", "cancel": "warning"}


def ui(fn, *args):
    """Выполнить fn в потоке окна: из рабочих потоков интерфейс трогать нельзя."""
    GLib.idle_add(lambda: (fn(*args), False)[1])


def icon_name():
    theme = Gtk.IconTheme.get_default()
    for name in (APP_ID, WM_CLASS):
        if theme.has_icon(name):
            return name
    return "audio-x-generic"


def load_config():
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text()))
    except Exception:  # noqa: BLE001
        pass
    return cfg


def save_config(cfg):
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2))
    except Exception as e:  # noqa: BLE001
        print("Не смог сохранить настройки:", e, file=sys.stderr)


def mark(label, kind):
    ctx = label.get_style_context()
    for c in STATE_CLASSES.values():
        ctx.remove_class(c)
    if kind in STATE_CLASSES:
        ctx.add_class(STATE_CLASSES[kind])


def set_accent(btn, on):
    ctx = btn.get_style_context()
    if on:
        ctx.add_class("suggested-action")
    else:
        ctx.remove_class("suggested-action")


def status_info(j):
    """Что написать про файл: (текст, состояние, доля прогресса или None)."""
    if j["tr_busy"]:
        f = j.get("tr_frac", 0.0)
        return f"Переводится · {f * 100:.0f}%", "run", f
    st = j["status"]
    if st == "wait":
        return "В очереди", "wait", None
    if st == "run":
        f = j.get("frac", 0.0)
        return (f"Распознаётся · {f * 100:.0f}%" if f > 0 else "Распознаётся…"), "run", f
    if st == "done":
        if not j["text"]:
            return "Речи не найдено", "done", None
        if j["translation"]:
            return "Готово · есть перевод", "done", None
        if j["tr_error"]:
            return "Готово · ошибка перевода", "error", None
        return "Готово", "done", None
    if st == "error":
        return "Ошибка распознавания", "error", None
    return "Прервано", "cancel", None


class FileRow(Gtk.ListBoxRow):
    """Строка файла: имя, отдельно статус, отдельно полоска прогресса."""

    def __init__(self, jid):
        super().__init__()
        self.jid = jid
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        box.set_border_width(8)
        self.name = Gtk.Label(xalign=0)
        self.name.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.state = Gtk.Label(xalign=0)
        self.bar = Gtk.ProgressBar()
        box.pack_start(self.name, False, False, 0)
        box.pack_start(self.state, False, False, 0)
        box.pack_start(self.bar, False, False, 0)
        self.add(box)
        self.show_all()

    def set_state(self, name, text, kind, frac):
        self.name.set_text(name)
        self.name.set_tooltip_text(name)
        self.state.set_text(text)
        mark(self.state, kind)
        self.bar.set_visible(frac is not None)
        if frac is not None:
            self.bar.set_fraction(frac)


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Re Scribe")
        self.hide_on_close = False
        self.cfg = load_config()
        if self.cfg["model"] not in {q[0] for q in core.QUALITY}:
            self.cfg["model"] = "small"
        self.engine = core.Engine()
        self.jobs = []
        self.rows = {}
        self.next_id = 1
        self.running = False
        self.cancel = threading.Event()
        self.model_ready = False
        self.loading = False
        self.mode = "orig"
        self.ignore_tab = False
        self.scrolls = {}
        self.shown_id = None
        self.prev_sel = set()
        self.fixing = False

        self.set_icon_name(icon_name())
        w, h = (self.cfg.get("win") or [1040, 740])[:2]
        self.set_default_size(max(640, int(w)), max(420, int(h)))
        self.set_size_request(640, 420)
        self.build_ui()
        self.connect("delete-event", self.on_delete)

        self.drag_dest_set(Gtk.DestDefaults.ALL, [Gtk.TargetEntry.new("text/uri-list", 0, 0)],
                           Gdk.DragAction.COPY)
        self.connect("drag-data-received", self.on_drop)

        ag = Gtk.AccelGroup()
        self.add_accel_group(ag)
        for accel, fn in (("<Primary>v", self.paste), ("<Primary>o", self.choose_files),
                          ("<Primary>s", self.save), ("Delete", self.delete_selected),
                          ("<Primary>q", app.quit_all)):
            key, mods = Gtk.accelerator_parse(accel)
            ag.connect(key, mods, Gtk.AccelFlags.VISIBLE, lambda *_a, f=fn: (f(), True)[1])

    # ---------- сборка окна ----------
    def make_combo(self, items, active, handler):
        c = Gtk.ComboBoxText()
        for code, name in items:
            c.append(code, name)
        if not c.set_active_id(active):
            c.set_active(0)
        c.connect("changed", handler)
        return c

    def labeled(self, text, widget):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.pack_start(Gtk.Label(label=text), False, False, 0)
        box.pack_start(widget, False, False, 0)
        return box

    def build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_border_width(12)
        self.add(root)

        self.lang = self.make_combo(core.LANGUAGES, self.cfg["language"], self.on_lang)
        self.model_box = self.make_combo([(c, n) for c, n, _ in core.QUALITY], self.cfg["model"], self.on_model)
        self.model_box.set_tooltip_text("\n".join(f"{n}: {t}" for _c, n, t in core.QUALITY))
        self.target_box = self.make_combo(core.TARGET_CHOICES, self.cfg.get("target", "auto"), self.on_target)
        self.newline = Gtk.CheckButton(label="Каждая фраза с новой строки")
        self.newline.set_active(bool(self.cfg["newline_segments"]))
        self.newline.connect("toggled", self.on_newline)

        # FlowBox сам переносит настройки на вторую строку, если окно узкое
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_homogeneous(False)
        flow.set_column_spacing(16)
        flow.set_row_spacing(6)
        flow.set_min_children_per_line(1)
        flow.set_max_children_per_line(4)
        for w in (self.labeled("Язык записи", self.lang),
                  self.labeled("Качество", self.model_box),
                  self.labeled("Перевести на", self.target_box),
                  self.newline):
            flow.add(w)
        for ch in flow.get_children():
            ch.set_can_focus(False)
        root.pack_start(flow, False, False, 0)

        self.pages = Gtk.Stack()
        self.pages.add_named(self.build_empty(), "empty")
        self.pages.add_named(self.build_work(), "work")
        root.pack_start(self.pages, True, True, 0)

        self.status = Gtk.Label(label="Загружаю модель…", xalign=0)
        self.status.get_style_context().add_class("dim-label")
        root.pack_start(self.status, False, False, 0)

    def build_empty(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.CENTER)
        t = Gtk.Label()
        t.set_markup("<span size='x-large' weight='bold'>Добавь аудио или видео</span>")
        s = Gtk.Label(label="Перетащи файлы в окно или выбери их на компьютере")
        h = Gtk.Label(label="Подойдут WAV, MP3, M4A, OGG, FLAC и видео. Можно сразу несколько файлов.")
        h.get_style_context().add_class("dim-label")
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.set_halign(Gtk.Align.CENTER)
        b_pick = Gtk.Button(label="Выбрать файлы…")
        set_accent(b_pick, True)
        b_pick.connect("clicked", lambda *_: self.choose_files())
        b_paste = Gtk.Button(label="Вставить из буфера (Ctrl+V)")
        b_paste.connect("clicked", lambda *_: self.paste())
        row.pack_start(b_pick, False, False, 0)
        row.pack_start(b_paste, False, False, 0)
        for w in (t, s, h):
            box.pack_start(w, False, False, 0)
        box.pack_start(row, False, False, 8)
        return box

    def text_page(self):
        sw = Gtk.ScrolledWindow()
        sw.set_shadow_type(Gtk.ShadowType.IN)
        view = Gtk.TextView()
        view.set_editable(False)
        view.set_cursor_visible(False)
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        for m in ("left", "right", "top", "bottom"):
            getattr(view, f"set_{m}_margin")(12)
        view.drag_dest_unset()  # чтобы перетаскивание файлов ловило само окно
        sw.add(view)
        return sw, view

    def build_work(self):
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)

        # слева файлы
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        lh = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lab = Gtk.Label(xalign=0)
        lab.set_markup("<b>Файлы</b>")
        b_add = Gtk.Button(label="+ Добавить")
        b_add.connect("clicked", lambda *_: self.choose_files())
        more = Gtk.MenuButton(label="Ещё")
        menu = Gtk.Menu()
        for text, fn in (("Убрать выбранное", self.delete_selected), ("Очистить список", self.clear)):
            it = Gtk.MenuItem(label=text)
            it.connect("activate", lambda _i, f=fn: f())
            menu.append(it)
        menu.show_all()
        more.set_popup(menu)
        lh.pack_start(lab, True, True, 0)
        lh.pack_start(b_add, False, False, 0)
        lh.pack_start(more, False, False, 0)
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.MULTIPLE)
        self.listbox.connect("selected-rows-changed", self.on_sel_changed)
        self.listbox.connect("button-press-event", self.on_list_click)
        lsw = Gtk.ScrolledWindow()
        lsw.set_shadow_type(Gtk.ShadowType.IN)
        lsw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        lsw.add(self.listbox)
        left.pack_start(lh, False, False, 0)
        left.pack_start(lsw, True, True, 0)
        left.set_size_request(260, -1)

        # справа текст
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        right.set_margin_start(10)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hv = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.h_name = Gtk.Label(xalign=0)
        self.h_name.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.h_state = Gtk.Label(xalign=0)
        hv.pack_start(self.h_name, False, False, 0)
        hv.pack_start(self.h_state, False, False, 0)
        self.stop_btn = Gtk.Button(label="Отменить обработку")
        self.stop_btn.connect("clicked", lambda *_: self.stop())
        head.pack_start(hv, True, True, 0)
        head.pack_start(self.stop_btn, False, False, 0)
        self.h_bar = Gtk.ProgressBar()

        self.sw_orig, self.view_orig = self.text_page()
        self.sw_tr, self.view_tr = self.text_page()
        self.buf_orig = self.view_orig.get_buffer()
        self.buf_tr = self.view_tr.get_buffer()
        self.nb = Gtk.Notebook()
        self.nb.append_page(self.sw_orig, Gtk.Label(label="Оригинал"))
        self.nb.append_page(self.sw_tr, Gtk.Label(label="Перевод"))
        self.nb.connect("switch-page", self.on_tab)

        self.hint = Gtk.Label(xalign=0)
        self.hint.set_line_wrap(True)
        self.hint.get_style_context().add_class("dim-label")
        self.reason = Gtk.Label(xalign=0)
        self.reason.set_line_wrap(True)
        self.reason.get_style_context().add_class("dim-label")
        acts = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.b_translate = Gtk.Button(label="Перевести")
        self.b_translate.connect("clicked", lambda *_: self.start_translate())
        self.b_copy = Gtk.Button(label="Копировать оригинал")
        self.b_copy.connect("clicked", lambda *_: self.copy())
        self.b_save = Gtk.Button(label="Сохранить оригинал")
        self.b_save.connect("clicked", lambda *_: self.save())
        acts.pack_start(self.reason, True, True, 0)
        acts.pack_start(self.b_translate, False, False, 0)
        acts.pack_start(self.b_copy, False, False, 0)
        acts.pack_start(self.b_save, False, False, 0)

        for w, ex in ((head, False), (self.h_bar, False), (self.nb, True),
                      (self.hint, False), (acts, False)):
            right.pack_start(w, ex, ex, 0)

        paned.pack1(left, False, False)
        paned.pack2(right, True, False)
        paned.set_position(300)
        return paned

    def start(self):
        """Показать окно и привести всё в порядок (скрыть то, что сейчас не нужно)."""
        self.show_all()
        self.load_history()
        self.refresh_all()
        self.preload()

    def refresh_all(self):
        for j in self.jobs:
            self.refresh_item(j["id"])
        self.sync_running_ui()
        self.update_pages()
        self.refresh_view()

    def on_delete(self, *_):
        self.cfg["win"] = list(self.get_size())
        save_config(self.cfg)
        self.save_history()
        if self.hide_on_close:
            self.hide()
            return True
        return False

    def save_state(self):
        self.cfg["win"] = list(self.get_size())
        save_config(self.cfg)
        self.save_history()

    # ---------- настройки ----------
    def on_lang(self, c):
        self.cfg["language"] = c.get_active_id()
        save_config(self.cfg)
        self.refresh_view()

    def on_model(self, c):
        self.cfg["model"] = c.get_active_id()
        save_config(self.cfg)
        self.preload()

    def on_target(self, c):
        self.cfg["target"] = c.get_active_id()
        save_config(self.cfg)
        self.refresh_view()

    def on_newline(self, b):
        self.cfg["newline_segments"] = b.get_active()
        save_config(self.cfg)

    def sync_running_ui(self):
        """Кнопка отмены видна только во время работы, настройки распознавания на это время заблокированы."""
        self.stop_btn.set_visible(self.running)
        tip = "Во время обработки менять нельзя" if self.running else None
        for w in (self.lang, self.model_box, self.newline):
            w.set_sensitive(not self.running)
            w.set_tooltip_text(tip) if tip else None
        if not self.running:
            self.model_box.set_tooltip_text("\n".join(f"{n}: {t}" for _c, n, t in core.QUALITY))

    # ---------- модель ----------
    def preload(self):
        size = self.cfg["model"]
        self.model_ready = False
        self.loading = True
        if core.model_cached(size):
            self.set_status("Загружаю модель…")
        else:
            self.set_status("Скачиваю модель, это только в первый раз и может занять несколько минут "
                            "(нужен интернет, у «Точного» около 1,5 ГБ)…")

        def run():
            try:
                self.engine.model(size)
                ui(self.on_model_loaded, size)
            except Exception as e:  # noqa: BLE001
                print("Ошибка загрузки модели:", e, file=sys.stderr)
                ui(self.on_model_failed, size, str(e))

        threading.Thread(target=run, daemon=True).start()

    def on_model_loaded(self, size):
        if size != self.cfg["model"]:
            return
        self.loading = False
        self.model_ready = True
        self.set_status("Модель загружена, готов")
        self.maybe_start()

    def on_model_failed(self, size, err=""):
        if size != self.cfg["model"]:
            return
        self.loading = False
        short = " ".join(err.split())[:160]
        self.set_status(f"Модель не загрузилась: {short}. Смени качество или добавь файл, и я попробую ещё раз")

    # ---------- добавление файлов ----------
    def choose_files(self):
        dlg = Gtk.FileChooserNative.new("Выбери аудио или видео", self, Gtk.FileChooserAction.OPEN,
                                        "Открыть", "Отмена")
        dlg.set_select_multiple(True)
        dlg.set_current_folder(str(Path.home()))
        media = Gtk.FileFilter()
        media.set_name("Аудио и видео")
        media.add_mime_type("audio/*")
        media.add_mime_type("video/*")
        for ext in sorted(core.AUDIO_EXT):
            media.add_pattern("*" + ext)
        allf = Gtk.FileFilter()
        allf.set_name("Все файлы")
        allf.add_pattern("*")
        dlg.add_filter(media)
        dlg.add_filter(allf)
        if dlg.run() == Gtk.ResponseType.ACCEPT:
            self.add_files(dlg.get_filenames())

    def clipboard_paths(self):
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        paths = []
        uris = cb.wait_for_uris()
        if uris:
            paths = [Gio.File.new_for_uri(u).get_path() for u in uris]
        if not any(paths):
            sd = cb.wait_for_contents(Gdk.Atom.intern("x-special/gnome-copied-files", False))
            if sd is not None:
                raw = bytes(sd.get_data()).decode(errors="ignore")
                paths = [Gio.File.new_for_uri(x.strip()).get_path()
                         for x in raw.splitlines()[1:] if x.startswith("file:")]
        return [p for p in paths if p]

    def paste(self):
        paths = self.clipboard_paths()
        if not paths:
            self.set_status("В буфере нет файлов. Скопируй аудиофайл в файловом менеджере (Ctrl+C) и нажми сюда")
            return
        self.add_files(paths)

    def on_drop(self, _w, _ctx, _x, _y, data, _info, _time):
        paths = [Gio.File.new_for_uri(u).get_path() for u in (data.get_uris() or [])]
        paths = [p for p in paths if p]
        if paths:
            self.add_files(paths)

    def add_files(self, paths):
        audio = core.collect_audio(paths)
        if not audio:
            self.set_status("Это не аудио. Подойдут wav, mp3, m4a, ogg, flac и видеофайлы")
            return
        first = None
        for p in audio:
            job = {"id": self.next_id, "path": p, "name": Path(p).name, "status": "wait",
                   "text": "", "error": "", "lang": "", "translation": "", "tr_busy": False,
                   "tr_error": "", "tr_dst": "", "frac": 0.0, "tr_frac": 0.0, "sep": " "}
            self.next_id += 1
            self.jobs.append(job)
            self.add_row(job)
            first = first or job
        self.save_history()
        self.update_pages()
        if not self.listbox.get_selected_rows():
            self.listbox.select_row(self.rows[first["id"]])
        self.maybe_start()

    def add_row(self, job):
        row = FileRow(job["id"])
        self.rows[job["id"]] = row
        self.listbox.add(row)
        row.show_all()
        self.refresh_item(job["id"])

    def on_sel_changed(self, *_):
        """GTK в режиме «несколько» добавляет клик к выбору. Обычный клик должен выбирать один файл,
        а с Ctrl или Shift набираются несколько (для «Убрать выбранное»)."""
        if self.fixing:
            return
        ids = {r.jid for r in self.listbox.get_selected_rows()}
        added = ids - self.prev_sel
        ok, state = Gtk.get_current_event_state()
        held = ok and bool(state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK))
        if len(added) == 1 and len(ids) > 1 and not held:
            keep = self.rows[next(iter(added))]
            self.fixing = True
            self.listbox.unselect_all()
            self.listbox.select_row(keep)
            self.fixing = False
            ids = {keep.jid}
        self.prev_sel = ids
        self.refresh_view()

    def job(self, jid):
        return next((j for j in self.jobs if j["id"] == jid), None)

    def current_job(self):
        rows = self.listbox.get_selected_rows()
        return self.job(rows[0].jid) if rows else None

    def update_pages(self):
        self.pages.set_visible_child_name("work" if self.jobs else "empty")

    def refresh_item(self, jid):
        j, row = self.job(jid), self.rows.get(jid)
        if j and row:
            text, kind, frac = status_info(j)
            row.set_state(j["name"], text, kind, frac)

    # ---------- история ----------
    def save_history(self):
        try:
            data = [{k: j[k] for k in HISTORY_KEYS} for j in self.jobs]
            HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = HISTORY_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(HISTORY_PATH)
        except Exception as e:  # noqa: BLE001
            print("Не смог сохранить историю:", e, file=sys.stderr)

    def load_history(self):
        try:
            data = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return
        for d in data:
            try:
                job = {"id": self.next_id, "path": d["path"], "name": d["name"], "status": d["status"],
                       "text": d.get("text", ""), "error": d.get("error", ""), "lang": d.get("lang", ""),
                       "translation": d.get("translation", ""), "tr_busy": False,
                       "tr_error": d.get("tr_error", ""), "tr_dst": d.get("tr_dst", ""),
                       "frac": 1.0, "tr_frac": 0.0, "sep": " "}
            except KeyError:
                continue
            if job["status"] in ("wait", "run"):  # программу закрыли посреди работы
                job["status"] = "cancel"
            self.next_id += 1
            self.jobs.append(job)
            self.add_row(job)
        if self.jobs:
            self.listbox.select_row(self.rows[self.jobs[0]["id"]])

    # ---------- очередь расшифровки ----------
    def maybe_start(self):
        if self.running:
            return
        job = next((j for j in self.jobs if j["status"] == "wait"), None)
        if job is None:
            return
        if not self.model_ready:
            if not self.loading:
                self.preload()
            self.set_status("Модель ещё грузится, расшифровка начнётся сама")
            return
        self.running = True
        self.cancel.clear()
        job.update(status="run", frac=0.0, text="", error="",
                   sep="\n" if self.cfg["newline_segments"] else " ")
        self.sync_running_ui()
        self.refresh_item(job["id"])
        self.refresh_view()
        self.set_status(f"Расшифровываю: {job['name']}")
        opts = (self.cfg["language"], self.cfg["model"], self.cfg["newline_segments"])
        threading.Thread(target=self.work, args=(job["id"], job["path"], opts), daemon=True).start()

    def work(self, jid, path, opts):
        lang, size, lines = opts
        try:
            text, detected = self.engine.transcribe(
                path, lang=lang, size=size, lines=lines,
                on_progress=lambda f, t: ui(self.on_progress, jid, f, t),
                cancelled=self.cancel.is_set)
            ui(self.on_done, jid, text, detected)
        except core.Cancelled:
            ui(self.on_cancelled, jid)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            ui(self.on_failed, jid, str(e))

    def on_progress(self, jid, frac, piece):
        j = self.job(jid)
        if j is None:
            return
        if piece:
            j["text"] += (j["sep"] if j["text"] else "") + piece
        j["frac"] = frac
        self.refresh_item(jid)
        if self.current_job() is j:
            self.update_header(j)
            if piece:
                if self.buf_orig.get_char_count() == 0:
                    self.refresh_view()
                else:
                    adj = self.sw_orig.get_vadjustment()
                    at_bottom = adj.get_value() >= adj.get_upper() - adj.get_page_size() - 4
                    self.buf_orig.insert(self.buf_orig.get_end_iter(), j["sep"] + piece)
                    if at_bottom:  # если читаешь выше, текст не дёргается
                        GLib.idle_add(self._scroll, self.sw_orig, None)
            self.update_actions(j)

    def on_done(self, jid, text, lang):
        j = self.job(jid)
        if j is not None:
            j.update(status="done", text=text, frac=1.0, lang=lang or j["lang"])
            self.refresh_item(jid)
            self.save_history()
            if self.current_job() is j:
                self.refresh_view()
        self.next_job()

    def on_failed(self, jid, err):
        j = self.job(jid)
        if j is not None:
            j.update(status="error", error=err)
            self.refresh_item(jid)
            self.save_history()
            if self.current_job() is j:
                self.refresh_view()
        self.next_job()

    def on_cancelled(self, jid):
        j = self.job(jid)
        if j is not None:
            j["status"] = "cancel"
            self.refresh_item(jid)
        for other in self.jobs:
            if other["status"] == "wait":
                other["status"] = "cancel"
                self.refresh_item(other["id"])
        self.save_history()
        self.finish("Остановлено")
        self.refresh_view()

    def next_job(self):
        self.running = False
        if any(j["status"] == "wait" for j in self.jobs):
            self.maybe_start()
        else:
            self.finish("Готово")
            self.refresh_view()
            if not self.is_active() and shutil.which("notify-send"):
                subprocess.Popen(["notify-send", "Re Scribe", "Расшифровка готова"])

    def finish(self, text):
        self.running = False
        self.sync_running_ui()
        self.set_status(text)

    def stop(self):
        self.cancel.set()
        self.set_status("Останавливаю…")

    def retry(self, jid):
        j = self.job(jid)
        if j is None or j["status"] not in ("error", "cancel") or j["tr_busy"]:
            return
        j.update(status="wait", text="", error="", lang="", translation="", tr_error="", tr_dst="", frac=0.0)
        self.refresh_item(jid)
        self.save_history()
        self.refresh_view()
        self.maybe_start()

    # ---------- показ ----------
    def on_tab(self, _nb, _page, num):
        if self.ignore_tab:
            return
        self.mode = "orig" if num == 0 else "tr"
        self.refresh_view()

    def show_tab(self, mode):
        self.mode = mode
        self.ignore_tab = True
        self.nb.set_current_page(0 if mode == "orig" else 1)
        self.ignore_tab = False

    def target_info(self, j):
        cfg_lang = self.cfg["language"]
        src = j["lang"] or (cfg_lang if cfg_lang in core.TARGETS else "")
        return core.target_for(src, self.cfg.get("target", "auto"))

    def update_header(self, j):
        if j is None:
            self.h_name.set_markup("<b>Файл не выбран</b>")
            self.h_state.set_text("")
            self.h_bar.set_visible(False)
            return
        text, kind, frac = status_info(j)
        self.h_name.set_markup(f"<big><b>{GLib.markup_escape_text(j['name'])}</b></big>")
        self.h_name.set_tooltip_text(j["name"])
        self.h_state.set_text(text)
        mark(self.h_state, kind)
        self.h_bar.set_visible(frac is not None)
        if frac is not None:
            self.h_bar.set_fraction(frac)

    def shown_text(self):
        j = self.current_job()
        if j is None:
            return ""
        return j["translation"] if self.mode == "tr" else j["text"]

    def update_actions(self, j):
        txt = self.shown_text()
        which = "перевод" if self.mode == "tr" else "оригинал"
        self.b_copy.set_label(f"Копировать {which}")
        self.b_save.set_label(f"Сохранить {which}")
        self.b_copy.set_sensitive(bool(txt))
        self.b_save.set_sensitive(bool(txt))

        enabled, label, reason = False, "Перевести", ""
        if j is not None:
            if j["tr_busy"]:
                label, reason = "Переводится…", "Идёт перевод. Пока можно читать оригинал."
            elif j["status"] == "wait":
                reason = "Файл ждёт очереди на расшифровку"
            elif j["status"] == "run":
                reason = "Перевод станет доступен, когда закончится расшифровка"
            elif j["status"] == "cancel":
                reason = "Расшифровка была прервана, перевод недоступен"
            elif j["status"] == "error":
                reason = "Расшифровка не удалась, переводить нечего"
            elif not j["text"]:
                reason = "В записи нет речи, переводить нечего"
            else:
                dst, why = self.target_info(j)
                if dst is None:
                    reason = why
                else:
                    enabled = True
                    again = bool(j["translation"]) and j["tr_dst"] == dst
                    label = "Перевести заново" if again else f"Перевести на {core.LANG_NAMES[dst]}"
        self.b_translate.set_label(label)
        self.b_translate.set_sensitive(enabled)
        self.b_translate.set_tooltip_text(reason or None)
        self.reason.set_text(reason)
        self.reason.set_visible(bool(reason))
        primary = enabled and not (j and j["translation"])
        set_accent(self.b_translate, primary)
        set_accent(self.b_copy, bool(txt) and not primary)

    def orig_content(self, j):
        st = j["status"]
        if st == "error":
            return "", ("Не удалось расшифровать файл. Проверь, что он не битый, или попробуй другое "
                        "качество.\n\nПодробности: " + j["error"])
        if st == "wait":
            return "", "Файл в очереди. Расшифровка начнётся сама."
        if st == "cancel":
            note = "[Расшифровка была прервана, показана только готовая часть]"
            return (note + "\n\n" + j["text"], "") if j["text"] else ("", note)
        if st == "run":
            return j["text"], "Идёт расшифровка… Текст дописывается по ходу."
        return j["text"], "Речи не найдено."

    def tr_content(self, j):
        if j["status"] == "cancel":
            return "", "Расшифровка была прервана, поэтому перевода нет."
        if j["tr_busy"]:
            return "", "Перевожу… Пока можно открыть вкладку «Оригинал» и читать."
        if j["tr_error"]:
            return "", ("Не удалось получить перевод. Оригинал на месте, можно повторить.\n\n"
                        "Подробности: " + j["tr_error"])
        if j["translation"]:
            return j["translation"], ""
        return "", "Перевод ещё не создан.\nВыбери язык в «Перевести на» и нажми «Перевести»."

    @staticmethod
    def set_text(buf, text):
        start, end = buf.get_bounds()
        if buf.get_text(start, end, False) != text:
            buf.set_text(text)

    def _scroll(self, sw, pos):
        adj = sw.get_vadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size() if pos is None else pos)
        return False

    def refresh_view(self):
        j = self.current_job()
        new_id = j["id"] if j else None
        changed = new_id != self.shown_id
        if changed and self.shown_id is not None:
            self.scrolls[(self.shown_id, "orig")] = self.sw_orig.get_vadjustment().get_value()
            self.scrolls[(self.shown_id, "tr")] = self.sw_tr.get_vadjustment().get_value()
        self.shown_id = new_id
        self.update_header(j)
        self.update_actions(j)
        self.stop_btn.set_visible(self.running)
        if j is None:
            self.set_text(self.buf_orig, "")
            self.set_text(self.buf_tr, "")
            self.nb.set_tab_label_text(self.sw_tr, "Перевод")
            self.hint.set_text("Выбери файл в списке слева.")
            self.hint.set_visible(True)
            return
        if j["tr_busy"]:
            tab = "Перевод · идёт"
        elif j["tr_error"]:
            tab = "Перевод · ошибка"
        elif j["translation"]:
            tab = "Перевод · готов"
        else:
            tab = "Перевод"
        self.nb.set_tab_label_text(self.sw_tr, tab)
        otext, ohint = self.orig_content(j)
        ttext, thint = self.tr_content(j)
        self.set_text(self.buf_orig, otext)
        self.set_text(self.buf_tr, ttext)
        text, hint = (ttext, thint) if self.mode == "tr" else (otext, ohint)
        self.hint.set_text(hint)
        self.hint.set_visible(bool(hint) and not text)
        if self.nb.get_current_page() != (1 if self.mode == "tr" else 0):
            self.show_tab(self.mode)
        if changed:
            for mode, sw in (("orig", self.sw_orig), ("tr", self.sw_tr)):
                end = j["status"] == "run" and mode == "orig"
                GLib.idle_add(self._scroll, sw, None if end else self.scrolls.get((j["id"], mode), 0))

    # ---------- перевод ----------
    def start_translate(self):
        j = self.current_job()
        if j is None or j["tr_busy"] or j["status"] != "done" or not j["text"]:
            return
        dst, why = self.target_info(j)
        if dst is None:
            self.set_status(why)
            return
        src = j["lang"] or self.cfg["language"]
        j.update(tr_busy=True, tr_error="", tr_dst=dst, tr_frac=0.0)
        self.show_tab("tr")
        self.refresh_item(j["id"])
        self.refresh_view()
        self.set_status("Перевожу…")
        threading.Thread(target=self.tr_work, args=(j["id"], j["text"], src, dst), daemon=True).start()

    def tr_work(self, jid, text, src, dst):
        try:
            out = core.translate(text, src, dst,
                                 lambda f: ui(self.on_tr_progress, jid, f),
                                 lambda m: ui(self.set_status, m))
            ui(self.on_tr_done, jid, out, dst)
        except ImportError:
            ui(self.on_tr_failed, jid, "Не установлена библиотека перевода. "
                                       "Поставь её в окружение приложения: pip install argostranslate")
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            ui(self.on_tr_failed, jid, str(e))

    def on_tr_progress(self, jid, frac):
        j = self.job(jid)
        if j is None:
            return
        j["tr_frac"] = frac
        self.refresh_item(jid)
        if self.current_job() is j:
            self.update_header(j)
        self.set_status(f"Перевожу… {frac * 100:.0f}%")

    def on_tr_done(self, jid, text, dst):
        j = self.job(jid)
        if j is None:
            return
        j.update(translation=text, tr_busy=False, tr_error="", tr_dst=dst)
        self.refresh_item(jid)
        self.set_status("Перевод готов")
        self.save_history()
        if self.current_job() is j:
            self.refresh_view()

    def on_tr_failed(self, jid, err):
        j = self.job(jid)
        if j is None:
            return
        j.update(tr_busy=False, tr_error=err)
        self.refresh_item(jid)
        self.set_status("Ошибка перевода")
        self.save_history()
        self.refresh_view()

    # ---------- список: меню, удаление, очистка ----------
    def on_list_click(self, _lb, ev):
        if ev.button != 3:
            return False
        row = self.listbox.get_row_at_y(int(ev.y))
        if row is None:
            return True
        if not row.is_selected():
            self.listbox.unselect_all()
            self.listbox.select_row(row)
        j = self.job(row.jid)
        m = Gtk.Menu()
        if j and j["status"] in ("error", "cancel") and not j["tr_busy"]:
            it = Gtk.MenuItem(label="Повторить распознавание")
            it.connect("activate", lambda _i, jid=j["id"]: self.retry(jid))
            m.append(it)
        it = Gtk.MenuItem(label="Убрать из списка")
        it.connect("activate", lambda _i: self.delete_selected())
        m.append(it)
        m.show_all()
        m.popup_at_pointer(ev)
        return True

    def delete_selected(self):
        rows = self.listbox.get_selected_rows()
        if not rows:
            self.set_status("Выбери в списке, что убрать (можно несколько, с зажатым Ctrl или Shift)")
            return
        deleted = skipped = 0
        for row in rows:
            j = self.job(row.jid)
            if j is None:
                continue
            if j["status"] == "run" or j["tr_busy"]:
                skipped += 1
                continue
            self.jobs.remove(j)
            self.rows.pop(row.jid, None)
            self.listbox.remove(row)
            deleted += 1
        self.save_history()
        self.update_pages()
        self.refresh_view()
        msg = f"Убрано из списка: {deleted}. Сами файлы на диске не тронуты"
        if skipped:
            msg += ". Идущую расшифровку или перевод убрать нельзя, дождись конца или нажми «Отменить обработку»"
        self.set_status(msg)

    def clear(self):
        if self.running:
            self.set_status("Идёт расшифровка. Сначала дождись конца или нажми «Отменить обработку»")
            return
        if any(j["tr_busy"] for j in self.jobs):
            self.set_status("Идёт перевод, подожди")
            return
        for row in list(self.rows.values()):
            self.listbox.remove(row)
        self.jobs.clear()
        self.rows.clear()
        self.scrolls.clear()
        self.shown_id = None
        self.save_history()
        self.update_pages()
        self.refresh_view()
        self.set_status("Список очищен. Файлы на диске не тронуты")

    # ---------- копирование и сохранение ----------
    def copy(self):
        text = self.shown_text()
        if not text:
            self.set_status("Нечего копировать")
            return
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text, -1)
        self.set_status("Перевод скопирован" if self.mode == "tr" else "Оригинал скопирован")

    def save(self):
        text = self.shown_text()
        j = self.current_job()
        if not text or j is None:
            self.set_status("Нечего сохранять")
            return
        stem = Path(j["path"]).with_suffix("")
        suffix = f".{j['tr_dst'] or 'tr'}.txt" if self.mode == "tr" else ".txt"
        dlg = Gtk.FileChooserNative.new("Сохранить текст", self, Gtk.FileChooserAction.SAVE,
                                        "Сохранить", "Отмена")
        dlg.set_do_overwrite_confirmation(True)
        dlg.set_current_folder(str(stem.parent))
        dlg.set_current_name(stem.name + suffix)
        flt = Gtk.FileFilter()
        flt.set_name("Текст (*.txt)")
        flt.add_pattern("*.txt")
        dlg.add_filter(flt)
        if dlg.run() == Gtk.ResponseType.ACCEPT:
            path = dlg.get_filename()
            Path(path).write_text(text, encoding="utf-8")
            self.set_status(f"Сохранено: {Path(path).name}")

    def set_status(self, text):
        self.status.set_text(text)


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)
        self.win = None
        self.indicator = None

    def window(self):
        if self.win is None:
            self.win = Window(self)
            self.make_tray()
            self.win.start()
        return self.win

    def do_activate(self):
        self.window().present()

    def do_open(self, files, _n, _hint):
        w = self.window()
        w.present()
        w.add_files([f.get_path() for f in files if f.get_path()])

    def make_tray(self):
        """Значок в трее: закрытое окно прячется, модель остаётся в памяти, следующий файл идёт без ожидания."""
        if Indicator is None:
            return
        try:
            ind = Indicator.Indicator.new(APP_ID, icon_name(), Indicator.IndicatorCategory.APPLICATION_STATUS)
            ind.set_status(Indicator.IndicatorStatus.ACTIVE)
            menu = Gtk.Menu()
            show = Gtk.MenuItem(label="Открыть окно")
            show.connect("activate", lambda _i: self.win.present())
            quit_ = Gtk.MenuItem(label="Выйти")
            quit_.connect("activate", lambda _i: self.quit_all())
            menu.append(show)
            menu.append(quit_)
            menu.show_all()
            ind.set_menu(menu)
            ind.set_secondary_activate_target(show)
            self.indicator = ind
            self.win.hide_on_close = True
        except Exception as e:  # noqa: BLE001
            print("Трей не поднялся:", e, file=sys.stderr)

    def quit_all(self):
        if self.win is not None:
            self.win.save_state()
        self.quit()


def run(files):
    GLib.set_prgname(WM_CLASS)  # по этому имени панель задач связывает окно с ярлыком
    Gdk.set_program_class(WM_CLASS)
    return App().run([sys.argv[0]] + list(files))
