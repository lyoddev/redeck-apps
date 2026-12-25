#!/usr/bin/env python3
"""Re Voice: зажал клавишу, сказал, отпустил, и текст вставился туда, где курсор.
Всё локально (Parakeet), интернет нужен один раз, чтобы скачать модель. Только X11.

Окно и фон:
  re-voice                   открыть настройки (один экземпляр, живёт в фоне)
  re-voice --background      тихо запуститься в трей (для автозапуска)
  re-voice --quit            остановить работающую программу

Команда без окна (для цепочек с другими программами):
  re-voice --in запись.mp3 --out текст.txt
  re-voice --in запись.wav                 текст уходит в стандартный вывод
  cat запись.ogg | re-voice --in -         звук со стандартного ввода

Портативный режим: если рядом с программой лежит папка models/<модель>, берётся она.
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import voice_core as core  # noqa: E402


def cli(args):
    eng = core.Engine(core.load_config()["cpu_threads"])
    last = [-1]

    def progress(p):
        if p != last[0] and p % 5 == 0:
            last[0] = p
            print("re-voice: скачиваю модель %d%%" % p, file=sys.stderr)

    try:
        eng.load(progress)
    except Exception as e:
        print("re-voice: модель не загрузилась: %s" % e, file=sys.stderr)
        return 1

    code, texts = 0, []
    for item in args.inputs:
        label = "стандартный ввод" if item == "-" else item
        if item != "-" and not os.path.isfile(item):
            print("re-voice: нет файла %s" % label, file=sys.stderr)
            code = 1
            continue
        try:
            texts.append(core.transcribe_long(core.decode_audio(item), eng))
        except Exception as e:
            print("re-voice: %s: %s" % (label, e), file=sys.stderr)
            code = 1

    text = "\n\n".join(t for t in texts if t)
    if not text and code == 0:
        print("re-voice: речь не найдена", file=sys.stderr)
    if args.out and args.out != "-":
        Path(args.out).write_text(text + "\n" if text else "", encoding="utf-8")
    elif text:
        print(text)
    return code


def main():
    argv = sys.argv[1:]
    if any(a in argv for a in ("--in", "-h", "--help")):
        p = argparse.ArgumentParser(prog="re-voice", description="Re Voice: диктовка голосом")
        p.add_argument("--in", dest="inputs", nargs="+", metavar="ФАЙЛ", required=True,
                       help='распознать файлы без окна ("-" значит читать звук из стандартного ввода)')
        p.add_argument("--out", metavar="ФАЙЛ", help="куда записать текст (по умолчанию в стандартный вывод)")
        return cli(p.parse_args(argv))
    try:
        from voice_gui import run_gui
    except (ImportError, ValueError) as e:
        sys.exit("Не удалось запустить окно: %s\nПроверь, что стоят python3-gi, gir1.2-gtk-3.0 "
                 "и пакеты pynput, sounddevice" % e)
    return run_gui(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
