"""Uctan uca worker testleri — GERCEK Redis + GERCEK R2, kayitli LLM cevaplari.

Tek sahte parca LLM'dir (fixture). PDF gercekten R2'ye yuklenir, gorseller
gercekten R2'ye yazilir, checkpoint gercekten Redis'e duser.

Ilgisi olan her sey calisir durumda degilse dosya atlanir.
"""

from __future__ import annotations

import uuid

import pytest
import redis

from qparser import storage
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
    gecici_id = f"_test_{uuid.uuid4().hex[:12]}"
    key = storage.put_pdf(gecici_id, PDF_YOLU.read_bytes(), "ayt.pdf")
    yield key
    storage.delete_prefix(f"{storage.GECICI_PREFIX}/{gecici_id}/")


@pytest.fixture
def is_id(store, pdf_key):
    """Isi kuyruga koyar, sonunda uretilen gorselleri temizler."""
    _id = store.gonder(pdf_key, dosya_adi="ayt.pdf", params={"pages": "11-14"})
    yield _id
    storage.delete_prefix(f"{storage.URUN_PREFIX}/{_id}/")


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
        assert g["key"].startswith(f"{storage.URUN_PREFIX}/{is_id}/")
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


# --- hatali girdi ----------------------------------------------------------

def test_olmayan_is_sessizce_gecilir(store):
    assert isi_yurut(store, "boyle-bir-is-yok") == "yok"
