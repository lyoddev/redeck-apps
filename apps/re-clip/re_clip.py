#!/usr/bin/env python3
"""Re Clip: история буфера обмена с поиском (GTK3, X11).

  re-clip                  показать окно с историей (один экземпляр)
  re-clip --background     тихо работать в фоне и записывать историю
  re-clip --quit           остановить фоновую работу

Без окна:
  re-clip --in [ФАЙЛ]      добавить текст из файла (или из stdin) в историю
  re-clip --out [N]        напечатать запись номер N (1 = последняя)
  re-clip --list           показать список записей с номерами

История лежит в ~/.local/share/re-clip/history.json (читается только тобой).
Копии из менеджеров паролей, которые помечают свои данные, не записываются.
"""

import argparse
import sys

import clip_core as core


def cli(argv):
    p = argparse.ArgumentParser(prog="re-clip", description="История буфера обмена, без окна.")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--in", dest="src", nargs="?", const="-", metavar="ФАЙЛ",
                      help="добавить текст из файла или stdin")
    mode.add_argument("--out", dest="out", nargs="?", const=1, type=int, metavar="N",
                      help="напечатать запись N (1 = последняя)")
    mode.add_argument("--list", action="store_true", help="список записей")
    args = p.parse_args(argv)
    hist = core.History()

    if args.src is not None:
        try:
            raw = sys.stdin.buffer.read() if args.src == "-" else open(args.src, "rb").read()
        except OSError as exc:
            print(f"Не прочитать: {exc}", file=sys.stderr)
            return 1
        text = raw.decode("utf-8", errors="replace")
        if not text.strip():
            print("Пустой текст, ничего не добавлено.", file=sys.stderr)
            return 1
        if len(text) > core.MAX_LEN:
            print(f"Слишком длинный текст (больше {core.MAX_LEN} символов).", file=sys.stderr)
            return 1
        hist.add(text)
        return 0

    if args.list:
        for i, item in enumerate(hist.items, 1):
            line = " ".join(item["t"].split())
            print(f"{i:>3}  {line[:80]}{'…' if len(line) > 80 else ''}")
        return 0

    if not 1 <= args.out <= len(hist.items):
        print("Нет такой записи.", file=sys.stderr)
        return 1
    text = hist.items[args.out - 1]["t"]
    sys.stdout.write(text)
    if sys.stdout.isatty() and not text.endswith("\n"):
        sys.stdout.write("\n")
    return 0


def main():
    argv = sys.argv[1:]
    if any(a in argv for a in ("--in", "--out", "--list", "-h", "--help")):
        return cli(argv)
    from clip_gui import run_gui
    return run_gui(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
