"""Redis is deposu testleri — GERCEK Redis'e gider (docker compose up -d).

Ayri bir prefix kullanir ve her testte temizler; gercek kuyruga dokunmaz.
Redis erisilemiyorsa tum dosya atlanir.
"""

from __future__ import annotations

import time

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
    is_id = store.gonder("temporary/x/girdi.pdf", "sinav.pdf")
    d = store.durum(is_id)
    assert d["durum"] == "kuyrukta"
    assert d["pdf_key"] == "temporary/x/girdi.pdf"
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


# --- kalp atisi / olu worker tespiti ---------------------------------------

def test_dokunmayan_workerin_isi_devralinir(store):
    """Gercekten olmus worker: mesaja dokunan yok, esik dolmus."""
    is_id = store.gonder("k")
    store.is_al("w1", blok_ms=100)
    time.sleep(0.05)

    devralinan = store.devral("w2", bosta_ms=20)
    assert [i for _, i in devralinan] == [is_id]


def test_dokunan_workerin_uzun_isi_devralinmaz(store):
    """ASIL REGRESYON: eskiden devral() yalnizca 'mesaj 60 sn'dir onaylanmadi'
    diye bakiyordu. Bir is normalde de 60 sn'den uzun surer, dolayisiyla
    IKINCI bir worker calisan isi 'olmus' sanip devraliyor ve ayni sayfalari
    tekrar LLM'e gonderiyordu — cikti dogru kaliyor ama fatura ikiye
    katlaniyordu. Artik olcut sure degil, dokunulmus olmasi."""
    store.gonder("k")
    mesaj_id, _ = store.is_al("w1", blok_ms=100)

    # w1 uzun bir isi isliyor: esikten uzun surer ama duzenli dokunur
    for _ in range(4):
        time.sleep(0.03)
        assert store.dokun(mesaj_id, "w1") is True
        assert store.devral("w2", bosta_ms=25) == []   # w2 calamamali


def test_dokunma_bosta_sayacini_sifirlar(store):
    store.gonder("k")
    mesaj_id, _ = store.is_al("w1", blok_ms=100)
    time.sleep(0.05)

    store.dokun(mesaj_id, "w1")
    assert store.devral("w2", bosta_ms=40) == []       # sayac sifirlandi


def test_onaylanmis_mesaja_dokunulamaz(store):
    """Is bitmisse dokunma False doner — worker 'isi kaybettim' anlar."""
    store.gonder("k")
    mesaj_id, _ = store.is_al("w1", blok_ms=100)
    store.onayla(mesaj_id)

    assert store.dokun(mesaj_id, "w1") is False


def test_esik_kalp_atisindan_belirgin_buyuk(store):
    """Esik atis araligina yakin olursa tek bir gecikmis atis is calinmasina
    yol acar; pesipese birkac atis kacsa bile pay kalmali."""
    from qparser.jobstore import KALP_ATISI_ARALIK, OLU_WORKER_ESIGI_MS

    assert OLU_WORKER_ESIGI_MS / 1000 >= KALP_ATISI_ARALIK * 3


# --- isin sahibi -----------------------------------------------------------

def test_isi_isleyen_worker_kaydedilir(store):
    """"Bu isi kim isliyor" sorusu gunlukte grep'lemeden cevaplanabilmeli."""
    is_id = store.gonder("k")
    assert store.durum(is_id)["tuketici"] is None

    store.sahiplen(is_id, "taban-1")
    assert store.durum(is_id)["tuketici"] == "taban-1"


def test_devralinan_isin_sahibi_guncellenir(store):
    is_id = store.gonder("k")
    store.sahiplen(is_id, "taban-1")
    store.sahiplen(is_id, "gecici-3")

    assert store.durum(is_id)["tuketici"] == "gecici-3"


def test_sahiplenme_baslamadan_once_yazilir(store):
    """Regresyon: sahiplik basladi() icinde yaziliyordu, o da PDF indikten
    SONRA cagriliyor. Indirme patlayan iste sahip hic yazilmiyor, "bu is
    kimde" sorusu tam da en cok gerektigi anda cevapsiz kaliyordu."""
    is_id = store.gonder("k")
    store.sahiplen(is_id, "taban-1")

    d = store.durum(is_id)
    assert d["tuketici"] == "taban-1"
    assert d["durum"] == "kuyrukta"        # henuz islemeye baslamadi


# --- yeniden deneme --------------------------------------------------------

def test_yeniden_denenecek_ise_ttl_konmaz(store):
    """KRITIK: TTL konsa checkpoint'ler suresi dolup silinir ve sonraki
    deneme sayfalari bastan isler — yeniden denemenin butun anlami kacar."""
    is_id = store.gonder("k")
    store.sayfa_kaydet(is_id, 11, {"sayfa": 11, "sorular": []})

    store.yeniden_denenecek(is_id, "RateLimitError: 429", deneme=1)

    assert store.r.ttl(store._is(is_id)) == -1        # -1 = omur sinirsiz
    assert store.r.ttl(store._sayfalar(is_id)) == -1
    assert store.kaydedilmis_sayfa_nolari(is_id) == {11}


def test_yeniden_denenecek_bitis_yazmaz(store):
    """Is hala canli; bitis damgasi vurulursa raporlamada bitmis gorunur."""
    is_id = store.gonder("k")
    store.yeniden_denenecek(is_id, "RateLimitError: 429", deneme=2)

    d = store.durum(is_id)
    assert d["durum"] == "yeniden_denenecek"
    assert d["bitis"] is None
    assert d["deneme"] == 2
    assert "429" in d["hata"]


def test_kalici_hatada_ttl_baslar(store):
    """Karsit durum: is gercekten bittiyse kayit sonsuza kadar durmamali."""
    is_id = store.gonder("k")
    store.hata_verdi(is_id, "ValueError: bozuk")

    assert store.r.ttl(store._is(is_id)) > 0
    assert store.durum(is_id)["bitis"] is not None


def test_deneme_sayisi_teslimle_artar(store):
    store.gonder("k")
    mesaj_id, _ = store.is_al("w1", blok_ms=100)
    assert store.deneme_sayisi(mesaj_id) == 1

    store.devral("w2", bosta_ms=0)
    assert store.deneme_sayisi(mesaj_id) == 2


def test_onaylanan_mesajin_denemesi_sifir(store):
    store.gonder("k")
    mesaj_id, _ = store.is_al("w1", blok_ms=100)
    store.onayla(mesaj_id)

    assert store.deneme_sayisi(mesaj_id) == 0


# --- otomatik olcekleme girdisi --------------------------------------------

def test_kuyruk_derinligi_bekleyen_isi_sayar(store):
    assert store.kuyruk_derinligi() == 0
    store.gonder("k1")
    store.gonder("k2")
    assert store.kuyruk_derinligi() == 2


def test_teslim_edilen_is_derinlige_sayilmaz(store):
    """Olceklemenin girdisi 'kimsenin bakmadigi is'; islenmekte olanin sahibi
    var, yeni worker acmayi gerektirmez."""
    store.gonder("k1")
    store.gonder("k2")
    store.is_al("w1", blok_ms=100)

    assert store.kuyruk_derinligi() == 1
    assert store.bekleyen_sayisi() == 1


# --- toplu durdurma --------------------------------------------------------

def test_dur_bayragi_basilir_ve_temizlenir(store):
    assert store.dur_mu() is False
    store.dur_iste()
    assert store.dur_mu() is True
    store.dur_temizle()
    assert store.dur_mu() is False
