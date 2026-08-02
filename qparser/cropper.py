"""Render edilmis sayfadan bolge kirpma."""

from __future__ import annotations

import io

from PIL import Image

PADDING_PT = 3.0  # kirpima eklenen kucuk pay (punto)


def crop_region(render_png: bytes, bbox_pt, zoom: float) -> bytes:
    """PDF punto koordinatli bbox'i, zoom'lu render uzerinden PNG olarak kirpar."""
    img = Image.open(io.BytesIO(render_png))
    x0, y0, x1, y1 = bbox_pt
    box = (
        max(0, int((x0 - PADDING_PT) * zoom)),
        max(0, int((y0 - PADDING_PT) * zoom)),
        min(img.width, int((x1 + PADDING_PT) * zoom)),
        min(img.height, int((y1 + PADDING_PT) * zoom)),
    )
    if box[2] <= box[0] or box[3] <= box[1]:
        raise ValueError(f"Gecersiz bbox: {bbox_pt}")
    out = io.BytesIO()
    img.crop(box).save(out, format="PNG")
    return out.getvalue()
