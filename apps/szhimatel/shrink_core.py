"""Ядро Re Shrink: сжатие видео через ffmpeg. Без GUI, годится для CLI и окна."""

import json
import os
import subprocess
from pathlib import Path

VIDEO_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".flv",
             ".wmv", ".mts", ".m2ts", ".3gp", ".ts"}

# (название, описание, crf, макс. высота, битрейт звука)
PRESETS = [
    ("Лёгкое", "почти не видно разницы", 23, None, "128k"),
    ("Среднее", "хороший баланс", 28, None, "128k"),
    ("Сильное", "для мессенджеров, до 720p", 32, 720, "96k"),
    ("Максимум", "самый маленький файл, до 480p", 35, 480, "64k"),
]
PRESET_KEYS = ["light", "medium", "strong", "max"]

# (название, кодек ffmpeg, поправка к crf, описание)
CODECS = [
    ("H.264", "libx264", 0, "играет везде"),
    ("H.265", "libx265", 4, "файл меньше, играет не везде"),
]
CODEC_KEYS = ["h264", "h265"]


SETTINGS_FILE = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) \
    / "redeck" / "szhimatel.json"


def load_settings():
    """Настройки окна: {"preset": int, "codec": int, "out_dir": str|None}."""
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    preset = data.get("preset")
    codec = data.get("codec")
    out_dir = data.get("out_dir")
    return {
        "preset": preset if isinstance(preset, int) and 0 <= preset < len(PRESETS) else 1,
        "codec": codec if isinstance(codec, int) and 0 <= codec < len(CODECS) else 0,
        "out_dir": out_dir if isinstance(out_dir, str) and os.path.isdir(out_dir) else None,
    }


def save_settings(preset, codec, out_dir):
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"preset": preset, "codec": codec,
                                   "out_dir": out_dir}, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(SETTINGS_FILE)
    except OSError:
        pass


def human(n):
    n = float(n)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            return f"{n:.0f} {unit}" if unit in ("Б", "КБ") else f"{n:.1f} {unit}"
        n /= 1024


def get_duration(path):
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", path],
            capture_output=True, text=True, timeout=20).stdout.strip()
        return float(out)
    except Exception:
        return 0.0


def unique_path(folder, stem):
    p = Path(folder) / f"{stem}_сжато.mp4"
    i = 2
    while p.exists():
        p = Path(folder) / f"{stem}_сжато_{i}.mp4"
        i += 1
    return str(p)


def collect_videos(paths):
    """Файлы как есть, папки раскрываются в видео внутри (без рекурсии)."""
    found = []
    for p in paths:
        pp = Path(p)
        if pp.is_dir():
            found += [str(f) for f in sorted(pp.iterdir())
                      if f.is_file() and f.suffix.lower() in VIDEO_EXT]
        elif pp.is_file():
            found.append(str(pp))
    return found


def build_args(src, dst, preset=1, codec=0, overwrite=False):
    _, _, crf, height, abr = PRESETS[preset]
    _, vcodec, bonus, _ = CODECS[codec]
    args = ["-hide_banner", "-nostdin", "-y" if overwrite else "-n", "-i", src,
            "-map", "0:v:0", "-map", "0:a:0?",
            "-c:v", vcodec, "-crf", str(crf + bonus), "-preset", "medium",
            "-pix_fmt", "yuv420p"]
    if vcodec == "libx265":
        args += ["-tag:v", "hvc1"]
    if height:
        args += ["-vf", f"scale=-2:'min({height},ih)'"]
    args += ["-c:a", "aac", "-b:a", abr, "-movflags", "+faststart",
             "-progress", "pipe:1", "-nostats", dst]
    return args


def compress(src, dst, preset=1, codec=0, on_progress=None, cancel=None,
             overwrite=False):
    """Сжимает один файл. Возвращает (статус, текст ошибки).

    статус: "ok" | "cancel" | "error"
    on_progress(доля 0..1), cancel: threading.Event.
    """
    if not overwrite and os.path.exists(dst):
        return "error", f"файл уже существует: {dst}"
    duration = get_duration(src)
    try:
        proc = subprocess.Popen(
            ["ffmpeg", *build_args(src, dst, preset, codec, overwrite)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, errors="ignore")
    except FileNotFoundError:
        return "error", "ffmpeg не найден"

    tail = []
    try:
        for line in proc.stdout:
            if cancel is not None and cancel.is_set():
                proc.kill()
                break
            line = line.strip()
            if line.startswith(("out_time_us=", "out_time_ms=")):
                try:
                    sec = int(line.split("=")[1]) / 1_000_000
                except ValueError:
                    continue
                if duration > 0 and on_progress:
                    on_progress(min(sec / duration, 1.0))
            elif line and "=" not in line[:20]:
                tail.append(line)
                tail = tail[-15:]
        code = proc.wait()
    except BaseException:
        # Ctrl+C или другой обрыв: не оставляем ffmpeg и огрызок файла
        proc.kill()
        proc.wait()
        _remove(dst)
        raise

    if cancel is not None and cancel.is_set():
        _remove(dst)
        return "cancel", ""
    if code == 0 and os.path.exists(dst):
        if on_progress:
            on_progress(1.0)
        return "ok", ""
    _remove(dst)
    return "error", "\n".join(tail)


def _remove(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass
