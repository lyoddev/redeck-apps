#!/usr/bin/env python3
"""Re Mind: напоминания размяться, выпить воды и дать отдых глазам.

Без параметров открывает окно. Остальное смотри в --help.
"""

import argparse
import sys

import mind_core


def parse(argv):
    p = argparse.ArgumentParser(prog="re-mind", description="Напоминания")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--background", action="store_true", help="запустить только в трее")
    g.add_argument("--status", action="store_true", help="сколько осталось")
    g.add_argument("--done", nargs="?", const="", metavar="ID", help="сделано (без ID всё)")
    g.add_argument("--snooze", nargs="?", const="", metavar="ID", help="отложить (без ID всё)")
    g.add_argument("--pause", type=int, metavar="МИН", help="пауза, 0 снимает")
    g.add_argument("--notify", metavar="ТЕКСТ", help="показать разовое окошко")
    g.add_argument("--quit", action="store_true", help="закрыть программу")
    return p.parse_args(argv)


def main(argv=None):
    a = parse(argv)
    name, arg = "show", None
    for key in ("status", "done", "snooze", "pause", "notify", "quit"):
        value = getattr(a, key)
        if value is not None and value is not False:
            name, arg = key, value if isinstance(value, (str, int)) and value is not True else None

    reply = mind_core.send("ping" if a.background else name, arg)
    if reply is None:
        if name in ("status", "done", "snooze", "pause"):
            reply = mind_core.Core().command(name, arg)
        elif name == "quit":
            return 0
        elif name == "notify":
            print("Re Mind не запущен", file=sys.stderr)
            return 1
        else:
            import mind_gui
            return mind_gui.run(background=a.background)

    code, text = reply
    if text:
        print(text, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())
