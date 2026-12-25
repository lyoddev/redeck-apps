#!/usr/bin/env python3
"""Re Shot — десктопное приложение: генератор скриншотов постов (GTK3 + WebKit2)."""
import base64, datetime, json, os, sys

os.environ.setdefault("WEBKIT_DISABLE_COMPOSITING_MODE", "1")  # лечит чёрный экран на части видеокарт

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
for _v in ("4.0", "4.1"):
    try:
        gi.require_version("WebKit2", _v)
        break
    except ValueError:
        pass
else:
    sys.exit("Нет WebKit2. Поставь: sudo apt install gir1.2-webkit2-4.0")
from gi.repository import Gdk, GdkPixbuf, Gtk, WebKit2

HERE = os.path.dirname(os.path.realpath(__file__))
CONF = os.path.expanduser("~/.config/redeck/re-shot")
ACCS = os.path.join(CONF, "accounts.json")
OUT = os.path.expanduser("~/Pictures/ReShot")


def load_accounts():
    try:
        with open(ACCS, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


class App(Gtk.Window):
    def __init__(self):
        super().__init__(title="Re Shot")
        self.set_default_size(1200, 800)
        try:
            self.set_icon_from_file(os.path.join(HERE, "icon.svg"))
        except Exception:
            pass
        ucm = WebKit2.UserContentManager()
        ucm.register_script_message_handler("py")
        ucm.connect("script-message-received::py", self.on_msg)
        self.view = WebKit2.WebView.new_with_user_content_manager(ucm)
        self.view.connect("load-changed", self.on_load)
        self.view.load_uri("file://" + os.path.join(HERE, "re_shot.html"))
        self.add(self.view)

    def js(self, code):
        self.view.run_javascript(code, None, None, None)

    def on_load(self, view, event):
        if event == WebKit2.LoadEvent.FINISHED:
            self.js("loadAccs(%s)" % json.dumps(load_accounts(), ensure_ascii=False))

    def on_msg(self, _mgr, res):
        try:
            val = res.get_js_value() if hasattr(res, "get_js_value") else res
            m = json.loads(val.to_string())
            t = m.get("t")
            if t == "accs":
                os.makedirs(CONF, exist_ok=True)
                with open(ACCS, "w", encoding="utf-8") as f:
                    json.dump(m["d"], f, ensure_ascii=False)
            elif t in ("save", "copy"):
                raw = base64.b64decode(m["d"].split(",", 1)[1])
                if t == "save":
                    os.makedirs(OUT, exist_ok=True)
                    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
                    path = os.path.join(OUT, "%s-%s.png" % (m["n"], stamp))
                    with open(path, "wb") as f:
                        f.write(raw)
                    self.js("toast(%s)" % json.dumps("Сохранено: " + path, ensure_ascii=False))
                else:
                    ld = GdkPixbuf.PixbufLoader.new_with_type("png")
                    ld.write(raw)
                    ld.close()
                    cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
                    cb.set_image(ld.get_pixbuf())
                    cb.store()
                    self.js("toast('Скопировано в буфер')")
        except Exception as e:
            self.js("toast(%s)" % json.dumps("Ошибка: %s" % e, ensure_ascii=False))


def activate(app):
    """Второй запуск не открывает второе окно, а поднимает первое."""
    win = app.get_active_window()
    if not win:
        win = App()
        app.add_window(win)
        win.show_all()
    win.present()


if __name__ == "__main__":
    application = Gtk.Application(application_id="io.redeck.ReShot")
    application.connect("activate", activate)
    sys.exit(application.run([sys.argv[0]]))
