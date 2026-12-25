#!/usr/bin/env python3
"""Re Shrink: сжатие видео через ffmpeg.

Без аргументов или с файлами: открывает окно (один экземпляр).
С --in: сжимает без окна и выходит.

  re_shrink.py --in video.mkv [--out small.mp4] [--preset medium] [--codec h264]
"""

import argparse
import sys
import threading
from pathlib import Path

import shrink_core as core


def cli(argv):
    p = argparse.ArgumentParser(
        prog="re-shrink", description="Сжатие видео через ffmpeg, без окна.")
    p.add_argument("--in", dest="src", action="append", required=True,
                   metavar="ФАЙЛ", help="исходное видео (можно несколько раз)")
    p.add_argument("--out", metavar="ФАЙЛ",
                   help="куда сохранить (только для одного --in); "
                        "по умолчанию рядом с оригиналом, *_сжато.mp4")
    p.add_argument("--preset", choices=core.PRESET_KEYS, default="medium")
    p.add_argument("--codec", choices=core.CODEC_KEYS, default="h264")
    args = p.parse_args(argv)

    if args.out and len(args.src) > 1:
        p.error("--out работает только с одним --in")
    preset = core.PRESET_KEYS.index(args.preset)
    codec = core.CODEC_KEYS.index(args.codec)

    code = 0
    for src in args.src:
        if not Path(src).is_file():
            print(f"Нет файла: {src}", file=sys.stderr)
            code = 1
            continue
        dst = args.out or core.unique_path(Path(src).parent, Path(src).stem)
        last = [-1]

        def progress(frac, last=last):
            pct = int(frac * 100)
            if pct != last[0] and sys.stderr.isatty():
                last[0] = pct
                print(f"\r{pct}%", end="", file=sys.stderr, flush=True)

        try:
            status, err = core.compress(
                src, dst, preset, codec, on_progress=progress,
                cancel=threading.Event(), overwrite=bool(args.out))
        except KeyboardInterrupt:
            print(file=sys.stderr)
            return 130
        if sys.stderr.isatty():
            print(file=sys.stderr)
        if status == "ok":
            print(dst)
        else:
            print(f"Ошибка: {src}\n{err}", file=sys.stderr)
            code = 1
    return code


def main():
    argv = sys.argv[1:]
    if "--in" in argv or "-h" in argv or "--help" in argv:
        return cli(argv)
    from shrink_gui import run_gui
    return run_gui([sys.argv[0]] + argv)


if __name__ == "__main__":
    sys.exit(main())
