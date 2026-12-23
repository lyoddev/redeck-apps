"""Re QR: окно и значок в трее (GTK3)."""

import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk  # noqa: E402

try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator
except (ValueError, ImportError):
    AppIndicator = None

import qr_core as core  # noqa: E402

APP_ID = "dev.redeck.qr_restore"


class Cancelled(BaseException):
    """Прерывает старый поиск, когда открыли другую картинку."""


def to_pixbuf(img):
    code = core.cv2.COLOR_GRAY2RGB if img.ndim == 2 else core.cv2.COLOR_BGR2RGB
    rgb = core.cv2.cvtColor(img, code)
    h, w = rgb.shape[:2]
    return GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(rgb.tobytes()),
                                           GdkPixbuf.Colorspace.RGB, False, 8, w, h, w * 3)


def from_pixbuf(pb):
    if pb.get_has_alpha():
        pb = pb.composite_color_simple(pb.get_width(), pb.get_height(),
                                       GdkPixbuf.InterpType.NEAREST, 255, 8,
                                       0xFFFFFF, 0xFFFFFF)
    w, h, n, stride = (pb.get_width(), pb.get_height(), pb.get_n_channels(),
                       pb.get_rowstride())
    raw = core.np.frombuffer(pb.get_pixels(), core.np.uint8)
    # последняя строка в pixbuf может быть без выравнивания
    rows = [raw[y * stride:y * stride + w * n] for y in range(h)]
    arr = core.np.array(rows).reshape(h, w, n)[:, :, :3]
    return core.cv2.cvtColor(arr, core.cv2.COLOR_RGB2BGR)


class ImageView(Gtk.DrawingArea):
    """Картинка по центру. Если задан on_crop, мышкой можно обвести область."""

    def __init__(self, placeholder, on_crop=None):
        super().__init__()
        self.placeholder, self.on_crop = placeholder, on_crop
        self.pb = self.start = self.end = None
        self.geom = (0, 0, 1.0)
        self.set_size_request(280, 280)
        self.connect("draw", self.draw)
        if on_crop:
            self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                            | Gdk.EventMask.BUTTON1_MOTION_MASK)
            self.connect("button-press-event", self.press)
            self.connect("motion-notify-event", self.motion)
            self.connect("button-release-event", self.release)

    def show_image(self, pb):
        self.pb, self.start, self.end = pb, None, None
        self.queue_draw()

    def draw(self, _, cr):
        W, H = self.get_allocated_width(), self.get_allocated_height()
        if not self.pb:
            layout = self.create_pango_layout(self.placeholder)
            tw, th = layout.get_pixel_size()
            Gtk.render_layout(self.get_style_context(), cr, (W - tw) / 2, (H - th) / 2, layout)
            return
        pw, ph = self.pb.get_width(), self.pb.get_height()
        k = min(W / pw, H / ph)
        x, y = (W - pw * k) / 2, (H - ph * k) / 2
        self.geom = (x, y, k)
        cr.save()
        cr.translate(x, y)
        cr.scale(k, k)
        Gdk.cairo_set_source_pixbuf(cr, self.pb, 0, 0)
        cr.paint()
        cr.restore()
        if self.start and self.end:
            (x1, y1), (x2, y2) = self.start, self.end
            cr.rectangle(min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))
            cr.set_source_rgba(0.2, 0.5, 0.9, 0.3)
            cr.fill_preserve()
            cr.set_source_rgb(0.2, 0.5, 0.9)
            cr.set_line_width(2)
            cr.stroke()

    def press(self, _, e):
        if self.pb and e.button == 1:
            self.start = self.end = (e.x, e.y)

    def motion(self, _, e):
        if self.start:
            self.end = (e.x, e.y)
            self.queue_draw()

    def release(self, _, e):
        if not self.start or e.button != 1:
            return
        x, y, k = self.geom
        xs = sorted((self.start[0], e.x))
        ys = sorted((self.start[1], e.y))
        self.start = self.end = None
        self.queue_draw()
        if xs[1] - xs[0] < 8 or ys[1] - ys[0] < 8:
            return
        pw, ph = self.pb.get_width(), self.pb.get_height()
        x1, x2 = (int(min(max((v - x) / k, 0), pw)) for v in xs)
        y1, y2 = (int(min(max((v - y) / k, 0), ph)) for v in ys)
        if x2 - x1 > 1 and y2 - y1 > 1:
            self.on_crop(x1, y1, x2, y2)


def button(text, handler):
    b = Gtk.Button(label=text)
    b.connect("clicked", lambda *_: handler())
    return b


def row(*widgets):
    box = Gtk.Box(spacing=8, homogeneous=True)
    for w in widgets:
        box.pack_start(w, True, True, 0)
    return box


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Re QR")
        self.set_default_size(860, 560)
        self.set_icon_name("qr-restore")
        self.original = self.current = self.found = self.qr = None
        self.job = 0

        self.source = ImageView("Перетащите картинку с QR", self.crop)
        self.result = ImageView("Новый код")
        self.text = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.CHAR)
        scroll = Gtk.ScrolledWindow(shadow_type=Gtk.ShadowType.IN)
        scroll.set_size_request(-1, 90)
        scroll.add(self.text)
        self.status = Gtk.Label(xalign=0, wrap=True, max_width_chars=60)

        self.b_orig = button("Весь снимок", self.reset_crop)
        self.b_text = button("Копировать текст", self.copy_text)
        self.b_url = button("Открыть ссылку", self.open_url)
        self.b_img = button("Копировать картинку", self.copy_image)
        self.b_save = button("Сохранить…", self.save)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        frame = Gtk.Frame()
        frame.add(self.source)
        left.pack_start(frame, True, True, 0)
        left.pack_start(row(button("Открыть…", self.pick), button("Вставить", self.paste),
                            self.b_orig), False, False, 0)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        right.pack_start(self.result, True, True, 0)
        right.pack_start(scroll, False, False, 0)
        right.pack_start(row(self.b_text, self.b_url), False, False, 0)
        right.pack_start(row(self.b_img, self.b_save), False, False, 0)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, border_width=12)
        outer.pack_start(row(left, right), True, True, 0)
        outer.pack_start(self.status, False, False, 0)
        self.add(outer)

        self.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
        self.drag_dest_add_uri_targets()
        self.drag_dest_add_image_targets()
        self.connect("drag-data-received", self.dropped)
        self.connect("key-press-event", self.key)
        self.reset_result()
        self.b_orig.set_sensitive(False)
        outer.show_all()

    # картинка
    def load_path(self, path):
        try:
            self.set_image(core.load_image(path))
        except Exception as e:
            self.status.set_text(f"{Path(path).name}: {e}")

    def set_image(self, img, cropped=False):
        if not cropped:
            self.original = img
        self.current = img
        self.source.show_image(to_pixbuf(img))
        self.b_orig.set_sensitive(img is not self.original)
        self.start_search()

    def crop(self, x1, y1, x2, y2):
        self.set_image(self.current[y1:y2, x1:x2].copy(), cropped=True)

    def reset_crop(self):
        self.set_image(self.original, cropped=True)

    def pick(self):
        d = Gtk.FileChooserNative.new("Открыть", self, Gtk.FileChooserAction.OPEN, None, None)
        f = Gtk.FileFilter()
        f.set_name("Картинки")
        f.add_mime_type("image/*")
        d.add_filter(f)
        if d.run() == Gtk.ResponseType.ACCEPT:
            self.load_path(d.get_filename())
        d.destroy()

    def paste(self):
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        pb = cb.wait_for_image()
        if pb:
            self.set_image(from_pixbuf(pb))
        elif not self.open_uris(cb.wait_for_uris()):
            self.status.set_text("В буфере нет картинки")

    def open_uris(self, uris):
        path = Gio.File.new_for_uri(uris[0]).get_path() if uris else None
        if path:
            self.load_path(path)
        return bool(path)

    def dropped(self, _w, _c, _x, _y, data, _info, _time):
        if not self.open_uris(data.get_uris()):
            pb = data.get_pixbuf()
            if pb:
                self.set_image(from_pixbuf(pb))

    # поиск в отдельном потоке
    def start_search(self):
        self.job += 1
        job, img = self.job, self.current
        self.reset_result()
        self.status.set_text("Работаю…")

        def progress(text):
            if job != self.job:
                raise Cancelled
            GLib.idle_add(self.progress, job, text)

        def work():
            try:
                found, _ = core.restore(img, progress)
                error = None
            except Cancelled:
                return
            except Exception as e:
                found, error = [], str(e)
            GLib.idle_add(self.finished, job, found, error)

        threading.Thread(target=work, daemon=True).start()

    def progress(self, job, text):
        if job == self.job:
            self.status.set_text(text)

    def finished(self, job, found, error):
        if job != self.job:
            return
        if not found:
            self.status.set_text(error or "Не прочитался. Обведите мышкой только сам код "
                                          "или возьмите снимок покрупнее.")
            return
        self.found = found
        extra = f", ещё кодов: {len(found) - 1}" if len(found) > 1 else ""
        self.status.set_text(f"Готово. Способ: {found[0].method}{extra}")
        text = found[0].text
        self.text.get_buffer().set_text(text.replace("\0", " "))
        self.b_text.set_sensitive(True)
        self.b_url.set_sensitive(text.lower().startswith(("http://", "https://")))
        try:
            self.qr = core.make_qr(found[0].data)
            pil = core.qr_to_pil(self.qr)
            rgb = core.np.array(pil)
            self.result.show_image(to_pixbuf(core.cv2.cvtColor(rgb, core.cv2.COLOR_RGB2BGR)))
        except Exception as e:
            self.qr = None
            self.status.set_text(f"Текст есть, а новый код не нарисовался: {e}")
        self.b_img.set_sensitive(self.qr is not None)
        self.b_save.set_sensitive(self.qr is not None)

    # результат
    def reset_result(self):
        self.found = self.qr = None
        self.result.show_image(None)
        self.text.get_buffer().set_text("")
        for b in (self.b_text, self.b_url, self.b_img, self.b_save):
            b.set_sensitive(False)

    def copy_text(self):
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        cb.set_text(self.found[0].text.replace("\0", " "), -1)
        cb.store()
        self.status.set_text("Текст скопирован")

    def open_url(self):
        Gtk.show_uri_on_window(self, self.found[0].text.strip(), Gdk.CURRENT_TIME)

    def copy_image(self):
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        cb.set_image(self.result.pb)
        cb.store()
        self.status.set_text("Картинка скопирована")

    def save(self):
        d = Gtk.FileChooserNative.new("Сохранить", self, Gtk.FileChooserAction.SAVE, None, None)
        d.set_do_overwrite_confirmation(True)
        d.set_current_name("qr.png")
        if d.run() == Gtk.ResponseType.ACCEPT:
            path = d.get_filename()
            if Path(path).suffix.lower() not in (".png", ".svg", ".txt"):
                path += ".png"
            try:
                core.save_result(path, self.found, self.qr)
                self.status.set_text(f"Сохранено: {path}")
            except Exception as e:
                self.status.set_text(f"Не сохранилось: {e}")
        d.destroy()

    def key(self, _, e):
        ctrl = e.state & Gdk.ModifierType.CONTROL_MASK
        name = (Gdk.keyval_name(e.keyval) or "").lower()
        code = e.hardware_keycode  # чтобы клавиши работали и в русской раскладке
        if name == "escape":
            self.close()
        elif ctrl and (name == "v" or code == 55):
            self.paste()
        elif ctrl and (name == "o" or code == 32):
            self.pick()
        elif ctrl and (name == "s" or code == 39) and self.qr:
            self.save()
        elif ctrl and (name == "w" or code == 25):
            self.close()
        elif ctrl and (name == "q" or code == 24):
            self.get_application().quit()
        else:
            return False
        return True


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.window = self.indicator = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.window = Window(self)
        if not AppIndicator:
            return  # без значка в трее в фоне не остаёмся
        menu = Gtk.Menu()
        for text, handler in (("Открыть", self.show),
                              ("Из буфера", lambda: (self.show(), self.window.paste())),
                              ("Выход", self.quit)):
            item = Gtk.MenuItem(label=text)
            item.connect("activate", lambda _, h=handler: h())
            menu.append(item)
        menu.show_all()
        self.indicator = AppIndicator.Indicator.new(
            APP_ID, "qr-restore", AppIndicator.IndicatorCategory.APPLICATION_STATUS)
        self.indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)
        self.indicator.set_menu(menu)
        self.window.connect("delete-event", lambda w, _: w.hide() or True)
        self.hold()

    def show(self):
        self.window.present()

    def do_command_line(self, line):
        args = line.get_arguments()[1:]
        if "--background" not in args:
            self.show()
        files = [a for a in args if not a.startswith("--")]
        if files:
            # путь считаем от папки, из которой запустили
            self.window.load_path(line.create_file_for_arg(files[0]).get_path())
        return 0


def run(path=None, background=False):
    GLib.set_prgname("qr-restore")
    GLib.set_application_name("Re QR")
    argv = [sys.argv[0]]
    if background:
        argv.append("--background")
    if path:
        argv.append(str(Path(path).resolve()))
    return App().run(argv)
