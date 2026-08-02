"""Pipeline'da dolasan veri yapilari."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional


@dataclass
class TextBlock:
    """PDF metin katmanindan gelen tek bir metin blogu."""

    index: int
    bbox: tuple[float, float, float, float]  # PDF punto (pt) koordinatlari: x0, y0, x1, y1
    text: str
    fonts: list[str] = field(default_factory=list)
    math_suspect: bool = False  # matematik fontu iceriyor -> metnine guvenme


@dataclass
class ImageRegion:
    """Sayfada tespit edilen gorsel bolge (bitmap veya vektor cizim kumesi)."""

    index: int
    bbox: tuple[float, float, float, float]
    kind: str  # "bitmap" | "vector"


@dataclass
class PageData:
    """Tek bir sayfanin analiz sonucu."""

    page_number: int  # 1 tabanli
    width: float
    height: float
    has_text_layer: bool
    blocks: list[TextBlock]
    image_regions: list[ImageRegion]
    render_png: bytes  # zoom ile render edilmis sayfa
    zoom: float


@dataclass
class Question:
    soru_no: int
    metin: str
    secenekler: list[dict]  # [{"harf": "A", "metin": "..."}]
    gorsel_dosyalari: list[str] = field(default_factory=list)
    ortak_paragraf_id: Optional[str] = None
    ders_tahmini: Optional[str] = None
    kaynak: dict = field(default_factory=dict)  # {"pdf": ..., "sayfa": ..., "bbox": [...]}

    def to_dict(self) -> dict:
        return asdict(self)
