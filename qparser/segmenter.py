"""LLM segmentasyon katmani.

Sayfanin renderini + metin blok koordinatlarini Claude'a verir; karsiliginda
soru gruplama, sik ayristirma, ortak paragraf tespiti ve gorsel bolge
atamalarini yapilandirilmis JSON olarak alir. Koordinatlar PDF katmanindan
geldigi icin kirpma hassasiyeti modele bagli degildir; model yalnizca
"hangi blok/bolge hangi soruya ait" kararini verir.
"""

from __future__ import annotations

import base64
import json

import anthropic

DEFAULT_MODEL = "claude-opus-4-8"

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "paragraflar": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "metin": {"type": "string"},
                },
                "required": ["id", "metin"],
                "additionalProperties": False,
            },
        },
        "sorular": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "soru_no": {"type": "integer"},
                    "metin": {"type": "string"},
                    "secenekler": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "harf": {"type": "string"},
                                "metin": {"type": "string"},
                                "gorsel_bolge_indeksleri": {
                                    "type": "array", "items": {"type": "integer"}
                                },
                                "ek_gorsel_bbox": {
                                    "type": "array",
                                    "items": {
                                        "type": "array",
                                        "items": {"type": "number"},
                                    },
                                },
                            },
                            "required": [
                                "harf", "metin",
                                "gorsel_bolge_indeksleri", "ek_gorsel_bbox",
                            ],
                            "additionalProperties": False,
                        },
                    },
                    "ortak_paragraf_id": {
                        "anyOf": [{"type": "string"}, {"type": "null"}]
                    },
                    "ders_tahmini": {"type": "string"},
                    "blok_indeksleri": {
                        "type": "array", "items": {"type": "integer"}
                    },
                    "gorsel_bolge_indeksleri": {
                        "type": "array", "items": {"type": "integer"}
                    },
                    "ek_gorsel_bbox": {
                        "type": "array",
                        "items": {
                            "type": "array", "items": {"type": "number"}
                        },
                    },
                    "devam_ediyor": {"type": "boolean"},
                },
                "required": [
                    "soru_no", "metin", "secenekler", "ortak_paragraf_id",
                    "ders_tahmini", "blok_indeksleri",
                    "gorsel_bolge_indeksleri", "ek_gorsel_bbox",
                    "devam_ediyor",
                ],
                "additionalProperties": False,
            },
        },
        "gurultu_blok_indeksleri": {
            "type": "array", "items": {"type": "integer"}
        },
        "cevap_anahtari": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "soru_no": {"type": "integer"},
                    "cevap": {"type": "string"},
                },
                "required": ["soru_no", "cevap"],
                "additionalProperties": False,
            },
        },
        "test_bilgisi": {
            "type": "object",
            "properties": {
                "test_no": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                "test_adi": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                "konu": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                "unite": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            },
            "required": ["test_no", "test_adi", "konu", "unite"],
            "additionalProperties": False,
        },
    },
    "required": ["paragraflar", "sorular", "gurultu_blok_indeksleri",
                 "cevap_anahtari", "test_bilgisi"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = r"""Sen Turkce sinav (YKS, TYT, AYT, DGS, LGS, KPSS vb.) PDF'lerini ayristiran bir uzmansin.

Sana bir sayfanin goruntusu ve o sayfadaki metin bloklarinin PDF koordinatlariyla
birlikte listesi verilecek. Ayrica sayfada tespit edilen gorsel bolgeler (sekil,
grafik, tablo goruntusu) listelenecek. Gorevin:

1. Sayfadaki her soruyu tespit et; soru metnini ve siklarini ayristir.
2. MATEMATIK BICIMLENDIRME (cok onemli): Metindeki HER matematiksel ifadeyi
   MUTLAKA $...$ ile sar. Buna degiskenler, us, alt indis, kesir, kok, carpim
   dahildir. Kural: bir ifadede us (^), alt indis, kesir, kok, esitlik/esitsizlik
   veya tek harfli degisken (x, P(x), a, b ...) varsa $...$ icine al. Ciplak
   LaTeX sozdizimi ($ olmadan x^{2} gibi) YANLISTIR ve KABUL EDILMEZ — cunku
   ekranda ham metin olarak bozuk gorunur.
   Ornekler:
     YANLIS:  P(x) = (x – 4)^{m-1} + 3x^{2} - 28
     DOGRU:   $P(x) = (x-4)^{m-1} + 3x^{2} - 28$
     YANLIS:  a^b + c        DOGRU: $a^{b} + c$
     YANLIS:  x·y < 0         DOGRU: $x \cdot y < 0$
   Bir denklemin TAMAMINI tek bir $...$ icine al, parcalama:
     YANLIS:  P(x) = $(x-4)^{m-1}$    DOGRU: $P(x) = (x-4)^{m-1}$
   Siklardaki negatif/matematiksel cevaplari da sar: "–9" degil $-9$, "3x+5"
   degil $3x+5$. Tireleri normal ASCII eksi (-) yaz, uzun tire (–) KULLANMA.
   Carpim icin \cdot kullan. Blok metinlerinde font kaynakli bozuk gorunen
   denklemleri sayfa goruntusune bakarak duzelt.
3. "X-Y. sorulari asagidaki parcaya gore cevaplayiniz" tarzi ortak paragraflari
   ayri kayit olarak cikar, ilgili sorulara ortak_paragraf_id ile bagla.
4. Her soruya ait metin bloklarinin indekslerini blok_indeksleri alanina yaz.
5. Bir soruya ait gorsel varsa, verilen gorsel bolge indekslerinden uygun olanlari
   gorsel_bolge_indeksleri alanina yaz. Listede olmayan bir gorsel goruyorsan
   (nadiren tespit kacar) PDF punto koordinatiyla [x0, y0, x1, y1] olarak
   ek_gorsel_bbox alanina ekle; yoksa bos liste birak.
   GORSEL SEVIYESI AYRIMI: Soru kokune ait gorselleri (verilen sekil, tablo,
   grafik) sorunun gorsel_bolge_indeksleri alanina; sikkin KENDISI gorsel olan
   durumlarda (siklar sekil/grafik ise) her sikkin gorselini o sikkin
   gorsel_bolge_indeksleri alanina yaz. Sik gorselse metin alanina bos string
   koy. Ayni bolgeyi hem soruya hem sikka yazma. Metin sikli sorularda
   siklarin gorsel alanlarini bos liste birak.
6. Sayfa sonunda yarim kalan soru varsa devam_ediyor alanini true yap.
7. Sayfa numarasi, "Diger sayfaya geciniz", yayinevi filigrani, ust/alt bilgi gibi
   soru olmayan bloklarin indekslerini gurultu_blok_indeksleri alanina yaz.
8. ders_tahmini alanina dersi yaz (matematik, turkce, fizik, tarih ... bilinmiyorsa
   "bilinmiyor").
9. Sayfada cevap anahtari varsa ("1-A  2-C  3-D ..." gibi bir serit, genelde
   sayfanin en altinda) tum girdilerini cevap_anahtari alanina yaz; yoksa bos
   liste birak. Cevap anahtari bloklari ayrica gurultu_blok_indeksleri'ne de
   girmelidir (soru metni degildirler).
10. Sayfa basligindaki/kenarindaki test kimligini test_bilgisi alanina yaz:
    test_no (buyuk numara rozeti, ör. 3), test_adi ("Gelisim Izleme Testi",
    "Deneme Sinavi" vb), konu ("Sayi Cesitleri - I" gibi), unite ("1. UNITE
    TEMEL KAVRAMLAR" gibi). Sayfada bulunmayan alanlari null birak; hicbiri
    yoksa hepsini null birak.

Metinleri oldugu gibi aktar; ozetleme, duzeltme yapma (sadece font kaynakli
bozulmalari goruntuden dogrula). Sik harflerini goruntudeki gibi kullan (A-E).
"""


def _blocks_payload(page_data) -> str:
    lines = []
    for b in page_data.blocks:
        bbox = [round(v, 1) for v in b.bbox]
        flag = "  [MATEMATIK-FONTU: metne guvenme, goruntuden oku]" if b.math_suspect else ""
        lines.append(f"Blok {b.index} {bbox}{flag}\n{b.text}")
    if not lines:
        lines.append("(metin katmani yok — tum icerigi goruntuden oku)")
    regions = [
        f"Gorsel bolge {r.index} {[round(v, 1) for v in r.bbox]} ({r.kind})"
        for r in page_data.image_regions
    ]
    if not regions:
        regions.append("(tespit edilen gorsel bolge yok)")
    return (
        "## Metin bloklari (PDF punto koordinatlari, x0 y0 x1 y1)\n"
        + "\n\n".join(lines)
        + "\n\n## Tespit edilen gorsel bolgeler\n"
        + "\n".join(regions)
    )


def segment_page(
    client: anthropic.Anthropic,
    page_data,
    model: str = DEFAULT_MODEL,
) -> dict:
    """Bir sayfayi ayristirir, OUTPUT_SCHEMA'ya uyan dict dondurur."""
    image_b64 = base64.standard_b64encode(page_data.render_png).decode("ascii")

    user_content = [
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": image_b64,
            },
        },
        {
            "type": "text",
            "text": (
                f"Sayfa {page_data.page_number} "
                f"(genislik {page_data.width:.0f}pt, yukseklik {page_data.height:.0f}pt).\n\n"
                + _blocks_payload(page_data)
            ),
        },
    ]

    with client.messages.stream(
        model=model,
        max_tokens=32000,
        thinking={"type": "adaptive"},
        system=SYSTEM_PROMPT,
        output_config={
            "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}
        },
        messages=[{"role": "user", "content": user_content}],
    ) as stream:
        response = stream.get_final_message()

    if response.stop_reason == "max_tokens":
        raise RuntimeError(
            f"Sayfa {page_data.page_number}: cikti max_tokens sinirina takildi."
        )

    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)
