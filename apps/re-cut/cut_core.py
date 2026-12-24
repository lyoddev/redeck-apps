"""Re Cut: удаление фона. Без окон и без GTK."""

import hashlib
import os
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

MODELS_DIR = Path.home() / ".local" / "share" / "re-cut" / "models"
BASE_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/"
EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
# имя: (файл, sha256, сторона входа, среднее, разброс)
MODELS = {
    "exact": ("isnet-general-use.onnx", "60920e99c45464f2ba57bee2ad08c919a52bbf852739e96947fbb4358c0d964a", 1024, (0.5, 0.5, 0.5), (1.0, 1.0, 1.0)),
    "fast": ("u2netp.onnx", "309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8", 320, (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)),
}
_sessions = {}


def model_path(name, progress=None):
    """Путь к модели; при первом запуске скачивает и проверяет её."""
    file, digest = MODELS[name][:2]
    path = MODELS_DIR / file
    if path.exists():
        return path
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    sha = hashlib.sha256()
    try:
        with urllib.request.urlopen(BASE_URL + file, timeout=30) as r, open(tmp, "wb") as f:
            total, done = int(r.headers.get("Content-Length") or 0), 0
            while block := r.read(1 << 20):
                f.write(block)
                sha.update(block)
                done += len(block)
                if progress and total:
                    progress(f"Скачиваю модель, один раз: {done * 100 // total}%")
        if sha.hexdigest() != digest:
            raise RuntimeError("модель скачалась повреждённой, попробуйте ещё раз")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def load_image(path):
    return ImageOps.exif_transpose(Image.open(path)).convert("RGBA")


def cut(img, model="exact", progress=None):
    """RGBA на входе, RGBA без фона на выходе."""
    _, _, side, mean, std = MODELS[model]
    if model not in _sessions:
        import onnxruntime
        _sessions[model] = onnxruntime.InferenceSession(
            str(model_path(model, progress)), providers=["CPUExecutionProvider"])
    session = _sessions[model]
    a = np.asarray(img.convert("RGB").resize((side, side), Image.LANCZOS), dtype=np.float32)
    a = (a / max(a.max(), 1) - mean) / std
    x = a.transpose(2, 0, 1)[None].astype(np.float32)
    m = session.run(None, {session.get_inputs()[0].name: x})[0][0, 0]
    m = (m - m.min()) / max(float(m.max() - m.min()), 1e-6)
    mask = Image.fromarray((m * 255).astype(np.uint8)).resize(img.size, Image.LANCZOS)
    alpha = np.asarray(img.getchannel("A"), np.uint16) * np.asarray(mask, np.uint16) // 255
    out = img.copy()
    out.putalpha(Image.fromarray(alpha.astype(np.uint8)))
    return out


def save(img, path, background=None):
    """background: None (прозрачно) или цвет вида #rrggbb. JPEG всегда с фоном."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in (".png", ".webp", ".jpg", ".jpeg"):
        raise ValueError("сохранять можно в .png, .webp или .jpg")
    if ext in (".jpg", ".jpeg"):
        background = background or "#ffffff"
    if background:
        img = Image.alpha_composite(Image.new("RGBA", img.size, background), img)
    if ext in (".jpg", ".jpeg"):
        img = img.convert("RGB")
    tmp = path.with_name(f".{path.stem}.part{ext}")
    img.save(tmp)
    os.replace(tmp, path)


def next_name(src, folder=None):
    """фото.jpg -> фото_без_фона.png, существующие файлы не затираются."""
    src = Path(src)
    folder = Path(folder or src.parent)
    path, n = folder / f"{src.stem}_без_фона.png", 2
    while path.exists():
        path, n = folder / f"{src.stem}_без_фона_{n}.png", n + 1
    return path


def collect(paths):
    found = []
    for p in map(Path, paths):
        if p.is_dir():
            found += sorted(f for f in p.iterdir() if f.suffix.lower() in EXT)
        else:
            found.append(p)
    return found
