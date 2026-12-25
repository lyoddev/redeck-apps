"""Re QR: восстановление и рисование QR. Без окон и без GTK."""

import io
import os
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import qrcode
import qrcode.image.svg
import zxingcpp
from qrcode.constants import (ERROR_CORRECT_H, ERROR_CORRECT_L,
                              ERROR_CORRECT_M, ERROR_CORRECT_Q)

# ───────────────────────────── ядро: восстановление ─────────────────────────────

QR_FORMATS = zxingcpp.BarcodeFormat.QRCode | zxingcpp.BarcodeFormat.MicroQRCode


@dataclass
class Found:
    text: str
    data: bytes
    method: str


def _zxing(img, binarizer=None):
    kw = dict(formats=QR_FORMATS, try_rotate=True, try_downscale=True, try_invert=True)
    if binarizer is not None:
        kw["binarizer"] = binarizer
    try:
        return zxingcpp.read_barcodes(img, **kw)
    except Exception:
        return []


def _opencv(img):
    """Запасной декодер от OpenCV: иногда ловит то, что zxing не смог."""
    out = []
    dets = [cv2.QRCodeDetector()]
    if hasattr(cv2, "QRCodeDetectorAruco"):
        dets.append(cv2.QRCodeDetectorAruco())
    for d in dets:
        try:
            txt, _pts, _ = d.detectAndDecode(img)
            if txt:
                out.append(txt)
        except Exception:
            pass
    return out


def _gray(img):
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img


def _pad(g, frac=0.12):
    """Тихая зона: белая рамка вокруг кода. Многие обрезанные коды без неё не читаются."""
    p = max(20, int(max(g.shape[:2]) * frac))
    return cv2.copyMakeBorder(g, p, p, p, p, cv2.BORDER_CONSTANT, value=255)


def _fit(g, target=900):
    """Приводим к удобному размеру: мелкое увеличиваем, огромное уменьшаем."""
    h, w = g.shape[:2]
    m = max(h, w)
    if m == 0:
        return g
    s = target / m
    if 0.8 < s < 1.25:
        return g
    interp = cv2.INTER_CUBIC if s > 1 else cv2.INTER_AREA
    return cv2.resize(g, None, fx=s, fy=s, interpolation=interp)


def _order_pts(pts):
    pts = pts.reshape(4, 2).astype(np.float32)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)],
                     pts[np.argmax(s)], pts[np.argmax(d)]], dtype=np.float32)


def _warp(g, quad, size=700):
    dst = np.array([[0, 0], [size - 1, 0], [size - 1, size - 1], [0, size - 1]], np.float32)
    M = cv2.getPerspectiveTransform(_order_pts(quad), dst)
    return cv2.warpPerspective(g, M, (size, size), flags=cv2.INTER_CUBIC,
                               borderMode=cv2.BORDER_REPLICATE)


def _quads(g):
    """Ищем четырёхугольник, в котором сидит код (для выпрямления перекоса)."""
    quads = []
    try:
        ok, pts = cv2.QRCodeDetector().detect(g)
        if ok and pts is not None:
            quads.append(pts.reshape(-1, 2)[:4])
    except Exception:
        pass
    try:
        small = _fit(g, 800)
        k = small.shape[1] / g.shape[1]
        blur = cv2.GaussianBlur(small, (5, 5), 0)
        _, th = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        th = cv2.morphologyEx(th, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
        cnts, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cnts = sorted(cnts, key=cv2.contourArea, reverse=True)[:3]
        for c in cnts:
            if cv2.contourArea(c) < 0.02 * small.shape[0] * small.shape[1]:
                continue
            peri = cv2.arcLength(c, True)
            ap = cv2.approxPolyDP(c, 0.03 * peri, True)
            if len(ap) == 4:
                quads.append(ap.reshape(4, 2) / k)
            else:
                box = cv2.boxPoints(cv2.minAreaRect(c))
                quads.append(box / k)
    except Exception:
        pass
    return quads


def variants(img):
    """Генератор картинок: от простых к хитрым. Останавливаемся на первой удачной."""
    g0 = _gray(img)
    yield "как есть", img
    yield "серый + белая рамка", _pad(g0)

    g = _fit(g0, 900)
    gp = _pad(g)
    yield "подогнан размер", gp

    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
    yield "контраст", _pad(clahe.apply(g))

    _, otsu = cv2.threshold(cv2.GaussianBlur(g, (3, 3), 0), 0, 255,
                            cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    yield "чёрно-белое (Оцу)", _pad(otsu)

    for bs in (31, 51, 91):
        ad = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                   cv2.THRESH_BINARY, bs | 1, 8)
        yield f"адаптивный порог {bs}", _pad(ad)

    blur = cv2.GaussianBlur(g, (0, 0), 3)
    sharp = cv2.addWeighted(g, 2.2, blur, -1.2, 0)
    yield "резкость", _pad(sharp)
    _, sh_o = cv2.threshold(sharp, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    yield "резкость + ч/б", _pad(sh_o)

    med = cv2.medianBlur(g, 5)
    _, med_o = cv2.threshold(med, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    yield "убрали шум", _pad(med_o)

    k3 = np.ones((3, 3), np.uint8)
    yield "залатали дыры", _pad(cv2.morphologyEx(otsu, cv2.MORPH_OPEN, k3))
    yield "стёрли мусор", _pad(cv2.morphologyEx(otsu, cv2.MORPH_CLOSE, k3))
    yield "жирнее", _pad(cv2.erode(otsu, k3))
    yield "тоньше", _pad(cv2.dilate(otsu, k3))

    # мелкий размер -> потом крупно: сглаживает мутный шум
    for scale in (0.5, 0.33):
        sm = cv2.resize(g, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        big = cv2.resize(sm, None, fx=1 / scale, fy=1 / scale, interpolation=cv2.INTER_CUBIC)
        _, b = cv2.threshold(big, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        yield f"сгладили (x{scale})", _pad(b)

    # выпрямление перекоса
    for qi, q in enumerate(_quads(g0)):
        try:
            w = _warp(g0, q)
        except Exception:
            continue
        yield f"выпрямили #{qi + 1}", _pad(w)
        _, wo = cv2.threshold(cv2.GaussianBlur(w, (3, 3), 0), 0, 255,
                              cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        yield f"выпрямили #{qi + 1} + ч/б", _pad(wo)
        wa = cv2.adaptiveThreshold(w, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                   cv2.THRESH_BINARY, 41, 6)
        yield f"выпрямили #{qi + 1} + порог", _pad(wa)

    # последняя надежда: разные способы бинаризации у zxing
    yield "__binarizers__", gp


def restore(img, progress=None):
    """Возвращает (список Found, картинка-победитель или None)."""
    n = 0
    for name, v in variants(img):
        n += 1
        if progress:
            progress(f"Пробую: {name}")
        if name == "__binarizers__":
            for bn in ("GlobalHistogram", "FixedThreshold", "LocalAverage"):
                b = getattr(zxingcpp.Binarizer, bn, None)
                if b is None:
                    continue
                res = _zxing(v, b)
                if res:
                    return [Found(r.text, bytes(r.bytes), f"zxing / {bn}") for r in res], v
            continue
        res = _zxing(v)
        if res:
            return [Found(r.text, bytes(r.bytes), f"{name}") for r in res], v
        for t in _opencv(v):
            return [Found(t, t.encode("utf-8"), f"{name} (OpenCV)")], v
    return [], None


def make_qr(data, border=4):
    """Рисуем чистый QR. Берём максимальную защиту, а если данных много — снижаем."""
    last = None
    for ec in (ERROR_CORRECT_H, ERROR_CORRECT_Q, ERROR_CORRECT_M, ERROR_CORRECT_L):
        try:
            qr = qrcode.QRCode(error_correction=ec, box_size=12, border=border)
            qr.add_data(data)
            qr.make(fit=True)
            return qr
        except Exception as e:  # слишком много данных для этого уровня
            last = e
    raise last


def qr_to_pil(qr):
    return qr.make_image(fill_color="black", back_color="white").convert("RGB")


def qr_to_svg_bytes(qr):
    img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue()

def load_image(path):
    data = np.fromfile(str(path), dtype=np.uint8)  # работает и с кириллицей в пути
    img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED) if data.size else None
    if img is None:
        raise ValueError("Не получилось открыть этот файл как картинку")
    if img.dtype == np.uint16:
        img = (img // 257).astype(np.uint8)
    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    if img.shape[2] == 4:  # прозрачное кладём на белое, иначе код сливается с фоном
        a = img[:, :, 3:].astype(np.float32) / 255
        return (img[:, :, :3] * a + 255 * (1 - a)).astype(np.uint8)
    return img


def save_result(path, found, qr=None):
    """Тип по расширению: .png и .svg это новый код, .txt это текст."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".txt":
        data = "\n".join(f.text for f in found).encode("utf-8")
    elif ext == ".svg":
        data = qr_to_svg_bytes(qr or make_qr(found[0].data))
    elif ext == ".png":
        buf = io.BytesIO()
        qr_to_pil(qr or make_qr(found[0].data)).save(buf, "PNG")
        data = buf.getvalue()
    else:
        raise ValueError("Нужно расширение .png, .svg или .txt")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
