"""Сохранение изображений, контактный лист, JSON с настройками."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass

import numpy as np
from PIL import Image, ImageDraw


@dataclass
class ExportOptions:
    fmt: str = "png"                 # png | webp | jpeg
    folder: str = ""
    prefix: str = "variant"
    digits: int = 3
    keep_alpha: bool = True
    webp_quality: int = 90
    webp_lossless: bool = False
    jpeg_quality: int = 95
    jpeg_bg: str = "#ffffff"
    scale_pct: int = 100

    def to_dict(self):
        return asdict(self)

    @staticmethod
    def from_dict(d):
        o = ExportOptions()
        for k, v in (d or {}).items():
            if hasattr(o, k):
                setattr(o, k, v)
        return o


EXT = {"png": ".png", "webp": ".webp", "jpeg": ".jpg"}


def variant_filename(index: int, o: ExportOptions) -> str:
    return f"{o.prefix}_{index:0{o.digits}d}{EXT[o.fmt]}"


def _hex(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def save_image(rgba: np.ndarray, path: str, o: ExportOptions):
    im = Image.fromarray(rgba, "RGBA")
    if o.scale_pct != 100:
        w, h = im.size
        im = im.resize((max(1, w * o.scale_pct // 100), max(1, h * o.scale_pct // 100)),
                       Image.NEAREST if o.scale_pct > 100 else Image.LANCZOS)
    if o.fmt == "png":
        if not o.keep_alpha:
            im = _flatten(im, (255, 255, 255))
        im.save(path, "PNG", optimize=False)
    elif o.fmt == "webp":
        if not o.keep_alpha:
            im = _flatten(im, (255, 255, 255))
        im.save(path, "WEBP", quality=o.webp_quality, lossless=o.webp_lossless, method=4)
    elif o.fmt == "jpeg":
        _flatten(im, _hex(o.jpeg_bg)).save(path, "JPEG", quality=o.jpeg_quality, subsampling=0)
    else:
        raise ValueError(o.fmt)


def _flatten(im: Image.Image, bg):
    base = Image.new("RGBA", im.size, bg + (255,))
    base.alpha_composite(im)
    return base.convert("RGB")


def contact_sheet(thumbs: list[np.ndarray], numbers: list[int], cols: int = 10, cell: int = 160,
                  bg=(32, 33, 36)) -> Image.Image:
    n = len(thumbs)
    cols = max(1, min(cols, n))
    rows = (n + cols - 1) // cols
    pad, label_h = 8, 16
    W = cols * (cell + pad) + pad
    H = rows * (cell + label_h + pad) + pad
    sheet = Image.new("RGB", (W, H), bg)
    d = ImageDraw.Draw(sheet)
    for i, (t, num) in enumerate(zip(thumbs, numbers)):
        r, c = divmod(i, cols)
        x = pad + c * (cell + pad)
        y = pad + r * (cell + label_h + pad)
        im = Image.fromarray(t, "RGBA")
        im.thumbnail((cell, cell))
        tile = Image.new("RGBA", (cell, cell), (60, 60, 64, 255))
        tile.alpha_composite(im, ((cell - im.width) // 2, (cell - im.height) // 2))
        sheet.paste(tile.convert("RGB"), (x, y))
        d.text((x + 2, y + cell + 2), f"#{num:03d}", fill=(210, 210, 210))
    return sheet


def save_json(path: str, data: dict):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def load_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def ensure_dir(path: str):
    os.makedirs(path, exist_ok=True)
