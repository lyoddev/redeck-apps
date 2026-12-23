"""Перекраска каналов с сохранением контуров, теней и антиалиасинга."""
from __future__ import annotations

from dataclasses import asdict, dataclass

import cv2
import numpy as np

from .colorutils import adjust_color, hex_to_rgb, lab_to_rgb, rgb_to_lab
from .masks import MaskStore
from .segmentation import ID_BG, Analysis


@dataclass
class Channel:
    id: int
    name: str
    color: str = "#808080"
    orig: str = "#808080"
    enabled: bool = True
    brightness: int = 0          # -100..100
    saturation: int = 0          # -100..100
    mode: str = "shade"          # "shade" — сохранять светлоту/тени, "flat" — точная замена цвета
    strength: int = 100          # 0..100 — сколько внутренних теней сохранять (режим shade)
    keep_alpha: bool = True      # только для фона: оставить прозрачность
    extra: bool = False          # пользовательский (удаляемый) канал

    def to_dict(self):
        return asdict(self)

    @staticmethod
    def from_dict(d):
        ch = Channel(id=int(d["id"]), name=d.get("name", f"Канал {d['id']}"))
        for k, v in d.items():
            if hasattr(ch, k):
                setattr(ch, k, v)
        return ch

    def target_rgb(self):
        return adjust_color(hex_to_rgb(self.color), self.brightness, self.saturation)


def default_channels(orig_colors: dict[int, str] | None = None) -> list[Channel]:
    names = [(0, "Фон (Background)"), (1, "Капюшон (Hood)"), (2, "Боковая часть (Side)"),
             (3, "Лицо (Face)"), (4, "Дополнительный (Extra)")]
    out = []
    for cid, name in names:
        c = (orig_colors or {}).get(cid, "#808080")
        out.append(Channel(id=cid, name=name, color=c, orig=c))
    return out


class Colorizer:
    def __init__(self, an: Analysis, store: MaskStore):
        self.an = an
        self.store = store
        self._ver = -1
        self._groups: dict[int, dict] = {}
        self._owner_full = None

    # ------------------------------------------------------------ подготовка
    def prepare(self):
        if self._ver == self.store.version:
            return
        an = self.an
        own = self.store.owner.ravel()
        ed = an.editable.ravel()
        if an.nn is None:
            of = np.where(ed, own, -1).astype(np.int16)
        else:
            of = np.where(ed, own, own[an.nn]).astype(np.int16)
        self._owner_full = of.reshape(an.h, an.w)
        rgb = an.rgb.reshape(-1, 3)
        f = an.f.reshape(-1, 3)
        a = an.a.ravel()
        groups = {}
        for cid in np.unique(of):
            if cid < 0:
                continue
            idx = np.flatnonzero(of == cid)
            F = f[idx]
            Lf = rgb_to_lab(F)[:, 0]
            core_sel = an.core.ravel()[idx]
            Lref = float(Lf[core_sel].mean()) if core_sel.any() else float(Lf.mean())
            groups[int(cid)] = {
                "idx": idx, "F": F.astype(np.float32), "P": rgb[idx].astype(np.float32),
                "A": a[idx], "dL": (Lf - Lref).astype(np.float32), "Lf": Lf,
                "flat_like": bool(np.abs(Lf - Lref).max() < 0.5),
            }
        self._groups = groups
        self._ver = self.store.version

    def owner_full(self) -> np.ndarray:
        self.prepare()
        return self._owner_full

    def original_color(self, cid: int) -> str | None:
        """Средний исходный цвет канала (по ядровым пикселям)."""
        sel = (self.store.owner == cid) & self.an.core
        if not sel.any():
            return None
        m = self.an.rgb[sel].reshape(-1, 3).mean(axis=0)
        return "#%02x%02x%02x" % tuple(int(round(v)) for v in m)

    def pixel_count(self, cid: int) -> int:
        return int((self.store.owner == cid).sum())

    # ------------------------------------------------------------ рендер
    def render(self, channels: list[Channel]) -> np.ndarray:
        """Возвращает RGBA uint8 того же размера, что и исходное изображение."""
        self.prepare()
        an = self.an
        out = an.rgba.copy()
        out_flat = out.reshape(-1, 4)
        bg = None
        for ch in channels:
            if ch.id == ID_BG:
                bg = ch
            g = self._groups.get(ch.id)
            if g is None or not ch.enabled:
                continue
            target = np.array(ch.target_rgb(), np.float32)
            if ch.mode == "flat" or g["flat_like"]:
                Fn = np.broadcast_to(target, g["F"].shape)
            else:
                tl = rgb_to_lab(target.astype(np.uint8))
                s = ch.strength / 100.0
                Ln = np.clip(tl[0] + g["dL"] * s, 0, 100)
                lab = np.stack([Ln, np.full_like(Ln, tl[1]), np.full_like(Ln, tl[2])], axis=1)
                Fn = lab_to_rgb(lab)
                exact = np.abs(g["dL"] * s) < 0.05
                if exact.any():
                    Fn[exact] = target
            res = g["P"] + (1.0 - g["A"])[:, None] * (Fn - g["F"])
            out_flat[g["idx"], :3] = np.clip(np.rint(res), 0, 255).astype(np.uint8)

        # Прозрачный фон -> заливка цветом (композит работает и для сглаженных краёв)
        if bg is not None and bg.enabled and an.has_transparency and not bg.keep_alpha:
            col = np.array(bg.target_rgb(), np.float32)
            al = out[..., 3:4].astype(np.float32) / 255.0
            rgbf = out[..., :3].astype(np.float32) * al + col * (1.0 - al)
            out[..., :3] = np.clip(np.rint(rgbf), 0, 255).astype(np.uint8)
            out[..., 3] = 255
        return out

    # ------------------------------------------------------------ оверлеи
    def mask_overlay(self, channels: list[Channel], show_outline=False, alpha=120, quick=False, show_masks=True) -> np.ndarray:
        """quick=True — быстрый оверлей прямо по маске (для рисования кистью), без подготовки кэшей."""
        if not quick:
            self.prepare()
        owner_arr = self.store.owner if quick else self._owner_full
        pal = [(255, 70, 70), (70, 160, 255), (80, 220, 120), (255, 210, 60), (200, 100, 255),
               (255, 140, 40), (60, 220, 220), (255, 100, 200), (160, 160, 255)]
        ids = [c.id for c in channels]
        m = max(ids + [0]) + 2
        lut = np.zeros((m + 1, 4), np.uint8)
        for i, cid in enumerate(ids):
            r, g, b = pal[i % len(pal)]
            lut[cid + 1] = (r, g, b, alpha)
        ov = lut[np.clip(owner_arr.astype(np.int32) + 1, 0, m)]
        if not show_masks:
            ov[:] = 0
        if show_outline:
            sel = self.an.a > 0.5
            ov[sel] = (255, 0, 255, 150)
        return ov


def apply_palette(channels: list[Channel], palette: dict[int, str]) -> list[Channel]:
    """Копия списка каналов с подставленными цветами из палитры варианта."""
    out = []
    for ch in channels:
        c = Channel.from_dict(ch.to_dict())
        if c.id in palette:
            c.color = palette[c.id]
            c.enabled = True
        out.append(c)
    return out
