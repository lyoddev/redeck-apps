#!/usr/bin/env python3
"""Re QR: достаёт содержимое из битых и мутных QR и рисует новый код.

Окно:        qr_restore.py [картинка]
Без окна:    qr_restore.py --in фото.jpg [--out код.png|код.svg|текст.txt]
"""

import argparse
import sys


def main():
    p = argparse.ArgumentParser(prog="re-qr", description="Восстановление QR-кодов")
    p.add_argument("file", nargs="?", help="открыть картинку в окне")
    p.add_argument("--in", dest="src", metavar="ФАЙЛ", help="картинка с QR (без окна)")
    p.add_argument("--out", metavar="ФАЙЛ", help=".png, .svg или .txt; без него текст в консоль")
    p.add_argument("--background", action="store_true", help="запустить только в трее")
    a = p.parse_args()

    if a.out and not a.src:
        p.error("--out работает только вместе с --in")
    if a.src:
        import qr_core
        try:
            found, _ = qr_core.restore(qr_core.load_image(a.src))
            if not found:
                print("QR не прочитался", file=sys.stderr)
                return 1
            if a.out:
                qr_core.save_result(a.out, found)
            else:
                print("\n".join(f.text for f in found))
        except Exception as e:
            print(e, file=sys.stderr)
            return 1
        return 0

    import qr_gui
    return qr_gui.run(a.file, a.background)


if __name__ == "__main__":
    sys.exit(main())
