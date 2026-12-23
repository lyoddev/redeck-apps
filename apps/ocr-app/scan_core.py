"""Движок Re Scan: распознавание текста через Tesseract.

Здесь нет графики, поэтому модуль грузится мгновенно и годится для командной строки.
"""
import subprocess
from urllib.parse import unquote, urlparse

LANGS = "rus+eng"
IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")


class OcrError(Exception):
    """Распознавание не удалось; текст ошибки можно показывать как есть."""


def is_image(path):
    return str(path).lower().endswith(IMG_EXT)


def recognize(path, langs=LANGS):
    """Вернуть текст с картинки. При проблеме бросает OcrError."""
    try:
        r = subprocess.run(
            ["tesseract", str(path), "stdout", "-l", langs],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
    except FileNotFoundError:
        raise OcrError(
            "Tesseract не установлен (sudo apt install tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng)"
        )
    if r.returncode != 0:
        raise OcrError(r.stderr.strip() or "tesseract вернул ошибку")
    return r.stdout.strip()


def uris_to_paths(uris):
    """Из списка file:// ссылок оставить пути к картинкам."""
    paths = []
    for u in uris or []:
        p = urlparse(u)
        if p.scheme == "file":
            path = unquote(p.path)
            if is_image(path):
                paths.append(path)
    return paths
