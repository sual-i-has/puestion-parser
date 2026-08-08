"""Redis is deposu testleri — GERCEK Redis'e gider (docker compose up -d).

Ayri bir prefix kullanir ve her testte temizler; gercek kuyruga dokunmaz.
Redis erisilemiyorsa tum dosya atlanir.
"""

from __future__ import annotations

import pytest
import redis

from qparser.jobstore import JobStore

TEST_PREFIX = "qparser_test"


def _redis_var() -> bool:
    try:
        JobStore(prefix=TEST_PREFIX).r.ping()
        return True
    except (redis.ConnectionError, redis.TimeoutError):
        return False


pytestmark = pytest.mark.skipif(
    not _redis_var(), reason="Redis calismiyor (docker compose up -d)")


@pytest.fixture
def store():
    s = JobStore(prefix=TEST_PREFIX)
    s.temizle()
    s._grup_kur()
    yield s
    s.temizle()


# --- is yasam dongusu ------------------------------------------------------

def test_gonderilen_is_kuyrukta_baslar(store):
    is_id = store.gonder("gecici/isler/x/girdi.pdf", "sinav.pdf")
    d = store.durum(is_id)
    assert d["durum"] == "kuyrukta"
    assert d["pdf_key"] == "gecici/isler/x/girdi.pdf"
    assert d["dosya_adi"] == "sinav.pdf"
    assert d["sayfa_islenen"] == 0


def test_olmayan_is_none_doner(store):
    assert store.durum("boyle-bir-is-yok") is None


def test_ilerleme_yuzdesi_hesaplanir(store):
    is_id = store.gonder("k")
    assert store.durum(is_id)["yuzde"] is None  # sayfa sayisi henuz bilinmiyor
    store.basladi(is_id, sayfa_toplam=4)
    store.sayfa_kaydet(is_id, 11, {"sayfa": 11, "sorular": []})
    d = store.durum(is_id)
    assert d["durum"] == "isleniyor"
    assert (d["sayfa_islenen"], d["sayfa_toplam"], d["yuzde"]) == (1, 4, 25.0)


def test_tamamlanan_isin_sonucu_okunur(store):
    is_id = store.gonder("k")
    store.tamamlandi(is_id, {"sorular": [{"soru_no": 1}], "uyarilar": []})
    assert store.durum(is_id)["durum"] == "tamamlandi"
    assert store.sonuc(is_id)["sorular"] == [{"soru_no": 1}]


def test_hata_kaydedilir_ve_is_kaybolmaz(store):
    is_id = store.gonder("k")
    store.hata_verdi(is_id, "RuntimeError: token siniri")
    d = store.durum(is_id)
    assert d["durum"] == "hata"
    assert "token siniri" in d["hata"]


def test_biten_ise_ttl_konur(store):
    """Redis calisan isin defteri; biten is sonsuza kadar durmamali."""
    is_id = store.gonder("k")
    assert store.r.ttl(store._is(is_id)) == -1  # suresiz
    store.tamamlandi(is_id, {})
    assert store.r.ttl(store._is(is_id)) > 0


# --- sayfa checkpoint'leri -------------------------------------------------

def test_kaydedilen_sayfa_geri_okunur(store):
    is_id = store.gonder("k")
    sayfa = {"sayfa": 11, "sorular": [{"soru_no": 1, "metin": "$x^{2}$"}],
             "cevap_anahtari": []}
    store.sayfa_kaydet(is_id, 11, sayfa)
    assert store.kaydedilmis_sayfalar(is_id) == {11: sayfa}
    assert store.kaydedilmis_sayfa_nolari(is_id) == {11}


def test_ayni_sayfa_iki_kez_islenirse_sayac_sismez(store):
    """Cokme sonrasi bir sayfa tekrar islenebilir; bu zararsiz olmali."""
    is_id = store.gonder("k")
    store.basladi(is_id, sayfa_toplam=2)
    store.sayfa_kaydet(is_id, 11, {"sayfa": 11})
    store.sayfa_kaydet(is_id, 11, {"sayfa": 11})
    assert store.durum(is_id)["sayfa_islenen"] == 1


def test_devam_ederken_bitmis_sayfalar_atlanir(store):
    """Kesintiden donus senaryosu."""
    is_id = store.gonder("k")
    store.basladi(is_id, sayfa_toplam=4)
    for no in (11, 12):
        store.sayfa_kaydet(is_id, no, {"sayfa": no})

    hedef = {11, 12, 13, 14}
    kalan = hedef - store.kaydedilmis_sayfa_nolari(is_id)
    assert kalan == {13, 14}


# --- iptal (kooperatif) ----------------------------------------------------

def test_iptal_bayragi_okunur(store):
    is_id = store.gonder("k")
    assert store.iptal_mi(is_id) is False
    assert store.iptal_iste(is_id) is True
    assert store.iptal_mi(is_id) is True
    assert store.durum(is_id)["iptal_istendi"] is True


def test_olmayan_is_iptal_edilemez(store):
    assert store.iptal_iste("yok") is False


def test_iptal_edilen_is_durumu(store):
    is_id = store.gonder("k")
    store.iptal_iste(is_id)
    store.iptal_edildi(is_id)
    assert store.durum(is_id)["durum"] == "iptal"


# --- kuyruk ----------------------------------------------------------------

def test_is_kuyruktan_alinir(store):
    is_id = store.gonder("k")
    alinan = store.is_al("w1", blok_ms=100)
    assert alinan is not None
    _, alinan_id = alinan
    assert alinan_id == is_id


def test_bos_kuyruk_none_doner(store):
    assert store.is_al("w1", blok_ms=100) is None


def test_ayni_is_iki_worker_a_verilmez(store):
    store.gonder("k")
    assert store.is_al("w1", blok_ms=100) is not None
    assert store.is_al("w2", blok_ms=100) is None


def test_onaylanmayan_is_bekleyende_kalir(store):
    store.gonder("k")
    store.is_al("w1", blok_ms=100)
    assert store.bekleyen_sayisi() == 1


def test_onaylanan_is_bekleyenden_duser(store):
    store.gonder("k")
    mesaj_id, _ = store.is_al("w1", blok_ms=100)
    store.onayla(mesaj_id)
    assert store.bekleyen_sayisi() == 0


def test_olmus_workerin_isi_devralinir(store):
    """Kuyrugun Stream olmasinin sebebi: w1 isi alip cokerse is kaybolmamali."""
    is_id = store.gonder("k")
    store.is_al("w1", blok_ms=100)  # w1 aldi ve "coktu" (onaylamadi)

    devralinan = store.devral("w2", bosta_ms=0)
    assert [i for _, i in devralinan] == [is_id]

    mesaj_id = devralinan[0][0]
    store.onayla(mesaj_id)
    assert store.bekleyen_sayisi() == 0


def test_workerin_gercek_blok_suresiyle_beklenebilir(store):
    """Regresyon: redis-py 8 varsayilan 5 sn soket zaman asimi koyuyor;
    worker'in blok suresi (5000 ms) ona esitti ve is_al TimeoutError
    firlatiyordu. Testler kisa blok kullandigi icin gorunmemisti."""
    from qparser.jobstore import VARSAYILAN_BLOK_MS

    assert store.is_al("w1", blok_ms=VARSAYILAN_BLOK_MS) is None  # patlamamali


def test_soket_zaman_asimini_asan_blok_reddedilir(store):
    from qparser.jobstore import SOKET_ZAMAN_ASIMI

    with pytest.raises(ValueError, match="soket zaman asimindan"):
        store.is_al("w1", blok_ms=int(SOKET_ZAMAN_ASIMI * 1000))


def test_saglikli_workerin_isi_devralinmaz(store):
    """bosta_ms dolmadan devralma olmamali, yoksa ayni is iki kez islenir."""
    store.gonder("k")
    store.is_al("w1", blok_ms=100)
    assert store.devral("w2", bosta_ms=60_000) == []
