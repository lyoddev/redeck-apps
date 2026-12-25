"""Re ColorForge: окно (GTK3)."""
import os
import sys
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk  # noqa: E402

import cf_core as core  # noqa: E402
from cf_extra import Extra  # noqa: E402


def pixbuf(rgba):
    h, w = rgba.shape[:2]
    return GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(rgba.tobytes()),
                                           GdkPixbuf.Colorspace.RGB, True, 8, w, h, w * 4)


def button(text, handler):
    b = Gtk.Button(label=text)
    b.connect("clicked", lambda *_: handler())
    return b


def combo(items, active):
    c = Gtk.ComboBoxText()
    for key, text in items:
        c.append(key, text)
    c.set_active_id(active)
    return c


class Window(Extra, Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Re ColorForge")
        self.set_default_size(1200, 760)
        self.doc = self.pb = self.index = None
        self.pending = 0
        self.geom = (0, 0, 1)

        bar = Gtk.Box(spacing=6)
        self.scheme = combo(core.SCHEMES + [("palettes", "Из моих палитр")], "harmonic")
        self.count = Gtk.SpinButton.new_with_range(1, 500, 1)
        self.count.set_value(20)
        for w in (button("Открыть…", self.open_dialog), button("Сохранить проект…", self.save),
                  button("Отменить", lambda: self.history("undo")),
                  button("Вернуть", lambda: self.history("redo")),
                  self.scheme, self.count, button("Сгенерировать", self.generate)):
            bar.pack_start(w, False, False, 0)
        bar.pack_end(button("Экспорт…", self.export), False, False, 0)

        self.channels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        side = Gtk.ScrolledWindow()
        side.set_size_request(280, -1)
        side.add(self.channels)

        self.canvas = Gtk.DrawingArea(hexpand=True, vexpand=True)
        self.canvas.connect("draw", self.draw)
        self.connect_canvas()

        self.thumbs = Gtk.ListStore(GdkPixbuf.Pixbuf, str, int)
        self.grid = Gtk.IconView(model=self.thumbs, pixbuf_column=0, text_column=1)
        self.grid.set_columns(1)
        self.grid.set_item_width(132)
        self.grid.set_selection_mode(Gtk.SelectionMode.MULTIPLE)
        self.grid.connect("selection-changed", self.selected)
        scroll = Gtk.ScrolledWindow()
        scroll.set_size_request(170, -1)
        scroll.add(self.grid)

        self.body = Gtk.Box(spacing=8)
        self.body.pack_start(side, False, False, 0)
        self.body.pack_start(self.canvas, True, True, 0)
        self.body.pack_start(scroll, False, False, 0)
        self.status = Gtk.Label(xalign=0)
        self.status.set_text("Перетащите картинку или проект")
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, border_width=8)
        root.pack_start(bar, False, False, 0)
        root.pack_start(self.body, True, True, 0)
        root.pack_start(self.status, False, False, 0)
        self.add(root)
        self.bar = bar
        self.build_extra(root)
        self.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
        self.drag_dest_add_uri_targets()
        self.connect("drag-data-received", self.dropped)
        root.show_all()

    def dropped(self, _w, _c, _x, _y, data, _i, _t):
        uris = data.get_uris()
        if uris and self.body.get_sensitive():
            self.load(Gio.File.new_for_uri(uris[0]).get_path())

    def choose(self, title, action, name=None):
        d = Gtk.FileChooserNative.new(title, self, action, None, None)
        d.set_do_overwrite_confirmation(True)
        if name:
            d.set_current_name(name)
        path = d.get_filename() if d.run() == Gtk.ResponseType.ACCEPT else None
        d.destroy()
        return path

    def open_dialog(self):
        path = self.choose("Открыть", Gtk.FileChooserAction.OPEN)
        if path:
            self.load(path)

    def load(self, path):
        try:
            scale = 1.0
            if path.lower().endswith(".svg"):
                scale = self.ask_number("Во сколько раз увеличить SVG?", 1, 1, 4)
                if scale is None:
                    return
            self.doc = core.Doc(path, float(scale))
        except Exception as e:
            self.status.set_text(f"Не открылось: {e}")
            return
        self.index, self.zoom, self.pan = None, 1.0, [0, 0]
        self.thumbs.clear()
        self.build_channels()
        self.refresh()
        self.status.set_text(f"Открыто: {os.path.basename(path)}")
        if self.doc.variants:
            self.make_thumbs()

    def build_channels(self):
        for w in self.channels.get_children():
            w.destroy()
        self.radios = {}
        group = None
        for ch in self.doc.channels:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            head = Gtk.Box(spacing=6)
            radio = Gtk.RadioButton.new_with_label_from_widget(group, ch.name)
            group = group or radio
            self.radios[ch.id] = radio
            on = Gtk.CheckButton(active=ch.enabled, tooltip_text="Красить этот канал")
            on.connect("toggled", lambda w, c=ch: self.change(c, "enabled", w.get_active()))
            rgba = Gdk.RGBA()
            rgba.parse(ch.color)
            color = Gtk.ColorButton(rgba=rgba)
            color.connect("color-set", self.pick_color, ch)
            head.pack_start(on, False, False, 0)
            head.pack_start(radio, True, True, 0)
            head.pack_start(color, False, False, 0)
            box.pack_start(head, False, False, 0)
            for key, text, low in (("brightness", "Яркость", -100), ("saturation", "Насыщ.", -100),
                                   ("strength", "Тени", 0)):
                line = Gtk.Box(spacing=6)
                line.pack_start(Gtk.Label(label=text, xalign=0, width_chars=8), False, False, 0)
                s = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, low, 100, 1)
                s.set_value(getattr(ch, key))
                s.connect("value-changed",
                          lambda w, c=ch, k=key: self.change(c, k, int(w.get_value())))
                line.pack_start(s, True, True, 0)
                box.pack_start(line, False, False, 0)
            self.channel_tail(box, ch)
            self.channels.pack_start(box, False, False, 0)
        self.channels.show_all()

    def pick_color(self, w, ch):
        c = w.get_rgba()
        self.change(ch, "color", "#%02x%02x%02x" % tuple(
            round(v * 255) for v in (c.red, c.green, c.blue)))

    def change(self, ch, key, value):
        setattr(ch, key, value)
        self.grid.unselect_all()
        self.index = None
        if not self.pending:
            self.pending = GLib.timeout_add(60, self.refresh)

    def history(self, name):
        if self.doc and self.body.get_sensitive():
            getattr(self.doc.store, name)()
            self.refresh()

    def busy(self, text, job, done):
        self.bar.set_sensitive(False)
        self.body.set_sensitive(False)
        self.toolbar2.set_sensitive(False)
        self.status.set_text(text)

        def work():
            try:
                result, error = job(), None
            except Exception as e:
                result, error = None, str(e)
            GLib.idle_add(finish, result, error)

        def finish(result, error):
            self.bar.set_sensitive(True)
            self.body.set_sensitive(True)
            self.toolbar2.set_sensitive(True)
            if error:
                self.status.set_text(f"Ошибка: {error}")
            else:
                done(result)

        threading.Thread(target=work, daemon=True).start()

    def make_thumbs(self):
        def job():
            out = []
            for i in range(len(self.doc.variants)):
                pb = pixbuf(self.doc.render(i))
                k = 128 / max(pb.get_width(), pb.get_height())
                out.append(pb.scale_simple(max(1, int(pb.get_width() * k)),
                                           max(1, int(pb.get_height() * k)),
                                           GdkPixbuf.InterpType.BILINEAR))
            return out

        def done(thumbs):
            self.thumbs.clear()
            for i, pb in enumerate(thumbs):
                self.thumbs.append([pb, f"{i + 1:03d}", i])
            self.status.set_text(f"Вариантов: {len(thumbs)}")

        self.busy("Генерирую…", job, done)

    def generate(self):
        if not self.doc:
            return
        self.count.update()
        try:
            self.doc.generate(self.count.get_value_as_int(), self.scheme.get_active_id(),
                              self.base_color())
        except ValueError as e:
            self.status.set_text(str(e))
            return
        self.make_thumbs()

    def chosen(self):
        return sorted(self.thumbs[p][2] for p in self.grid.get_selected_items())

    def selected(self, _):
        chosen = self.chosen()
        if chosen:
            self.index = chosen[-1]
            self.refresh()

    def export(self):
        if not self.doc or not self.doc.variants:
            self.status.set_text("Сначала сгенерируйте варианты")
            return
        if not self.export_settings():
            return
        folder = self.choose("Папка для вариантов", Gtk.FileChooserAction.SELECT_FOLDER)
        if folder:
            indexes = self.chosen() or None
            self.busy("Сохраняю…", lambda: self.doc.export(folder, None, indexes),
                      lambda n: self.status.set_text(f"Сохранено файлов: {n}"))

    def save(self):
        if not self.doc:
            return
        path = self.choose("Сохранить проект", Gtk.FileChooserAction.SAVE,
                           os.path.basename(self.doc.project or "project.cfproj"))
        if path:
            if not path.endswith(".cfproj"):
                path += ".cfproj"
            try:
                self.doc.save(path)
                self.status.set_text(f"Проект сохранён: {path}")
            except OSError as e:
                self.status.set_text(f"Не сохранилось: {e}")


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="io.redeck.ReColorForge",
                         flags=Gio.ApplicationFlags.HANDLES_OPEN)

    def do_activate(self):
        (self.get_active_window() or Window(self)).present()

    def do_open(self, files, _n, _hint):
        self.do_activate()
        self.get_windows()[0].load(files[0].get_path())


def run(path=None):
    GLib.set_prgname("io.redeck.ReColorForge")
    return App().run([sys.argv[0]] + ([os.path.abspath(path)] if path else []))
