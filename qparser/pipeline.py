"""Ayristirma cekirdegi: CLI ve worker bunun uzerine kurulur.

Akis uc parcaya ayrilir:

  1. pdf_loader.analyze_page()  -> PageData (render + bloklar + gorsel bolgeler)
  2. build_page_result()        -> KENDI KENDINE YETEN sayfa sonucu
                                   (LLM cevabi + KESILMIS gorseller)
  3. assemble()                 -> sayfa sonuclarini tek butune baglar

Ayrimin sebebi: (2) bittikten sonra sayfanin render'ina bir daha ihtiyac
kalmaz, yani sayfa sonucu tek basina kalicilastirilabilir (checkpoint). (3) ise
saf bir JSON islemidir; PDF'e de LLM'e de ihtiyac duymaz, bu yuzden kesintiden
donuldugunde bedavaya bastan calistirilabilir.

parse_pdf() gorselleri bellekte (bytes) tasiyan bir sozluk dondurur. Cagiran
taraf gorselleri diske yazar (CLI) veya base64'e cevirir (API); bu modul dosya
sistemine dokunmaz.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

import pymupdf

from . import cropper, pdf_loader


# SDK'nin kendi yeniden denemesi. Varsayilan 2; kisa rate limit
# dalgalanmalari burada yutulur ve isin yarida kalmasina hic gerek kalmaz
# (SDK Retry-After basligina uyar). Bu yetmezse is katmani devreye girer:
# worker mesaji onaylamaz, is checkpoint'ten devam eder (bkz. worker.py).
SDK_YENIDEN_DENEME = 6


def make_client(backend: str):
    """Backend'e gore (client, varsayilan_model) dondurur."""
    if backend == "openai":
        from openai import OpenAI
        return OpenAI(max_retries=SDK_YENIDEN_DENEME), "gpt-5-mini"
    import anthropic
    return anthropic.Anthropic(max_retries=SDK_YENIDEN_DENEME), "claude-opus-4-8"


def get_segment_fn(backend: str) -> Callable:
    if backend == "openai":
        from .segmenter_openai import segment_page_openai
        return segment_page_openai
    from .segmenter import segment_page
    return segment_page


def parse_pages_spec(spec: Optional[str], page_count: int) -> list[int]:
    """'1-3,7' gibi bir araligi 0 tabanli sayfa listesine cevirir."""
    if not spec:
        return list(range(page_count))
    pages: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-")
            pages.update(range(int(a) - 1, int(b)))
        elif part:
            pages.add(int(part) - 1)
    return sorted(p for p in pages if 0 <= p < page_count)


def check_numbering(questions: list[dict]) -> list[str]:
    """Soru numarasi ardisiklik kontrolu — test bazinda gruplanarak yapilir."""
    warnings: list[str] = []
    groups: dict = {}
    for q in questions:
        groups.setdefault(q.get("test_id"), []).append(q)
    for test_id, qs in groups.items():
        etiket = f"[{test_id}] " if test_id else ""
        nos = sorted(q["soru_no"] for q in qs)
        missing = [n for n in range(nos[0], nos[-1] + 1) if n not in nos]
        dupes = sorted({n for n in nos if nos.count(n) > 1})
        if missing:
            warnings.append(f"{etiket}Eksik soru numaralari: {missing}")
        if dupes:
            warnings.append(f"{etiket}Tekrarlanan soru numaralari: {dupes}")
    return warnings


def _same_test(a: dict, b: dict) -> bool:
    """Iki sayfa basligi ayni teste mi ait? Dolu olan alanlar uzerinden kiyasla."""
    keys = ("test_no", "test_adi", "konu", "unite")
    ortak = [k for k in keys if a.get(k) is not None and b.get(k) is not None]
    if not ortak:
        return True  # kiyaslanacak ortak alan yok -> devam sayfasi varsay
    return all(a[k] == b[k] for k in ortak)


def _collect_images(page_data, region_indices, ek_bboxes, name_prefix: str) -> list[dict]:
    """Bolge indekslerini + ek bbox'lari kirpip [{"ad", "png"}] listesi dondurur."""
    bboxes = [
        page_data.image_regions[i].bbox
        for i in region_indices
        if 0 <= i < len(page_data.image_regions)
    ]
    bboxes += [tuple(bb) for bb in ek_bboxes if len(bb) == 4]
    gorseller = []
    for j, bbox in enumerate(bboxes):
        ad = f"{name_prefix}_g{j}.png"
        try:
            png = cropper.crop_region(page_data.render_png, bbox, page_data.zoom)
        except ValueError:
            continue
        gorseller.append({"ad": ad, "png": png})
    return gorseller


def build_page_result(page_data, llm_result: dict, pdf_name: str) -> dict:
    """LLM cevabini KENDI KENDINE YETEN bir sayfa sonucuna cevirir.

    Gorseller burada kesilir, soru bbox'lari burada hesaplanir. Bu fonksiyon
    donduktikten sonra page_data.render_png'ye bir daha ihtiyac YOKTUR —
    checkpoint'i mumkun kilan sey budur.

    Eksik kalan tek alanlar test_id ve cevap'tir; ikisini de assemble()
    doldurur (ikisi de sayfalar arasi bilgi gerektirir).
    """
    sorular = []
    for q in llm_result.get("sorular", []):
        prefix = f"s{page_data.page_number:03d}_soru{q['soru_no']}"
        gorseller = _collect_images(
            page_data,
            q.get("gorsel_bolge_indeksleri", []),
            q.get("ek_gorsel_bbox", []),
            prefix,
        )

        secenekler = []
        for s in q["secenekler"]:
            secenekler.append({
                "harf": s["harf"],
                "metin": s["metin"],
                "gorseller": _collect_images(
                    page_data,
                    s.get("gorsel_bolge_indeksleri", []),
                    s.get("ek_gorsel_bbox", []),
                    f"{prefix}_{s['harf']}",
                ),
            })

        blk_boxes = [
            page_data.blocks[i].bbox
            for i in q.get("blok_indeksleri", [])
            if 0 <= i < len(page_data.blocks)
        ]
        union = None
        if blk_boxes:
            union = [
                min(b[0] for b in blk_boxes), min(b[1] for b in blk_boxes),
                max(b[2] for b in blk_boxes), max(b[3] for b in blk_boxes),
            ]

        sorular.append({
            "soru_no": q["soru_no"],
            "test_id": None,   # assemble() doldurur
            "metin": q["metin"],
            "secenekler": secenekler,
            "gorseller": gorseller,
            "cevap": None,     # assemble() doldurur
            "ortak_paragraf_id": q.get("ortak_paragraf_id"),
            "ders_tahmini": q.get("ders_tahmini"),
            "kaynak": {
                "pdf": pdf_name,
                "sayfa": page_data.page_number,
                "bbox": union,
                "devam_ediyor": q.get("devam_ediyor", False),
            },
        })

    return {
        "sayfa": page_data.page_number,
        "test_bilgisi": llm_result.get("test_bilgisi") or {},
        "cevap_anahtari": llm_result.get("cevap_anahtari", []),
        "paragraflar": [
            {**p, "sayfa": page_data.page_number}
            for p in llm_result.get("paragraflar", [])
        ],
        "sorular": sorular,
    }


def assemble(page_results: list[dict]) -> dict:
    """Sayfa sonuclarini tek butune baglar: test gruplama, cevap dagitimi, uyarilar.

    Saf fonksiyon — PDF, LLM, ag ya da dosya sistemi gerektirmez; yalnizca
    sayfa sonuclarindaki JSON ile calisir. Bu yuzden kesintiden donuldugunde
    kaydedilmis sayfa sonuclari uzerinde bedavaya yeniden calistirilabilir.

    Sayfa SIRASI onemlidir: test gruplama onceki sayfanin durumuna bakar.
    """
    all_questions: list[dict] = []
    all_paragraphs: list[dict] = []
    testler: list[dict] = []  # {"id", "test_no", "test_adi", "konu", "unite", "sayfalar"}

    for pr in page_results:
        # --- test kimligi belirleme ---
        # Birincil sinyal soru numaralandirmasidir: 1'den baslayan sayfa yeni
        # test, onceki testin kaldigi yerden devam eden sayfa ayni testtir
        # (basliklar sayfadan sayfaya kucuk farklarla yazilabiliyor: "TEST-1
        # Polinomlar" vs "Polinomlar - I"). Baslik kiyaslamasi yalnizca
        # belirsiz durumlarda devreye girer.
        info = pr.get("test_bilgisi") or {}
        info = {k: info.get(k) for k in ("test_no", "test_adi", "konu", "unite")}
        qs_nos = sorted(q["soru_no"] for q in pr["sorular"])
        prev = testler[-1] if testler else None

        if prev is None:
            yeni = True
        elif not qs_nos:
            # sorusuz sayfa (konu anlatimi, kapak, anahtar sayfasi) mevcut teste
            yeni = False
        elif (info.get("test_no") is not None and prev.get("test_no") is not None
              and info["test_no"] != prev["test_no"]):
            yeni = True  # baslik acikca farkli bir test numarasi soyluyor
        elif qs_nos[0] == 1:
            # numaralandirma sifirlandi -> onceki testte soru varsa yeni test
            yeni = prev.get("_max_no") is not None
        elif prev.get("_max_no") is not None and qs_nos[0] == prev["_max_no"] + 1:
            yeni = False  # kaldigi yerden devam ediyor
        else:
            yeni = not _same_test(prev, info)

        if yeni:
            testler.append({"id": f"t{len(testler) + 1}", **info,
                            "sayfalar": [], "cevap_anahtari": {}, "_max_no": None})
        else:
            # devam sayfasi: bos alanlari doldur, daha spesifik basligi tercih et
            for k, v in info.items():
                if v is None:
                    continue
                old = testler[-1].get(k)
                if old is None or (isinstance(old, str) and old != v and old in v):
                    testler[-1][k] = v
        testler[-1]["sayfalar"].append(pr["sayfa"])
        if qs_nos:
            testler[-1]["_max_no"] = max(qs_nos[-1],
                                         testler[-1].get("_max_no") or 0)
        test_id = testler[-1]["id"]

        # cevap anahtari TESTE aittir (sayfaya degil): anahtar testin basinda,
        # sonunda veya her sayfada olabilir; hangi sayfada bulunursa bulunsun
        # o testin anahtarina eklenir, eslestirme tum sayfalar islendikten
        # sonra test bazinda yapilir
        testler[-1]["cevap_anahtari"].update({
            c["soru_no"]: c["cevap"].strip().upper()
            for c in pr.get("cevap_anahtari", [])
        })

        all_paragraphs.extend(pr["paragraflar"])
        for q in pr["sorular"]:
            all_questions.append({**q, "test_id": test_id})

    for t in testler:
        t.pop("_max_no", None)  # ic kullanim, ciktiya girmesin

    # cevaplari test anahtarindan doldur (anahtar hangi sayfada bulunmus olursa
    # olsun ayni testin tum sorularina uygulanir)
    anahtar_by_test = {t["id"]: t["cevap_anahtari"] for t in testler}
    for q in all_questions:
        q["cevap"] = anahtar_by_test.get(q["test_id"], {}).get(q["soru_no"])

    uyarilar = check_numbering(all_questions)
    for q in all_questions:
        harfler = {s["harf"].strip().upper() for s in q["secenekler"]}
        if q["cevap"] and harfler and q["cevap"] not in harfler:
            uyarilar.append(
                f"Sayfa {q['kaynak']['sayfa']} soru {q['soru_no']}: cevap "
                f"anahtari '{q['cevap']}' diyor ama siklar {sorted(harfler)}")

    return {
        "testler": testler,
        "paragraflar": all_paragraphs,
        "sorular": all_questions,
        "uyarilar": uyarilar,
    }


def parse_pdf(
    doc: pymupdf.Document,
    pdf_name: str,
    pages: Optional[str] = None,
    backend: str = "openai",
    model: Optional[str] = None,
    zoom: float = 2.5,
    client=None,
    progress: Optional[Callable[[str], None]] = None,
    max_workers: int = 5,
    segment_fn: Optional[Callable] = None,
) -> dict:
    """PDF'i isler; sorular, paragraflar ve uyarilar iceren sozluk dondurur.

    Her sorunun "gorseller" alani [{"ad": dosya_adi, "png": bytes}] tasir.

    segment_fn verilirse LLM yerine o cagrilir (testlerde kayitli cevaplari
    oynatmak icin); bu durumda hic API istemcisi kurulmaz.
    """
    default_model = "gpt-5-mini" if backend == "openai" else "claude-opus-4-8"
    if client is None and segment_fn is None:
        client, default_model = make_client(backend)
    model = model or default_model
    segment = segment_fn or get_segment_fn(backend)

    page_indices = parse_pages_spec(pages, doc.page_count)

    # --- Asama 1a: sayfalari SIRAYLA render et. PyMuPDF thread-guvenli
    #     degildir; render zaten hizli (~0.1 sn/sayfa), darbogaz degil. ---
    page_datas = [pdf_loader.analyze_page(doc[pno], zoom=zoom) for pno in page_indices]

    # --- Asama 1b: LLM cagrisi + gorsel kirpma, PARALEL. Yalnizca bellekteki
    #     byte'lar uzerinde calisir (Document'a dokunulmaz), thread-guvenli. ---
    def isle(page_data) -> dict:
        llm_result = segment(client, page_data, model=model)
        sayfa_sonucu = build_page_result(page_data, llm_result, pdf_name)
        if progress:
            progress(f"sayfa {page_data.page_number} islendi: "
                     f"{len(sayfa_sonucu['sorular'])} soru")
        return sayfa_sonucu

    if max_workers > 1 and len(page_datas) > 1:
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            page_results = list(ex.map(isle, page_datas))  # ex.map sirayi korur
    else:
        page_results = [isle(pd) for pd in page_datas]

    # --- Asama 2: montaj (SIRAYLA — test gruplama sayfa sirasina bagli) ---
    return assemble(page_results)
