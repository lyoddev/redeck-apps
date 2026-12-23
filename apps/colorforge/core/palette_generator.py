"""Генерация цветовых комбинаций для каналов."""
from __future__ import annotations

import colorsys
import itertools
import random

from .colorutils import delta_e, hex_to_rgb, rgb_to_hex

SCHEMES = [
    ("random", "Полностью случайные"),
    ("harmonic", "Гармоничные сочетания"),
    ("complementary", "Комплементарные"),
    ("analogous", "Аналогичные"),
    ("pastel", "Пастельная палитра"),
    ("neon", "Неоновые"),
    ("dark", "Тёмные палитры"),
    ("shades", "Оттенки основного цвета"),
]


def _hsv(h, s, v):
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, max(0, min(1, s)), max(0, min(1, v)))
    return rgb_to_hex((r * 255, g * 255, b * 255))


def _base_hue(rng, base):
    if base:
        r, g, b = (c / 255 for c in hex_to_rgb(base))
        return colorsys.rgb_to_hsv(r, g, b)
    return rng.random(), rng.uniform(0.5, 1), rng.uniform(0.6, 1)


def make_colors(scheme: str, n: int, rng: random.Random, base: str | None = None) -> list[str]:
    """n цветов по выбранному алгоритму (порядок случайный)."""
    h0, s0, v0 = _base_hue(rng, base)
    cols = []
    if scheme == "random":
        cols = [rgb_to_hex((rng.randrange(256), rng.randrange(256), rng.randrange(256))) for _ in range(n)]
    elif scheme == "harmonic":
        offs = rng.choice([[0, 1 / 3, 2 / 3], [0, 0.25, 0.5, 0.75], [0, 0.42, 0.58], [0, 1 / 6, 0.5]])
        for i in range(n):
            cols.append(_hsv(h0 + offs[i % len(offs)], rng.uniform(0.45, 0.9), rng.uniform(0.45, 1)))
    elif scheme == "complementary":
        for i in range(n):
            cols.append(_hsv(h0 + (0.5 if i % 2 else 0.0), rng.uniform(0.4, 0.95), rng.uniform(0.35, 1)))
    elif scheme == "analogous":
        for i in range(n):
            cols.append(_hsv(h0 + rng.uniform(-0.09, 0.09), rng.uniform(0.4, 0.95), rng.uniform(0.35, 1)))
    elif scheme == "pastel":
        for _ in range(n):
            cols.append(_hsv(rng.random() if not base else h0 + rng.uniform(-.1, .1), rng.uniform(0.2, 0.45), rng.uniform(0.9, 1)))
    elif scheme == "neon":
        for _ in range(n):
            cols.append(_hsv(rng.random() if not base else h0 + rng.uniform(-.15, .15), rng.uniform(0.85, 1), 1.0))
    elif scheme == "dark":
        for _ in range(n):
            cols.append(_hsv(rng.random() if not base else h0 + rng.uniform(-.1, .1), rng.uniform(0.3, 0.85), rng.uniform(0.1, 0.4)))
    elif scheme == "shades":
        for _ in range(n):
            cols.append(_hsv(h0 + rng.uniform(-0.02, 0.02), rng.uniform(0.15, 1), rng.uniform(0.15, 1)))
    else:
        raise ValueError(scheme)
    rng.shuffle(cols)
    return cols


def generate_random(channel_ids: list[int], count: int, scheme: str = "random", base: str | None = None,
                    seed: int | None = None, min_delta: float = 14.0, unique: bool = True) -> list[dict[int, str]]:
    """count палитр {channel_id: '#rrggbb'}. Следит, чтобы каналы внутри варианта не сливались."""
    rng = random.Random(seed)
    out, seen = [], set()
    attempts = 0
    while len(out) < count and attempts < count * 40 + 200:
        attempts += 1
        cols = make_colors(scheme, len(channel_ids), rng, base)
        ok = all(delta_e(hex_to_rgb(a), hex_to_rgb(b)) >= min_delta for a, b in itertools.combinations(cols, 2)) \
            if min_delta > 0 else True
        if not ok and attempts < count * 30:
            continue
        key = tuple(cols)
        if unique and key in seen:
            continue
        seen.add(key)
        out.append(dict(zip(channel_ids, cols)))
    return out


def combos_count(palettes: dict[int, list[str]]) -> int:
    n = 1
    for v in palettes.values():
        n *= max(1, len(v))
    return n


def generate_from_palettes(palettes: dict[int, list[str]], limit: int, seed: int | None = None) -> list[dict[int, str]]:
    """Комбинации из заданных палитр. Если их больше limit — случайная выборка без повторов."""
    ids = [cid for cid, v in palettes.items() if v]
    if not ids:
        return []
    lists = [palettes[c] for c in ids]
    total = 1
    for l in lists:
        total *= len(l)
    if total <= limit:
        return [dict(zip(ids, combo)) for combo in itertools.product(*lists)]
    rng = random.Random(seed)
    picks = rng.sample(range(total), limit)
    out = []
    for p in picks:
        combo = []
        for l in reversed(lists):
            p, r = divmod(p, len(l))
            combo.append(l[r])
        out.append(dict(zip(ids, reversed(combo))))
    return out
