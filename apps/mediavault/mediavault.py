#!/usr/bin/env python3
"""Re Saver: скачивание видео и аудио через yt-dlp.

Без аргументов или со ссылкой: открывает окно (один экземпляр).
С --in: качает без окна и выходит.

  mediavault.py --in ССЫЛКА [--in ССЫЛКА2] [--out ПАПКА] [--preset v720]
  mediavault.py --in список.txt          (ссылки по одной в строке)
  mediavault.py --update                 (обновить yt-dlp)
"""

import argparse
import sys
import threading
from pathlib import Path

import saver_core as core


def _read_links(item):
    """Ссылка как есть; текстовый файл раскрывается в ссылки из него."""
    if core.URL_RE.match(item):
        return [item], None
    path = Path(item)
    if path.is_file():
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            return [], f"Не прочитать {item}: {exc}"
        links = [l.strip() for l in lines
                 if core.URL_RE.match(l.strip())]
        return links, None if links else f"В файле нет ссылок: {item}"
    return [], f"Это не ссылка и не файл: {item}"


def cli(argv):
    settings = core.Settings.load()
    p = argparse.ArgumentParser(
        prog="mediavault", description="Скачивание видео и аудио через yt-dlp, без окна.")
    p.add_argument("--in", dest="src", action="append", metavar="ССЫЛКА",
                   help="ссылка или текстовый файл со ссылками (можно несколько раз)")
    p.add_argument("--out", metavar="ПАПКА",
                   help=f"куда сохранить (по умолчанию из настроек: {settings.download_dir})")
    p.add_argument("--preset", choices=list(core.PRESETS), default=settings.default_format,
                   help="качество: " + ", ".join(
                       f"{p.id} ({p.label})" for p in core.PRESETS.values()))
    p.add_argument("--update", action="store_true", help="обновить yt-dlp и выйти")
    args = p.parse_args(argv)

    if args.update:
        result = core.run_update()
        print(result.message, file=sys.stderr if result.status == "failed" else sys.stdout)
        return 1 if result.status == "failed" else 0
    if not args.src:
        p.error("нужен хотя бы один --in")

    links, code = [], 0
    for item in args.src:
        found, err = _read_links(item)
        if err:
            print(err, file=sys.stderr)
            code = 1
        links += found

    preset = core.PRESETS[args.preset]
    dest = args.out or settings.download_dir
    tty = sys.stderr.isatty()

    for url in links:
        last = [-1]

        def progress(frac, text, last=last):
            pct = int(frac * 100)
            if tty and (pct != last[0] or text):
                last[0] = pct
                print(f"\r{pct}% {text}".ljust(60), end="", file=sys.stderr, flush=True)

        try:
            status, value = core.download_blocking(
                url, preset, dest, on_progress=progress, cancel=threading.Event())
        except KeyboardInterrupt:
            print(file=sys.stderr)
            return 130
        if tty:
            print(file=sys.stderr)
        if status == "ok":
            print(value)
        else:
            print(f"Ошибка: {url}\n{value}", file=sys.stderr)
            code = 1
    return code


def main():
    argv = sys.argv[1:]
    if "--in" in argv or "--update" in argv or "-h" in argv or "--help" in argv:
        return cli(argv)
    from saver_gui import run_gui
    return run_gui([sys.argv[0]] + argv)


if __name__ == "__main__":
    sys.exit(main())
