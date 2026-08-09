"""Montaj davranisi testleri — kayitli LLM cevaplariyla, ucretsiz ve deterministik.

Fixture: ayt.pdf sayfa 11-14. Bu dortlu montajin tum dallarini tetikler:
  - sayfa 11: TEST-1 baslar (sorular 1-5), cevap anahtari YOK
  - sayfa 12: TEST-1 devam (sorular 6-10), cevap anahtari VAR (1-10)
  - sayfa 13: sorular 1'den yeniden baslar -> YENI TEST
  - sayfa 14: TEST-2 devam, cevap anahtari VAR

    .\\.venv\\Scripts\\python.exe -m pytest tests -q
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from qparser.pipeline import assemble
from tests.yardimci import (
    PDF_YOLU,
    gorselsiz,
    karsilastirilabilir,
    sayfa_sonuclarini_uret,
    sonucu_calistir,
)

GOLDEN = Path(__file__).parent / "golden" / "ayt_11_14.json"

# sample/ gitignore'da; PDF yoksa testler calisamaz (LLM cevaplari kayitli ama
# blok/bolge analizi gercek PDF'ten yapiliyor)
pytestmark = pytest.mark.skipif(
    not PDF_YOLU.exists(), reason=f"{PDF_YOLU} yok — sample/ gitignore'da")


@pytest.fixture(scope="module")
def sonuc():
    return sonucu_calistir()


# --- test gruplama ---------------------------------------------------------

def test_iki_test_bulunur(sonuc):
    assert [t["id"] for t in sonuc["testler"]] == ["t1", "t2"]


def test_testler_dogru_sayfalara_yayilir(sonuc):
    sayfalar = {t["id"]: t["sayfalar"] for t in sonuc["testler"]}
    assert sayfalar == {"t1": [11, 12], "t2": [13, 14]}


def test_numaralandirma_sifirlaninca_yeni_test_acilir(sonuc):
    """Sayfa 13 yine 1'den basliyor; ayni teste eklenmemeli."""
    s13 = [q for q in sonuc["sorular"] if q["kaynak"]["sayfa"] == 13]
    assert {q["soru_no"] for q in s13} == {1, 2, 3, 4, 5}
    assert {q["test_id"] for q in s13} == {"t2"}


def test_devam_sayfasi_ayni_teste_baglanir(sonuc):
    """Sayfa 12 (sorular 6-10) sayfa 11 ile ayni testte olmali."""
    s12 = [q for q in sonuc["sorular"] if q["kaynak"]["sayfa"] == 12]
    assert {q["test_id"] for q in s12} == {"t1"}


# --- cevap anahtari: TEST bazinda, SAYFA bazinda degil ---------------------

def test_anahtar_baska_sayfadan_gelen_sorulara_uygulanir(sonuc):
    """En kritik davranis: anahtar sayfa 12'de, sorular sayfa 11'de."""
    s11 = {q["soru_no"]: q for q in sonuc["sorular"]
           if q["kaynak"]["sayfa"] == 11}
    assert s11[1]["cevap"] == "C"
    assert s11[5]["cevap"] == "B"
    assert all(q["cevap"] is not None for q in s11.values())


def test_her_sorunun_cevabi_dolu(sonuc):
    bos = [(q["test_id"], q["soru_no"]) for q in sonuc["sorular"]
           if q["cevap"] is None]
    assert bos == []


def test_anahtarlar_testler_arasinda_karismaz(sonuc):
    """t1 ve t2'nin 1. sorusu farkli cevaplara sahip (C ve C degil, ayri havuz)."""
    anahtar = {t["id"]: t["cevap_anahtari"] for t in sonuc["testler"]}
    assert anahtar["t1"][2] == "B"
    assert anahtar["t2"][2] == "D"


# --- gorseller -------------------------------------------------------------

def test_gorseller_kesilir_ve_bos_degil(sonuc):
    gorseller = [g for q in sonuc["sorular"] for g in q["gorseller"]]
    assert len(gorseller) == 11
    assert all(g["png"].startswith(b"\x89PNG") for g in gorseller)
    assert all(len(g["png"]) > 1000 for g in gorseller)


def test_gorsel_adlari_sayfa_ve_soruyu_tasir(sonuc):
    q = next(q for q in sonuc["sorular"]
             if q["kaynak"]["sayfa"] == 11 and q["soru_no"] == 3)
    assert q["gorseller"][0]["ad"] == "s011_soru3_g0.png"


# --- uyarilar --------------------------------------------------------------

def test_temiz_pdfte_uyari_cikmaz(sonuc):
    assert sonuc["uyarilar"] == []


# --- checkpoint'in dayandigi iddia: assemble() saftir ----------------------

def test_sayfa_sonucu_kendi_kendine_yeter():
    """build_page_result cikan sayfa sonucunda gorseller KESILMIS olmali —
    yani sayfanin render'ina bir daha ihtiyac kalmamali."""
    sayfa_sonuclari = sayfa_sonuclarini_uret()
    assert [pr["sayfa"] for pr in sayfa_sonuclari] == [11, 12, 13, 14]
    gorseller = [g for pr in sayfa_sonuclari
                 for q in pr["sorular"] for g in q["gorseller"]]
    assert len(gorseller) == 11
    assert all(g["png"].startswith(b"\x89PNG") for g in gorseller)


def test_assemble_json_uzerinden_ayni_sonucu_verir():
    """Checkpoint senaryosunun kaniti: sayfa sonuclarini JSON'a yaz, PNG
    byte'larini yollarla degistir, geri oku, assemble et — test gruplama,
    cevap dagitimi ve uyarilar birebir ayni cikmali.

    Bu gecerse kesintiden donuldugunde montaj bedavaya bastan calistirilabilir.
    """
    sayfa_sonuclari = sayfa_sonuclarini_uret()
    dogrudan = assemble(sayfa_sonuclari)

    # diske yazilip geri okunmus gibi: PNG yok, saf JSON
    yalin = json.loads(json.dumps([gorselsiz(pr) for pr in sayfa_sonuclari],
                                  ensure_ascii=False))
    checkpointten = assemble(yalin)

    assert checkpointten["testler"] == dogrudan["testler"]
    assert checkpointten["uyarilar"] == dogrudan["uyarilar"]
    assert [(q["test_id"], q["soru_no"], q["cevap"], q["metin"])
            for q in checkpointten["sorular"]] == \
           [(q["test_id"], q["soru_no"], q["cevap"], q["metin"])
            for q in dogrudan["sorular"]]


# --- golden karsilastirmasi ------------------------------------------------

def test_golden_ile_birebir_ayni(sonuc):
    """Cikti butunuyle referansla ayni mi (gorseller SHA-256 ile).

    Bu test kasitli bir davranis degisikliginde de kirilir; o durumda
    `python tests\\golden_uret.py` ile yenile ve git diff'i gozle incele.
    """
    beklenen = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert karsilastirilabilir(sonuc) == beklenen
