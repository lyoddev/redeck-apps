#!/usr/bin/env python3
"""Re Cut: убирает фон с картинок. Всё работает на компьютере.

Окно:      re-cut [картинки]
Без окна:  re-cut --in фото.jpg [--out результат.png]
           re-cut --in папка --out папка/
"""

import argparse
import sys
from pathlib import Path


def main():
    p = argparse.ArgumentParser(prog="re-cut", description="Удаление фона")
    p.add_argument("files", nargs="*")
    p.add_argument("--in", dest="src", metavar="ПУТЬ")
    p.add_argument("--out", metavar="ПУТЬ")
    p.add_argument("--fast", action="store_true", help="быстрая модель, грубее края")
    p.add_argument("--bg", metavar="#RRGGBB", help="залить фон цветом")
    a = p.parse_args()

    if not a.src:
        if a.out:
            p.error("--out работает вместе с --in")
        import cut_gui
        return cut_gui.run(a.files)

    import cut_core as core
    files = core.collect([a.src])
    to_dir = bool(a.out) and (a.out.endswith("/") or Path(a.out).is_dir() or Path(a.src).is_dir())
    if not files:
        print("Нет картинок", file=sys.stderr)
        return 1
    if to_dir:
        Path(a.out).mkdir(parents=True, exist_ok=True)
    failed = 0
    for f in files:
        try:
            out = Path(a.out) if a.out and not to_dir else core.next_name(f, a.out)
            result = core.cut(core.load_image(f), "fast" if a.fast else "exact")
            core.save(result, out, a.bg)
            print(out)
        except Exception as e:
            print(f"{f.name}: {e}", file=sys.stderr)
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
