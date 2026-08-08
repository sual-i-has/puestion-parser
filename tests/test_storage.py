"""R2 depolama katmani testleri — GERCEK bucket'a gider.

Kendi temizligini yapar; yazdigi her sey "_test_*" is id'si altindadir ve
her testin sonunda silinir (unutulan kalsa bile gecici/ prefix'indeki yasam
dongusu kurali 7 gun icinde temizler).

R2 ayarlanmamissa tum dosya atlanir.
"""

from __future__ import annotations

import uuid

import pytest

from qparser import storage

pytestmark = pytest.mark.skipif(
    not storage.is_configured(), reason="R2 ayarlari yok (.env)")


@pytest.fixture
def is_id():
    """Her test icin benzersiz is id'si; sonunda tum nesneleri temizler."""
    _id = f"_test_{uuid.uuid4().hex[:12]}"
    yield _id
    storage.delete_prefix(f"{storage.GECICI_PREFIX}/{_id}/")
    storage.delete_prefix(f"{storage.URUN_PREFIX}/{_id}/")


# --- anahtar semasi (ag gerektirmez) ---------------------------------------

def test_pdf_gecici_prefixte_durur():
    assert storage.pdf_key("abc123") == "gecici/isler/abc123/girdi.pdf"


def test_gorsel_urun_prefixte_durur():
    assert storage.gorsel_key("abc123", "s011_soru3_g0.png") == \
        "urun/abc123/gorseller/s011_soru3_g0.png"


def test_pdf_ve_gorsel_ayri_omur_prefixlerinde():
    """Ikisi ayni prefix'e duserse yasam dongusu kurali urunu de siler."""
    assert storage.pdf_key("x").startswith(storage.GECICI_PREFIX)
    assert storage.gorsel_key("x", "a.png").startswith(storage.URUN_PREFIX)
    assert not storage.gorsel_key("x", "a.png").startswith(storage.GECICI_PREFIX)


# --- gercek R2 turu --------------------------------------------------------

def test_pdf_yaz_oku_ayni_baytlar(is_id):
    veri = b"%PDF-1.7\n" + uuid.uuid4().bytes * 10
    key = storage.put_pdf(is_id, veri)
    assert storage.get_pdf(key) == veri


def test_gorsel_yaz_oku(is_id):
    png = b"\x89PNG\r\n\x1a\n" + b"sahte-png-icerigi"
    key = storage.put_gorsel(is_id, "s011_soru3_g0.png", png)
    assert key == storage.gorsel_key(is_id, "s011_soru3_g0.png")
    assert storage.get(key) == png


def test_exists_yazmadan_once_false_sonra_true(is_id):
    key = storage.pdf_key(is_id)
    assert storage.exists(key) is False
    storage.put_pdf(is_id, b"%PDF-1.7 test")
    assert storage.exists(key) is True


def test_delete_nesneyi_kaldirir(is_id):
    key = storage.put_pdf(is_id, b"%PDF-1.7 test")
    storage.delete(key)
    assert storage.exists(key) is False


def test_delete_prefix_hepsini_siler(is_id):
    for i in range(3):
        storage.put_gorsel(is_id, f"g{i}.png", b"\x89PNG test")
    silinen = storage.delete_prefix(f"{storage.URUN_PREFIX}/{is_id}/")
    assert silinen == 3
    assert storage.exists(storage.gorsel_key(is_id, "g0.png")) is False


def test_is_bittiginde_pdf_silinip_gorseller_kalabilir(is_id):
    """Gercek yasam dongusu: girdi atilir, urun durur."""
    pdf_k = storage.put_pdf(is_id, b"%PDF-1.7 test")
    gorsel_k = storage.put_gorsel(is_id, "g0.png", b"\x89PNG test")

    storage.delete_prefix(f"{storage.GECICI_PREFIX}/{is_id}/")

    assert storage.exists(pdf_k) is False
    assert storage.exists(gorsel_k) is True


# --- herkese acik URL ------------------------------------------------------

def test_public_url_anahtari_tabana_ekler(monkeypatch):
    monkeypatch.setenv("R2_PUBLIC_URL", "https://ornek.test/")
    assert storage.public_url("urun/a/gorseller/b.png") == \
        "https://ornek.test/urun/a/gorseller/b.png"


def test_public_url_tanimli_degilse_none(monkeypatch):
    monkeypatch.delenv("R2_PUBLIC_URL", raising=False)
    assert storage.public_url("urun/a/b.png") is None
