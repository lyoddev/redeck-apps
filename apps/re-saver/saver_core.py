"""Ядро Re Saver: yt-dlp (метаданные, пресеты, загрузка, очередь, обновление).

Без GUI: годится и для CLI, и для окна. yt-dlp запускается как отдельная
программа (готовый бинарник), а не как Python-библиотека.
Рабочие потоки вызывают переданные callback'и из своего потока; доставкой в
главный поток GTK занимается saver_gui (через параметр dispatch очереди).
Ссылки и история загрузок на диск не пишутся.
"""

from __future__ import annotations

import glob
import itertools
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from collections import deque
from dataclasses import asdict, dataclass, field, fields
from enum import Enum
from pathlib import Path
from typing import Callable, Optional

# --------------------------------------------------------------------------
# Пути
# --------------------------------------------------------------------------


def _xdg(env: str, default: str) -> Path:
    value = os.environ.get(env)
    return Path(value) if value and os.path.isabs(value) else Path.home() / default


CONFIG_DIR = _xdg("XDG_CONFIG_HOME", ".config")
DATA_DIR = _xdg("XDG_DATA_HOME", ".local/share")
SETTINGS_FILE = CONFIG_DIR / "redeck" / "mediavault.json"
OLD_SETTINGS_FILE = CONFIG_DIR / "mediavault" / "settings.json"  # от старой версии
BIN_DIR = DATA_DIR / "mediavault" / "bin"
BIN_PATH = str(BIN_DIR / "yt-dlp")

URL_RE = re.compile(r"^https?://", re.I)


def default_download_dir() -> str:
    try:
        for line in (CONFIG_DIR / "user-dirs.dirs").read_text(encoding="utf-8").splitlines():
            if line.startswith("XDG_DOWNLOAD_DIR="):
                value = line.split("=", 1)[1].strip().strip('"')
                value = value.replace("$HOME", str(Path.home()))
                if value:
                    return value
    except OSError:
        pass
    return str(Path.home() / "Downloads")


# --------------------------------------------------------------------------
# Настройки
# --------------------------------------------------------------------------


@dataclass
class Settings:
    download_dir: str = field(default_factory=default_download_dir)
    default_format: str = "v1080"
    autostart: bool = True      # начинать загрузку сразу после добавления в очередь
    auto_update: bool = True    # тихо обновлять yt-dlp при запуске
    last_update_check: float = 0.0

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        raw = None
        for path in (SETTINGS_FILE, OLD_SETTINGS_FILE):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                break
            except (OSError, ValueError):
                continue
        if not isinstance(raw, dict):
            return s
        for fld in fields(cls):
            if fld.name not in raw:
                continue
            value, expected = raw[fld.name], type(getattr(s, fld.name))
            if expected is float:
                ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            else:
                ok = isinstance(value, expected)
            if ok:
                setattr(s, fld.name, value)
        if s.default_format not in PRESETS or s.default_format == "best":
            s.default_format = "v1080"
        if not s.download_dir:
            s.download_dir = default_download_dir()
        return s

    def save(self) -> None:
        try:
            SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = SETTINGS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2),
                           encoding="utf-8")
            tmp.replace(SETTINGS_FILE)  # атомарно: файл не испортится при сбое
        except OSError:
            pass


# --------------------------------------------------------------------------
# Пресеты качества
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Preset:
    id: str           # стабильный идентификатор (хранится в настройках)
    label: str        # подпись в списке
    kind: str         # 'video' или 'audio'
    height: int = 0   # для видео: максимальная высота кадра
    bitrate: int = 0  # для аудио: битрейт MP3, кбит/с


_PRESET_LIST = (
    Preset("v1080", "1080p", "video", height=1080),
    Preset("v720", "720p", "video", height=720),
    Preset("v480", "480p", "video", height=480),
    Preset("v360", "360p", "video", height=360),
    Preset("best", "Максимум", "video"),
    Preset("a320", "MP3, 320 кбит/с", "audio", bitrate=320),
    Preset("a192", "MP3, 192 кбит/с", "audio", bitrate=192),
    Preset("a128", "MP3, 128 кбит/с", "audio", bitrate=128),
)
PRESETS = {p.id: p for p in _PRESET_LIST}
# То, что можно выбрать как «формат по умолчанию» в настройках
DEFAULT_CHOICES = [p for p in _PRESET_LIST if p.id != "best"]

VIDEO_TIERS = (1080, 720, 480, 360)


def available_presets(heights: set[int], has_audio: bool,
                      has_unsized_video: bool = False) -> list[Preset]:
    """Оставляем только те пресеты, которые реально есть у этого ролика.

    Пресет «720p» показываем, если есть формат с высотой в диапазоне
    (480, 720]. Так «720p» гарантированно найдёт что скачать.
    has_unsized_video: видео есть, но высота кадра неизвестна (прямая ссылка на файл).
    """
    result: list[Preset] = []
    for i, h in enumerate(VIDEO_TIERS):
        lower = VIDEO_TIERS[i + 1] if i + 1 < len(VIDEO_TIERS) else 0
        if any(lower < x <= h for x in heights):
            result.append(PRESETS[f"v{h}"])
    # Ролик только в 1440p/4K (или нестандартный размер): даём «Максимум»
    if (heights and (not result or max(heights) > VIDEO_TIERS[0])) \
            or (not heights and has_unsized_video):
        result.append(PRESETS["best"])
    if has_audio:
        result += [PRESETS[i] for i in ("a320", "a192", "a128")]
    return result


def pick_default(available: list[Preset], default_id: str) -> str:
    """Выбираем предпочтительный пресет из доступных (ближайший к настройке)."""
    ids = [p.id for p in available]
    if default_id in ids:
        return default_id
    want = PRESETS.get(default_id)
    if want and want.kind == "video":
        videos = [p for p in available if p.kind == "video" and p.height]
        lower = [p for p in videos if p.height <= want.height]
        if lower:
            return max(lower, key=lambda p: p.height).id
        if videos:
            return min(videos, key=lambda p: p.height).id
    return ids[0] if ids else ""


# --------------------------------------------------------------------------
# Форматирование
# --------------------------------------------------------------------------


def format_size(n: Optional[float]) -> str:
    if n is None:
        return "—"
    n = float(n)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            text = f"{n:.0f} {unit}" if unit == "Б" else f"{n:.1f} {unit}"
            return text.replace(".", ",")
        n /= 1024
    return "—"


def format_speed(bps: Optional[float]) -> str:
    return f"{format_size(bps)}/с" if bps else ""


def format_duration(seconds: Optional[float]) -> str:
    if not seconds:
        return ""
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def format_eta(seconds: Optional[float]) -> str:
    return format_duration(seconds) or "0:00"


# --------------------------------------------------------------------------
# Ошибки
# --------------------------------------------------------------------------


class DownloaderError(Exception):
    """Ошибка с готовым русским текстом для пользователя."""


class BinaryError(Exception):
    """Не удалось подготовить yt-dlp. Текст: готовое сообщение для пользователя."""


_ANSI = re.compile(r"\x1b\[[0-9;]*m")

_NETWORK_MARKERS = (
    "urlopen error", "temporary failure in name resolution", "name or service not known",
    "timed out", "connection reset", "connection refused", "network is unreachable",
    "remote end closed", "transporterror", "failed to resolve", "max retries",
    "unable to download", "getaddrinfo", "ssl:",
)
_UNAVAILABLE_MARKERS = (
    "video unavailable", "private video", "this video is not available", "has been removed",
    "members-only", "members only", "age-restricted", "confirm your age",
    "not available in your country", "geo restrict", "this video is unavailable",
)
_JS_MARKERS = (
    "javascript runtime", "js runtime", "n challenge", "challenge solving",
    "yt-dlp-ejs", "signature solving", "jsc",
)
_DENO_HINT = "curl -fsSL https://deno.land/install.sh | sh"


def humanize_error(exc: BaseException) -> str:
    """Превращаем техническую ошибку yt-dlp в понятное сообщение."""
    raw = _ANSI.sub("", str(exc)).strip()
    low = raw.lower()

    if "ffmpeg" in low or "ffprobe" in low:
        if any(s in low for s in ("not found", "not installed", "no such file")):
            return "Не найден ffmpeg. Установите его: sudo apt install ffmpeg"
    if "no space left" in low:
        return "На диске закончилось место."
    if "permission denied" in low:
        return "Нет прав на запись в выбранную папку."
    if any(s in low for s in _JS_MARKERS) and find_js_runtime() is None:
        return f"YouTube требует JS-раннер. Установите deno: {_DENO_HINT}"
    if "not a bot" in low:
        return ("YouTube принял запрос за бота (часто из-за IP или VPN-сервера). "
                "Смените сервер VPN или подождите и повторите.")
    if "http error 429" in low:
        return "Сайт просит подождать (слишком много запросов). Попробуйте позже."
    if "http error 403" in low:
        return "Сайт отказал в доступе (403). Попробуйте обновить yt-dlp в настройках."
    if "http error 404" in low:
        return "Ничего не найдено по этой ссылке (404)."
    if "unsupported url" in low:
        return "Эта ссылка не поддерживается."
    if "sign in" in low or any(s in low for s in _UNAVAILABLE_MARKERS):
        return "Видео недоступно: оно приватное, удалено или ограничено по региону/возрасту."
    if any(s in low for s in _NETWORK_MARKERS):
        return "Проблема с сетью. Проверьте подключение и попробуйте снова."

    first = raw.splitlines()[0] if raw else "неизвестная ошибка"
    first = re.sub(r"^ERROR:\s*", "", first)
    return f"Ошибка yt-dlp: {first[:200]}"


def _error_text(stderr_lines) -> str:
    """Из хвоста stderr берём строки ERROR (если есть), иначе весь хвост."""
    lines = [l for l in stderr_lines if l.strip()]
    errors = [l for l in lines if l.startswith("ERROR")]
    return "\n".join(errors or lines)


# --------------------------------------------------------------------------
# ffmpeg и JS-раннер
# --------------------------------------------------------------------------


def ffmpeg_available() -> bool:
    """yt-dlp нужны оба: ffmpeg (склейка/конвертация) и ffprobe (анализ)."""
    return bool(shutil.which("ffmpeg")) and bool(shutil.which("ffprobe"))


def find_js_runtime() -> Optional[tuple[str, str]]:
    """Ищем deno или node. Возвращает (имя, путь) или None.

    Приложение, запущенное из меню, не видит PATH из .zshrc, поэтому
    дополнительно смотрим в ~/.deno и ~/.nvm, куда ставят их без sudo.
    """
    home = str(Path.home())
    deno = shutil.which("deno") or os.path.join(home, ".deno", "bin", "deno")
    if os.path.isfile(deno) and os.access(deno, os.X_OK):
        return "deno", deno
    node = shutil.which("node")
    if not node:
        found = sorted(
            glob.glob(os.path.join(home, ".nvm", "versions", "node", "*", "bin", "node")),
            key=lambda p: [int(x) for x in re.findall(
                r"\d+", p.split("/versions/node/")[1].split("/")[0])])
        node = found[-1] if found else None
    if node and os.path.isfile(node) and os.access(node, os.X_OK):
        return "node", node
    return None


def _common_args() -> list[str]:
    args = ["--ignore-config", "--no-colors", "--no-playlist", "--socket-timeout", "20"]
    js = find_js_runtime()
    if js:
        args += ["--js-runtimes", f"{js[0]}:{js[1]}"]
    return args


# --------------------------------------------------------------------------
# Установка и обновление yt-dlp (готовый бинарник с GitHub, без pip и sudo)
# --------------------------------------------------------------------------

BASE_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/"
_ASSETS = {
    "x86_64": "yt-dlp_linux",
    "aarch64": "yt-dlp_linux_aarch64",
    "armv7l": "yt-dlp_linux_armv7l",
}
CHECK_INTERVAL = 12 * 3600  # автопроверка не чаще раза в 12 часов
_lock = threading.Lock()
_version_cache: Optional[str] = None


@dataclass
class UpdateResult:
    status: str        # 'updated' | 'up_to_date' | 'failed' | 'busy'
    message: str
    old: str = ""
    new: str = ""


def _query_version() -> str:
    try:
        proc = subprocess.run([BIN_PATH, "--version"], capture_output=True, text=True,
                              timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def installed_version() -> str:
    """Версия yt-dlp в папке приложения ('' если не установлен). Может занять секунду."""
    global _version_cache
    if not os.path.isfile(BIN_PATH):
        return ""
    if _version_cache is None:
        _version_cache = _query_version()
    return _version_cache or ""


def _explain(text: str) -> str:
    low = (text or "").lower()
    if any(s in low for s in ("connection", "resolution", "timed out", "urlopen", "network",
                              "unreachable", "ssl", "http error")):
        return ("Не удалось скачать yt-dlp с GitHub. Проверьте интернет/VPN. "
                f"Можно положить файл yt-dlp_linux вручную как {BIN_PATH} "
                "(и сделать chmod +x).")
    return "Не удалось обновить yt-dlp."


def _cleanup(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _install() -> str:
    """Скачивает свежий бинарник. Возвращает версию. Бросает BinaryError."""
    global _version_cache
    asset = _ASSETS.get(platform.machine())
    if not asset:
        raise BinaryError(
            f"Архитектура {platform.machine()} не поддерживается автоустановкой yt-dlp.")
    try:
        BIN_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise BinaryError("Нет доступа к папке данных приложения.") from None

    tmp = BIN_PATH + ".new"
    try:
        req = urllib.request.Request(BASE_URL + asset, headers={"User-Agent": "Re-Saver"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as out:
            while True:
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                out.write(chunk)
        if os.path.getsize(tmp) < 1_000_000:
            raise BinaryError("Скачался подозрительно маленький файл. Попробуйте позже.")
        os.chmod(tmp, 0o755)
        check = subprocess.run([tmp, "--version"], capture_output=True, text=True,
                               timeout=60, stdin=subprocess.DEVNULL)
        version = check.stdout.strip()
        if check.returncode != 0 or not version:
            raise BinaryError("Скачанный yt-dlp не запускается: "
                              + (check.stderr.strip()[:120] or "?"))
        os.replace(tmp, BIN_PATH)
    except BinaryError:
        _cleanup(tmp)
        raise
    except Exception as exc:  # noqa: BLE001
        _cleanup(tmp)
        raise BinaryError(_explain(str(exc))) from None
    _version_cache = version
    return version


def ensure_binary() -> str:
    """Путь к yt-dlp; при первом запуске скачивает его. Блокирующий вызов."""
    if os.path.isfile(BIN_PATH) and os.access(BIN_PATH, os.X_OK):
        return BIN_PATH
    with _lock:
        if not (os.path.isfile(BIN_PATH) and os.access(BIN_PATH, os.X_OK)):
            _install()
    return BIN_PATH


def _binary() -> str:
    try:
        return ensure_binary()
    except BinaryError as exc:
        raise DownloaderError(str(exc)) from None


def _do_update() -> UpdateResult:
    global _version_cache
    if not os.path.isfile(BIN_PATH):
        try:
            new = _install()
        except BinaryError as exc:
            return UpdateResult("failed", str(exc))
        return UpdateResult("updated", f"yt-dlp установлен ({new}).", "", new)

    old = installed_version()
    try:
        proc = subprocess.run([BIN_PATH, "-U"], capture_output=True, text=True,
                              timeout=300, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return UpdateResult("failed", "Обновление заняло слишком много времени.", old)
    except OSError:
        return UpdateResult("failed", "Не удалось запустить yt-dlp.", old)

    if proc.returncode != 0 or "ERROR" in (proc.stderr + proc.stdout):
        # Встроенное самообновление не сработало: просто качаем свежий файл заново
        try:
            new = _install()
        except BinaryError as exc:
            return UpdateResult("failed", str(exc), old)
        if new != old:
            return UpdateResult("updated", f"yt-dlp обновлён до {new}.", old, new)
        return UpdateResult("up_to_date", f"Уже последняя версия ({new}).", old, new)

    _version_cache = None
    new = installed_version()
    if new and new != old:
        return UpdateResult("updated", f"yt-dlp обновлён до {new}.", old, new)
    return UpdateResult("up_to_date", f"Уже последняя версия ({new or old}).", old, new or old)


def run_update() -> UpdateResult:
    """Блокирующее обновление. Вызывать из рабочего потока."""
    if not _lock.acquire(blocking=False):
        return UpdateResult("busy", "Обновление уже идёт.")
    try:
        return _do_update()
    finally:
        _lock.release()


def update_in_background(on_done: Callable[[UpdateResult], None]) -> None:
    """Обновление в потоке; on_done вызывается из этого потока (не из GTK)."""
    def worker():
        on_done(run_update())
    threading.Thread(target=worker, daemon=True).start()


def auto_update(settings: Settings, on_done: Callable[[UpdateResult], None]) -> None:
    """Тихая проверка при старте (не чаще раза в CHECK_INTERVAL; без бинарника сразу)."""
    now = time.time()
    if os.path.isfile(BIN_PATH) and now - settings.last_update_check < CHECK_INTERVAL:
        return
    settings.last_update_check = now  # ставим сразу, чтобы не долбить сеть при сбоях
    settings.save()
    update_in_background(on_done)


# --------------------------------------------------------------------------
# Метаданные
# --------------------------------------------------------------------------


@dataclass
class MediaInfo:
    url: str
    title: str
    channel: str
    duration: Optional[int]
    thumbnail_urls: list[str]
    presets: list[Preset]


def _thumbnail_candidates(info: dict) -> list[str]:
    """Адреса обложки от лучшего к запасному. Только jpg/png: webp GTK может не показать."""
    urls: list[str] = []
    thumbs = [t for t in (info.get("thumbnails") or []) if t.get("url")]
    good = [t for t in thumbs
            if t["url"].split("?")[0].lower().endswith((".jpg", ".jpeg", ".png"))]
    for t in reversed(good):  # yt-dlp сортирует от худшего к лучшему
        w = t.get("width")
        if not w or w <= 1280:
            urls.append(t["url"])
    urls += [t["url"] for t in reversed(good) if t["url"] not in urls]
    if info.get("thumbnail") and info["thumbnail"] not in urls:
        urls.append(info["thumbnail"])
    return urls[:4]


_VIDEO_EXT = {"mp4", "webm", "mkv", "mov", "avi", "flv", "m4v", "ts", "3gp"}


def fetch_info(url: str) -> MediaInfo:
    """Блокирующий вызов: только из рабочего потока."""
    cmd = [_binary(), *_common_args(), "-J", "--no-warnings", "--", url]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                              timeout=120, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise DownloaderError("Проблема с сетью: yt-dlp не ответил за 2 минуты.") from None
    except OSError:
        raise DownloaderError("Не удалось запустить yt-dlp.") from None

    if proc.returncode != 0:
        raise DownloaderError(humanize_error(Exception(_error_text(proc.stderr.splitlines()))))
    try:
        info = json.loads(proc.stdout)
    except ValueError:
        raise DownloaderError("Не удалось получить данные по ссылке.") from None

    if not info:
        raise DownloaderError("Не удалось получить данные по ссылке.")
    if info.get("_type") == "playlist":
        raise DownloaderError("Это плейлист. Вставьте ссылку на одно видео.")
    if info.get("is_live"):
        raise DownloaderError("Это прямая трансляция: её нельзя скачать целиком.")

    heights: set[int] = set()
    has_audio = False
    unsized_video = False
    formats = info.get("formats") or []
    for f in formats:
        if f.get("ext") == "mhtml":  # раскадровки — не медиа
            continue
        if f.get("vcodec") != "none" and f.get("height"):
            heights.add(int(f["height"]))
        elif f.get("vcodec") != "none" and f.get("ext") in _VIDEO_EXT:
            unsized_video = True  # видеофайл, у которого сайт не указал высоту
        if f.get("acodec") != "none":
            has_audio = True
    if not formats:  # некоторые сайты отдают один прямой файл без списка форматов
        if info.get("height"):
            heights.add(int(info["height"]))
        has_audio = True

    presets = available_presets(heights, has_audio, unsized_video)
    if not presets:
        raise DownloaderError("Не нашлось подходящих форматов для скачивания.")

    return MediaInfo(
        url=url,
        title=info.get("title") or "Без названия",
        channel=info.get("channel") or info.get("uploader") or "Неизвестный автор",
        duration=int(info["duration"]) if info.get("duration") else None,
        thumbnail_urls=_thumbnail_candidates(info),
        presets=presets,
    )


def fetch_thumbnail(urls: list[str]) -> Optional[bytes]:
    """Скачивает обложку (первый рабочий адрес). Блокирующий вызов."""
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = resp.read(6 * 1024 * 1024)
            if data:
                return data
        except Exception:  # noqa: BLE001  обложка не критична
            continue
    return None


# --------------------------------------------------------------------------
# Загрузка
# --------------------------------------------------------------------------

# Строки прогресса, которые yt-dlp печатает в stdout; префиксы MVP/MVPP нужны, чтобы
# отличать их от остального вывода. Имя файла стоит последним: в нём может быть «|».
_DL_TEMPLATE = ("download:MVP|%(progress.status)s|%(progress.downloaded_bytes)s|"
                "%(progress.total_bytes)s|%(progress.total_bytes_estimate)s|"
                "%(progress.speed)s|%(progress.eta)s|%(progress.fragment_index)s|"
                "%(progress.fragment_count)s|%(progress.filename)s")
_PP_TEMPLATE = "postprocess:MVPP|%(progress.postprocessor)s|%(progress.status)s"


def build_command(preset: Preset, dest_dir: str, done_file: str, url: str) -> list[str]:
    cmd = [_binary(), *_common_args(),
           "-o", os.path.join(dest_dir, "%(title)s [%(id)s].%(ext)s"),
           "--trim-filenames", "200",
           # .part-файлы остаются на диске: благодаря этому работает «пауза»
           "--continue", "--no-overwrites",
           "--retries", "5", "--fragment-retries", "5",
           "--newline", "--progress",
           "--progress-template", _DL_TEMPLATE,
           "--progress-template", _PP_TEMPLATE,
           "--print-to-file", "after_move:%(filepath)s", done_file]
    if preset.kind == "audio":
        cmd += ["-f", "bestaudio/best", "-x", "--audio-format", "mp3",
                "--audio-quality", f"{preset.bitrate}K", "--embed-metadata"]
    else:
        if preset.height:
            h = preset.height
            cmd += ["-f", f"bv*[height<={h}]+ba/b[height<={h}]/b"]
        else:
            cmd += ["-f", "bv*+ba/b"]
        # Сначала разрешение, затем предпочитаем h264+aac: они играют везде
        cmd += ["-S", "res,vcodec:h264,acodec:aac",
                "--merge-output-format", "mp4", "--embed-metadata"]
    cmd += ["--", url]
    return cmd


def remove_partial_files(paths) -> None:
    """Удаляет недокачанные файлы (.part, .ytdl, фрагменты) после отмены."""
    suffixes = (".part", ".ytdl", "-Frag", ".temp")
    for path in set(paths):
        folder, base = os.path.split(path)
        try:
            for entry in os.scandir(folder):
                tail = entry.name[len(base):]
                if (entry.is_file() and entry.name.startswith(base)
                        and (not tail or tail.startswith(suffixes))):
                    try:
                        os.remove(entry.path)
                    except OSError:
                        pass
        except OSError:
            pass


def _num(text: str) -> Optional[float]:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


class DownloadJob:
    """Одна загрузка: отдельный процесс yt-dlp и поток, который читает его вывод.

    Пауза — это остановка процесса с сохранением .part-файлов: при «Продолжить»
    создаётся новая задача, и yt-dlp докачивает файл с того же места.
    События уходят в emit(dict) из рабочего потока:
    progress / file / processing / done / paused / cancelled / error.
    """

    def __init__(self, url: str, preset: Preset, dest_dir: str,
                 emit: Callable[[dict], None]):
        self.url = url
        self.preset = preset
        self.dest_dir = dest_dir
        self._emit = emit
        self._pause = threading.Event()
        self._cancel = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen] = None
        self._seen: set[str] = set()      # файлы, которые начали качаться в этой задаче
        self._finished: set[str] = set()  # потоки (видео/аудио), докачанные до конца
        self._last_emit = 0.0

    # -- управление --------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def pause(self) -> None:
        self._pause.set()
        self._stop_process()

    def cancel(self) -> None:
        self._cancel.set()
        self._stop_process()

    def _stop_process(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    # -- рабочий поток -----------------------------------------------------
    def _run(self) -> None:
        if not ffmpeg_available():
            self._emit({"type": "error",
                        "message": "Не найден ffmpeg. Установите его: sudo apt install ffmpeg"})
            return
        try:
            os.makedirs(self.dest_dir, exist_ok=True)
        except OSError:
            self._emit({"type": "error", "message": "Не удалось создать папку для загрузки."})
            return

        fd, done_file = tempfile.mkstemp(prefix="re-saver-", suffix=".txt")
        os.close(fd)
        stderr_tail: deque = deque(maxlen=40)
        try:
            try:
                cmd = build_command(self.preset, self.dest_dir, done_file, self.url)
                self._proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                    errors="replace", bufsize=1, stdin=subprocess.DEVNULL)
            except DownloaderError as exc:
                self._emit({"type": "error", "message": str(exc)})
                return
            except OSError:
                self._emit({"type": "error", "message": "Не удалось запустить yt-dlp."})
                return

            proc = self._proc
            if self._cancel.is_set() or self._pause.is_set():  # нажали до старта процесса
                self._stop_process()

            def read_stderr() -> None:
                for line in proc.stderr:
                    stderr_tail.append(_ANSI.sub("", line.rstrip()))
            err_thread = threading.Thread(target=read_stderr, daemon=True)
            err_thread.start()

            for line in proc.stdout:
                self._handle_line(line.rstrip("\n"))
            code = proc.wait()
            err_thread.join(timeout=2)

            if self._cancel.is_set():
                self._emit({"type": "cancelled"})
            elif self._pause.is_set():
                self._emit({"type": "paused"})
            elif code == 0:
                self._emit({"type": "done", "path": self._final_path(done_file)})
            else:
                self._emit({"type": "error",
                            "message": humanize_error(Exception(_error_text(stderr_tail)))})
        finally:
            try:
                os.remove(done_file)
            except OSError:
                pass

    def _final_path(self, done_file: str) -> str:
        try:
            with open(done_file, encoding="utf-8", errors="replace") as fh:
                lines = [l.strip() for l in fh if l.strip()]
            if lines:
                return lines[-1]
        except OSError:
            pass
        return next(iter(sorted(self._finished)), "") if self._finished else ""

    def _handle_line(self, line: str) -> None:
        if line.startswith("MVP|"):
            self._on_progress(line.split("|", 9)[1:])
        elif line.startswith("MVPP|"):
            self._on_postprocess(line.split("|", 2)[1:])

    def _on_progress(self, f: list[str]) -> None:
        if len(f) < 9:
            return
        status, done_s, total_s, est_s, speed_s, eta_s, fidx_s, fcnt_s, fname = f[:9]
        # Видео обычно качается двумя потоками (картинка + звук), аудио одним
        streams = max(2 if self.preset.kind == "video" else 1, len(self._seen))

        if status == "finished":
            if fname:
                self._finished.add(fname)
            frac = min(len(self._finished) / streams, 0.99)
            self._emit({"type": "progress", "fraction": frac, "speed": None, "eta": None})
            return
        if status != "downloading":
            return

        if fname and fname not in self._seen:
            self._seen.add(fname)
            self._emit({"type": "file", "path": fname})

        now = time.monotonic()
        if now - self._last_emit < 0.2:  # не заваливаем интерфейс событиями
            return
        self._last_emit = now

        done = _num(done_s) or 0
        total = _num(total_s) or _num(est_s)
        if total:
            part = done / total
        elif _num(fcnt_s):
            part = (_num(fidx_s) or 0) / _num(fcnt_s)
        else:
            part = 0.0
        frac = min((len(self._finished) + min(part, 1.0)) / streams, 0.99)
        self._emit({"type": "progress", "fraction": frac,
                    "speed": _num(speed_s), "eta": _num(eta_s)})

    def _on_postprocess(self, f: list[str]) -> None:
        if len(f) < 2 or f[1] != "started":
            return
        name = f[0]
        if "Merge" in name:
            label = "Склейка видео и звука…"
        elif "ExtractAudio" in name:
            label = "Конвертация в MP3…"
        else:
            return
        self._emit({"type": "processing", "label": label})


def download_blocking(url: str, preset: Preset, dest_dir: str,
                      on_progress: Optional[Callable[[float, str], None]] = None,
                      cancel: Optional[threading.Event] = None):
    """Скачивает одну ссылку и ждёт конца (для CLI). Возвращает (статус, путь или ошибка).

    статус: "ok" | "cancel" | "error". on_progress(доля 0..1, текст), вызывается из
    рабочего потока. При Ctrl+C процесс останавливается, недокачанное удаляется.
    """
    finished = threading.Event()
    result: dict = {}
    partial: set[str] = set()

    def emit(ev: dict) -> None:
        kind = ev.get("type")
        if kind == "progress" and on_progress:
            parts = []
            if ev.get("speed"):
                parts.append(format_speed(ev["speed"]))
            if ev.get("eta") is not None:
                parts.append("осталось " + format_eta(ev["eta"]))
            on_progress(ev["fraction"], ", ".join(parts))
        elif kind == "processing" and on_progress:
            on_progress(0.99, ev.get("label", ""))
        elif kind == "file":
            partial.add(ev["path"])
        elif kind in ("done", "error", "cancelled", "paused"):
            result.update(ev)
            finished.set()

    job = DownloadJob(url, preset, dest_dir, emit)
    job.start()
    try:
        while not finished.wait(0.2):
            if cancel is not None and cancel.is_set():
                job.cancel()
    except BaseException:
        job.cancel()
        finished.wait(10)
        remove_partial_files(partial)
        raise

    kind = result.get("type")
    if kind == "done":
        return "ok", result.get("path", "")
    remove_partial_files(partial)
    if kind == "error":
        return "error", result.get("message", "Неизвестная ошибка")
    return "cancel", ""


# --------------------------------------------------------------------------
# Очередь загрузок (только в памяти)
# --------------------------------------------------------------------------


class State(Enum):
    WAITING = "waiting"          # ждёт свободный слот
    DOWNLOADING = "downloading"
    PROCESSING = "processing"    # склейка / конвертация
    PAUSED = "paused"            # пауза или «ещё не запускали»
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"


TERMINAL = (State.DONE, State.ERROR, State.CANCELLED)


class QueueItem:
    def __init__(self, uid: int, url: str, title: str, channel: str,
                 preset: Preset, dest_dir: str, thumbnail) -> None:
        self.uid = uid
        self.url = url              # только в памяти!
        self.title = title
        self.channel = channel
        self.preset = preset
        self.dest_dir = dest_dir
        self.thumbnail = thumbnail  # что угодно: ядро его не трогает (GUI кладёт Pixbuf)

        self.state = State.WAITING
        self.fraction = 0.0
        self.speed: Optional[float] = None
        self.eta: Optional[float] = None
        self.error = ""
        self.path = ""
        self.process_label = ""
        self.touched = False        # загрузка хоть раз стартовала
        self.stopping = ""          # '' | 'pause' | 'cancel': ждём остановки потока
        self.partial_files: set[str] = set()
        self.job: Optional[DownloadJob] = None
        self.job_alive = False


def _direct(fn: Callable, *args) -> None:
    fn(*args)


class DownloadQueue:
    """Очередь: состояния, параллельность, пауза/продолжение/отмена.

    Все методы вызываются из одного (главного) потока. События из рабочих потоков
    возвращаются в него через dispatch(fn, *args). В GUI это GLib.idle_add.
    """

    def __init__(self,
                 on_added: Callable[[QueueItem], None],
                 on_changed: Callable[[QueueItem, State], None],
                 on_removed: Callable[[QueueItem], None],
                 max_parallel: int = 2,
                 dispatch: Callable = _direct) -> None:
        self._on_added = on_added
        self._on_changed = on_changed
        self._on_removed = on_removed
        self._max_parallel = max_parallel
        self._dispatch = dispatch
        self._counter = itertools.count(1)
        self.items: list[QueueItem] = []
        self._by_id: dict[int, QueueItem] = {}

    # ---------------------------------------------------------------- добавление
    def add(self, url: str, title: str, channel: str, preset: Preset,
            dest_dir: str, thumbnail, autostart: bool) -> QueueItem:
        item = QueueItem(next(self._counter), url, title, channel, preset, dest_dir, thumbnail)
        if not autostart:
            item.state = State.PAUSED  # ждёт, пока пользователь нажмёт «Старт»
        self.items.append(item)
        self._by_id[item.uid] = item
        self._on_added(item)
        self._pump()
        return item

    # ---------------------------------------------------------------- управление
    def pause(self, item: QueueItem) -> None:
        if item.state == State.WAITING:
            self._set_state(item, State.PAUSED)
        elif item.state == State.DOWNLOADING and item.job_alive and not item.stopping:
            item.stopping = "pause"
            item.job.pause()
            self._on_changed(item, item.state)

    def resume(self, item: QueueItem) -> None:
        """Продолжить с паузы или повторить после ошибки/отмены."""
        if item.job_alive or item.state not in (State.PAUSED, State.ERROR, State.CANCELLED):
            return
        if item.state in (State.ERROR, State.CANCELLED):
            item.fraction = 0.0
            item.error = ""
        self._set_state(item, State.WAITING)
        self._pump()

    def cancel(self, item: QueueItem) -> None:
        if item.job_alive:
            if item.state == State.DOWNLOADING and item.stopping != "cancel":
                item.stopping = "cancel"
                item.job.cancel()
                self._on_changed(item, item.state)
        elif item.state in (State.WAITING, State.PAUSED):
            remove_partial_files(item.partial_files)
            item.partial_files.clear()
            item.fraction = 0.0
            self._set_state(item, State.CANCELLED)
            self._pump()

    def remove(self, item: QueueItem) -> None:
        if item.job_alive or item.state not in TERMINAL:
            return
        self.items.remove(item)
        self._by_id.pop(item.uid, None)
        self._on_removed(item)

    def clear_finished(self) -> None:
        for item in [i for i in self.items if i.state in TERMINAL]:
            self.remove(item)

    def has_active(self) -> bool:
        return any(i.job_alive or i.state == State.WAITING for i in self.items)

    def shutdown(self) -> None:
        """При выходе мягко останавливаем загрузки (файлы .part сохраняются)."""
        for item in self.items:
            if item.job_alive and item.job:
                item.job.pause()

    # ---------------------------------------------------------------- внутреннее
    def _set_state(self, item: QueueItem, new: State) -> None:
        old = item.state
        item.state = new
        self._on_changed(item, old)

    def _pump(self) -> None:
        """Запускает ожидающие загрузки, пока есть свободные слоты."""
        running = sum(1 for i in self.items if i.job_alive)
        for item in self.items:
            if running >= self._max_parallel:
                break
            if item.state == State.WAITING and not item.job_alive:
                self._launch(item)
                running += 1

    def _launch(self, item: QueueItem) -> None:
        item.touched = True
        item.stopping = ""
        item.speed = None
        item.eta = None
        item.job_alive = True
        item.job = DownloadJob(
            item.url, item.preset, item.dest_dir,
            emit=lambda ev, uid=item.uid: self._dispatch(self._on_event, uid, ev))
        self._set_state(item, State.DOWNLOADING)
        item.job.start()

    def _on_event(self, uid: int, ev: dict) -> None:
        item = self._by_id.get(uid)
        if item is None:
            return
        kind = ev.get("type")

        if kind == "progress":
            if item.state == State.DOWNLOADING:
                item.fraction = ev["fraction"]
                item.speed = ev.get("speed")
                item.eta = ev.get("eta")
                self._on_changed(item, item.state)
        elif kind == "file":
            item.partial_files.add(ev["path"])
        elif kind == "processing":
            item.process_label = ev.get("label", "")
            item.speed = item.eta = None
            self._set_state(item, State.PROCESSING)
        elif kind == "done":
            item.job_alive = False
            item.stopping = ""
            item.fraction = 1.0
            item.path = ev.get("path", "")
            item.partial_files.clear()
            self._set_state(item, State.DONE)
            self._pump()
        elif kind == "paused":
            item.job_alive = False
            item.stopping = ""
            item.speed = item.eta = None
            self._set_state(item, State.PAUSED)
            self._pump()
        elif kind == "cancelled":
            item.job_alive = False
            item.stopping = ""
            remove_partial_files(item.partial_files)
            item.partial_files.clear()
            item.fraction = 0.0
            self._set_state(item, State.CANCELLED)
            self._pump()
        elif kind == "error":
            item.job_alive = False
            item.stopping = ""
            item.error = ev.get("message", "Неизвестная ошибка")
            item.speed = item.eta = None
            self._set_state(item, State.ERROR)
            self._pump()
