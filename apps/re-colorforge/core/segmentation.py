"""Анализ изображения и автоматическая сегментация на области.

Идея (почему нет цветных ореолов):
  * «Ядро» (core) — пиксели, которые на 100% принадлежат заливке области
    (не чёрный контур и не антиалиасинг рядом с контуром).
  * Остальные пиксели (контур + сглаженные края) привязываются к ближайшему
    ядровому пикселю: от него берётся «локальный цвет заливки» f.
  * Любой пиксель p моделируется как смесь чёрного контура и заливки:
        p ≈ (1 - a) * f + a * чёрный
    Коэффициент a (прозрачность контура) считается проекцией p на f.
  * При перекраске меняется только f:  out = p + (1 - a) * (f_new - f).
    Чёрные пиксели (a = 1) не меняются вообще, а края плавно смешиваются
    с новым цветом — получается тот же антиалиасинг, что и в оригинале.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import cv2
import numpy as np

from .colorutils import rgb_to_lab

# Идентификаторы стандартных каналов
ID_BG, ID_HOOD, ID_SIDE, ID_FACE, ID_EXTRA = 0, 1, 2, 3, 4


@dataclass
class SegParams:
    color_tol: float = 8.0       # ΔE: насколько близкие цвета считаются одним
    outline_thr: int = 24        # max(R,G,B) ≤ порога → «чёрный контур»
    edge_radius: int = 2         # ширина зоны антиалиасинга у контура, px
    min_area_pct: float = 0.05   # минимальная площадь области, % картинки
    merge_tol: float = 20.0      # ΔE: мелкие пятна присоединяются к соседям
    detail_residual: int = 28    # порог «это не сглаживание, а настоящая деталь»

    def to_dict(self):
        return asdict(self)

    @staticmethod
    def from_dict(d):
        p = SegParams()
        for k, v in (d or {}).items():
            if hasattr(p, k):
                setattr(p, k, type(getattr(p, k))(v))
        return p


class Analysis:
    """Кэш всех вычислений, зависящих только от картинки и настроек сегментации."""

    def __init__(self, rgba: np.ndarray, params: SegParams):
        self.params = params
        self.rgba = np.ascontiguousarray(rgba)
        self.h, self.w = rgba.shape[:2]
        self.rgb = self.rgba[..., :3]
        self.alpha = self.rgba[..., 3]
        self.transp = self.alpha < 8
        self.has_transparency = bool(self.transp.mean() > 0.001)

        mx = self.rgb.max(axis=2)
        self.outline = (mx <= params.outline_thr) & ~self.transp

        self.core, self.nn = _compute_core(self.rgb, self.alpha, self.outline, self.transp, params)
        self.editable = self.core | self.transp

        flat = self.rgb.reshape(-1, 3)
        if self.nn is None:
            self.f = self.rgb.copy()
        else:
            self.f = flat[self.nn].reshape(self.h, self.w, 3)
        self.a = _blend_alpha(self.rgb, self.f, self.outline)

        # Lab для заливки/допуска; прозрачные — «сентинел», не совпадающий с цветами
        self.lab = rgb_to_lab(self.rgb)
        self.lab[self.transp] = (-200.0, 0.0, 0.0)


# ---------------------------------------------------------------- helpers
def nearest_index(mask: np.ndarray):
    """Для каждого пикселя — плоский индекс ближайшего True-пикселя mask."""
    if not mask.any():
        return None
    src = np.where(mask, 0, 255).astype(np.uint8)
    _, labels = cv2.distanceTransformWithLabels(
        src, cv2.DIST_L2, cv2.DIST_MASK_5, labelType=cv2.DIST_LABEL_PIXEL
    )
    labels = labels.ravel()
    zi = np.flatnonzero(mask.ravel())
    lut = np.zeros(int(labels.max()) + 1, dtype=np.int32)
    lut[labels[zi]] = zi          # метка ближайшего «нулевого» пикселя -> его индекс
    return lut[labels]


def _blend_alpha(rgb, f, outline):
    p = rgb.astype(np.float32)
    ff3 = f.astype(np.float32)
    pf = (p * ff3).sum(axis=2)
    ff = (ff3 * ff3).sum(axis=2)
    a = np.where(ff > 400.0, 1.0 - pf / np.maximum(ff, 1.0), 0.0)
    a = np.clip(a, 0.0, 1.0).astype(np.float32)
    a[outline] = 1.0
    return a


def _compute_core(rgb, alpha, outline, transp, p: SegParams):
    h, w = alpha.shape
    opaque = alpha >= 250
    k = 2 * max(1, p.edge_radius) + 1
    near_black = cv2.dilate(outline.astype(np.uint8), np.ones((k, k), np.uint8)).astype(bool)
    zone = near_black & ~outline
    core0 = opaque & ~outline & ~zone
    nn0 = nearest_index(core0)
    if nn0 is None:
        return core0, None
    f0 = rgb.reshape(-1, 3)[nn0].reshape(h, w, 3)
    a0 = _blend_alpha(rgb, f0, outline)
    model = (1.0 - a0)[..., None] * f0.astype(np.float32)
    res = np.abs(rgb.astype(np.float32) - model).max(axis=2)
    # пиксель в зоне контура, который НЕ объясняется «чёрный + заливка» — настоящая деталь
    detail = zone & opaque & (res > p.detail_residual)
    core = core0 | detail
    return core, nearest_index(core)


def cluster_colors(rgbc: np.ndarray, tol: float):
    """Жадная кластеризация цветов по ΔE (Lab). Возвращает (id на пиксель, центры Lab)."""
    q = rgbc
    packed = (q[:, 0].astype(np.int32) << 16) | (q[:, 1].astype(np.int32) << 8) | q[:, 2].astype(np.int32)
    uniq, inv, counts = np.unique(packed, return_inverse=True, return_counts=True)
    if len(uniq) > 20000:       # фото/градиенты: огрубляем, чтобы не считать вечно
        q = (rgbc & 0xF8) | 4
        packed = (q[:, 0].astype(np.int32) << 16) | (q[:, 1].astype(np.int32) << 8) | q[:, 2].astype(np.int32)
        uniq, inv, counts = np.unique(packed, return_inverse=True, return_counts=True)
    ur = np.stack([(uniq >> 16) & 255, (uniq >> 8) & 255, uniq & 255], axis=1).astype(np.uint8)
    ulab = rgb_to_lab(ur)
    order = np.argsort(-counts)
    centers = np.empty((len(uniq), 3), np.float32)
    assign = np.empty(len(uniq), np.int32)
    K = 0
    for i in order:
        if K:
            d = np.linalg.norm(centers[:K] - ulab[i], axis=1)
            j = int(d.argmin())
            if d[j] <= tol:
                assign[i] = j
                continue
        centers[K] = ulab[i]
        assign[i] = K
        K += 1
    return assign[inv.ravel()], centers[:K]


def auto_segment(an: Analysis, ids=(ID_BG, ID_HOOD, ID_SIDE, ID_FACE, ID_EXTRA)):
    """Возвращает owner (H,W int16): id канала для каждого ядрового пикселя, -1 — ничей."""
    p = an.params
    H, W = an.h, an.w
    id_bg, id_hood, id_side, id_face, id_extra = ids
    owner = np.full((H, W), -1, np.int16)
    min_area = max(12, int(p.min_area_pct / 100.0 * H * W))

    if an.has_transparency:
        owner[an.transp] = id_bg

    core_idx = np.flatnonzero(an.core)
    if core_idx.size == 0:
        return owner
    rgbc = an.rgb.reshape(-1, 3)[core_idx]
    cid, centers = cluster_colors(rgbc, p.color_tol)
    K = len(centers)
    ccount = np.bincount(cid, minlength=K)

    cmap = np.full(H * W, -1, np.int32)
    cmap[core_idx] = cid
    cmap = cmap.reshape(H, W)

    # --- связные компоненты каждого цветового кластера
    reg_map = np.full((H, W), -1, np.int32)
    regions = []   # dict(cluster, area)
    for k in np.argsort(-ccount):
        if ccount[k] < min_area:
            continue
        mask = (cmap == k).astype(np.uint8)
        n, lab, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=4)
        for c in range(1, n):
            x, y, w, h, area = stats[c]
            if area < min_area:
                continue
            rid = len(regions)
            sub = lab[y:y + h, x:x + w] == c
            reg_map[y:y + h, x:x + w][sub] = rid
            regions.append({"cluster": int(k), "area": int(area)})
    if not regions:
        return owner

    # --- касание границы изображения
    bw = 2
    strips = np.concatenate([reg_map[:bw].ravel(), reg_map[-bw:].ravel(),
                             reg_map[:, :bw].ravel(), reg_map[:, -bw:].ravel()])
    strips = strips[strips >= 0]
    border = np.bincount(strips, minlength=len(regions)) if strips.size else np.zeros(len(regions), int)

    bg_rids = set()
    if not an.has_transparency and border.max() > 0:
        main = int(border.argmax())
        main_lab = centers[regions[main]["cluster"]]
        for rid, r in enumerate(regions):
            if border[rid] > 0 and np.linalg.norm(centers[r["cluster"]] - main_lab) <= p.color_tol * 2:
                bg_rids.add(rid)

    # --- роли: группируем оставшиеся компоненты по кластеру
    groups: dict[int, list[int]] = {}
    for rid, r in enumerate(regions):
        if rid not in bg_rids:
            groups.setdefault(r["cluster"], []).append(rid)
    glist = sorted(groups.keys(), key=lambda k: centers[k][0])      # по светлоте L, тёмные первыми
    role_of_cluster = {}
    if glist:
        role_of_cluster[glist[0]] = id_hood
        rest = sorted(glist[1:], key=lambda k: -centers[k][0])      # светлые первыми
        order_roles = [id_face, id_side]
        for i, k in enumerate(rest):
            role_of_cluster[k] = order_roles[i] if i < len(order_roles) else id_extra

    lut = np.full(len(regions) + 1, -1, np.int16)   # индекс rid+1 -> channel id, 0 (rid=-1) -> -1
    for rid, r in enumerate(regions):
        if rid in bg_rids:
            lut[rid + 1] = id_bg
        else:
            lut[rid + 1] = role_of_cluster.get(r["cluster"], -1)
    core_owner = lut[reg_map + 1]
    sel = an.core & (core_owner >= 0)
    owner[sel] = core_owner[sel]

    # --- мелкие пятна: присоединяем к ближайшей области, если цвет близок
    assigned = an.core & (owner >= 0)
    todo = an.core & (owner < 0)
    if assigned.any() and todo.any():
        nn = nearest_index(assigned)
        ty, tx = np.nonzero(todo)
        src = nn[ty * W + tx]
        lab_flat = an.lab.reshape(-1, 3)
        d = np.linalg.norm(lab_flat[ty * W + tx] - lab_flat[src], axis=1)
        ok = d <= p.merge_tol
        owner[ty[ok], tx[ok]] = owner.reshape(-1)[src[ok]]
    return owner
