#!/usr/bin/env python3
"""Re Scribe: аудио или видео -> текст -> перевод. Всё работает на твоём компьютере.

Окно:
    re-scribe                      пустое окно
    re-scribe запись.mp3 ...       окно, файлы сразу в очереди («Открыть с помощью»)

Без окна (файл на входе, результат на выходе, удобно для цепочек):
    re-scribe --in запись.mp3 --out запись.txt
    re-scribe --in запись.mp3 --translate ru > перевод.txt
    re-scribe --in лекции/ --out тексты/
"""

import argparse
import sys
from pathlib import Path

EXAMPLES = """примеры:
  re-scribe --in запись.mp3                    текст в терминал
  re-scribe --in запись.mp3 --out запись.txt   текст в файл
  re-scribe --in запись.mp3 --translate en     вместо оригинала выдать перевод
  re-scribe --in лекции/ --out тексты/         папка в папку (рядом с .txt ляжет перевод)
"""


def build_parser():
    p = argparse.ArgumentParser(
        prog="re-scribe", description="Re Scribe: расшифровка и перевод аудио.",
        epilog=EXAMPLES, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="*", metavar="файл",
                   help="файлы для очереди (без --in и --out откроется окно)")
    p.add_argument("--in", dest="inputs", action="append", metavar="ФАЙЛ",
                   help="аудио, видео или папка; можно несколько раз")
    p.add_argument("--out", metavar="ПУТЬ",
                   help="файл или папка (с «/» на конце); без него или с «-» текст идёт в терминал")
    p.add_argument("--lang", default="ru", choices=("ru", "en", "de", "auto"),
                   help="язык записи (по умолчанию ru)")
    p.add_argument("--model", default="small", choices=("base", "small", "medium", "parakeet"),
                   help="качество: base быстро, medium точно, parakeet из Re Voice (по умолчанию small)")
    p.add_argument("--translate", nargs="?", const="auto", choices=("auto", "ru", "en"),
                   metavar="ЯЗЫК", help="перевести (auto, ru или en); результатом станет перевод")
    p.add_argument("--lines", action="store_true", help="каждая фраза с новой строки")
    p.add_argument("-q", "--quiet", action="store_true", help="не писать ход работы")
    return p


def say(msg):
    print(msg, file=sys.stderr)


def progress_printer(name, quiet):
    if quiet or not sys.stderr.isatty():
        return lambda frac, piece: None
    last = {"pct": -1}

    def cb(frac, piece):
        pct = int(frac * 100)
        if pct != last["pct"]:
            last["pct"] = pct
            sys.stderr.write(f"\r{name}: {pct}%")
            sys.stderr.flush()
    return cb


def run_cli(a):
    import scribe_core as core

    # положительные файлы: свои из --in, плюс те, что просто перечислены
    wanted = (a.inputs or []) + a.files
    if not wanted:
        say("Не указано, что расшифровывать. Дай --in файл (или папку).")
        return 2
    files = []
    for p in wanted:
        pp = Path(p)
        if pp.is_dir():
            files += core.collect_audio([p])
        elif pp.is_file():
            files.append(str(pp))
        else:
            say(f"Нет такого файла: {p}")
            return 2
    if not files:
        say("В папке нет аудио или видео.")
        return 2

    out = a.out
    to_stdout = out in (None, "-")
    to_dir = (not to_stdout) and (out.endswith("/") or Path(out).is_dir())
    if not to_stdout and not to_dir and len(files) > 1:
        say("Файлов несколько, а --out указывает на один файл. Укажи папку (с «/» на конце).")
        return 2
    if to_dir:
        Path(out).mkdir(parents=True, exist_ok=True)

    engine = core.Engine()
    failed = 0
    results = []
    for path in files:
        name = Path(path).name
        try:
            text, lang = engine.transcribe(
                path, lang=a.lang, size=a.model, lines=a.lines,
                on_progress=progress_printer(name, a.quiet))
            if not a.quiet and sys.stderr.isatty():
                sys.stderr.write("\r" + " " * (len(name) + 8) + "\r")
            main_text, dst = text, ""
            if a.translate and text:
                src = lang or a.lang
                dst, why = core.target_for(src, a.translate)
                if dst is None:
                    raise RuntimeError(why)
                main_text = core.translate(
                    text, src, dst, on_status=lambda m: None if a.quiet else say(m))
        except KeyboardInterrupt:
            say("Остановлено.")
            return 130
        except Exception as e:  # noqa: BLE001
            say(f"{name}: {e}")
            failed += 1
            continue

        if to_dir:
            stem = Path(path).stem
            (Path(out) / f"{stem}.txt").write_text(text + "\n", encoding="utf-8")
            if dst:
                (Path(out) / f"{stem}.{dst}.txt").write_text(main_text + "\n", encoding="utf-8")
            if not a.quiet:
                say(f"{name}: готово")
        elif to_stdout:
            results.append(main_text)
        else:
            Path(out).write_text(main_text + "\n", encoding="utf-8")
            if not a.quiet:
                say(f"{name}: сохранено в {out}")

    if to_stdout and results:
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        print("\n\n".join(results))
    return 1 if failed else 0


def main():
    a = build_parser().parse_args()
    if a.inputs or a.out is not None:
        return run_cli(a)
    try:
        from scribe_gui import run
    except (ImportError, ValueError) as e:
        say(f"Не получилось открыть окно: {e}")
        say("Нужны системные пакеты: python3-gi gir1.2-gtk-3.0")
        return 1
    return run(a.files)


if __name__ == "__main__":
    sys.exit(main())
