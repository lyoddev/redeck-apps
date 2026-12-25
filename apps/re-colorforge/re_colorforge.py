#!/usr/bin/env python3
"""Re ColorForge.  Окно: cf.py [файл]   Без окна: cf.py --in файл --out папка"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main():
    p = argparse.ArgumentParser(prog="re-colorforge")
    p.add_argument("file", nargs="?")
    p.add_argument("--in", dest="src", help="картинка или .cfproj")
    p.add_argument("--out", help="папка для вариантов")
    p.add_argument("--count", type=int, default=0, help="сколько сгенерить заново")
    p.add_argument("--scheme", default="harmonic")
    p.add_argument("--format", default="png", choices=["png", "webp", "jpeg"])
    a = p.parse_args()
    if bool(a.src) != bool(a.out):
        p.error("--in и --out нужны вместе")
    if not a.src:
        import cf_gui
        return cf_gui.run(a.file)
    import cf_core
    try:
        doc = cf_core.Doc(a.src)
        if a.count or not doc.variants:
            doc.generate(a.count or 10, a.scheme)
        print(doc.export(a.out, a.format))
    except Exception as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
