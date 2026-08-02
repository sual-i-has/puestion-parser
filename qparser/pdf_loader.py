"""PDF katmani: sayfa render, metin bloklari ve gorsel bolge tespiti.

Onemli: sinav PDF'lerindeki geometri sekilleri cogunlukla vektor cizimdir,
get_images() ile gelmez. Bu yuzden gorselleri "cikarmak" yerine sayfayi
yuksek cozunurlukte render edip bolge koordinatlarini topluyoruz; kirpma
islemi cropper.py'de render uzerinden yapilir.
"""

from __future__ import annotations

import pymupdf

from .models import ImageRegion, PageData, TextBlock

# Bu fontlardan biri gecen blogun metin katmanina guvenilmez (denklem olabilir)
MATH_FONT_HINTS = (
    "symbol", "mt-extra", "mtextra", "math", "cmmi", "cmsy", "cmex",
    "euclid", "mtsy", "msam", "msbm",
)

# Bolge kumeleme parametreleri (punto)
CLUSTER_GAP = 8.0        # bu mesafeden yakin cizimler ayni sekle ait sayilir
MIN_REGION_SIZE = 18.0   # kisa kenari bundan kucuk bolgeler elenir (cizgi, sus)
MAX_PAGE_AREA_RATIO = 0.55  # sayfanin yarisindan buyuk "bolge" = sayfa cercevesi, ele


def open_pdf(path: str) -> pymupdf.Document:
    return pymupdf.open(path)


def _rect_close(a: pymupdf.Rect, b: pymupdf.Rect, gap: float) -> bool:
    inflated = pymupdf.Rect(a.x0 - gap, a.y0 - gap, a.x1 + gap, a.y1 + gap)
    return inflated.intersects(b)


def _cluster_rects(rects: list[pymupdf.Rect], gap: float) -> list[pymupdf.Rect]:
    """Yakin dikdortgenleri tek bolgede birlestir (basit iteratif birlesme)."""
    clusters: list[pymupdf.Rect] = []
    for r in rects:
        merged = True
        while merged:
            merged = False
            for i, c in enumerate(clusters):
                if _rect_close(c, r, gap):
                    r = r | c  # birlesim
                    clusters.pop(i)
                    merged = True
                    break
        clusters.append(r)
    return clusters


def _detect_image_regions(page: pymupdf.Page) -> list[ImageRegion]:
    page_area = abs(page.rect)
    rects: list[tuple[pymupdf.Rect, str]] = []

    for info in page.get_image_info():
        r = pymupdf.Rect(info["bbox"]) & page.rect  # sayfa disina tasani kirp
        if not r.is_empty:
            rects.append((r, "bitmap"))

    for d in page.get_drawings():
        r = pymupdf.Rect(d["rect"]) & page.rect  # sayfa disina tasani kirp
        if r.is_empty:
            continue
        # tam sayfa cerceve / sutun ayirici gibi dev cizimleri kumeye sokma
        if abs(r) > page_area * MAX_PAGE_AREA_RATIO:
            continue
        rects.append((r, "vector"))

    clustered = _cluster_rects([r for r, _ in rects], CLUSTER_GAP)

    regions: list[ImageRegion] = []
    for r in clustered:
        if min(r.width, r.height) < MIN_REGION_SIZE:
            continue
        if abs(r) > page_area * MAX_PAGE_AREA_RATIO:
            continue
        kind = "bitmap" if any(
            k == "bitmap" and orig.intersects(r) for orig, k in rects
        ) else "vector"
        regions.append(ImageRegion(index=len(regions), bbox=tuple(r), kind=kind))
    return regions


def _extract_blocks(page: pymupdf.Page) -> list[TextBlock]:
    blocks: list[TextBlock] = []
    data = page.get_text("dict")
    for raw in data["blocks"]:
        if raw["type"] != 0:  # 0 = metin
            continue
        lines = []
        fonts: set[str] = set()
        for line in raw["lines"]:
            spans = [s["text"] for s in line["spans"]]
            lines.append("".join(spans))
            fonts.update(s["font"] for s in line["spans"])
        text = "\n".join(lines).strip()
        if not text:
            continue
        math_suspect = any(
            hint in f.lower() for f in fonts for hint in MATH_FONT_HINTS
        )
        blocks.append(TextBlock(
            index=len(blocks),
            bbox=tuple(raw["bbox"]),
            text=text,
            fonts=sorted(fonts),
            math_suspect=math_suspect,
        ))
    return blocks


def analyze_page(page: pymupdf.Page, zoom: float = 2.5) -> PageData:
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))
    blocks = _extract_blocks(page)
    text_len = sum(len(b.text) for b in blocks)
    return PageData(
        page_number=page.number + 1,
        width=page.rect.width,
        height=page.rect.height,
        has_text_layer=text_len > 50,
        blocks=blocks,
        image_regions=_detect_image_regions(page),
        render_png=pix.tobytes("png"),
        zoom=zoom,
    )
