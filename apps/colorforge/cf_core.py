"""Re ColorForge: общая логика без окон (поверх core/)."""
import os

import numpy as np
from PIL import Image

from core.colorizer import Channel, Colorizer, apply_palette, default_channels
from core.exporter import ExportOptions, save_image, variant_filename
from core.masks import MaskStore
from core.palette_generator import SCHEMES, generate_from_palettes, generate_random
from core.project import load_project, save_project
from core.segmentation import ID_BG, Analysis, SegParams, auto_segment
from core.svgload import render_svg


class Doc:
    def __init__(self, path, svg_scale=1.0):
        meta = load_project(path) if path.lower().endswith(".cfproj") else None
        self.meta = meta or {}
        self.project = path if meta else ""
        self.image = meta["image_path"] if meta else os.path.abspath(path)
        self.svg_scale = (self.meta.get("extra") or {}).get("svg_scale", svg_scale)
        self.seg = SegParams.from_dict(self.meta.get("seg_params")) if meta else SegParams()
        if self.image.lower().endswith(".svg"):
            rgba = render_svg(self.image, self.svg_scale)
        else:
            rgba = np.array(Image.open(self.image).convert("RGBA"))
        self.an = Analysis(rgba, self.seg)
        owner = meta["owner"] if meta else auto_segment(self.an)
        if owner.shape != self.an.core.shape:
            raise ValueError("Маски проекта не подходят к этой картинке")
        self.store = MaskStore(self.an, owner)
        self.cz = Colorizer(self.an, self.store)
        if meta:
            self.channels = [Channel.from_dict(c) for c in meta["channels"]]
        else:
            colors = {i: self.cz.original_color(i) for i in range(5)}
            self.channels = default_channels({i: c for i, c in colors.items() if c})
        self.variants = self.meta.get("variants", [])
        self.palettes = self.meta.get("custom_palettes", {})
        self.opts = ExportOptions.from_dict(self.meta.get("export_opts"))

    def paintable(self):
        return [c.id for c in self.channels
                if c.enabled and self.cz.pixel_count(c.id)
                and not (c.id == ID_BG and self.an.has_transparency and c.keep_alpha)]

    def generate(self, count, scheme, base=None):
        ids = self.paintable()
        if not ids:
            raise ValueError("Нечего красить: нет включённых каналов")
        if scheme == "palettes":
            pals = {i: self.palettes[i] for i in ids if self.palettes.get(i)}
            if not pals:
                raise ValueError("Сначала заполните палитры")
            self.variants = generate_from_palettes(pals, count)
        else:
            self.variants = generate_random(ids, count, scheme, base)

    def render(self, index=None):
        channels = self.channels
        if index is not None:
            channels = apply_palette(channels, self.variants[index])
        return self.cz.render(channels)

    def export(self, folder, fmt=None, indexes=None):
        opts = self.opts
        opts.folder, opts.fmt = folder, fmt or opts.fmt
        os.makedirs(folder, exist_ok=True)
        indexes = range(len(self.variants)) if indexes is None else indexes
        for i in indexes:
            save_image(self.render(i), os.path.join(folder, variant_filename(i + 1, opts)), opts)
        return len(indexes)

    def save(self, path):
        m = self.meta
        save_project(path, image_path=self.image, channels=[c.to_dict() for c in self.channels],
                     owner=self.store.owner, seg_params=self.seg.to_dict(),
                     custom_palettes=self.palettes,
                     gen_settings=m.get("gen_settings", {}), variants=self.variants,
                     export_opts=self.opts.to_dict(), extra={"svg_scale": self.svg_scale})
        self.project = path
