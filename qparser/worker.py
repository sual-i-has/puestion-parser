"""Isci sureci: kuyruktan is alir, PDF'i depodan ceker, sayfa sayfa isler.

    .\\.venv\\Scripts\\python.exe -m qparser.worker

API surecinden AYRIDIR: API cokse bile isler devam eder, worker sayisi ayri
olceklenir.

Isleme duzeni
-------------
Sayfalar OBEK OBEK islenir (varsayilan 5). Her obekte:

    1. render      SIRAYLA  — PyMuPDF thread-guvenli degil
    2. LLM + kirpma PARALEL — yalnizca bellekteki byte'lar
    3. gorseller R2'ye      — sonra checkpoint (SIRA ONEMLI, asagi bak)

Obekli olmasinin sebebi bellek: tum sayfalari basta render edip tutmak 1000
sayfalik bir PDF'te ~1 GB eder. Obekte bellek sabit kalir ve checkpoint daha
sik yazilir.

YAZMA SIRASI — cokme guvenliginin dayandigi kural
--------------------------------------------------
Once gorseller R2'ye yazilir, depo onayladiktan SONRA Redis'e "sayfa bitti"
denir. Ters sirada cokulurse Redis sayfayi bitmis sayar ama gorsel ortada
olmaz; devam eden worker o sayfayi atlar ve cikti SESSIZCE eksik kalir.
Dogru sirada en kotu ihtimalle sayfa iki kez islenir — ayni anahtarin
uzerine yazildigi icin zararsizdir.

Iptal kooperatiftir: devam eden bir LLM cagrisi disaridan temiz sekilde
durdurulamaz, o yuzden bayrak SAYFA SINIRINDA kontrol edilir (en fazla bir
sayfa gecikme).
"""

from __future__ import annotations

import io
import json
import os
import signal
import socket
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

import pymupdf
from dotenv import load_dotenv

from . import pdf_loader, storage
from .jobstore import JobStore
from .pipeline import assemble, build_page_result, get_segment_fn, make_client, parse_pages_spec

OBEK = 5  # bir obekte kac sayfa (paralellik ve checkpoint sikligi)


class IptalEdildi(Exception):
    """Is iptal bayragi gorulunce firlatilir."""


def _gorselleri_yukle(is_id: str, sayfa_sonucu: dict) -> dict:
    """PNG bytes'lari R2'ye yazar, sayfa sonucundaki gorselleri anahtarlara
    cevirir. CHECKPOINT'TEN ONCE calisir — modul basindaki yazma sirasi kurali.
    """

    def yukle(gorseller: list[dict]) -> list[dict]:
        cikti = []
        for g in gorseller:
            key = storage.put_gorsel(is_id, g["ad"], g["png"])
            kayit = {"ad": g["ad"], "key": key, "boyut_bayt": len(g["png"])}
            url = storage.public_url(key)
            if url:
                kayit["url"] = url
            cikti.append(kayit)
        return cikti

    return {
        **sayfa_sonucu,
        "sorular": [
            {**q,
             "gorseller": yukle(q["gorseller"]),
             "secenekler": [{**s, "gorseller": yukle(s["gorseller"])}
                            for s in q["secenekler"]]}
            for q in sayfa_sonucu["sorular"]
        ],
    }


def isi_yurut(
    store: JobStore,
    is_id: str,
    segment_fn: Optional[Callable] = None,
    obek: int = OBEK,
) -> str:
    """Tek bir isi bastan sona (veya kaldigi yerden) isler; son durumu dondurur."""
    bilgi = store.durum(is_id)
    if bilgi is None:
        return "yok"

    ham = store.r.hget(store._is(is_id), "params")
    params = json.loads(ham) if ham else {}
    backend = params.get("backend", "openai")
    model = params.get("model")
    zoom = float(params.get("zoom", 2.5))

    client = None
    if segment_fn is None:
        client, varsayilan = make_client(backend)
        model = model or varsayilan
    segment = segment_fn or get_segment_fn(backend)

    pdf_baytlari = storage.get_pdf(bilgi["pdf_key"])
    doc = pymupdf.open(stream=io.BytesIO(pdf_baytlari), filetype="pdf")
    try:
        indeksler = parse_pages_spec(params.get("pages"), doc.page_count)
        store.basladi(is_id, sayfa_toplam=len(indeksler))

        # kesintiden donus: kayitli sayfalari atla
        bitmis = store.kaydedilmis_sayfa_nolari(is_id)
        kalan = [i for i in indeksler if (i + 1) not in bitmis]

        def isle(page_data) -> None:
            """Tek sayfa: LLM -> kirpma -> R2 -> checkpoint. Sira onemli."""
            llm = segment(client, page_data, model=model)
            sayfa_sonucu = build_page_result(page_data, llm, bilgi["dosya_adi"])
            yuklenmis = _gorselleri_yukle(is_id, sayfa_sonucu)   # 1) once R2
            store.sayfa_kaydet(is_id, page_data.page_number, yuklenmis)  # 2) sonra Redis

        for bas in range(0, len(kalan), obek):
            if store.iptal_mi(is_id):
                raise IptalEdildi
            dilim = kalan[bas:bas + obek]

            # render SIRAYLA (PyMuPDF thread-guvenli degil)
            page_datas = [pdf_loader.analyze_page(doc[i], zoom=zoom) for i in dilim]

            # LLM + kirpma + yukleme + checkpoint PARALEL. Checkpoint sayfa
            # basina yazilir (obek sonunda degil): cokmede en fazla o an
            # islenen sayfalar kaybolur. redis-py istemcisi thread-guvenlidir.
            if len(page_datas) > 1:
                with ThreadPoolExecutor(max_workers=len(page_datas)) as ex:
                    list(ex.map(isle, page_datas))
            else:
                for pd in page_datas:
                    isle(pd)
    finally:
        doc.close()

    # montaj: saf JSON islemi, kayitli sayfa sonuclarindan yeniden uretilebilir
    sayfalar = store.kaydedilmis_sayfalar(is_id)
    sonuc = assemble([sayfalar[no] for no in sorted(sayfalar)])
    store.tamamlandi(is_id, sonuc)
    return "tamamlandi"


def _yurut_ve_isaretle(store: JobStore, is_id: str, mesaj_id: str,
                       segment_fn: Optional[Callable] = None) -> str:
    """isi_yurut'u sarar: hatayi/iptali is kaydina yazar, mesaji onaylar."""
    try:
        durum = isi_yurut(store, is_id, segment_fn=segment_fn)
    except IptalEdildi:
        store.iptal_edildi(is_id)
        durum = "iptal"
    except Exception as e:  # isci thread'i cokmemeli
        store.hata_verdi(is_id, f"{type(e).__name__}: {e}")
        durum = "hata"
    store.onayla(mesaj_id)
    return durum


def calis(store: Optional[JobStore] = None, tuketici: Optional[str] = None,
          dur_bayragi: Optional[Callable[[], bool]] = None) -> None:
    """Worker dongusu. Once olmus worker'larin islerini devralir, sonra
    kuyruktan yeni is alir."""
    store = store or JobStore()
    tuketici = tuketici or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    print(f"worker '{tuketici}' basladi, kuyruk: {store.stream}", flush=True)

    while not (dur_bayragi and dur_bayragi()):
        for mesaj_id, is_id in store.devral(tuketici):
            print(f"  devralindi: {is_id}", flush=True)
            durum = _yurut_ve_isaretle(store, is_id, mesaj_id)
            print(f"  {is_id} -> {durum}", flush=True)

        alinan = store.is_al(tuketici, blok_ms=5000)
        if alinan is None:
            continue
        mesaj_id, is_id = alinan
        print(f"  alindi: {is_id}", flush=True)
        basla = time.time()
        durum = _yurut_ve_isaretle(store, is_id, mesaj_id)
        print(f"  {is_id} -> {durum} ({time.time() - basla:.1f} sn)", flush=True)


def main() -> int:
    load_dotenv()
    durduruldu = False

    def dur(_signum, _frame):
        nonlocal durduruldu
        durduruldu = True
        print("kapatiliyor: siradaki dongude cikilacak", flush=True)

    signal.signal(signal.SIGINT, dur)
    signal.signal(signal.SIGTERM, dur)
    calis(dur_bayragi=lambda: durduruldu)
    return 0


if __name__ == "__main__":
    sys.exit(main())
