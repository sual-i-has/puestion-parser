"""Komut satiri arayuzu.

Kullanim:
    python -m qparser girdi.pdf -o cikti/                # tam pipeline
    python -m qparser girdi.pdf -o cikti/ --dry-run      # sadece PDF analizi (LLM yok)
    python -m qparser girdi.pdf -o cikti/ --pages 1-3    # sayfa araligi
    python -m qparser girdi.pdf -o cikti/ --use-mathpix  # Mathpix OCR destegi
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

from . import cropper, pdf_loader
from .pipeline import parse_pages_spec, parse_pdf


def _dump_dry_run(page_data, out_dir: Path) -> None:
    debug = {
        "sayfa": page_data.page_number,
        "metin_katmani_var": page_data.has_text_layer,
        "blok_sayisi": len(page_data.blocks),
        "bloklar": [
            {
                "index": b.index,
                "bbox": [round(v, 1) for v in b.bbox],
                "math_suspect": b.math_suspect,
                "fonts": b.fonts,
                "text": b.text,
            }
            for b in page_data.blocks
        ],
        "gorsel_bolgeler": [
            {"index": r.index, "bbox": [round(v, 1) for v in r.bbox], "tur": r.kind}
            for r in page_data.image_regions
        ],
    }
    path = out_dir / f"sayfa_{page_data.page_number:03d}_analiz.json"
    path.write_text(json.dumps(debug, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / f"sayfa_{page_data.page_number:03d}.png").write_bytes(page_data.render_png)
    for r in page_data.image_regions:
        png = cropper.crop_region(page_data.render_png, r.bbox, page_data.zoom)
        (out_dir / f"sayfa_{page_data.page_number:03d}_bolge_{r.index}.png").write_bytes(png)
    print(f"  sayfa {page_data.page_number}: {len(page_data.blocks)} blok, "
          f"{len(page_data.image_regions)} gorsel bolge -> {path.name}")


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(
        prog="qparser", description="Sinav PDF'lerinden soru ayristirici (prototip)")
    parser.add_argument("pdf", help="Girdi PDF dosyasi")
    parser.add_argument("-o", "--out", default="cikti", help="Cikti klasoru")
    parser.add_argument("--pages", help="Sayfa araligi, ör. 1-5 veya 1,3,7")
    parser.add_argument("--backend", choices=["openai", "claude"], default="openai",
                        help="LLM saglayicisi (varsayilan: openai)")
    parser.add_argument("--model", default=None,
                        help="Model ID (varsayilan: backend'e gore gpt-5 / claude-opus-4-8)")
    parser.add_argument("--zoom", type=float, default=2.5,
                        help="Render zoom (2.5 ≈ 180 DPI)")
    parser.add_argument("--dry-run", action="store_true",
                        help="LLM cagrisi yapmadan sadece PDF analizini yaz")
    parser.add_argument("--use-mathpix", action="store_true",
                        help="Sayfa OCR'i icin Mathpix kullan (env: MATHPIX_APP_ID/KEY)")
    args = parser.parse_args(argv)

    pdf_path = Path(args.pdf)
    if not pdf_path.exists():
        print(f"Hata: {pdf_path} bulunamadi", file=sys.stderr)
        return 1

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    doc = pdf_loader.open_pdf(str(pdf_path))
    pages = parse_pages_spec(args.pages, doc.page_count)
    print(f"{pdf_path.name}: {len(pages)} sayfa islenecek")

    if args.dry_run:
        for pno in pages:
            _dump_dry_run(pdf_loader.analyze_page(doc[pno], zoom=args.zoom), out_dir)
        return 0

    result = parse_pdf(
        doc,
        pdf_name=pdf_path.name,
        pages=args.pages,
        backend=args.backend,
        model=args.model,
        use_mathpix=args.use_mathpix,
        zoom=args.zoom,
        progress=lambda msg: print(f"  {msg}"),
    )

    # gorselleri diske yaz, JSON'da dosya yoluna cevir
    img_dir = out_dir / "gorseller"
    img_dir.mkdir(exist_ok=True)

    def yaz(gorseller: list[dict]) -> list[str]:
        dosyalar = []
        for g in gorseller:
            (img_dir / g["ad"]).write_bytes(g["png"])
            dosyalar.append(f"gorseller/{g['ad']}")
        return dosyalar

    for q in result["sorular"]:
        q["gorseller"] = yaz(q["gorseller"])
        for s in q["secenekler"]:
            s["gorseller"] = yaz(s["gorseller"])

    out_file = out_dir / "sorular.json"
    out_file.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    for w in result["uyarilar"]:
        print(f"UYARI: {w}", file=sys.stderr)
    print(f"Toplam {len(result['sorular'])} soru -> {out_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
