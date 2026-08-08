r"""Fixture kaydedici — GERCEK LLM cagrisi yapar, PARA HARCAR.

Tek seferlik calistirilir; ciktilari tests/fixtures/ayt_pNNN.json olarak yazar.
Testler bu kayitli cevaplari oynatir, bir daha LLM'e gitmez.

    .\.venv\Scripts\python.exe tests\fixtures\kaydet.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from dotenv import load_dotenv

PROJ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJ))
load_dotenv(PROJ / ".env")

from qparser import pdf_loader  # noqa: E402
from qparser.pipeline import make_client  # noqa: E402
from qparser.segmenter_openai import segment_page_openai  # noqa: E402

PDF = PROJ / "sample" / "ayt.pdf"
SAYFALAR = [11, 12, 13, 14]  # TEST-1 (11-12) + TEST-2 (13-14), anahtarlar 12 ve 14'te
HEDEF = Path(__file__).parent


def main() -> int:
    if not PDF.exists():
        print(f"Hata: {PDF} yok", file=sys.stderr)
        return 1

    client, model = make_client("openai")
    doc = pdf_loader.open_pdf(str(PDF))
    try:
        for sayfa_no in SAYFALAR:
            page_data = pdf_loader.analyze_page(doc[sayfa_no - 1], zoom=2.5)
            print(f"sayfa {sayfa_no}: LLM'e gidiliyor "
                  f"({len(page_data.blocks)} blok, "
                  f"{len(page_data.image_regions)} gorsel bolge)...")
            sonuc = segment_page_openai(client, page_data, model=model)
            hedef = HEDEF / f"ayt_p{sayfa_no:03d}.json"
            hedef.write_text(json.dumps(sonuc, ensure_ascii=False, indent=2),
                             encoding="utf-8")
            print(f"  -> {hedef.name}: {len(sonuc.get('sorular', []))} soru, "
                  f"{len(sonuc.get('cevap_anahtari', []))} cevap anahtari girdisi")
    finally:
        doc.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
