"""Маски областей: владелец каждого пикселя, ручные инструменты, undo/redo."""
from __future__ import annotations

import cv2
import numpy as np

from .segmentation import Analysis


class MaskStore:
    def __init__(self, an: Analysis, owner: np.ndarray):
        self.an = an
        self.owner = owner.astype(np.int16, copy=True)
        self.version = 0
        self._undo: list = []
        self._redo: list = []
        self._snap = None
        self.limit = 60

    # ----- транзакции (для undo) -----
    def begin(self):
        self._snap = self.owner.copy()

    def end(self) -> bool:
        snap, self._snap = self._snap, None
        if snap is None:
            return False
        d = self.owner != snap
        if not d.any():
            return False
        rows = np.flatnonzero(d.any(axis=1))
        cols = np.flatnonzero(d.any(axis=0))
        y0, y1, x0, x1 = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
        self._undo.append(((y0, y1, x0, x1), snap[y0:y1, x0:x1].copy(), self.owner[y0:y1, x0:x1].copy()))
        if len(self._undo) > self.limit:
            self._undo.pop(0)
        self._redo.clear()
        return True

    def can_undo(self):
        return bool(self._undo)

    def can_redo(self):
        return bool(self._redo)

    def undo(self):
        if not self._undo:
            return False
        (y0, y1, x0, x1), old, new = self._undo.pop()
        self.owner[y0:y1, x0:x1] = old
        self._redo.append(((y0, y1, x0, x1), old, new))
        self.version += 1
        return True

    def redo(self):
        if not self._redo:
            return False
        (y0, y1, x0, x1), old, new = self._redo.pop()
        self.owner[y0:y1, x0:x1] = new
        self._undo.append(((y0, y1, x0, x1), old, new))
        self.version += 1
        return True

    def reset(self, owner):
        self.owner = owner.astype(np.int16, copy=True)
        self._undo.clear()
        self._redo.clear()
        self.version += 1

    # ----- инструменты -----
    def flood(self, x: int, y: int, cid: int, tol: float, contiguous: bool = True, remove: bool = False):
        an = self.an
        if not (0 <= x < an.w and 0 <= y < an.h) or not an.editable[y, x]:
            return False
        seed = an.lab[y, x]
        d = np.sqrt(((an.lab - seed) ** 2).sum(axis=2))
        cand = (d <= tol) & an.editable
        if contiguous:
            _, lab = cv2.connectedComponents(cand.astype(np.uint8), connectivity=4)
            if lab[y, x] == 0:
                return False
            sel = lab == lab[y, x]
        else:
            sel = cand
        self._apply(sel, cid, remove)
        return True

    def _apply(self, sel, cid, remove):
        if remove:
            sel = sel & (self.owner == cid)
            self.owner[sel] = -1
        else:
            self.owner[sel] = cid
        self.version += 1

    def brush(self, x: int, y: int, radius: int, cid: int, erase: bool = False):
        an = self.an
        r = max(1, int(radius))
        x0, x1 = max(0, x - r), min(an.w, x + r + 1)
        y0, y1 = max(0, y - r), min(an.h, y + r + 1)
        if x0 >= x1 or y0 >= y1:
            return
        yy, xx = np.ogrid[y0:y1, x0:x1]
        disc = ((xx - x) ** 2 + (yy - y) ** 2) <= r * r
        sub = self.owner[y0:y1, x0:x1]
        ed = an.editable[y0:y1, x0:x1]
        if erase:
            sub[disc & ed & (sub == cid)] = -1
        else:
            sub[disc & ed] = cid
        self.version += 1

    def brush_line(self, x0, y0, x1, y1, radius, cid, erase=False):
        dist = max(abs(x1 - x0), abs(y1 - y0))
        step = max(1, int(radius) // 3)
        n = max(1, dist // step)
        for i in range(n + 1):
            t = i / n
            self.brush(int(round(x0 + (x1 - x0) * t)), int(round(y0 + (y1 - y0) * t)), radius, cid, erase)

    def clear_channel(self, cid):
        self.owner[self.owner == cid] = -1
        self.version += 1
