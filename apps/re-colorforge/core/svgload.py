"""Загрузка SVG: рендерим в RGBA нужного размера (движок resvg, без системных библиотек)."""
from __future__ import annotations

import io
import re

import numpy as np
from PIL import Image


def svg_native_size(path: str) -> tuple[int, int]:
    txt = open(path, "r", encoding="utf-8", errors="ignore").read(4000)
    m = re.search(r"<svg[^>]*>", txt, re.S)
    head = m.group(0) if m else ""

    def num(name):
        mm = re.search(rf'\b{name}\s*=\s*"([\d.]+)', head)
        return float(mm.group(1)) if mm else None

    w, h = num("width"), num("height")
    if not (w and h):
        vb = re.search(r'viewBox\s*=\s*"[\d.\-]+[ ,]+[\d.\-]+[ ,]+([\d.]+)[ ,]+([\d.]+)', head)
        if vb:
            w, h = float(vb.group(1)), float(vb.group(2))
    return int(round(w or 1000)), int(round(h or 1000))


def render_svg(path: str, scale: float = 1.0) -> np.ndarray:
    import resvg_py
    w, h = svg_native_size(path)
    W, H = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    data = resvg_py.svg_to_bytes(svg_path=path, width=W, height=H)
    return np.array(Image.open(io.BytesIO(bytes(data))).convert("RGBA"))
