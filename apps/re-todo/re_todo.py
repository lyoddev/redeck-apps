#!/usr/bin/env python3
"""Re Todo.  Без параметров открывает окно.

re_todo.py --add "Прочитать лекцию #учёба"
re_todo.py --in задачи.txt            (одна строка = одна задача)
re_todo.py --list                     (что осталось на сегодня)
re_todo.py --out сегодня.txt
"""

import argparse
import sys
from datetime import date
from pathlib import Path


def main():
    p = argparse.ArgumentParser(prog="re-todo", description="Задачи")
    p.add_argument("--add", action="append", default=[], metavar="ТЕКСТ")
    p.add_argument("--in", dest="src", metavar="ФАЙЛ", help="добавить задачи из файла")
    p.add_argument("--date", metavar="ГГГГ-ММ-ДД", help="день для новых задач, по умолчанию сегодня")
    p.add_argument("--list", action="store_true")
    p.add_argument("--out", metavar="ФАЙЛ", help="сохранить задачи на сегодня")
    a = p.parse_args()

    if not (a.add or a.src or a.list or a.out):
        if a.date:
            p.error("--date работает вместе с --add или --in")
        import todo_gui
        return todo_gui.run()

    import todo_core
    try:
        st = todo_core.Store(todo_core.DB_PATH)
        today = st.today()
        texts = list(a.add)
        if a.src:
            texts += Path(a.src).read_text(encoding="utf-8").splitlines()
        texts = [t.strip() for t in texts if t.strip()]
        day = date.fromisoformat(a.date).isoformat() if a.date else today
        if texts and day < today:
            raise ValueError("нельзя поставить задачу на прошедший день")
        if any(len(t) > 1500 for t in texts):
            raise ValueError("текст задачи не длиннее 1500 символов")
        for text in texts:
            st.add(text, month=day[:7], day=day[8:])
        left = [(t["time"] + " " if t["time"] else "") + t["text"] for t in st.for_day(today, False)]
        if a.out:
            Path(a.out).write_text("".join(x + "\n" for x in left), encoding="utf-8")
        if a.list:
            print("\n".join(left) or "на сегодня пусто")
    except (OSError, ValueError, todo_core.sqlite3.Error) as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
