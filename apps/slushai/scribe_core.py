#!/usr/bin/env python3
"""Ядро Re Scribe: аудио или видео -> текст (Whisper) -> перевод (Argos Translate).

Здесь нет ни окон, ни GTK: ядро работает и из окна, и из командной строки.

Портативный режим: если рядом лежит папка models/<модель>, берётся она,
а если папка argos-packages, языковые модели перевода берутся из неё.
"""

import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
_ARGOS_LOCAL = BASE_DIR / "argos-packages"
if _ARGOS_LOCAL.is_dir():
    os.environ.setdefault("ARGOS_TRANSLATE_PACKAGES_DIR", str(_ARGOS_LOCAL))

SAMPLE_RATE = 16000
# та же модель, что в Re Voice: берём уже скачанную, второй раз не качаем
PARAKEET = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"
PROMPT = "Привет. Это расшифровка, с нормальными запятыми и точками."

AUDIO_EXT = {".wav", ".mp3", ".m4a", ".ogg", ".opus", ".flac", ".aac", ".wma",
             ".amr", ".mp4", ".mkv", ".webm", ".mov", ".avi"}

LANGUAGES = (("ru", "Русский"), ("en", "English"), ("de", "Deutsch"), ("auto", "Определять само"))
LANG_NAMES = {"ru": "русский", "en": "English", "de": "Deutsch"}
# на какой язык переводим по умолчанию: русский -> English, English -> русский, Deutsch -> русский
TARGETS = {"ru": "en", "en": "ru", "de": "ru"}
TARGET_CHOICES = (("auto", "Авто (по записи)"), ("ru", "Русский"), ("en", "English"))
QUALITY = (
    ("parakeet", "Parakeet (тест)", "Модель из Re Voice: быстрая, язык определяет сама"),
    ("base", "Быстрое", "Работает быстро и мало грузит компьютер, но чаще ошибается (модель base)"),
    ("small", "Сбалансированное", "Золотая середина между скоростью и качеством (модель small)"),
    ("medium", "Точное", "Лучшее качество, но медленнее и сильнее грузит компьютер (модель medium)"),
)


class Cancelled(Exception):
    pass


# ---------- файлы ----------
def model_source(size):
    """Если рядом лежит папка models/<размер>, берём её (портативный режим)."""
    local = BASE_DIR / "models" / size
    return str(local) if (local / "model.bin").exists() else size


def parakeet_dir():
    for d in (BASE_DIR / "models" / PARAKEET,
              Path.home() / ".local" / "share" / "re-voice" / "models" / PARAKEET):
        if (d / "encoder.int8.onnx").exists():
            return d
    return None


def load_parakeet():
    d = parakeet_dir()
    if not d:
        raise RuntimeError("Нет модели Parakeet: один раз запусти Re Voice, она скачается")
    import sherpa_onnx
    return sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=str(d / "encoder.int8.onnx"), decoder=str(d / "decoder.int8.onnx"),
        joiner=str(d / "joiner.int8.onnx"), tokens=str(d / "tokens.txt"),
        num_threads=max(2, (os.cpu_count() or 8) // 2), sample_rate=SAMPLE_RATE,
        feature_dim=128, decoding_method="greedy_search", model_type="nemo_transducer")


def quiet_chunks(audio, window=15 * SAMPLE_RATE, block=1600):
    """Границы кусков по 12-18 с, разрез в самом тихом месте."""
    i = 0
    while len(audio) - i > window + 5 * SAMPLE_RATE:
        lo, hi = i + window - 3 * SAMPLE_RATE, i + window + 3 * SAMPLE_RATE
        n = (hi - lo) // block
        rms = (audio[lo:lo + n * block].reshape(n, block) ** 2).mean(axis=1)
        cut = lo + int(rms.argmin()) * block
        yield i, cut
        i = cut
    yield i, len(audio)


def guess_language(text):
    """Parakeet не сообщает язык, а переводу он нужен."""
    if re.search("[а-яё]", text, re.I):
        return "ru"
    if re.search(r"[äöüß]|\b(und|ich|nicht|ist|das|der|die)\b", text, re.I):
        return "de"
    return "en"


def model_cached(size):
    """Лежит ли модель на диске (рядом с программой или в кэше Hugging Face)."""
    if size == "parakeet":
        return parakeet_dir() is not None
    if (BASE_DIR / "models" / size / "model.bin").exists():
        return True
    hub = os.environ.get("HF_HUB_CACHE") or os.path.join(
        os.environ.get("HF_HOME") or os.path.expanduser("~/.cache/huggingface"), "hub")
    snaps = Path(hub) / f"models--Systran--faster-whisper-{size}" / "snapshots"
    return any(snaps.glob("*/model.bin")) if snaps.is_dir() else False


def collect_audio(paths):
    """Из списка файлов и папок оставляет только аудио и видео."""
    found = []
    for p in paths:
        pp = Path(p)
        if pp.is_dir():
            found += [str(f) for f in sorted(pp.iterdir())
                      if f.is_file() and f.suffix.lower() in AUDIO_EXT]
        elif pp.is_file() and pp.suffix.lower() in AUDIO_EXT:
            found.append(str(pp))
    return found


def ascii_safe_path(path):
    """Временная ссылка с латинским именем: русские буквы в имени иногда ломают чтение."""
    try:
        path.encode("ascii")
        return path, lambda: None
    except UnicodeEncodeError:
        pass
    tmpdir = tempfile.mkdtemp(prefix="slushai-")
    ext = Path(path).suffix.lower()
    if not ext.isascii():
        ext = ""
    link = os.path.join(tmpdir, "audio" + ext)
    path = os.path.abspath(path)  # относительный путь из ссылки в другой папке не открылся бы
    try:
        os.symlink(path, link)
    except OSError:
        shutil.copyfile(path, link)
    return link, lambda: shutil.rmtree(tmpdir, ignore_errors=True)


def load_audio(path):
    """Декодирует файл через ffmpeg в массив 16 кГц.
    Если ffmpeg нет, отдаём путь как есть, и файл прочитает сам Whisper."""
    ff = shutil.which("ffmpeg")
    if not ff:
        return path
    import numpy as np
    r = subprocess.run(
        [ff, "-nostdin", "-v", "error", "-i", path, "-vn", "-map", "0:a:0",
         "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"],
        capture_output=True)
    if r.returncode != 0 or not r.stdout:
        msg = r.stderr.decode("utf-8", "replace").strip()[-300:]
        raise RuntimeError("ffmpeg не смог прочитать файл. " + msg)
    return np.frombuffer(r.stdout, dtype=np.float32).copy()


# ---------- расшифровка ----------
class Engine:
    """Держит загруженную модель Whisper: второй файл расшифровывается без ожидания."""

    def __init__(self):
        self._model = None
        self._size = None
        self._lock = threading.Lock()

    def model(self, size):
        with self._lock:
            if size == "parakeet":
                if self._model is None or self._size != size:
                    self._model, self._size = load_parakeet(), size
            elif self._model is None or self._size != size:
                from faster_whisper import WhisperModel
                self._model = WhisperModel(model_source(size), device="cpu", compute_type="int8")
                self._size = size
            return self._model

    def transcribe(self, path, lang="ru", size="small", lines=False,
                   on_progress=None, cancelled=None):
        """Возвращает (текст, определённый язык).
        on_progress(доля, новый_кусок_текста) вызывается после каждой фразы."""
        on_progress = on_progress or (lambda frac, piece: None)
        cancelled = cancelled or (lambda: False)
        model = self.model(size)
        safe, cleanup = ascii_safe_path(path)
        try:
            audio = load_audio(safe)
            if size == "parakeet":
                return self._parakeet(model, audio, lang, lines, on_progress, cancelled)
            lang_arg = None if lang == "auto" else lang
            segments, info = model.transcribe(
                audio, language=lang_arg, vad_filter=True, beam_size=5,
                initial_prompt=PROMPT if lang_arg == "ru" else None)
            total = max(float(info.duration or 0), 0.1)
            sep = "\n" if lines else " "
            parts = []
            for seg in segments:
                if cancelled():
                    raise Cancelled()
                t = seg.text.strip()
                if t:
                    parts.append(t)
                on_progress(min(seg.end / total, 1.0), t)
            detected = getattr(info, "language", "") or lang_arg or ""
            return sep.join(parts), detected
        finally:
            cleanup()


    def _parakeet(self, model, audio, lang, lines, on_progress, cancelled):
        if isinstance(audio, str):
            raise RuntimeError("для Parakeet нужен ffmpeg")
        parts = []
        for start, end in quiet_chunks(audio):
            if cancelled():
                raise Cancelled()
            stream = model.create_stream()
            stream.accept_waveform(SAMPLE_RATE, audio[start:end])
            model.decode_stream(stream)
            t = stream.result.text.strip()
            if t and lines:
                t = re.sub(r"(?<=[.!?…]) +", "\n", t)
            if t:
                parts.append(t)
            on_progress(end / max(len(audio), 1), t)
        text = ("\n" if lines else " ").join(parts)
        return text, guess_language(text) if lang == "auto" else lang


# ---------- перевод ----------
def target_for(src, pick="auto"):
    """На какой язык переводить: (код, "") или (None, причина)."""
    if src not in TARGETS:
        return None, "Перевод есть для русского, английского и немецкого"
    dst = TARGETS[src] if pick == "auto" else pick
    if dst == src:
        return None, "Запись уже на этом языке. Выбери другой язык в «Перевести на»"
    return dst, ""


def chunk_text(line, limit=1200):
    """Режет длинную строку на куски по предложениям, чтобы перевод шёл по частям."""
    sentences = re.split(r"(?<=[.!?…])\s+", line)
    chunks, cur = [], ""
    for s in sentences:
        if cur and len(cur) + len(s) + 1 > limit:
            chunks.append(cur)
            cur = s
        else:
            cur = (cur + " " + s).strip()
    if cur:
        chunks.append(cur)
    return chunks


class Pivot:
    """Перевод через английский: например немецкий -> английский -> русский."""

    def __init__(self, first, second):
        self.first = first
        self.second = second

    def translate(self, text):
        return self.second.translate(self.first.translate(text))


def translate(text, src, dst, on_progress=None, on_status=None):
    """Переводит текст офлайн через Argos Translate.
    Нужные языковые модели при первом разе скачивает (нужен интернет)."""
    on_progress = on_progress or (lambda frac: None)
    on_status = on_status or (lambda msg: None)
    import argostranslate.package as apkg
    import argostranslate.translate as atr

    def lang(code):
        return next((x for x in atr.get_installed_languages() if x.code == code), None)

    def direct(a, b):
        la, lb = lang(a), lang(b)
        return la.get_translation(lb) if la and lb else None

    def find():
        tr = direct(src, dst)
        if tr is not None:
            return tr
        t1, t2 = direct(src, "en"), direct("en", dst)
        return Pivot(t1, t2) if t1 and t2 else None

    tr = find()
    if tr is None:
        on_status("Скачиваю языковые модели для перевода (один раз, нужен интернет)…")
        apkg.update_package_index()
        avail = apkg.get_available_packages()

        def get(a, b):
            pkg = next((x for x in avail if x.from_code == a and x.to_code == b), None)
            if pkg is None:
                raise RuntimeError(f"Не нашёл языковую модель {a} → {b}")
            apkg.install_from_path(pkg.download())

        if any(x.from_code == src and x.to_code == dst for x in avail):
            get(src, dst)
        else:
            # прямой модели нет, идём через английский
            if direct(src, "en") is None:
                get(src, "en")
            if direct("en", dst) is None:
                get("en", dst)
        tr = find()
        if tr is None:
            raise RuntimeError("Модели скачались, но перевод не собрался")

    lines = text.split("\n")
    total = sum(len(chunk_text(x)) for x in lines if x.strip()) or 1
    done = 0
    out = []
    for line in lines:
        if not line.strip():
            out.append("")
            continue
        parts = []
        for ch in chunk_text(line):
            parts.append(tr.translate(ch))
            done += 1
            on_progress(done / total)
        out.append(" ".join(parts))
    return "\n".join(out)
