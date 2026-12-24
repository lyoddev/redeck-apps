"""Re Cut: окно (GTK3)."""

import sys
import tempfile
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk  # noqa: E402
from PIL import Image  # noqa: E402

import cut_core as core  # noqa: E402

APP_ID = "io.redeck.ReCut"


def to_pixbuf(img):
    return GdkPixbuf.Pixbuf.new_from_bytes(
        GLib.Bytes.new(img.tobytes()), GdkPixbuf.Colorspace.RGB, True, 8,
        img.width, img.height, img.width * 4)


def button(text, handler):
    b = Gtk.Button(label=text)
    b.connect("clicked", lambda *_: handler())
    return b


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Re Cut")
        self.set_default_size(760, 560)
        self.original = self.result = self.source = self.shown = None
        self.busy = False

        self.model = Gtk.ComboBoxText()
        self.model.append("exact", "Точно")
        self.model.append("fast", "Быстро")
        self.model.set_active_id("exact")
        self.model.connect("changed", lambda *_: self.original and self.process())
        self.before = Gtk.ToggleButton(label="Оригинал")
        self.before.connect("toggled", lambda *_: self.redraw())
        self.fill = Gtk.CheckButton(label="Фон цветом")
        self.color = Gtk.ColorButton(rgba=Gdk.RGBA(1, 1, 1, 1))
        self.fill.connect("toggled", lambda *_: self.redraw())
        self.color.connect("color-set", lambda *_: self.fill.set_active(True) or self.redraw())

        top = Gtk.Box(spacing=8)
        for w in (button("Открыть…", self.pick), button("Вставить", self.paste),
                  self.model, self.before):
            top.pack_start(w, False, False, 0)
        top.pack_end(self.color, False, False, 0)
        top.pack_end(self.fill, False, False, 0)

        self.area = Gtk.DrawingArea(hexpand=True, vexpand=True)
        self.area.connect("draw", self.draw)
        self.save_btn = button("Сохранить…", self.save)
        self.copy_btn = button("Копировать", self.copy)
        self.status = Gtk.Label(xalign=0, ellipsize=3)
        self.status.set_text("Перетащите картинки или папку")
        bottom = Gtk.Box(spacing=8)
        bottom.pack_start(self.status, True, True, 0)
        bottom.pack_end(self.save_btn, False, False, 0)
        bottom.pack_end(self.copy_btn, False, False, 0)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, border_width=10)
        root.pack_start(top, False, False, 0)
        root.pack_start(self.area, True, True, 0)
        root.pack_start(bottom, False, False, 0)
        self.add(root)
        self.top = top
        self.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
        self.drag_dest_add_uri_targets()
        self.connect("drag-data-received", self.dropped)
        self.connect("key-press-event", self.key)
        self.ready(False)
        root.show_all()

    def ready(self, yes):
        self.save_btn.set_sensitive(yes)
        self.copy_btn.set_sensitive(yes)

    # ---------- откуда берём ----------
    def pick(self):
        d = Gtk.FileChooserNative.new("Открыть", self, Gtk.FileChooserAction.OPEN, None, None)
        d.set_select_multiple(True)
        f = Gtk.FileFilter()
        f.set_name("Картинки")
        f.add_mime_type("image/*")
        d.add_filter(f)
        files = d.get_filenames() if d.run() == Gtk.ResponseType.ACCEPT else []
        d.destroy()
        self.open(files)

    def dropped(self, _w, _c, _x, _y, data, _i, _t):
        self.open([Gio.File.new_for_uri(u).get_path() for u in data.get_uris()])

    def paste(self):
        if self.busy:
            return
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        pb = cb.wait_for_image()
        if not pb:
            uris = cb.wait_for_uris()
            if uris:
                self.open([Gio.File.new_for_uri(u).get_path() for u in uris])
            else:
                self.status.set_text("В буфере нет картинки")
            return
        with tempfile.NamedTemporaryFile(suffix=".png") as tmp:
            pb.savev(tmp.name, "png", [], [])
            self.original, self.source = core.load_image(tmp.name), None
        self.process()

    def open(self, paths):
        paths = core.collect([p for p in paths if p])
        if self.busy or not paths:
            return
        if len(paths) > 1:
            self.batch(paths)
            return
        try:
            self.original, self.source = core.load_image(paths[0]), paths[0]
        except Exception as e:
            self.status.set_text(f"{paths[0].name}: {e}")
            return
        self.process()

    # ---------- работа в отдельном потоке ----------
    def run_job(self, job, done):
        self.busy = True
        self.top.set_sensitive(False)
        self.ready(False)
        self.status.set_text("Убираю фон…")

        def progress(text):
            GLib.idle_add(self.status.set_text, text)

        def work():
            try:
                result, error = job(progress), None
            except Exception as e:
                result, error = None, str(e)
            GLib.idle_add(finish, result, error)

        def finish(result, error):
            self.busy = False
            self.top.set_sensitive(True)
            if error:
                self.status.set_text(f"Не вышло: {error}")
            else:
                done(result)

        threading.Thread(target=work, daemon=True).start()

    def process(self):
        img, model = self.original, self.model.get_active_id()
        self.result = None
        self.redraw()

        def done(result):
            self.result = result
            self.before.set_active(False)
            self.ready(True)
            self.status.set_text("Готово")
            self.redraw()

        self.run_job(lambda progress: core.cut(img, model, progress), done)

    def batch(self, paths):
        model, color = self.model.get_active_id(), self.background()

        def job(progress):
            failed = []
            for i, path in enumerate(paths, 1):
                progress(f"{i} из {len(paths)}: {path.name}")
                try:
                    out = core.cut(core.load_image(path), model, progress)
                    core.save(out, core.next_name(path), color)
                except Exception:
                    failed.append(path.name)
            return failed

        def done(failed):
            self.ready(self.result is not None)
            text = f"Сохранено рядом с оригиналами: {len(paths) - len(failed)}"
            self.status.set_text(text + (f", не вышло: {', '.join(failed)}" if failed else ""))

        self.run_job(job, done)

    # ---------- показ и результат ----------
    def background(self):
        if not self.fill.get_active():
            return None
        c = self.color.get_rgba()
        return "#%02x%02x%02x" % tuple(round(v * 255) for v in (c.red, c.green, c.blue))

    def redraw(self):
        img = self.original if self.before.get_active() or not self.result else self.result
        if img is not None and img is self.result and self.background():
            img = Image.alpha_composite(Image.new("RGBA", img.size, self.background()), img)
        if img is not None:
            img = img.copy()
            img.thumbnail((1600, 1600))
        self.shown = None if img is None else to_pixbuf(img)
        self.area.queue_draw()

    def draw(self, area, cr):
        if not self.shown:
            return
        W, H = area.get_allocated_width(), area.get_allocated_height()
        w, h = self.shown.get_width(), self.shown.get_height()
        k = min(W / w, H / h, 1.0)
        x, y = int((W - w * k) / 2), int((H - h * k) / 2)
        cr.rectangle(x, y, int(w * k), int(h * k))
        cr.clip()
        for iy in range(int(h * k) // 12 + 1):  # шашечки под прозрачным
            for ix in range(int(w * k) // 12 + 1):
                v = 0.8 if (ix + iy) % 2 else 0.95
                cr.set_source_rgb(v, v, v)
                cr.rectangle(x + ix * 12, y + iy * 12, 12, 12)
                cr.fill()
        cr.translate(x, y)
        cr.scale(k, k)
        Gdk.cairo_set_source_pixbuf(cr, self.shown, 0, 0)
        cr.paint()

    def save(self):
        d = Gtk.FileChooserNative.new("Сохранить", self, Gtk.FileChooserAction.SAVE, None, None)
        d.set_do_overwrite_confirmation(True)
        if self.source:
            d.set_current_folder(str(Path(self.source).parent))
            d.set_current_name(core.next_name(self.source).name)
        else:
            d.set_current_name("без_фона.png")
        path = d.get_filename() if d.run() == Gtk.ResponseType.ACCEPT else None
        d.destroy()
        if not path:
            return
        if not Path(path).suffix:
            path += ".png"
        try:
            core.save(self.result, path, self.background())
            self.status.set_text(f"Сохранено: {path}")
        except (OSError, ValueError) as e:
            self.status.set_text(f"Не сохранилось: {e}")

    def copy(self):
        img = self.result
        if self.background():
            img = Image.alpha_composite(Image.new("RGBA", img.size, self.background()), img)
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        cb.set_image(to_pixbuf(img))
        cb.store()
        self.status.set_text("Скопировано")

    def key(self, _, e):
        if not e.state & Gdk.ModifierType.CONTROL_MASK:
            return False
        code = e.hardware_keycode  # работает и в русской раскладке
        if code == 55:  # V
            self.paste()
        elif code == 32 and not self.busy:  # O
            self.pick()
        elif code == 39 and self.save_btn.get_sensitive():  # S
            self.save()
        elif code == 54 and self.copy_btn.get_sensitive():  # C
            self.copy()
        elif code in (24, 25):  # Q, W
            self.close()
        else:
            return False
        return True


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)

    def do_activate(self):
        (self.get_active_window() or Window(self)).present()

    def do_open(self, files, _n, _hint):
        self.do_activate()
        self.get_active_window_or_first().open([f.get_path() for f in files])

    def get_active_window_or_first(self):
        return self.get_active_window() or self.get_windows()[0]


def run(files=()):
    GLib.set_prgname(APP_ID)
    GLib.set_application_name("Re Cut")
    return App().run([sys.argv[0]] + [str(Path(f).resolve()) for f in files])
