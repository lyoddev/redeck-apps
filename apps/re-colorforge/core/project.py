"""Проекты ColorForge (.cfproj = zip: project.json + owner.npy)."""
from __future__ import annotations

import io
import json
import os
import zipfile

import numpy as np

VERSION = 1


def save_project(path: str, *, image_path: str, channels: list[dict], owner: np.ndarray,
                 seg_params: dict, custom_palettes: dict, gen_settings: dict,
                 variants: list[dict], export_opts: dict | None = None, extra: dict | None = None):
    rel = os.path.relpath(image_path, os.path.dirname(os.path.abspath(path))) if image_path else ""
    meta = {
        "version": VERSION,
        "image_path": os.path.abspath(image_path) if image_path else "",
        "image_rel": rel,
        "image_shape": list(owner.shape),
        "channels": channels,
        "seg_params": seg_params,
        "custom_palettes": {str(k): v for k, v in custom_palettes.items()},
        "gen_settings": gen_settings,
        "variants": [{str(k): v for k, v in p.items()} for p in variants],
        "export_opts": export_opts or {},
        "extra": extra or {},
    }
    buf = io.BytesIO()
    np.save(buf, owner.astype(np.int16))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("project.json", json.dumps(meta, ensure_ascii=False, indent=2))
        z.writestr("owner.npy", buf.getvalue())


def load_project(path: str) -> dict:
    with zipfile.ZipFile(path) as z:
        meta = json.loads(z.read("project.json").decode("utf-8"))
        owner = np.load(io.BytesIO(z.read("owner.npy")))
    meta["owner"] = owner
    meta["custom_palettes"] = {int(k): v for k, v in meta.get("custom_palettes", {}).items()}
    meta["variants"] = [{int(k): v for k, v in p.items()} for p in meta.get("variants", [])]
    # путь к картинке: абсолютный, иначе относительно проекта
    ip = meta.get("image_path", "")
    if not (ip and os.path.exists(ip)):
        rel = meta.get("image_rel", "")
        cand = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(path)), rel)) if rel else ""
        if cand and os.path.exists(cand):
            meta["image_path"] = cand
    return meta
