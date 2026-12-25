"""Ядро Re Voice: настройки, запись с микрофона, нарезка по паузам, распознавание,
вставка текста, автозапуск. Без GTK, годится и для командной строки.

Распознаёт Parakeet TDT v3 через sherpa-onnx: сам понимает русский, английский,
немецкий и ещё 22 языка, сам ставит заглавные буквы и знаки препинания. В отличие
от Whisper, время считается по длине звука, поэтому пока ты говоришь, программа
режет речь по паузам и считает куски в фоне, а после отпускания клавиши остаётся
посчитать только последний короткий кусок.
"""

import json
import os
import queue
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np

APP_ID = "io.redeck.ReVoice"   # он же DESKTOP_ID и WMCLASS в app.conf, и имя иконки
CMD_NAME = "re-voice"            # ID в app.conf: команда в ~/.local/bin
SR = 16000
BLOCK = 1600                   # один «кирпичик» звука = 0.1 с
MIN_SECONDS = 0.4              # короче этого считаем случайным нажатием

# Нарезка во время записи. Цена пропорциональна длине звука, так что хвост после
# отпускания короткий, если куски не длиннее нескольких секунд.
PAUSE_BLOCKS = 7               # пауза 0.7 с: тут можно резать
MIN_SPEECH_BLOCKS = 60         # режем по паузе, когда в куске уже не меньше 6 с речи
MAX_SEG_BLOCKS = 150           # совсем без пауз режем принудительно на 15 с
PAD_BLOCKS = 3                 # оставляем 0.3 с тишины после слова, чтобы не обрезать конец

MODEL_NAME = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"
MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
             + MODEL_NAME + ".tar.bz2")

HOME = Path.home()
CONFIG_PATH = HOME / ".config" / "re-voice" / "config.json"
DATA_DIR = HOME / ".local" / "share" / "re-voice"
MODELS_DIR = DATA_DIR / "models"
TIMINGS_PATH = DATA_DIR / "timings.log"
CACHE_DIR = HOME / ".cache" / "re-voice"
AUTOSTART_FILE = HOME / ".config" / "autostart" / f"{APP_ID}.desktop"
BASE_DIR = Path(__file__).resolve().parent

# следы прежней версии (на Qt), которые чистим при первом запуске
OLD_CONFIG = HOME / ".config" / "govori" / "config.json"
OLD_AUTOSTART = HOME / ".config" / "autostart" / "govori.desktop"
OLD_FILES = (
    HOME / ".local" / "share" / "applications" / "govori.desktop",
    OLD_AUTOSTART,
    HOME / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "govori.svg",
    HOME / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "govori-tray.svg",
)

DEFAULTS = {
    "hotkey": "Key.ctrl_r",
    "terminal_paste": "ctrl+shift+v",
    "restore_clipboard": True,
    "autostart": False,
    "cpu_threads": 0,       # 0 = подобрать само
}

TERMINALS = ("terminal", "kitty", "alacritty", "konsole", "xterm", "tilix",
             "terminator", "wezterm", "foot", "ptyxis", "cosmic-term")


# ---------- настройки ----------
def load_config():
    """Читает настройки. При первом запуске подхватывает старые и убирает старые ярлыки."""
    first = not CONFIG_PATH.exists()
    cfg = dict(DEFAULTS)
    try:
        data = json.loads((OLD_CONFIG if first else CONFIG_PATH).read_text(encoding="utf-8"))
        cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
    except Exception:
        pass
    if first:
        if OLD_AUTOSTART.exists():
            cfg["autostart"] = True
        for f in OLD_FILES:
            try:
                f.unlink()
            except OSError:
                pass
    return cfg


def save_config(cfg):
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        print("Не удалось сохранить настройки:", exc, file=sys.stderr)


# ---------- автозапуск (как в Re Clip) ----------
def launch_command():
    exe = HOME / ".local" / "bin" / CMD_NAME
    if exe.exists():
        return str(exe)
    return f'"{sys.executable}" "{BASE_DIR / "re_voice.py"}"'


def autostart_enabled():
    try:
        lines = AUTOSTART_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    off = {"X-GNOME-Autostart-enabled=false", "Hidden=true"}
    return not any(line.strip() in off for line in lines)


def set_autostart(on):
    if not on:
        try:
            AUTOSTART_FILE.unlink()
        except FileNotFoundError:
            pass
        return
    AUTOSTART_FILE.parent.mkdir(parents=True, exist_ok=True)
    AUTOSTART_FILE.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Re Voice\n"
        f"Exec={launch_command()} --background\n"
        f"Icon={APP_ID}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n",
        encoding="utf-8")


# ---------- модель ----------
def model_dir():
    """Папка с моделью: рядом с программой (портативный режим) или в данных программы."""
    for d in (BASE_DIR / "models" / MODEL_NAME, MODELS_DIR / MODEL_NAME):
        if (d / "encoder.int8.onnx").exists():
            return d
    return None


def _safe_extract(archive, dest):
    dest = Path(dest).resolve()
    with tarfile.open(archive, "r:bz2") as t:
        for m in t.getmembers():
            target = (dest / m.name).resolve()
            if dest not in target.parents and target != dest:
                raise RuntimeError("в архиве модели подозрительный путь: " + m.name)
            if m.issym() or m.islnk() or m.isdev():
                raise RuntimeError("в архиве модели неожиданный тип файла: " + m.name)
        t.extractall(dest)


def download_model(progress=None):
    """Скачивает модель (около 0.5 ГБ). progress(процент) вызывается по ходу."""
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = MODELS_DIR / (MODEL_NAME + ".tar.bz2.part")
    try:
        with urllib.request.urlopen(MODEL_URL, timeout=30) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
                done += len(b)
                if progress and total:
                    progress(done * 100 // total)
        _safe_extract(tmp, MODELS_DIR)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    d = MODELS_DIR / MODEL_NAME
    if not (d / "encoder.int8.onnx").exists():
        raise RuntimeError("в скачанном архиве нет файлов модели")
    return d


class Engine:
    """Распознаватель. Один на программу; куски считаются по очереди."""

    def __init__(self, threads=0):
        self.threads = int(threads or 0) or max(2, (os.cpu_count() or 8) // 2)
        self.lock = threading.Lock()
        self.rec = None
        self.fixed_cost = None

    def load(self, progress=None):
        d = model_dir() or download_model(progress)
        import sherpa_onnx
        self.rec = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(d / "encoder.int8.onnx"), decoder=str(d / "decoder.int8.onnx"),
            joiner=str(d / "joiner.int8.onnx"), tokens=str(d / "tokens.txt"),
            num_threads=self.threads, sample_rate=SR, feature_dim=128,
            decoding_method="greedy_search", model_type="nemo_transducer")
        silence = np.zeros(SR, dtype="float32")
        self.transcribe(silence)            # прогрев: первый вызов всегда медленнее
        t = time.time()
        self.transcribe(silence)
        self.fixed_cost = time.time() - t

    def transcribe(self, audio):
        with self.lock:
            s = self.rec.create_stream()
            s.accept_waveform(SR, audio)
            self.rec.decode_stream(s)
            return s.result.text.strip()


def join_parts(parts):
    return " ".join(p.strip() for p in parts if p and p.strip())


# ---------- запись ----------
class Recorder:
    """Пишет микрофон в один растущий буфер. Его же читает Dictation, пока ты говоришь."""

    def __init__(self):
        self.lock = threading.Lock()
        self.buf = np.zeros(SR * 120, dtype="float32")
        self.n = 0
        self.stream = None

    def start(self):
        import sounddevice as sd
        with self.lock:
            self.n = 0
        self.stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32",
                                     blocksize=BLOCK, callback=self._cb)
        self.stream.start()

    def _cb(self, indata, frames, t, status):
        x = indata[:, 0]
        with self.lock:
            end = self.n + len(x)
            if end > len(self.buf):
                extra = np.zeros(max(len(self.buf), len(x)), dtype="float32")
                self.buf = np.concatenate([self.buf, extra])
            self.buf[self.n:end] = x
            self.n = end

    def stop(self):
        s, self.stream = self.stream, None
        if s:
            s.stop()
            s.close()
        return self.length()

    def length(self):
        with self.lock:
            return self.n

    def get(self, a, b):
        with self.lock:
            return self.buf[a:min(b, self.n)].copy()


def speech_threshold(levels):
    """Порог громкости, выше которого считаем, что человек говорит."""
    if not len(levels):
        return 0.01
    floor = float(np.percentile(levels, 10))
    # потолок нужен, чтобы при сплошной речи порог не уехал выше самой речи
    return min(max(0.006, floor * 3.0), 0.015)


class Dictation:
    """Одна диктовка. Пока ты говоришь, режет речь на куски по паузам и сразу
    распознаёт их в фоне. Когда отпустил клавишу, остаётся распознать только хвост."""

    def __init__(self, rec, engine, on_text, on_error):
        self.rec = rec
        self.engine = engine
        self.on_text = on_text
        self.on_error = on_error
        self.cursor = 0          # с какого сэмпла начинается ещё не отданный кусок
        self.levels = []         # громкость по кирпичикам по 0.1 с
        self.q = queue.Queue()
        self.parts = []
        self.error = None
        self.total = 0
        self.ended = threading.Event()
        self.cancelled = False
        self.t_release = 0.0
        self.chunks = []         # замеры: (длина куска, сколько считался, начат после отпускания)

    def start(self):
        threading.Thread(target=self._cutter, daemon=True).start()
        threading.Thread(target=self._worker, daemon=True).start()

    def finish(self):
        self.t_release = time.time()
        self.total = self.rec.length()
        self.ended.set()

    def cancel(self):
        self.cancelled = True
        self.ended.set()

    # --- нарезка (пока идёт запись) ---
    def _cutter(self):
        try:
            while not self.ended.wait(0.1):
                self._update_levels(self.rec.length())
                self._maybe_cut()
            if not self.cancelled:
                self._update_levels(self.total)
                self._flush_tail()
        except Exception as e:
            self.error = str(e)
        finally:
            self.q.put(None)

    def _update_levels(self, n):
        done = len(self.levels)
        nb = n // BLOCK
        if nb > done:
            a = self.rec.get(done * BLOCK, nb * BLOCK)
            blocks = a[: (nb - done) * BLOCK].reshape(-1, BLOCK)
            self.levels.extend(np.sqrt((blocks ** 2).mean(axis=1)).tolist())

    def _commit(self, end_block):
        audio = self.rec.get(self.cursor, end_block * BLOCK)
        self.cursor = end_block * BLOCK
        self.q.put(audio)

    def _maybe_cut(self):
        lv = self.levels
        n = len(lv)
        start = self.cursor // BLOCK
        if n - start < 2:
            return
        thr = speech_threshold(lv)
        seg = np.asarray(lv[start:])
        loud = np.nonzero(seg > thr)[0]
        if len(loud) == 0:
            if len(seg) > 30:        # 3 с тишины подряд: выкидываем, оставив 0.5 с запаса
                self.cursor = (n - 5) * BLOCK
            return
        first, last = int(loud[0]), int(loud[-1])
        quiet_tail = len(seg) - 1 - last
        if quiet_tail >= PAUSE_BLOCKS and last - first + 1 >= MIN_SPEECH_BLOCKS:
            self._commit(start + min(len(seg), last + 1 + PAD_BLOCKS))
        elif len(seg) >= MAX_SEG_BLOCKS:
            # пауз нет: режем в самом тихом месте последних 4 секунд
            lo = max(len(seg) - 40, 10)
            sm = [seg[i:i + 3].mean() for i in range(lo, len(seg) - 3)]
            self._commit(start + lo + int(np.argmin(sm)) + 2)

    def _flush_tail(self):
        audio = self.rec.get(self.cursor, self.total)
        if len(audio) < SR * 0.25:
            return
        pad = (-len(audio)) % BLOCK
        blocks = np.pad(audio, (0, pad)).reshape(-1, BLOCK)
        if float(np.sqrt((blocks ** 2).mean(axis=1)).max()) < 0.004:
            return                   # там одна тишина
        self.q.put(audio)

    # --- распознавание (отдельный поток, куски по очереди) ---
    def _worker(self):
        while True:
            audio = self.q.get()
            if audio is None:
                break
            if self.cancelled or self.error:
                continue
            try:
                t = time.time()
                text = self.engine.transcribe(audio)
                took = time.time() - t
                dur = len(audio) / SR
                self.chunks.append((dur, took, bool(self.t_release) and t >= self.t_release))
                print(f"[re-voice] кусок {dur:.1f} с распознан за {took:.2f} с", file=sys.stderr)
                if text:
                    self.parts.append(text)
            except Exception as e:
                self.error = str(e)
        if self.cancelled:
            return
        if self.error:
            self.on_error(self.error)
        else:
            if self.t_release:
                print(f"[re-voice] после отпускания клавиши ждали "
                      f"{time.time() - self.t_release:.2f} с", file=sys.stderr)
            self.on_text(join_parts(self.parts), self.stats())

    def stats(self):
        return {"speech": self.total / SR, "chunks": list(self.chunks),
                "t_release": self.t_release, "t_ready": time.time()}


# ---------- файлы (для командной строки) ----------
def decode_audio(path):
    """Любой аудио- или видеофайл (или "-" для стандартного ввода) в моно 16 кГц."""
    if path == "-":
        cmd = ["ffmpeg", "-v", "error", "-i", "pipe:0", "-vn", "-ac", "1", "-ar", str(SR),
               "-f", "f32le", "pipe:1"]
        r = subprocess.run(cmd, input=sys.stdin.buffer.read(), capture_output=True)
    else:
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-vn", "-ac", "1",
               "-ar", str(SR), "-f", "f32le", "pipe:1"]
        r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode(errors="replace").strip() or "ffmpeg не смог прочитать файл")
    return np.frombuffer(r.stdout, dtype="float32")


def transcribe_long(audio, engine, window=15 * SR):
    """Длинный звук режет в самых тихих местах около каждых 15 с и склеивает текст."""
    parts, i = [], 0
    while len(audio) - i > window + 5 * SR:
        lo, hi = i + window - 3 * SR, i + window + 3 * SR
        seg = audio[lo:hi]
        n = len(seg) // BLOCK
        rms = np.sqrt((seg[: n * BLOCK].reshape(n, BLOCK) ** 2).mean(axis=1))
        cut = lo + int(np.argmin(rms)) * BLOCK
        parts.append(engine.transcribe(audio[i:cut]))
        i = cut
    parts.append(engine.transcribe(audio[i:]))
    return join_parts(parts)


# ---------- вставка текста (X11) ----------
def paste_text(text, terminal_combo, restore):
    old = None
    try:
        if restore:
            try:
                r = subprocess.run(["xclip", "-selection", "clipboard", "-o"],
                                   capture_output=True, timeout=2)
                if r.returncode == 0 and r.stdout:
                    old = r.stdout
            except subprocess.TimeoutExpired:
                pass

        p = subprocess.Popen(["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        p.stdin.write(text.encode())
        p.stdin.close()
        time.sleep(0.08)

        cls = ""
        try:
            cls = subprocess.run(["xdotool", "getactivewindow", "getwindowclassname"],
                                 capture_output=True, text=True, timeout=2).stdout.lower()
        except subprocess.TimeoutExpired:
            pass
        combo = terminal_combo if any(t in cls for t in TERMINALS) else "ctrl+v"
        subprocess.run(["xdotool", "key", "--clearmodifiers", combo])
    except FileNotFoundError as e:
        raise RuntimeError("не хватает программы для вставки: %s (нужны xclip и xdotool)" % e.filename)

    if old is not None:
        # прежний буфер возвращаем чуть позже и в фоне, чтобы не задерживать программу
        threading.Timer(0.35, _restore_clipboard, args=(old,)).start()


def _restore_clipboard(old):
    try:
        q = subprocess.Popen(["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        q.stdin.write(old)
        q.stdin.close()
    except Exception:
        pass


# ---------- замеры скорости ----------
def append_timing(line):
    """Дописывает строку в лог замеров; лог не раздувается (последние ~100 строк)."""
    try:
        TIMINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(TIMINGS_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        if TIMINGS_PATH.stat().st_size > 60_000:
            lines = TIMINGS_PATH.read_text(encoding="utf-8").splitlines()[-100:]
            TIMINGS_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as e:
        print("Не смог записать замер:", e, file=sys.stderr)


def read_timings(n=15):
    try:
        return TIMINGS_PATH.read_text(encoding="utf-8").splitlines()[-n:]
    except OSError:
        return []


def power_info():
    """От сети или от батареи (на батарее процессор медленнее) и профиль питания."""
    parts = []
    try:
        for p in sorted(Path("/sys/class/power_supply").iterdir()):
            if (p / "type").read_text().strip() == "Mains":
                online = (p / "online").read_text().strip() == "1"
                parts.append("от сети" if online else "от батареи")
                break
    except OSError:
        pass
    try:
        r = subprocess.run(["system76-power", "profile"], capture_output=True,
                           text=True, timeout=2)
        for line in r.stdout.splitlines():
            if line.startswith("Power Profile"):
                parts.append("профиль: " + line.split(":", 1)[1].strip())
                break
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ", ".join(parts) or "не удалось узнать"
