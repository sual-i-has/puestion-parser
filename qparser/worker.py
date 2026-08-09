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

import argparse
import io
import json
import os
import signal
import socket
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Callable, Optional

import pymupdf
import redis
from dotenv import load_dotenv

from . import gunluk, pdf_loader, storage
from .jobstore import KALP_ATISI_ARALIK, JobStore
from .pipeline import assemble, build_page_result, get_segment_fn, make_client, parse_pages_spec

gun = gunluk.al("worker")

OBEK = 5  # bir obekte kac sayfa (paralellik ve checkpoint sikligi)

# Gecici hatada is kac kez denenir (Redis'in teslim sayacina bakilir).
# Her deneme checkpoint'ten devam ettigi icin denemeler ILERLER: 40 sayfalik
# isin 35'i bitmisse sonraki deneme yalnizca 5 sayfa ister.
MAKS_DENEME = 5

# Rate limit, ag kopmasi, saglayici 5xx: is BITMEDI, sadece yarida kaldi.
GECICI_HTTP = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
GECICI_HATA_ADLARI = frozenset({
    "RateLimitError", "APIConnectionError", "APITimeoutError",
    "InternalServerError", "APIError",                 # openai
    "ConnectTimeoutError", "ReadTimeoutError", "EndpointConnectionError",
    "ConnectionClosedError", "IncompleteReadError",    # botocore
    "ProtocolError", "ReadTimeout", "ConnectTimeout",  # urllib3 / httpx
})


class IptalEdildi(Exception):
    """Is iptal bayragi gorulunce firlatilir."""


def _http_kodu(e: BaseException) -> Optional[int]:
    """Istisnadan HTTP durum kodunu cikarir (openai, httpx, botocore)."""
    kod = getattr(e, "status_code", None)
    if isinstance(kod, int):
        return kod
    yanit = getattr(e, "response", None)
    kod = getattr(yanit, "status_code", None)
    if isinstance(kod, int):
        return kod
    if isinstance(yanit, dict):  # botocore ClientError
        kod = yanit.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if isinstance(kod, int):
            return kod
    return None


def _gecici_mi(e: BaseException) -> bool:
    """Hata yeniden denemeye deger mi?

    GECICI (429, ag, 5xx): is olmez. Mesaj ONAYLANMADAN birakilir; devral()
    onu baska bir worker'a verir ve is CHECKPOINT'TEN devam eder. Bitmis
    sayfalar tekrar LLM'e gitmez, yani her deneme daha az yuk bindirir.

    KALICI (bozuk PDF, gecersiz parametre, depoda olmayan anahtar): tekrar
    denemek ayni sonucu verir; isi kapatmak dogrudur.
    """
    if isinstance(e, (redis.ConnectionError, redis.TimeoutError)):
        return True
    kod = _http_kodu(e)
    if kod is not None:
        return kod in GECICI_HTTP
    return type(e).__name__ in GECICI_HATA_ADLARI


@contextmanager
def kalp_atisi(store: JobStore, mesaj_id: str, tuketici: str,
               aralik: Optional[float] = None):
    """Is islenirken arka planda duzenli "yasiyorum" isareti birakir.

    Olmus worker tespiti mesaja en son ne zaman dokunuldugu uzerinden calisir.
    Bu olmadan esikten uzun suren HER is olmus sayilir ve ikinci bir worker
    ayni isi bastan isler — cikti dogru kalir ama LLM bedeli iki katina cikar.

    Redis gecici koparsa atis atlanir, dongu devam eder: tek bir atisi
    kacirmak zararsizdir, esik birkac atislik pay birakacak kadar genistir.
    """
    # modul duzeyinden cagri aninda okunur (testler kisaltabilsin)
    aralik = KALP_ATISI_ARALIK if aralik is None else aralik
    dur = threading.Event()

    def at() -> None:
        while not dur.wait(aralik):
            try:
                store.dokun(mesaj_id, tuketici)
            except redis.RedisError:
                pass  # bir sonraki atis dener

    is_parcacigi = threading.Thread(target=at, daemon=True,
                                    name=f"kalp-{mesaj_id}")
    is_parcacigi.start()
    try:
        yield
    finally:
        dur.set()
        is_parcacigi.join(timeout=5)


def _gorselleri_yukle(is_id: str, sayfa_sonucu: dict) -> dict:
    """PNG bytes'lari R2'ye yazar, sayfa sonucundaki gorselleri anahtarlara
    cevirir. CHECKPOINT'TEN ONCE calisir — modul basindaki yazma sirasi kurali.
    """

    sayac = {"adet": 0, "bayt": 0}

    def yukle(gorseller: list[dict]) -> list[dict]:
        cikti = []
        for g in gorseller:
            key = storage.put_gorsel(is_id, g["ad"], g["png"])
            kayit = {"ad": g["ad"], "key": key, "boyut_bayt": len(g["png"])}
            url = storage.public_url(key)
            if url:
                kayit["url"] = url
            cikti.append(kayit)
            sayac["adet"] += 1
            sayac["bayt"] += len(g["png"])
            gun.ayrinti("gorsel_yuklendi", key=key, bayt=len(g["png"]))
        return cikti

    sonuc = {
        **sayfa_sonucu,
        "sorular": [
            {**q,
             "gorseller": yukle(q["gorseller"]),
             "secenekler": [{**s, "gorseller": yukle(s["gorseller"])}
                            for s in q["secenekler"]]}
            for q in sayfa_sonucu["sorular"]
        ],
    }
    gun.olay("gorseller_yazildi", sayfa=sayfa_sonucu.get("sayfa"),
             adet=sayac["adet"], bayt=sayac["bayt"])
    return sonuc


def isi_yurut(
    store: JobStore,
    is_id: str,
    segment_fn: Optional[Callable] = None,
    obek: int = OBEK,
    tuketici: Optional[str] = None,
) -> str:
    """Tek bir isi bastan sona (veya kaldigi yerden) isler; son durumu dondurur."""
    bilgi = store.durum(is_id)
    if bilgi is None:
        gun.uyari("is_kaydi_yok")
        return "yok"

    # sahibi HEMEN yaz: indirme takilirsa/patlarsa bile "is kimde" bilinsin
    store.sahiplen(is_id, tuketici)

    ham = store.r.hget(store._is(is_id), "params")
    params = json.loads(ham) if ham else {}
    backend = params.get("backend", "openai")
    model = params.get("model")
    zoom = float(params.get("zoom", 2.5))
    is_basi = time.time()

    gun.olay("is_basliyor", pdf_key=bilgi["pdf_key"], dosya=bilgi["dosya_adi"],
             backend=backend, model=model, zoom=zoom,
             sayfalar=params.get("pages") or "hepsi")

    client = None
    if segment_fn is None:
        client, varsayilan = make_client(backend)
        model = model or varsayilan
    segment = segment_fn or get_segment_fn(backend)

    t = time.time()
    pdf_baytlari = storage.get_pdf(bilgi["pdf_key"])
    gun.olay("pdf_indirildi", bayt=len(pdf_baytlari),
             sure_sn=round(time.time() - t, 2))

    doc = pymupdf.open(stream=io.BytesIO(pdf_baytlari), filetype="pdf")
    try:
        indeksler = parse_pages_spec(params.get("pages"), doc.page_count)
        store.basladi(is_id, sayfa_toplam=len(indeksler))

        # kesintiden donus: kayitli sayfalari atla
        bitmis = store.kaydedilmis_sayfa_nolari(is_id)
        kalan = [i for i in indeksler if (i + 1) not in bitmis]
        if bitmis:
            gun.olay("checkpointten_devam", hazir=len(bitmis), kalan=len(kalan),
                     atlanan=sorted(bitmis))
        else:
            gun.olay("sayfalar_secildi", islenecek=len(kalan),
                     pdf_toplam=doc.page_count)

        def isle(page_data) -> None:
            """Tek sayfa: LLM -> kirpma -> R2 -> checkpoint. Sira onemli."""
            no = page_data.page_number
            sayfa_basi = time.time()
            gun.olay("sayfa_basliyor", sayfa=no, blok=len(page_data.blocks),
                     bolge=len(page_data.image_regions),
                     render_bayt=len(page_data.render_png))

            t0 = time.time()
            llm = segment(client, page_data, model=model)
            llm_sure = time.time() - t0
            gun.olay("llm_bitti", sayfa=no, sure_sn=round(llm_sure, 2),
                     soru=len(llm.get("sorular", [])))

            sayfa_sonucu = build_page_result(page_data, llm, bilgi["dosya_adi"])
            yuklenmis = _gorselleri_yukle(is_id, sayfa_sonucu)   # 1) once R2
            store.sayfa_kaydet(is_id, no, yuklenmis)             # 2) sonra Redis

            sayfa_sure = time.time() - sayfa_basi
            gun.olay("sayfa_bitti", sayfa=no, soru=len(yuklenmis["sorular"]),
                     sure_sn=round(sayfa_sure, 2),
                     llm_pay=round(llm_sure / max(sayfa_sure, 1e-9), 3))

        for bas in range(0, len(kalan), obek):
            if store.iptal_mi(is_id):
                gun.uyari("iptal_bayragi_goruldu")
                raise IptalEdildi
            dilim = kalan[bas:bas + obek]

            # render SIRAYLA (PyMuPDF thread-guvenli degil)
            t0 = time.time()
            page_datas = [pdf_loader.analyze_page(doc[i], zoom=zoom) for i in dilim]
            gun.olay("obek_render_edildi", sayfalar=[i + 1 for i in dilim],
                     sure_sn=round(time.time() - t0, 2))

            # LLM + kirpma + yukleme + checkpoint PARALEL. Checkpoint sayfa
            # basina yazilir (obek sonunda degil): cokmede en fazla o an
            # islenen sayfalar kaybolur. redis-py istemcisi thread-guvenlidir.
            if len(page_datas) > 1:
                with ThreadPoolExecutor(max_workers=len(page_datas)) as ex:
                    # baglamli(): thread'e is_id tasinsin, gunlukte iz kopmasin
                    list(ex.map(gunluk.baglamli(isle), page_datas))
            else:
                for pd in page_datas:
                    isle(pd)
    finally:
        doc.close()

    # montaj: saf JSON islemi, kayitli sayfa sonuclarindan yeniden uretilebilir
    sayfalar = store.kaydedilmis_sayfalar(is_id)
    sonuc = assemble([sayfalar[no] for no in sorted(sayfalar)])
    store.tamamlandi(is_id, sonuc)

    gun.olay("is_tamamlandi", sure_sn=round(time.time() - is_basi, 2),
             sayfa=len(sayfalar), test=len(sonuc["testler"]),
             soru=len(sonuc["sorular"]), uyari=len(sonuc["uyarilar"]))
    for uyari in sonuc["uyarilar"]:
        gun.uyari("montaj_uyarisi", metin=uyari)
    return "tamamlandi"


def _yurut_ve_isaretle(store: JobStore, is_id: str, mesaj_id: str,
                       tuketici: str,
                       segment_fn: Optional[Callable] = None,
                       maks_deneme: int = MAKS_DENEME) -> str:
    """isi_yurut'u sarar: kalp atisini surdurur, sonucu is kaydina yazar ve
    isin kuyruktan dusup dusmeyecegine karar verir.

    Kritik nokta ONAYLAMA (XACK): onaylanan mesaj bir daha bulunamaz. Gecici
    bir hatada onaylarsak kaydedilmis sayfalar Redis'te mahsur kalir, is
    "hata" damgasi yer ve yeniden gonderim YENI bir is_id acar — o ana kadar
    odenmis LLM bedeli bosa gider. Bu yuzden gecici hatada onaylamiyoruz.
    """
    with gunluk.is_baglami(is_id):   # bu blokta yazilan her satir is_id tasir
        try:
            with kalp_atisi(store, mesaj_id, tuketici):
                durum = isi_yurut(store, is_id, segment_fn=segment_fn,
                                  tuketici=tuketici)
        except IptalEdildi:
            store.iptal_edildi(is_id)
            gun.olay("is_iptal_edildi")
            durum = "iptal"
        except Exception as e:  # isci sureci cokmemeli
            mesaj = f"{type(e).__name__}: {e}"
            deneme = store.deneme_sayisi(mesaj_id)
            if _gecici_mi(e) and deneme < maks_deneme:
                # ONAYLAMIYORUZ: mesaj beklemede kalir, kalp atisi durur, esik
                # dolunca devral() baska bir worker'a verir ve is kaldigi
                # sayfadan devam eder. Esik ayni zamanda dogal bir beklemedir —
                # rate limit'e aninda geri donmeyiz.
                store.yeniden_denenecek(is_id, mesaj, deneme)
                gun.uyari("yeniden_deneme", deneme=deneme,
                          maks=maks_deneme, sebep=mesaj)
                return "yeniden_denenecek"
            gun.hata("is_basarisiz", izle=True, deneme=deneme, sebep=mesaj)
            store.hata_verdi(is_id, mesaj)
            durum = "hata"
        store.onayla(mesaj_id)
        return durum


def calis(store: Optional[JobStore] = None, tuketici: Optional[str] = None,
          dur_bayragi: Optional[Callable[[], bool]] = None,
          bosta_cikis: Optional[float] = None) -> str:
    """Worker dongusu. Once olmus worker'larin islerini devralir, sonra
    kuyruktan yeni is alir. Cikis sebebini dondurur.

    bosta_cikis verilirse worker o kadar saniye is bulamayinca kendi kendine
    cikar. Denetci'nin actigi GECICI worker'lar boyle sonlanir: yuk dusunce
    fazladan surecler kendiliginden kapanir, kimsenin oldurmesi gerekmez.
    """
    store = store or JobStore()
    tuketici = tuketici or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    gun.olay("worker_basladi", kuyruk=store.stream, bosta_cikis=bosta_cikis)
    son_is = time.time()

    while not (dur_bayragi and dur_bayragi()):
        calisti = False

        for mesaj_id, is_id in store.devral(tuketici):
            gun.olay("is_devralindi", is_id=is_id)
            basla = time.time()
            durum = _yurut_ve_isaretle(store, is_id, mesaj_id, tuketici)
            gun.olay("is_bitti", is_id=is_id, durum=durum,
                     sure_sn=round(time.time() - basla, 2), kaynak="devralma")
            calisti = True

        alinan = store.is_al(tuketici, blok_ms=5000)
        if alinan is not None:
            mesaj_id, is_id = alinan
            gun.olay("is_alindi", is_id=is_id)
            basla = time.time()
            durum = _yurut_ve_isaretle(store, is_id, mesaj_id, tuketici)
            gun.olay("is_bitti", is_id=is_id, durum=durum,
                     sure_sn=round(time.time() - basla, 2), kaynak="kuyruk")
            calisti = True

        if calisti:
            son_is = time.time()
        elif bosta_cikis is not None and time.time() - son_is >= bosta_cikis:
            gun.olay("worker_bosta_cikiyor", bosta_sn=bosta_cikis)
            return "bosta"

    gun.olay("worker_durduruldu")
    return "durduruldu"


def main(argv: Optional[list[str]] = None) -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(
        description="qparser worker: kuyruktan is alir ve isler.")
    ap.add_argument("--tuketici", help="consumer adi (varsayilan: otomatik)")
    ap.add_argument("--bosta-cikis", type=float, metavar="SN",
                    help="bu kadar saniye is gelmezse cik (denetci gecici "
                         "worker'lari boyle kapatir)")
    args = ap.parse_args(argv)

    tuketici = args.tuketici or f"{socket.gethostname()}-{os.getpid()}"
    gunluk.kur("worker", tuketici=tuketici)

    durduruldu = False

    def dur(_signum, _frame):
        nonlocal durduruldu
        durduruldu = True
        gun.olay("kapatma_isareti_alindi")

    signal.signal(signal.SIGINT, dur)
    signal.signal(signal.SIGTERM, dur)

    store = JobStore()
    # Yerel sinyal ya da denetcinin bastigi toplu dur bayragi
    calis(store=store, tuketici=args.tuketici,
          dur_bayragi=lambda: durduruldu or store.dur_mu(),
          bosta_cikis=args.bosta_cikis)
    return 0


if __name__ == "__main__":
    sys.exit(main())
