#!/usr/bin/env python3
"""Re Launcher: установка и запуск программ из репо redeck-apps (работает поверх install.sh)."""
import glob
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango  # noqa: E402

HOME = os.path.expanduser("~")
SELF = os.path.abspath(__file__)
ROOT = os.path.join(HOME, ".local/share/redeck/apps")
BIN = os.path.join(HOME, ".local/bin")
DESK = os.path.join(HOME, ".local/share/applications")
CFG = os.path.join(HOME, ".config/redeck-launcher.txt")
LAUNCHER_ICON = os.path.join(os.path.dirname(SELF), "launcher-icon.svg")
WM_CLASS = "ReLauncher"
ICON_SIZE = 40


# ---------- Режим «спросить пароль» ----------
# sudo внутри install.sh вызывает этот же файл с --askpass и берёт пароль из stdout.

def askpass():
    dlg = Gtk.Dialog(title="Пароль")
    dlg.add_button("Отмена", Gtk.ResponseType.CANCEL)
    ok = dlg.add_button("Продолжить", Gtk.ResponseType.OK)
    ok.get_style_context().add_class("suggested-action")
    dlg.set_default_response(Gtk.ResponseType.OK)
    box = dlg.get_content_area()
    box.set_spacing(8)
    box.set_border_width(12)
    box.add(Gtk.Label(label="Нужен пароль, чтобы установить системные пакеты", xalign=0))
    entry = Gtk.Entry(visibility=False, activates_default=True)
    box.add(entry)
    dlg.show_all()
    resp = dlg.run()
    pw = entry.get_text()
    dlg.destroy()
    if resp != Gtk.ResponseType.OK:
        sys.exit(1)
    print(pw)
    sys.exit(0)


# ---------- Репо и программы ----------

def has_installer(d):
    return bool(d) and os.path.isfile(os.path.join(d, "install.sh"))


def find_repo():
    for d in (os.path.dirname(SELF), os.path.join(HOME, "apps/redeck-apps")):
        if has_installer(d):
            return d
    try:
        d = open(CFG, encoding="utf-8").read().strip()
        if has_installer(d):
            return d
    except OSError:
        pass
    dlg = Gtk.FileChooserDialog(title="Где лежит репо redeck-apps (там, где install.sh)",
                                action=Gtk.FileChooserAction.SELECT_FOLDER)
    dlg.add_buttons("Отмена", Gtk.ResponseType.CANCEL, "Выбрать", Gtk.ResponseType.OK)
    d = dlg.get_filename() if dlg.run() == Gtk.ResponseType.OK else None
    dlg.destroy()
    if has_installer(d):
        os.makedirs(os.path.dirname(CFG), exist_ok=True)
        with open(CFG, "w", encoding="utf-8") as f:
            f.write(d)
        return d
    sys.exit("Не нашёл репо с install.sh")


def parse_conf(path):
    d = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            try:
                parts = shlex.split(v)
            except ValueError:
                parts = [v]
            d[k.strip()] = parts[0] if parts else ""
    return d


def load_apps(repo):
    apps = []
    for c in sorted(glob.glob(os.path.join(repo, "apps", "*", "app.conf"))):
        try:
            d = parse_conf(c)
        except OSError:
            continue
        d["_dir"] = os.path.dirname(c)
        d.setdefault("ID", os.path.basename(d["_dir"]))
        d.setdefault("NAME", d["ID"])
        apps.append(d)
    return apps


def is_installed(a):
    return os.path.isfile(os.path.join(BIN, a["ID"])) and os.path.isdir(os.path.join(ROOT, a["ID"]))


def needle(a):
    if a.get("RUN_MODULE"):
        return "-m " + a["RUN_MODULE"]
    return os.path.join(ROOT, a["ID"], a.get("MAIN", ""))


def running_commands():
    """Один вызов ps вместо отдельного pgrep на каждую программу."""
    try:
        out = subprocess.run(["ps", "-eo", "args="], capture_output=True, text=True).stdout
    except OSError:
        return ""
    return out


def load_icon(path, size):
    try:
        return GdkPixbuf.Pixbuf.new_from_file_at_size(path, size, size)
    except GLib.Error:
        return None


CSS = b"""
.running { color: #2ec27e; }
.log-view { font-family: monospace; font-size: 9pt; }
"""


# ---------- Окно ----------

class Launcher(Gtk.Window):
    def __init__(self, repo):
        super().__init__(title="Re Launcher")
        self.repo = repo
        self.busy = False
        self.rows = []  # (app, status_label, run_button)

        self.set_default_size(640, 560)
        self.set_size_request(420, 360)
        if os.path.isfile(LAUNCHER_ICON):
            try:
                self.set_icon_from_file(LAUNCHER_ICON)
            except GLib.Error:
                pass

        self.build_header()

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(outer)

        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        scroll.add(self.listbox)
        outer.pack_start(scroll, True, True, 0)

        self.expander = Gtk.Expander(label="Журнал", margin=8)
        log_scroll = Gtk.ScrolledWindow(shadow_type=Gtk.ShadowType.IN, min_content_height=130)
        self.log = Gtk.TextView(editable=False, cursor_visible=False, monospace=True,
                                wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=6, right_margin=6)
        self.log.get_style_context().add_class("log-view")
        log_scroll.add(self.log)
        self.expander.add(log_scroll)
        outer.pack_start(self.expander, False, False, 0)

        self.refresh()
        GLib.timeout_add_seconds(3, self.tick)

    def build_header(self):
        bar = Gtk.HeaderBar(show_close_button=True, title="Re Launcher")
        self.set_titlebar(bar)

        self.spinner = Gtk.Spinner()
        bar.pack_end(self.spinner)

        menu = Gtk.Menu()
        item = Gtk.MenuItem(label="Добавить лончер в меню приложений")
        item.connect("activate", lambda *_: self.make_shortcut())
        menu.append(item)
        menu.show_all()
        mbtn = Gtk.MenuButton(popup=menu)
        mbtn.add(Gtk.Image.new_from_icon_name("open-menu-symbolic", Gtk.IconSize.BUTTON))
        bar.pack_end(mbtn)

        pull = Gtk.Button(label="git pull", tooltip_text="Скачать новые версии программ из репозитория")
        pull.connect("clicked", lambda *_: self.run(["git", "pull"], "git pull"))
        bar.pack_end(pull)

        ref = Gtk.Button(tooltip_text="Обновить список")
        ref.add(Gtk.Image.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.BUTTON))
        ref.connect("clicked", lambda *_: self.refresh())
        bar.pack_start(ref)

    # ----- журнал -----

    def write(self, text):
        buf = self.log.get_buffer()
        buf.insert(buf.get_end_iter(), text + "\n")
        mark = buf.create_mark(None, buf.get_end_iter(), False)
        self.log.scroll_to_mark(mark, 0, False, 0, 0)
        buf.delete_mark(mark)

    # ----- список -----

    def refresh(self):
        for child in self.listbox.get_children():
            self.listbox.remove(child)
        self.rows.clear()
        for a in load_apps(self.repo):
            self.listbox.add(self.make_row(a))
        self.listbox.show_all()
        self.tick()

    def make_row(self, a):
        installed = is_installed(a)
        box = Gtk.Box(spacing=12, margin=10)

        img = Gtk.Image()
        src = os.path.join(a["_dir"], a.get("ICON_FILE", "")) if a.get("ICON_FILE") else ""
        pix = load_icon(src, ICON_SIZE) if os.path.isfile(src) else None
        if pix:
            img.set_from_pixbuf(pix)
        else:
            img.set_from_icon_name("application-x-executable", Gtk.IconSize.DND)
            img.set_pixel_size(ICON_SIZE)
        if not installed:
            img.set_opacity(0.5)
        box.pack_start(img, False, False, 0)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        name = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        name.set_markup("<b>%s</b>" % GLib.markup_escape_text(a["NAME"]))
        if not installed:
            name.set_opacity(0.6)
        text.pack_start(name, False, False, 0)
        comment = Gtk.Label(label=a.get("COMMENT", ""), xalign=0, ellipsize=Pango.EllipsizeMode.END)
        comment.get_style_context().add_class("dim-label")
        text.pack_start(comment, False, False, 0)
        box.pack_start(text, True, True, 0)

        if not installed:
            btn = Gtk.Button(label="Установить", valign=Gtk.Align.CENTER)
            btn.get_style_context().add_class("suggested-action")
            btn.connect("clicked", lambda *_: self.run(["bash", "install.sh", a["ID"]], "установка " + a["NAME"]))
            box.pack_end(btn, False, False, 0)
            return self.wrap(box)

        menu = Gtk.Menu()
        for label, cb in (("Обновить программу", lambda *_: self.update(a)),
                          ("Обновить ярлык в меню", lambda *_: self.run(["bash", "install.sh", "ярлык", a["ID"]], "ярлык " + a["NAME"])),
                          ("Удалить", lambda *_: self.remove(a))):
            it = Gtk.MenuItem(label=label)
            it.connect("activate", cb)
            menu.append(it)
        menu.show_all()
        mbtn = Gtk.MenuButton(popup=menu, valign=Gtk.Align.CENTER)
        mbtn.add(Gtk.Image.new_from_icon_name("view-more-symbolic", Gtk.IconSize.BUTTON))
        box.pack_end(mbtn, False, False, 0)

        run_btn = Gtk.Button(label="Запуск", valign=Gtk.Align.CENTER, width_request=80)
        run_btn.connect("clicked", lambda *_: self.toggle(a))
        box.pack_end(run_btn, False, False, 0)

        status = Gtk.Label(label="")
        box.pack_end(status, False, False, 0)
        self.rows.append((a, status, run_btn))
        return self.wrap(box)

    @staticmethod
    def wrap(box):
        row = Gtk.ListBoxRow(activatable=False, selectable=False)
        row.add(box)
        return row

    def tick(self):
        ps = running_commands()
        for a, status, run_btn in self.rows:
            running = needle(a) in ps
            status.set_text("работает" if running else "")
            ctx = status.get_style_context()
            (ctx.add_class if running else ctx.remove_class)("running")
            run_btn.set_label("Стоп" if running else "Запуск")
            ctx = run_btn.get_style_context()
            for cls, on in (("destructive-action", running), ("suggested-action", not running)):
                (ctx.add_class if on else ctx.remove_class)(cls)
        return True

    # ----- действия -----

    def toggle(self, a):
        if needle(a) in running_commands():
            subprocess.run(["pkill", "-f", "--", needle(a)])
            self.write("стоп: " + a["NAME"])
            GLib.timeout_add(500, self.tick)
        else:
            try:
                subprocess.Popen([os.path.join(BIN, a["ID"])], start_new_session=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.write("запуск: " + a["NAME"])
                GLib.timeout_add(1500, self.tick)
            except OSError as e:
                self.write("не запустилось: %s" % e)
                self.expander.set_expanded(True)

    def update(self, a):
        """Быстрое обновление: перекопировать файлы из репо. Полная переустановка, только если поменялись библиотеки."""
        if self.busy:
            self.write("подожди, предыдущая команда ещё идёт")
            return
        src, dst = a["_dir"], os.path.join(ROOT, a["ID"])
        keys = ("PIP", "APT", "PYMODE", "SYSTEM_SITE", "USE_ENV_OF", "RUN_MODULE", "MAIN")

        def deps(d):
            try:
                conf = parse_conf(os.path.join(d, "app.conf"))
                req_path = os.path.join(d, "requirements.txt")
                req = ""
                if os.path.exists(req_path):
                    with open(req_path, encoding="utf-8") as f:
                        req = f.read()
                return [conf.get(k, "") for k in keys], req
            except OSError:
                return None

        if deps(src) != deps(dst):
            self.run(["bash", "install.sh", a["ID"]], "полное обновление %s (поменялись библиотеки)" % a["NAME"])
            return
        try:
            shutil.copytree(src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns("venv", "__pycache__"))
        except OSError as e:
            self.write("ошибка, не скопировалось: %s" % e)
            self.expander.set_expanded(True)
            return
        self.run(["bash", "install.sh", "ярлык", a["ID"]],
                 "обновление %s (если программа открыта, перезапусти её)" % a["NAME"])

    def remove(self, a):
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                text="Удалить «%s»?" % a["NAME"])
        dlg.format_secondary_text("Настройки и данные программы останутся.")
        dlg.add_button("Отмена", Gtk.ResponseType.CANCEL)
        yes = dlg.add_button("Удалить", Gtk.ResponseType.OK)
        yes.get_style_context().add_class("destructive-action")
        resp = dlg.run()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK:
            self.run(["bash", "install.sh", "удалить", a["ID"]], "удаление " + a["NAME"])

    def make_shortcut(self):
        os.makedirs(DESK, exist_ok=True)
        icon = "applications-other"
        hicolor = os.path.join(HOME, ".local/share/icons/hicolor")
        if os.path.isfile(LAUNCHER_ICON):
            d = os.path.join(hicolor, "scalable/apps")
            os.makedirs(d, exist_ok=True)
            shutil.copy(LAUNCHER_ICON, os.path.join(d, "io.redeck.ReLauncher.svg"))
            icon = "io.redeck.ReLauncher"
        old = os.path.join(DESK, "io.redeck.Launcher.desktop")
        if os.path.exists(old):
            os.remove(old)
        path = os.path.join(DESK, "io.redeck.ReLauncher.desktop")
        with open(path, "w", encoding="utf-8") as f:
            f.write("[Desktop Entry]\nType=Application\nName=Re Launcher\n"
                    "Comment=Установка и запуск программ ReDeck\n"
                    'Exec=python3 "%s"\nIcon=%s\nTerminal=false\nCategories=Utility;\n'
                    "StartupWMClass=%s\n" % (SELF, icon, WM_CLASS))
        subprocess.run(["gtk-update-icon-cache", "-f", "-t", hicolor], capture_output=True)
        subprocess.run(["update-desktop-database", DESK], capture_output=True)
        self.write("ярлык лончера добавлен в меню приложений")

    # ----- запуск install.sh в фоне -----

    def run(self, cmd, label):
        if self.busy:
            self.write("подожди, предыдущая команда ещё идёт")
            return
        self.busy = True
        self.listbox.set_sensitive(False)
        self.spinner.start()
        self.expander.set_expanded(True)
        self.write("> " + label)
        threading.Thread(target=self._run, args=(cmd,), daemon=True).start()

    def _run(self, cmd):
        tmp = tempfile.mkdtemp()
        ok = False
        try:
            # sudo внутри install.sh спросит пароль через окошко, а не через терминал
            for name, body in (("sudo", '#!/bin/sh\nexec /usr/bin/sudo -A "$@"\n'),
                               ("askpass", '#!/bin/sh\nexec python3 "%s" --askpass\n' % SELF)):
                p = os.path.join(tmp, name)
                with open(p, "w") as f:
                    f.write(body)
                os.chmod(p, 0o755)
            env = dict(os.environ, PATH=tmp + ":" + os.environ.get("PATH", ""),
                       SUDO_ASKPASS=os.path.join(tmp, "askpass"))
            proc = subprocess.Popen(cmd, cwd=self.repo, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for line in proc.stdout:
                GLib.idle_add(self.write, line.rstrip())
            proc.wait()
            ok = proc.returncode == 0
            msg = "готово" if ok else "ошибка, код %d" % proc.returncode
        except Exception as e:  # noqa: BLE001
            msg = "ошибка: %s" % e
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        GLib.idle_add(self.done, msg)

    def done(self, msg):
        self.write(msg)
        self.busy = False
        self.spinner.stop()
        self.listbox.set_sensitive(True)
        self.refresh()
        return False


def main():
    if "--askpass" in sys.argv:
        Gtk.init([])
        askpass()
        return
    Gdk.set_program_class(WM_CLASS)
    GLib.set_prgname(WM_CLASS)
    provider = Gtk.CssProvider()
    try:
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    except GLib.Error:
        pass
    win = Launcher(find_repo())
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
