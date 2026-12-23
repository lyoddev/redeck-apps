"""Инструменты окна: холст, маски, палитры, настройки."""
import cairo
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

from core.colorizer import Channel, Colorizer
from core.colorutils import hex_to_rgb, is_valid_hex, rgb_to_hex
from core.exporter import contact_sheet, load_json, save_json
from core.masks import MaskStore
from core.palette_generator import make_colors
from core.segmentation import Analysis, SegParams, auto_segment


def to_pixbuf(a):
    h, w = a.shape[:2]
    return GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(a.tobytes()),
                                           GdkPixbuf.Colorspace.RGB, True, 8, w, h, w * 4)


def spin(value, low, high, step=1, digits=0):
    s = Gtk.SpinButton.new_with_range(low, high, step)
    s.set_digits(digits)
    s.set_value(value)
    return s


def hex_of(button):
    c = button.get_rgba()
    return "#%02x%02x%02x" % (round(c.red * 255), round(c.green * 255), round(c.blue * 255))


class Extra:
    zoom, pan = 1.0, [0, 0]
    stroke = drag = overlay = None
    show_original = False

    # ---------------------------------------------------------- панель
    def build_extra(self, root):
        bar = Gtk.Box(spacing=6)
        self.tool = Gtk.ComboBoxText()
        for key, text in (("pan", "Рука"), ("fill", "Заливка"), ("brush", "Кисть"), ("erase", "Ластик")):
            self.tool.append(key, text)
        self.tool.set_active_id("pan")
        self.tol = spin(12, 1, 60)
        self.radius = spin(10, 1, 200)
        self.masks = Gtk.CheckButton(label="Маски")
        self.contig = Gtk.CheckButton(label="Только смежное", active=True)
        # с инструментом разметки маски должны быть видны
        self.tool.connect("changed", lambda w: w.get_active_id() != "pan"
                          and self.masks.set_active(True))
        self.outline = Gtk.CheckButton(label="Контур")
        for w in (self.masks, self.outline):
            w.connect("toggled", lambda *_: self.redraw())
        self.use_base = Gtk.CheckButton(label="От цвета")
        self.base = Gtk.ColorButton(rgba=Gdk.RGBA(0.2, 0.4, 0.8, 1))
        for w in (self.tool, Gtk.Label(label="Допуск"), self.tol, Gtk.Label(label="Кисть"),
                  self.radius, self.contig, self.masks, self.outline, self.use_base, self.base):
            bar.pack_start(w, False, False, 0)
        menu = Gtk.Menu()
        for text, handler in (("Палитры…", self.edit_palettes),
                              ("Добавить канал", self.add_channel),
                              ("Вариант в каналы", self.apply_variant),
                              ("Разметка заново…", self.resplit),
                              ("Контактный лист…", self.sheet),
                              ("Сохранить настройки…", self.save_settings),
                              ("Загрузить настройки…", self.load_settings)):
            item = Gtk.MenuItem(label=text)
            item.connect("activate", lambda _, h=handler: self.doc and h())
            menu.append(item)
        menu.show_all()
        more = Gtk.MenuButton(label="Ещё", popup=menu)
        bar.pack_end(more, False, False, 0)
        root.pack_start(bar, False, False, 0)
        root.reorder_child(bar, 1)
        self.toolbar2 = bar
        self.connect("key-press-event", self.space, True)
        self.connect("key-release-event", self.space, False)

    def base_color(self):
        return hex_of(self.base) if self.use_base.get_active() else None

    def space(self, _, e, down):
        if e.keyval != Gdk.KEY_space or not self.doc or isinstance(self.get_focus(), Gtk.Entry):
            return False
        if down != self.show_original:
            self.show_original = down
            self.refresh()
        return True

    # ---------------------------------------------------------- холст
    def connect_canvas(self):
        m = Gdk.EventMask
        self.canvas.add_events(m.BUTTON_PRESS_MASK | m.BUTTON_RELEASE_MASK
                               | m.POINTER_MOTION_MASK | m.SCROLL_MASK)
        self.canvas.connect("button-press-event", self.click)
        self.canvas.connect("button-release-event", self.release)
        self.canvas.connect("motion-notify-event", self.motion)
        self.canvas.connect("scroll-event", self.wheel)

    def refresh(self):
        self.pending = 0
        rgba = self.doc.an.rgba if self.show_original else self.doc.render(self.index)
        self.pb = to_pixbuf(rgba)
        self.redraw()
        return False

    def redraw(self, quick=False):
        self.overlay = None
        if self.doc and (self.masks.get_active() or self.outline.get_active() or quick):
            self.overlay = to_pixbuf(self.doc.cz.mask_overlay(
                self.doc.channels, show_outline=self.outline.get_active(), quick=quick,
                show_masks=self.masks.get_active() or quick))
        self.canvas.queue_draw()

    def draw(self, area, cr):
        if not self.pb:
            return
        W, H = area.get_allocated_width(), area.get_allocated_height()
        w, h = self.pb.get_width(), self.pb.get_height()
        k = min(W / w, H / h) * self.zoom
        x, y = (W - w * k) / 2 + self.pan[0], (H - h * k) / 2 + self.pan[1]
        self.geom = (x, y, k)
        cr.translate(x, y)
        cr.scale(k, k)
        cr.rectangle(0, 0, w, h)
        cr.set_source_rgb(0.75, 0.75, 0.75)  # подложка под прозрачность
        cr.fill()
        for pb in (self.pb, self.overlay):
            if pb:
                Gdk.cairo_set_source_pixbuf(cr, pb, 0, 0)
                cr.get_source().set_filter(cairo.FILTER_NEAREST if k > 2 else cairo.FILTER_GOOD)
                cr.paint()

    def point(self, e):
        x, y, k = self.geom
        return int((e.x - x) // k), int((e.y - y) // k)

    def channel_id(self):
        return next((i for i, r in self.radios.items() if r.get_active()), None)

    def click(self, _, e):
        if not self.doc:
            return
        tool = self.tool.get_active_id()
        if e.button == 2 or tool == "pan":
            self.drag = (e.x - self.pan[0], e.y - self.pan[1])
            return
        cid, (x, y) = self.channel_id(), self.point(e)
        if cid is None or e.button not in (1, 3):
            return
        self.erasing = tool == "erase" or e.button == 3
        self.tol.update()
        self.radius.update()
        self.doc.store.begin()
        if tool == "fill":
            self.doc.store.flood(x, y, cid, self.tol.get_value(), self.contig.get_active(),
                                 remove=e.button == 3)
            self.doc.store.end()
            self.refresh()
        else:
            self.stroke = (x, y)
            self.paint(x, y, cid)

    def paint(self, x, y, cid):
        x0, y0 = self.stroke
        self.doc.store.brush_line(x0, y0, x, y, self.radius.get_value_as_int(), cid,
                                  self.erasing)
        self.stroke = (x, y)
        self.redraw(quick=True)

    def motion(self, _, e):
        if self.drag:
            self.pan = [e.x - self.drag[0], e.y - self.drag[1]]
            self.canvas.queue_draw()
        elif self.stroke:
            self.paint(*self.point(e), self.channel_id())

    def release(self, *_):
        self.drag = None
        if self.stroke:
            self.stroke = None
            self.doc.store.end()
            self.refresh()

    def wheel(self, _, e):
        if e.direction == Gdk.ScrollDirection.UP:
            self.zoom = min(20, self.zoom * 1.25)
        elif e.direction == Gdk.ScrollDirection.DOWN:
            self.zoom = max(1, self.zoom / 1.25)
        if self.zoom == 1:
            self.pan = [0, 0]
        self.canvas.queue_draw()

    # ---------------------------------------------------------- каналы
    def channel_tail(self, box, ch):
        line = Gtk.Box(spacing=6)
        mode = Gtk.ComboBoxText()
        mode.append("shade", "С тенями")
        mode.append("flat", "Ровный цвет")
        mode.set_active_id(ch.mode)
        mode.connect("changed", lambda w: self.change(ch, "mode", w.get_active_id()))
        line.pack_start(mode, False, False, 0)
        if ch.id == 0:
            keep = Gtk.CheckButton(label="Прозрачный", active=ch.keep_alpha)
            keep.connect("toggled", lambda w: self.change(ch, "keep_alpha", w.get_active()))
            line.pack_start(keep, False, False, 0)
        if ch.extra:
            b = Gtk.Button(label="Удалить")
            b.connect("clicked", lambda *_: self.remove_channel(ch))
            line.pack_end(b, False, False, 0)
        box.pack_start(line, False, False, 0)

    def add_channel(self):
        cid = max(c.id for c in self.doc.channels) + 1
        name = self.ask_text("Название канала", f"Канал {cid}")
        if name:
            self.doc.channels.append(Channel(id=cid, name=name, extra=True))
            self.build_channels()

    def remove_channel(self, ch):
        self.doc.store.begin()
        self.doc.store.clear_channel(ch.id)
        self.doc.store.end()
        self.doc.channels.remove(ch)
        self.doc.palettes.pop(ch.id, None)
        self.build_channels()
        self.refresh()

    def apply_variant(self):
        if self.index is None:
            self.status.set_text("Сначала выберите вариант")
            return
        pal = self.doc.variants[self.index]
        for c in self.doc.channels:
            if c.id in pal:
                c.color, c.enabled = pal[c.id], True
        self.index = None
        self.build_channels()
        self.refresh()

    # ---------------------------------------------------------- диалоги
    def dialog(self, title, widget):
        d = Gtk.Dialog(title=title, transient_for=self, modal=True)
        d.add_buttons("Отмена", Gtk.ResponseType.CANCEL, "OK", Gtk.ResponseType.OK)
        d.set_default_response(Gtk.ResponseType.OK)
        widget.set_property("margin", 10)
        d.get_content_area().pack_start(widget, True, True, 0)
        d.show_all()
        ok = d.run() == Gtk.ResponseType.OK
        return d, ok

    def form(self, title, rows):
        grid = Gtk.Grid(row_spacing=6, column_spacing=10)
        for i, (text, w) in enumerate(rows):
            grid.attach(Gtk.Label(label=text, xalign=0), 0, i, 1, 1)
            grid.attach(w, 1, i, 1, 1)
        d, ok = self.dialog(title, grid)
        for _, w in rows:
            if isinstance(w, Gtk.SpinButton):
                w.update()
        return d, ok

    def ask_text(self, title, value):
        entry = Gtk.Entry(text=value, activates_default=True)
        d, ok = self.dialog(title, entry)
        text = entry.get_text().strip()
        d.destroy()
        return text if ok else None

    def ask_number(self, title, value, low, high):
        s = spin(value, low, high)
        d, ok = self.form(title, [("Множитель", s)])
        n = s.get_value_as_int()
        d.destroy()
        return n if ok else None

    def edit_palettes(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        entries = {}
        for ch in self.doc.channels:
            line = Gtk.Box(spacing=6)
            e = Gtk.Entry(text=" ".join(self.doc.palettes.get(ch.id, [])), hexpand=True,
                          placeholder_text="#ff0000 #00ff88")
            entries[ch.id] = e
            add = Gtk.Button(label="+5 случайных")
            add.connect("clicked", lambda _, e=e: e.set_text(" ".join(
                e.get_text().split() + make_colors("random", 5, __import__("random").Random()))))
            line.pack_start(Gtk.Label(label=ch.name, xalign=0, width_chars=24), False, False, 0)
            line.pack_start(e, True, True, 0)
            line.pack_start(add, False, False, 0)
            box.pack_start(line, False, False, 0)
        box.set_size_request(720, -1)
        d, ok = self.dialog("Палитры", box)
        if ok:
            for cid, e in entries.items():
                cols = ["#" + t.lstrip("#") for t in e.get_text().replace(",", " ").split()]
                self.doc.palettes[cid] = [rgb_to_hex(hex_to_rgb(t)) for t in cols if is_valid_hex(t)]
            self.scheme.set_active_id("palettes")
        d.destroy()

    def export_settings(self):
        o = self.doc.opts
        fmt = Gtk.ComboBoxText()
        for f in ("png", "webp", "jpeg"):
            fmt.append(f, f.upper())
        fmt.set_active_id(o.fmt)
        prefix = Gtk.Entry(text=o.prefix)
        scale, wq, jq = spin(o.scale_pct, 10, 400), spin(o.webp_quality, 1, 100), spin(o.jpeg_quality, 1, 100)
        alpha = Gtk.CheckButton(active=o.keep_alpha)
        lossless = Gtk.CheckButton(active=o.webp_lossless)
        bg = Gtk.ColorButton()
        rgba = Gdk.RGBA()
        rgba.parse(o.jpeg_bg)
        bg.set_rgba(rgba)
        d, ok = self.form("Экспорт", [("Формат", fmt), ("Начало имени", prefix), ("Масштаб, %", scale),
                                      ("Прозрачность", alpha), ("Качество WEBP", wq),
                                      ("WEBP без потерь", lossless), ("Качество JPEG", jq),
                                      ("Фон для JPEG", bg)])
        if ok:
            o.fmt, o.prefix = fmt.get_active_id(), prefix.get_text().strip() or "variant"
            o.scale_pct, o.webp_quality, o.jpeg_quality = (s.get_value_as_int() for s in (scale, wq, jq))
            o.keep_alpha, o.webp_lossless = alpha.get_active(), lossless.get_active()
            o.jpeg_bg = hex_of(bg)
        d.destroy()
        return ok

    def resplit(self):
        p = self.doc.seg
        fields = [("Близость цветов", "color_tol", 1, 60), ("Порог чёрного контура", "outline_thr", 0, 100),
                  ("Ширина сглаживания", "edge_radius", 1, 10), ("Мин. область, %", "min_area_pct", 0, 5),
                  ("Слияние пятен", "merge_tol", 0, 100), ("Порог деталей", "detail_residual", 0, 255)]
        spins = [spin(getattr(p, k), lo, hi, 0.05 if k == "min_area_pct" else 1,
                      2 if k == "min_area_pct" else 0) for _, k, lo, hi in fields]
        d, ok = self.form("Разметка заново (ручные правки пропадут)",
                          [(f[0], s) for f, s in zip(fields, spins)])
        if ok:
            new = SegParams.from_dict({f[1]: s.get_value() for f, s in zip(fields, spins)})
            doc = self.doc
            doc.seg, doc.an = new, Analysis(doc.an.rgba, new)
            doc.store = MaskStore(doc.an, auto_segment(doc.an))
            doc.cz = Colorizer(doc.an, doc.store)
            self.refresh()
        d.destroy()

    def sheet(self):
        if not self.doc.variants:
            self.status.set_text("Сначала сгенерируйте варианты")
            return
        path = self.choose("Контактный лист", Gtk.FileChooserAction.SAVE, "sheet.png")
        if not path:
            return
        indexes = self.chosen() or list(range(len(self.doc.variants)))

        def job():
            sheet = contact_sheet([self.doc.render(i) for i in indexes], [i + 1 for i in indexes])
            sheet.save(path if path.lower().endswith(".png") else path + ".png", "PNG")

        self.busy("Собираю лист…", job, lambda _: self.status.set_text("Лист сохранён"))

    def save_settings(self):
        path = self.choose("Сохранить настройки", Gtk.FileChooserAction.SAVE, "colorforge_settings.json")
        if path:
            save_json(path, {"colorforge_settings": 1,
                             "channels": [c.to_dict() for c in self.doc.channels],
                             "custom_palettes": {str(k): v for k, v in self.doc.palettes.items()},
                             "seg_params": self.doc.seg.to_dict()})

    def load_settings(self):
        path = self.choose("Загрузить настройки", Gtk.FileChooserAction.OPEN)
        if not path:
            return
        try:
            data = load_json(path)
            channels = [Channel.from_dict(c) for c in data["channels"]]
            palettes = {int(k): v for k, v in data.get("custom_palettes", {}).items()}
        except Exception as e:
            self.status.set_text(f"Не загрузилось: {e}")
            return
        self.doc.channels, self.doc.palettes = channels, palettes
        self.build_channels()
        self.refresh()
