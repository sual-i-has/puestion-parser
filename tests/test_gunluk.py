"""Gunlukleme testleri — gercek dosyaya yazar (tmp_path), altyapi gerektirmez.

Format sozlesmesi burada korunur: gunluk ileride gorsellestirilecek, yani
satirlarin ayristirilabilir kalmasi bir OZELLIKTIR, sunum detayi degil.
"""

from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest

from qparser import gunluk


@pytest.fixture(autouse=True)
def kok_logger_temiz():
    """Her test kendi yapilandirmasiyla ossun; kalinti handler kalmasin."""
    kok = logging.getLogger()
    eski_handler, eski_seviye = list(kok.handlers), kok.level
    yield
    for h in list(kok.handlers):
        h.close()
        kok.removeHandler(h)
    for h in eski_handler:
        kok.addHandler(h)
    kok.setLevel(eski_seviye)


def satirlar(dosya) -> list[dict]:
    """JSONL dosyasini ayristirir — gorsellestirmenin yapacagi seyin aynisi."""
    return [json.loads(s) for s in
            dosya.read_text(encoding="utf-8").splitlines() if s.strip()]


def olaylar(dosya, ad: str) -> list[dict]:
    return [s for s in satirlar(dosya) if s["olay"] == ad]


# --- dosya duzeni ----------------------------------------------------------

def test_tek_dosyaya_yazilir(tmp_path):
    """Butun surecler ayni dosyada bulussun diye ad SURECTEN bagimsizdir."""
    a = gunluk.kur("worker", tuketici="taban-1", dizin=str(tmp_path), konsol=False)
    b = gunluk.kur("grpc", dizin=str(tmp_path), konsol=False)

    assert a == b
    assert a.name == f"qparser-{date.today().isoformat()}.jsonl"


def test_ayni_dosyaya_ekler_ustune_yazmaz(tmp_path):
    """Ikinci surec acildiginda birincinin satirlari silinmemeli."""
    dosya = gunluk.kur("grpc", dizin=str(tmp_path), konsol=False)
    gunluk.al("x").olay("birinci")
    gunluk.kur("worker", tuketici="taban-1", dizin=str(tmp_path), konsol=False)
    gunluk.al("x").olay("ikinci")

    adlar = [s["olay"] for s in satirlar(dosya)]
    assert "birinci" in adlar and "ikinci" in adlar


def test_tekrar_kurulunca_cift_yazmaz(tmp_path):
    dosya = gunluk.kur("grpc", dizin=str(tmp_path), konsol=False)
    gunluk.kur("grpc", dizin=str(tmp_path), konsol=False)
    gunluk.al("x").olay("tek_satir")

    assert len(olaylar(dosya, "tek_satir")) == 1


# --- satir bicimi ----------------------------------------------------------

def test_her_satir_gecerli_json(tmp_path):
    dosya = gunluk.kur("worker", tuketici="taban-1", dizin=str(tmp_path),
                       konsol=False)
    gunluk.al("worker").olay("llm_bitti", sayfa=11, sure_sn=24.1, soru=5)

    for satir in satirlar(dosya):        # json.loads patlarsa test duser
        assert "ts" in satir and "olay" in satir


def test_ortak_alanlar_her_satirda(tmp_path):
    dosya = gunluk.kur("worker", tuketici="taban-1", dizin=str(tmp_path),
                       konsol=False)
    gunluk.al("worker").olay("sayfa_bitti", sayfa=11)

    s = olaylar(dosya, "sayfa_bitti")[0]
    assert s["surec"] == "worker"
    assert s["tuketici"] == "taban-1"
    assert s["seviye"] == "INFO"
    assert isinstance(s["pid"], int)
    assert s["ts"].endswith("+00:00")     # UTC, ayristirilabilir


def test_olay_alanlari_tipli_kalir(tmp_path):
    """Gorsellestirme sayilari sayi olarak istiyor; metne cevrilmemeli."""
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    gunluk.al("worker").olay("llm_bitti", sayfa=11, sure_sn=24.1, soru=5)

    s = olaylar(dosya, "llm_bitti")[0]
    assert s["sayfa"] == 11 and isinstance(s["sayfa"], int)
    assert s["sure_sn"] == 24.1 and isinstance(s["sure_sn"], float)


def test_liste_alani_korunur(tmp_path):
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    gunluk.al("worker").olay("obek_render_edildi", sayfalar=[11, 12, 13])

    assert olaylar(dosya, "obek_render_edildi")[0]["sayfalar"] == [11, 12, 13]


def test_ortak_alanlar_ezilemez(tmp_path):
    """Cagiran yanlislikla 'surec' gecerse satirin kimligi bozulmamali."""
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    gunluk.al("worker").olay("deneme", surec="sahte", pid=0)

    s = olaylar(dosya, "deneme")[0]
    assert s["surec"] == "worker"
    assert s["pid"] != 0


def test_cakisan_alan_adi_patlatmaz(tmp_path):
    """Regresyon: 'seviye'/'olay' adli bir alan ic parametrelerle cakisip
    TypeError firlatiyordu. Gunluk cagrisi uygulamayi asla dusurmemeli."""
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    gunluk.al("worker").olay("deneme", seviye="KRITIK", olay="baska",
                             exc_info="x")

    s = olaylar(dosya, "deneme")[0]
    assert s["seviye"] == "INFO"


def test_turkce_karakter_bozulmaz(tmp_path):
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    gunluk.al("worker").uyari("montaj_uyarisi", metin="şık eksik ÇĞİÖŞÜ")

    assert olaylar(dosya, "montaj_uyarisi")[0]["metin"] == "şık eksik ÇĞİÖŞÜ"


def test_seviyeler_ayirt_edilir(tmp_path):
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    g = gunluk.al("worker")
    g.olay("a")
    g.uyari("b")
    g.hata("c")

    seviyeler = {s["olay"]: s["seviye"] for s in satirlar(dosya)}
    assert (seviyeler["a"], seviyeler["b"], seviyeler["c"]) == \
        ("INFO", "WARNING", "ERROR")


def test_hata_izi_satira_girer(tmp_path):
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    try:
        raise ValueError("bozuk sema")
    except ValueError:
        gunluk.al("worker").hata("is_basarisiz", izle=True, deneme=3)

    s = olaylar(dosya, "is_basarisiz")[0]
    assert s["deneme"] == 3
    assert "ValueError: bozuk sema" in s["traceback"]


def test_asiri_uzun_satir_kisaltilir(tmp_path):
    """Tek bir dev satir hem dosyayi sisirir hem de atomik yazmayi bozar."""
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    gunluk.al("worker").hata("is_basarisiz", sebep="x" * 50_000)

    ham = dosya.read_text(encoding="utf-8").splitlines()
    assert all(len(s) <= gunluk.MAKS_SATIR for s in ham)


# --- is kimligi ------------------------------------------------------------

def test_baglam_disinda_is_id_yok(tmp_path):
    dosya = gunluk.kur("grpc", dizin=str(tmp_path), konsol=False)
    gunluk.al("grpc").olay("grpc_dinliyor", port=50051)

    assert "is_id" not in olaylar(dosya, "grpc_dinliyor")[0]


def test_baglam_icinde_is_id_yazar(tmp_path):
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    with gunluk.is_baglami("abc123"):
        gunluk.al("worker").olay("sayfa_bitti", sayfa=11)

    assert olaylar(dosya, "sayfa_bitti")[0]["is_id"] == "abc123"


def test_baglam_cikista_temizlenir(tmp_path):
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    with gunluk.is_baglami("abc123"):
        pass
    gunluk.al("worker").olay("sonraki")

    assert "is_id" not in olaylar(dosya, "sonraki")[0]


def test_ic_ice_baglam_geri_doner(tmp_path):
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    g = gunluk.al("worker")
    with gunluk.is_baglami("dis"):
        with gunluk.is_baglami("ic"):
            g.olay("icerideyim")
        g.olay("disaridayim")

    assert olaylar(dosya, "icerideyim")[0]["is_id"] == "ic"
    assert olaylar(dosya, "disaridayim")[0]["is_id"] == "dis"


def test_baglam_is_bilmeyen_modullere_de_isler(tmp_path):
    """storage.py "is" kavramini bilmez ama satirlari yine de etiketlenmeli."""
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    with gunluk.is_baglami("xyz789"):
        logging.getLogger("qparser.storage").warning("yeniden deneniyor")

    assert satirlar(dosya)[-1]["is_id"] == "xyz789"


# --- thread'ler ------------------------------------------------------------

def test_thread_havuzunda_is_id_kaybolmaz(tmp_path):
    """ASIL TUZAK: ThreadPoolExecutor yeni thread'i BOS baglamla baslatir.
    Sarilmazsa paralel islenen sayfalarin satirlarinda is_id kaybolur — tam da
    izin en cok gerektigi yerde kopar."""
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)

    def sayfa_isle(no):
        gunluk.al("worker").olay("sayfa_bitti", sayfa=no)

    with gunluk.is_baglami("is42"):
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(gunluk.baglamli(sayfa_isle), range(4)))

    bitenler = olaylar(dosya, "sayfa_bitti")
    assert len(bitenler) == 4
    assert all(s["is_id"] == "is42" for s in bitenler)


def test_ayni_sarmal_es_zamanli_cagrilabilir(tmp_path):
    """Regresyon: sarmalayici tek bir Context nesnesini paylasirsa ikinci
    thread "cannot enter context: is already entered" ile patlar. Paralel
    sayfa isleme tam olarak boyle calisiyor."""
    gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    engel = threading.Barrier(4)

    def bekle_ve_calis(_):
        engel.wait(timeout=5)            # dordu de AYNI ANDA icerde olsun
        gunluk.al("worker").olay("tamam")

    with gunluk.is_baglami("is42"):
        sarmal = gunluk.baglamli(bekle_ve_calis)
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(sarmal, range(4)))   # patlamamali


def test_sarilmadan_baglam_tasinmaz(tmp_path):
    """baglamli() gercekten gerekli mi — evet. Karsit kanit."""
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)

    with gunluk.is_baglami("is42"):
        with ThreadPoolExecutor(max_workers=2) as ex:
            list(ex.map(lambda n: gunluk.al("worker").olay("sayfa_bitti",
                                                           sayfa=n), range(2)))

    assert all("is_id" not in s for s in olaylar(dosya, "sayfa_bitti"))


# --- eski dosya temizligi --------------------------------------------------

def test_eski_gunlukler_silinir(tmp_path):
    bugun = date.today()
    for gun_once in (0, 5, 40):
        (tmp_path / f"qparser-{bugun - timedelta(days=gun_once)}.jsonl").write_text("{}")

    silinen = gunluk.eskileri_sil(str(tmp_path), gun_sayisi=30)

    assert silinen == 1
    kalanlar = sorted(p.name for p in tmp_path.glob("*.jsonl"))
    assert len(kalanlar) == 2


def test_yabanci_dosyalara_dokunulmaz(tmp_path):
    (tmp_path / "onemli-notlar.jsonl").write_text("{}")
    (tmp_path / "qparser-bozukad.jsonl").write_text("{}")

    gunluk.eskileri_sil(str(tmp_path), gun_sayisi=0)

    assert (tmp_path / "onemli-notlar.jsonl").exists()
    assert (tmp_path / "qparser-bozukad.jsonl").exists()


# --- gurultu ---------------------------------------------------------------

def test_kutuphane_gurultusu_bastirilir(tmp_path):
    """botocore INFO'da her HTTP istegini yazar; gercek gunlugu bogar."""
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    logging.getLogger("botocore.endpoint").info("HTTP istegi gonderiliyor")
    gunluk.al("worker").olay("sayfa_bitti")

    adlar = [s["olay"] for s in satirlar(dosya)]
    assert "HTTP istegi gonderiliyor" not in adlar
    assert "sayfa_bitti" in adlar


def test_kutuphane_hatasi_yine_de_gorunur(tmp_path):
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    logging.getLogger("botocore.endpoint").error("baglanti koptu")

    assert "baglanti koptu" in [s["olay"] for s in satirlar(dosya)]


def test_debug_seviyesinde_ayrinti_acilir(tmp_path):
    dosya = gunluk.kur("worker", dizin=str(tmp_path), seviye="DEBUG",
                       konsol=False)
    gunluk.al("worker").ayrinti("gorsel_yuklendi", bayt=4096)

    assert olaylar(dosya, "gorsel_yuklendi")[0]["bayt"] == 4096


def test_info_seviyesinde_ayrinti_yazilmaz(tmp_path):
    dosya = gunluk.kur("worker", dizin=str(tmp_path), konsol=False)
    gunluk.al("worker").ayrinti("gorsel_yuklendi", bayt=4096)

    assert olaylar(dosya, "gorsel_yuklendi") == []
