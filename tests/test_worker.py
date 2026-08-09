"""Uctan uca worker testleri — GERCEK Redis + GERCEK R2, kayitli LLM cevaplari.

Tek sahte parca LLM'dir (fixture). PDF gercekten R2'ye yuklenir, gorseller
gercekten R2'ye yazilir, checkpoint gercekten Redis'e duser.

Ilgisi olan her sey calisir durumda degilse dosya atlanir.
"""

from __future__ import annotations

import threading
import time
import uuid

import pytest
import redis

from qparser import storage, worker
from qparser.jobstore import JobStore
from qparser.worker import IptalEdildi, isi_yurut
from tests.yardimci import PDF_YOLU, fixture_segment_fn

TEST_PREFIX = "qparser_test_worker"


def _redis_var() -> bool:
    try:
        JobStore(prefix=TEST_PREFIX).r.ping()
        return True
    except (redis.ConnectionError, redis.TimeoutError):
        return False


pytestmark = pytest.mark.skipif(
    not (_redis_var() and storage.is_configured() and PDF_YOLU.exists()),
    reason="Redis / R2 / sample PDF gerekli")


@pytest.fixture
def store():
    s = JobStore(prefix=TEST_PREFIX)
    s.temizle()
    s._grup_kur()
    yield s
    s.temizle()


@pytest.fixture(scope="module")
def pdf_key():
    """PDF'i R2'ye bir kez yukler; testler ayni anahtari paylasir (yukleme
    yavas, is id'sinden bagimsiz)."""
    ad = f"_test_{uuid.uuid4().hex[:12]}_ayt.pdf"
    key = storage.put_pdf(ad, PDF_YOLU.read_bytes())
    yield key
    storage.delete(key)


@pytest.fixture
def is_id(store, pdf_key):
    """Isi kuyruga koyar, sonunda uretilen gorselleri temizler."""
    _id = store.gonder(pdf_key, dosya_adi="ayt.pdf", params={"pages": "11-14"})
    yield _id
    storage.delete_prefix(storage.is_gorsel_oneki(_id))


# --- mutlu yol -------------------------------------------------------------

def test_is_bastan_sona_islenir(store, is_id):
    assert isi_yurut(store, is_id, segment_fn=fixture_segment_fn()) == "tamamlandi"

    d = store.durum(is_id)
    assert d["durum"] == "tamamlandi"
    assert (d["sayfa_islenen"], d["sayfa_toplam"], d["yuzde"]) == (4, 4, 100.0)

    sonuc = store.sonuc(is_id)
    assert [t["id"] for t in sonuc["testler"]] == ["t1", "t2"]
    assert len(sonuc["sorular"]) == 20
    assert sonuc["uyarilar"] == []


def test_cevap_anahtari_sayfalar_arasi_uygulanir(store, is_id):
    """Montaj worker uzerinden de dogru calismali: anahtar s12'de, sorular s11'de."""
    isi_yurut(store, is_id, segment_fn=fixture_segment_fn())
    sorular = store.sonuc(is_id)["sorular"]
    s11 = {q["soru_no"]: q for q in sorular if q["kaynak"]["sayfa"] == 11}
    assert s11[1]["cevap"] == "C"
    assert all(q["cevap"] is not None for q in sorular)


def test_gorseller_r2ye_yazilir_redise_degil(store, is_id):
    isi_yurut(store, is_id, segment_fn=fixture_segment_fn())
    gorseller = [g for q in store.sonuc(is_id)["sorular"] for g in q["gorseller"]]
    assert len(gorseller) == 11

    for g in gorseller:
        assert "png" not in g                      # bayt Redis'e girmemeli
        assert g["key"].startswith(storage.is_gorsel_oneki(is_id))
        assert storage.exists(g["key"])            # gercekten depoda

    png = storage.get(gorseller[0]["key"])
    assert png.startswith(b"\x89PNG")


# --- kesintiden devam ------------------------------------------------------

def test_cokme_sonrasi_kaldigi_sayfadan_devam_eder(store, is_id):
    """Asil iddia: 3. sayfada cokulurse ilk ikisi tekrar LLM'e GITMEZ."""
    kayitli = fixture_segment_fn()
    cagrilan: list[int] = []

    def ucuncude_cok(client, page_data, model=None, **kw):
        if len(cagrilan) == 2:
            raise RuntimeError("simule edilmis cokme")
        cagrilan.append(page_data.page_number)
        return kayitli(client, page_data, model)

    with pytest.raises(RuntimeError, match="simule edilmis cokme"):
        isi_yurut(store, is_id, segment_fn=ucuncude_cok, obek=1)

    assert store.kaydedilmis_sayfa_nolari(is_id) == {11, 12}
    assert store.durum(is_id)["sayfa_islenen"] == 2

    # yeni worker devraldi
    ikinci_turda: list[int] = []

    def sayarak(client, page_data, model=None, **kw):
        ikinci_turda.append(page_data.page_number)
        return kayitli(client, page_data, model)

    assert isi_yurut(store, is_id, segment_fn=sayarak) == "tamamlandi"

    assert ikinci_turda == [13, 14]          # 11 ve 12 tekrar islenmedi
    assert store.durum(is_id)["sayfa_islenen"] == 4


def test_kesintili_ve_kesintisiz_cikti_ayni(store, is_id):
    """Checkpoint'ten devam eden is, hic kesilmemis is ile ayni sonucu vermeli."""
    kayitli = fixture_segment_fn()

    def bir_kez_cok(client, page_data, model=None, **kw):
        if page_data.page_number == 13 and not getattr(bir_kez_cok, "oldu", False):
            bir_kez_cok.oldu = True
            raise RuntimeError("simule edilmis cokme")
        return kayitli(client, page_data, model)

    with pytest.raises(RuntimeError):
        isi_yurut(store, is_id, segment_fn=bir_kez_cok, obek=1)
    isi_yurut(store, is_id, segment_fn=bir_kez_cok, obek=1)
    kesintili = store.sonuc(is_id)

    # ayni isi sifirdan, kesintisiz calistir
    store.r.delete(store._sayfalar(is_id), store._sonuc(is_id))
    isi_yurut(store, is_id, segment_fn=kayitli)
    kesintisiz = store.sonuc(is_id)

    assert kesintili["testler"] == kesintisiz["testler"]
    assert kesintili["uyarilar"] == kesintisiz["uyarilar"]
    assert kesintili["sorular"] == kesintisiz["sorular"]


# --- iptal -----------------------------------------------------------------

def test_iptal_sayfa_sinirinda_devreye_girer(store, is_id):
    store.iptal_iste(is_id)
    with pytest.raises(IptalEdildi):
        isi_yurut(store, is_id, segment_fn=fixture_segment_fn(), obek=1)
    assert store.kaydedilmis_sayfa_nolari(is_id) == set()  # hic sayfa islenmedi


def test_ilk_obek_sonrasi_iptal(store, is_id):
    """Iptal anlik degil: o an islenen obek biter, sonrasi durur."""
    kayitli = fixture_segment_fn()

    def isle_ve_iptal_iste(client, page_data, model=None, **kw):
        if page_data.page_number == 11:
            store.iptal_iste(is_id)
        return kayitli(client, page_data, model)

    with pytest.raises(IptalEdildi):
        isi_yurut(store, is_id, segment_fn=isle_ve_iptal_iste, obek=1)

    assert store.kaydedilmis_sayfa_nolari(is_id) == {11}


# --- kalp atisi (cift islemeye karsi) --------------------------------------

def test_islenen_is_baska_worker_tarafindan_calinmaz(store, is_id, monkeypatch):
    """ASIL REGRESYON — iki worker calisirken ortaya cikan para kaybi.

    Devralma olcutu "mesaj X saniyedir onaylanmadi" oldugu icin, X'ten uzun
    suren her is olmus sanilip ikinci worker tarafindan bastan isleniyordu.
    Cikti bozulmuyordu (anahtarlar deterministik) ama ayni sayfalar iki kez
    LLM'e gidiyordu. Kalp atisi bunu keser.
    """
    monkeypatch.setattr(worker, "KALP_ATISI_ARALIK", 0.02)
    kayitli = fixture_segment_fn()
    mesaj_id, _ = store.is_al("w1", blok_ms=1000)
    calindi: list[int] = []

    def yavas(client, page_data, model=None, **kw):
        time.sleep(0.15)                                  # esikten uzun surer
        if store.devral("w2", bosta_ms=60):               # w2 calmayi dener
            calindi.append(page_data.page_number)
        return kayitli(client, page_data, model)

    durum = worker._yurut_ve_isaretle(store, is_id, mesaj_id, "w1",
                                      segment_fn=yavas)

    assert durum == "tamamlandi"
    assert calindi == []


def test_is_bitince_kalp_atisi_durur(store, is_id):
    """Atis surerse biten isin mesaji surekli 'taze' kalir ve gercek bir
    cokmede kimse devralamaz."""
    onceki = threading.active_count()
    mesaj_id, _ = store.is_al("w1", blok_ms=1000)

    worker._yurut_ve_isaretle(store, is_id, mesaj_id, "w1",
                              segment_fn=fixture_segment_fn())

    assert threading.active_count() <= onceki


def test_kalp_atisi_redis_kopmasinda_isi_dusurmez(store, is_id):
    """Gecici bir Redis hatasi tum isi cope atmamali: atis atlanir, devam."""
    mesaj_id, _ = store.is_al("w1", blok_ms=1000)
    cagri = {"n": 0}

    def patlayan_dokun(*_a, **_kw):
        cagri["n"] += 1
        raise redis.ConnectionError("gecici kopma")

    with worker.kalp_atisi(_SahteDokun(store, patlayan_dokun), mesaj_id,
                           "w1", aralik=0.01):
        time.sleep(0.05)

    assert cagri["n"] > 0          # gercekten denendi
    assert store.durum(is_id) is not None


class _SahteDokun:
    """dokun() disinda her seyi gercek store'a devreden ince sarmalayici."""

    def __init__(self, store, dokun):
        self._store = store
        self.dokun = dokun

    def __getattr__(self, ad):
        return getattr(self._store, ad)


# --- gecici hata: is olmez, kaldigi yerden devam eder ----------------------

class SahteRateLimit(Exception):
    """openai.RateLimitError'un testteki karsiligi (status_code=429)."""
    status_code = 429


def test_rate_limit_isi_oldurmez(store, is_id):
    """429 bir hata degil, "yavasla" demektir. Is kuyrukta kalmali."""
    mesaj_id, _ = store.is_al("w1", blok_ms=1000)

    def hep_429(client, page_data, model=None, **kw):
        raise SahteRateLimit("rate limit")

    durum = worker._yurut_ve_isaretle(store, is_id, mesaj_id, "w1",
                                      segment_fn=hep_429)

    assert durum == "yeniden_denenecek"
    assert store.durum(is_id)["durum"] == "yeniden_denenecek"


def test_rate_limitte_mesaj_onaylanmaz(store, is_id):
    """ASIL MESELE: onaylanan mesaj bir daha bulunamaz; islenmis sayfalara
    donecek kimse kalmaz ve odenmis LLM bedeli bosa gider."""
    mesaj_id, _ = store.is_al("w1", blok_ms=1000)

    def hep_429(client, page_data, model=None, **kw):
        raise SahteRateLimit("rate limit")

    worker._yurut_ve_isaretle(store, is_id, mesaj_id, "w1", segment_fn=hep_429)

    assert store.bekleyen_sayisi() == 1                  # hala kuyrukta
    assert [i for _, i in store.devral("w2", bosta_ms=0)] == [is_id]


def test_rate_limit_sonrasi_islenmis_sayfalar_korunur(store, is_id):
    """40 sayfanin 35'i bitmisken 429 yerse o 35 sayfa tekrar LLM'e GITMEMELI."""
    kayitli = fixture_segment_fn()
    mesaj_id, _ = store.is_al("w1", blok_ms=1000)

    def ucuncude_429(client, page_data, model=None, **kw):
        if page_data.page_number >= 13:
            raise SahteRateLimit("rate limit")
        return kayitli(client, page_data, model)

    worker._yurut_ve_isaretle(store, is_id, mesaj_id, "w1",
                              segment_fn=ucuncude_429, maks_deneme=5)
    assert store.kaydedilmis_sayfa_nolari(is_id) == {11, 12}

    # limit gecti, baska worker devraldi
    devralinan = store.devral("w2", bosta_ms=0)
    ikinci_turda: list[int] = []

    def sayarak(client, page_data, model=None, **kw):
        ikinci_turda.append(page_data.page_number)
        return kayitli(client, page_data, model)

    durum = worker._yurut_ve_isaretle(store, is_id, devralinan[0][0], "w2",
                                      segment_fn=sayarak)

    assert durum == "tamamlandi"
    assert ikinci_turda == [13, 14]              # 11-12 tekrar istenmedi
    assert len(store.sonuc(is_id)["sorular"]) == 20


def test_kalici_hata_yeniden_denenmez(store, is_id):
    """Bozuk girdi her denemede ayni sonucu verir; kuyrukta tutmak bosuna."""
    mesaj_id, _ = store.is_al("w1", blok_ms=1000)

    def bozuk(client, page_data, model=None, **kw):
        raise ValueError("sema disi LLM cevabi")

    durum = worker._yurut_ve_isaretle(store, is_id, mesaj_id, "w1",
                                      segment_fn=bozuk)

    assert durum == "hata"
    assert store.bekleyen_sayisi() == 0          # onaylandi, kuyruktan dustu


def test_deneme_ust_sinirinda_pes_edilir(store, is_id):
    """Limit gunlerce surerse is sonsuza kadar donup durmamali."""
    mesaj_id, _ = store.is_al("w1", blok_ms=1000)

    def hep_429(client, page_data, model=None, **kw):
        raise SahteRateLimit("rate limit")

    durum = worker._yurut_ve_isaretle(store, is_id, mesaj_id, "w1",
                                      segment_fn=hep_429, maks_deneme=1)

    assert durum == "hata"
    assert store.bekleyen_sayisi() == 0


def test_kalp_atisi_deneme_sayacini_sismez(store, is_id):
    """Sayac 'kacinci deneme' olmali; atislar sayilirsa is birkac saniyede
    ust sinira dayanir ve gercekten denenmeden pes edilir."""
    mesaj_id, _ = store.is_al("w1", blok_ms=1000)
    assert store.deneme_sayisi(mesaj_id) == 1

    for _ in range(5):
        store.dokun(mesaj_id, "w1")

    assert store.deneme_sayisi(mesaj_id) == 1


@pytest.mark.parametrize("istisna, gecici", [
    (SahteRateLimit("429"), True),
    (redis.ConnectionError("kopma"), True),
    (ValueError("bozuk sema"), False),
    (KeyError("eksik alan"), False),
])
def test_hata_siniflandirmasi(istisna, gecici):
    assert worker._gecici_mi(istisna) is gecici


def test_saglayici_5xx_gecicidir():
    class Sunucu(Exception):
        status_code = 503
    assert worker._gecici_mi(Sunucu()) is True


def test_istemci_4xx_kalicidir():
    """400/404 girdinin yanlis oldugunu soyler; tekrar denemek anlamsiz."""
    class Istek(Exception):
        status_code = 400
    assert worker._gecici_mi(Istek()) is False


# --- denetci ile konusan dongu ---------------------------------------------

def test_bosta_kalan_gecici_worker_kendi_kendine_cikar(store):
    """Olcek asagi bu sekilde olur: denetci fazla sureci oldurmez, worker
    isi kalmayinca kendi cikar (Windows'ta alt surece SIGTERM yok)."""
    assert worker.calis(store=store, tuketici="w1", bosta_cikis=0.1) == "bosta"


def test_taban_worker_bosta_kalinca_cikmaz(store):
    """bosta_cikis verilmezse worker sonsuza kadar bekler; yoksa kuyruga
    bakan kimse kalmaz."""
    tur = {"n": 0}

    def iki_turdan_sonra_dur():
        tur["n"] += 1
        return tur["n"] > 2

    assert worker.calis(store=store, tuketici="w1",
                        dur_bayragi=iki_turdan_sonra_dur) == "durduruldu"


def test_toplu_dur_bayragi_workeri_durdurur(store):
    """Denetci kapanirken bunu basar; cikis her zaman is sinirindadir."""
    store.dur_iste()
    assert worker.calis(store=store, tuketici="w1",
                        dur_bayragi=store.dur_mu) == "durduruldu"


# --- hatali girdi ----------------------------------------------------------

def test_olmayan_is_sessizce_gecilir(store):
    assert isi_yurut(store, "boyle-bir-is-yok") == "yok"


def test_is_alinir_alinmaz_sahiplenilir(store, is_id):
    """PDF indirilemese bile "bu is kimde" cevaplanabilmeli."""
    store.r.hset(store._is(is_id), "pdf_key", "temporary/olmayan-dosya.pdf")

    with pytest.raises(Exception):
        isi_yurut(store, is_id, tuketici="taban-1")

    assert store.durum(is_id)["tuketici"] == "taban-1"
