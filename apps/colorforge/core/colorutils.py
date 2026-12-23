"""Мелкие цветовые утилиты: HEX/RGB, Lab, коррекция яркости/насыщенности."""
from __future__ import annotations

import colorsys

import cv2
import numpy as np


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        raise ValueError(f"Некорректный HEX: {h!r}")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def rgb_to_hex(rgb) -> str:
    r, g, b = (int(max(0, min(255, round(float(v))))) for v in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def is_valid_hex(h: str) -> bool:
    try:
        hex_to_rgb(h)
        return True
    except ValueError:
        return False


def rgb_to_lab(arr) -> np.ndarray:
    """uint8 RGB (...,3) -> float32 Lab (L 0..100). Работает и для одного цвета."""
    a = np.asarray(arr)
    shape = a.shape
    flat = (a.reshape(-1, 1, 3).astype(np.float32)) / 255.0
    lab = cv2.cvtColor(flat, cv2.COLOR_RGB2Lab)
    return lab.reshape(shape)


def lab_to_rgb(lab) -> np.ndarray:
    """float32 Lab (...,3) -> float32 RGB 0..255 (с обрезкой)."""
    a = np.asarray(lab, dtype=np.float32)
    shape = a.shape
    rgb = cv2.cvtColor(a.reshape(-1, 1, 3), cv2.COLOR_Lab2RGB)
    return np.clip(rgb.reshape(shape) * 255.0, 0, 255)


def delta_e(c1, c2) -> float:
    l1 = rgb_to_lab(np.array(c1, dtype=np.uint8))
    l2 = rgb_to_lab(np.array(c2, dtype=np.uint8))
    return float(np.linalg.norm(l1 - l2))


def adjust_color(rgb, brightness: int = 0, saturation: int = 0) -> tuple[int, int, int]:
    """brightness/saturation: -100..100 (%). Работает в HSV."""
    r, g, b = (v / 255.0 for v in rgb)
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    if brightness >= 0:
        v = v + (1.0 - v) * (brightness / 100.0)
    else:
        v = v * (1.0 + brightness / 100.0)
    if saturation >= 0:
        s = s + (1.0 - s) * (saturation / 100.0)
    else:
        s = s * (1.0 + saturation / 100.0)
    r, g, b = colorsys.hsv_to_rgb(h, max(0, min(1, s)), max(0, min(1, v)))
    return int(round(r * 255)), int(round(g * 255)), int(round(b * 255))
