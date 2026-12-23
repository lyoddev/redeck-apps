#!/usr/bin/env python3
"""Re Scan: распознавание текста с картинок (Tesseract, русский + английский).

Окно:
  ocr-app                       открыть окно
  ocr-app фото.png скрин.jpg    открыть окно и сразу распознать файлы
  ocr-app --background          тихо запуститься в трей (для автозапуска)

Команда без окна (для цепочек с другими программами):
  ocr-app --in фото.png --out текст.txt
  ocr-app --in фото.png                  текст уходит в стандартный вывод
  cat фото.png | ocr-app --in -          картинка со стандартного ввода
"""
import argparse
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from scan_core import LANGS, OcrError, recognize  # noqa: E402


def cli(args):
    code = 0
    tmp, items = [], []
    texts = []
    try:
        for item in args.inputs:
            if item == "-":
                f = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
                f.write(sys.stdin.buffer.read())
                f.close()
                tmp.append(f.name)
                items.append((f.name, "стандартный ввод"))
            else:
                items.append((item, item))
        for path, label in items:
            if not os.path.isfile(path):
                print("ocr-app: нет файла %s" % label, file=sys.stderr)
                code = 1
                continue
            try:
                texts.append(recognize(path, args.lang))
            except OcrError as e:
                print("ocr-app: %s: %s" % (label, e), file=sys.stderr)
                code = 1
    finally:
        for t in tmp:
            try:
                os.unlink(t)
            except OSError:
                pass

    text = "\n\n".join(t for t in texts if t)
    if not text and code == 0:
        print("ocr-app: текст не найден", file=sys.stderr)
    if args.out and args.out != "-":
        Path(args.out).write_text(text + "\n" if text else "", encoding="utf-8")
    elif text:
        print(text)
    return code


def main():
    p = argparse.ArgumentParser(prog="ocr-app", description="Re Scan: распознавание текста с картинок")
    p.add_argument("--in", dest="inputs", nargs="+", metavar="ФАЙЛ",
                   help="распознать файлы без окна (\"-\" значит читать картинку из стандартного ввода)")
    p.add_argument("--out", metavar="ФАЙЛ", help="куда записать текст (по умолчанию в стандартный вывод)")
    p.add_argument("--lang", default=LANGS, help="языки Tesseract, по умолчанию %s" % LANGS)
    p.add_argument("--background", action="store_true", help="запуститься в трей без окна")
    p.add_argument("files", nargs="*", help="картинки, которые открыть в окне")
    args, _ = p.parse_known_args()

    if args.out and not args.inputs:
        p.error("--out работает только вместе с --in")
    if args.inputs:
        sys.exit(cli(args))

    try:
        from scan_gui import run
    except (ImportError, ValueError) as e:
        sys.exit("Не удалось запустить окно: %s\nПроверь, что стоят python3-gi и gir1.2-gtk-3.0" % e)
    sys.exit(run())


if __name__ == "__main__":
    main()
