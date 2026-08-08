"""Test yardimcilari: kayitli LLM cevaplarini oynatarak parse_pdf calistirir.

LLM'e HIC gidilmez, API anahtari gerekmez, ucretsizdir. PDF analizi (render,
blok cikarma, gorsel bolge tespiti) gercek PDF uzerinden yapilir — o kisim
deterministik oldugu icin tekrarlanabilir.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

PROJ = Path(__file__).resolve().parents[1]
FIXTURE_DIR = Path(__file__).parent / "fixtures"
PDF_YOLU = PROJ / "sample" / "ayt.pdf"
FIXTURE_SAYFALARI = "11-14"


def fixture_segment_fn():
    """page_data.page_number'a gore kayitli LLM cevabini dondurur."""
    kayitlar = {}
    for yol in sorted(FIXTURE_DIR.glob("ayt_p*.json")):
        sayfa_no = int(yol.stem.split("_p")[1])
        kayitlar[sayfa_no] = json.loads(yol.read_text(encoding="utf-8"))

    def segment(client, page_data, model=None, **_):
        if page_data.page_number not in kayitlar:
            raise KeyError(
                f"Sayfa {page_data.page_number} icin fixture yok. "
                f"Mevcut: {sorted(kayitlar)}")
        return kayitlar[page_data.page_number]

    return segment


def sonucu_calistir() -> dict:
    """Kayitli cevaplarla tam pipeline'i calistirir."""
    import pymupdf

    from qparser.pipeline import parse_pdf

    doc = pymupdf.open(str(PDF_YOLU))
    try:
        return parse_pdf(
            doc,
            pdf_name="ayt.pdf",
            pages=FIXTURE_SAYFALARI,
            segment_fn=fixture_segment_fn(),
            max_workers=1,  # testte determinizm icin sirali
        )
    finally:
        doc.close()


def sayfa_sonuclarini_uret() -> list[dict]:
    """Montaj ONCESI sayfa sonuclarini dondurur (checkpoint birimi)."""
    import pymupdf

    from qparser import pdf_loader
    from qparser.pipeline import build_page_result, parse_pages_spec

    segment = fixture_segment_fn()
    doc = pymupdf.open(str(PDF_YOLU))
    try:
        sonuclar = []
        for pno in parse_pages_spec(FIXTURE_SAYFALARI, doc.page_count):
            page_data = pdf_loader.analyze_page(doc[pno], zoom=2.5)
            llm = segment(None, page_data)
            sonuclar.append(build_page_result(page_data, llm, "ayt.pdf"))
        return sonuclar
    finally:
        doc.close()


def gorselsiz(sayfa_sonucu: dict) -> dict:
    """PNG bytes'lari yollarla degistirir — checkpoint'te R2 yolu duracagi icin
    gercek saklama bicimini taklit eder ve JSON'a yazilabilir hale getirir."""

    def yola_cevir(gorseller: list[dict]) -> list[dict]:
        return [{"ad": g["ad"], "yol": f"question_image/test/{g['ad']}"} for g in gorseller]

    return {
        **sayfa_sonucu,
        "sorular": [
            {**q,
             "gorseller": yola_cevir(q["gorseller"]),
             "secenekler": [{**s, "gorseller": yola_cevir(s["gorseller"])}
                            for s in q["secenekler"]]}
            for q in sayfa_sonucu["sorular"]
        ],
    }


def karsilastirilabilir(sonuc: dict) -> dict:
    """Sonucu JSON'a yazilabilir ve karsilastirilabilir hale getirir:
    PNG bytes -> SHA-256 ozeti, cevap anahtari int anahtarlari -> string
    (JSON nesne anahtarlari her zaman stringdir, gidip gelirken tip degisir)."""

    def ozetle(gorseller: list[dict]) -> list[dict]:
        return [
            {"ad": g["ad"],
             "sha256": hashlib.sha256(g["png"]).hexdigest(),
             "boyut": len(g["png"])}
            for g in gorseller
        ]

    kopya = {**sonuc, "sorular": []}
    kopya["testler"] = [
        {**t, "cevap_anahtari": {str(k): v for k, v in t["cevap_anahtari"].items()}}
        for t in sonuc["testler"]
    ]
    for q in sonuc["sorular"]:
        kopya["sorular"].append({
            **q,
            "gorseller": ozetle(q["gorseller"]),
            "secenekler": [
                {**s, "gorseller": ozetle(s["gorseller"])}
                for s in q["secenekler"]
            ],
        })
    return kopya
