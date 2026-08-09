"""Denetci testleri — gercek Redis, SAHTE surecler.

Worker surecleri sahtelenir: burada test edilen sey isin islenmesi degil,
denetcinin kac surec actigi/kapattigi ve hangi kosulda actigidir. Gercek
surec acmak testi saniyelere cikarir ve LLM'e gitme riski dogurur.
"""

from __future__ import annotations

import itertools
import subprocess

import pytest
import redis

from qparser.denetci import YENIDEN_BASLATMA_BEKLEMESI, Denetci
from qparser.jobstore import JobStore

TEST_PREFIX = "qparser_test_denetci"


def _redis_var() -> bool:
    try:
        JobStore(prefix=TEST_PREFIX).r.ping()
        return True
    except (redis.ConnectionError, redis.TimeoutError):
        return False


pytestmark = pytest.mark.skipif(
    not _redis_var(), reason="Redis calismiyor (docker compose up -d)")

_pid = itertools.count(1000)


class SahteSurec:
    """subprocess.Popen yerine gecer; olmeyi elle tetikleriz."""

    def __init__(self, komut, **_kw):
        self.komut = komut
        self.pid = next(_pid)
        self.returncode = None
        self.oldurumu = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            raise subprocess.TimeoutExpired(self.komut, timeout)
        return self.returncode

    def kill(self):
        self.oldurumu = True
        self.returncode = -9

    def bitir(self, kod=0):
        """Testin surece 'sen oldun' demesi."""
        self.returncode = kod


@pytest.fixture
def store():
    s = JobStore(prefix=TEST_PREFIX)
    s.temizle()
    s._grup_kur()
    yield s
    s.temizle()


@pytest.fixture
def sahte_popen(monkeypatch):
    acilanlar: list[SahteSurec] = []

    def fabrika(komut, **kw):
        s = SahteSurec(komut, **kw)
        acilanlar.append(s)
        return s

    monkeypatch.setattr(subprocess, "Popen", fabrika)
    return acilanlar


@pytest.fixture
def denetci(store, sahte_popen):
    return Denetci(store=store, min_isci=1, maks_isci=3, aralik=0)


# --- taban worker'lar ------------------------------------------------------

def test_ilk_turda_taban_workerlar_acilir(store, sahte_popen):
    d = Denetci(store=store, min_isci=2, maks_isci=4)
    d.tur()
    assert len(sahte_popen) == 2
    assert all(i.kalici for i in d.isciler)


def test_taban_worker_komutunda_bosta_cikis_yok(denetci, sahte_popen):
    """Taban worker bos kalinca da yasamali; cikarsa kuyruga bakan kimse kalmaz."""
    denetci.tur()
    assert "--bosta-cikis" not in sahte_popen[0].komut


def test_taban_sayisi_asilmaz(denetci, sahte_popen):
    denetci.tur()
    denetci.tur()
    denetci.tur()
    assert len(sahte_popen) == 1  # kuyruk bos, ek worker gerekmez


def test_olen_taban_worker_geri_gelir(denetci, sahte_popen):
    denetci.tur()
    sahte_popen[0].bitir(kod=1)          # coktu

    denetci.tur()                        # cokme farkedilir, bekleme baslar
    assert len(sahte_popen) == 1
    denetci._son_cokme -= YENIDEN_BASLATMA_BEKLEMESI + 1
    denetci.tur()

    assert len(sahte_popen) == 2
    assert len(denetci.isciler) == 1


def test_pespese_cokmede_spawn_firtinasi_olmaz(denetci, sahte_popen):
    """Hatali yapilandirmada worker aninda cokerse denetci saniyede yuzlerce
    surec acmamali."""
    denetci.tur()
    for _ in range(5):
        for s in sahte_popen:
            if s.returncode is None:
                s.bitir(kod=1)
        denetci.tur()

    assert len(sahte_popen) == 1  # bekleme suresi dolmadi, yenisi acilmadi


# --- otomatik olcekleme ----------------------------------------------------

def test_kuyruk_dolunca_gecici_worker_acilir(denetci, store, sahte_popen):
    denetci.tur()
    assert len(sahte_popen) == 1

    store.gonder("temporary/a.pdf")
    store.gonder("temporary/b.pdf")
    denetci.tur()

    assert len(sahte_popen) == 3
    assert sum(1 for i in denetci.isciler if not i.kalici) == 2


def test_gecici_worker_kendi_kendine_cikacak_sekilde_acilir(denetci, store,
                                                            sahte_popen):
    """Olcek asagi boyle olur: disaridan oldurme yok, worker bos kalinca cikar."""
    denetci.tur()
    store.gonder("temporary/a.pdf")
    denetci.tur()

    gecici = sahte_popen[-1].komut
    assert "--bosta-cikis" in gecici


def test_tavan_asilmaz(store, sahte_popen):
    d = Denetci(store=store, min_isci=1, maks_isci=2)
    for i in range(10):
        store.gonder(f"temporary/{i}.pdf")
    d.tur()
    d.tur()

    assert len(d.isciler) == 2


def test_islenmekte_olan_is_yeni_worker_acmaz(denetci, store, sahte_popen):
    """Sahibi olan is olcekleme girdisi degildir; yoksa her is icin bir worker
    daha acilir ve LLM limitine tosluyoruz."""
    denetci.tur()
    store.gonder("temporary/a.pdf")
    store.is_al("baska-worker", blok_ms=100)   # is teslim edildi

    denetci.tur()
    assert len(sahte_popen) == 1


def test_kapanan_gecici_worker_geri_acilmaz(denetci, store, sahte_popen):
    denetci.tur()
    store.gonder("temporary/a.pdf")
    denetci.tur()
    assert len(denetci.isciler) == 2

    sahte_popen[-1].bitir(kod=0)    # bosta kalip cikti
    store.is_al("baska-worker", blok_ms=100)   # kuyrugu bosalt
    denetci.tur()

    assert len(denetci.isciler) == 1


# --- kapanis ---------------------------------------------------------------

def test_kapanis_once_nazik_bayrak_basar(denetci, sahte_popen):
    """Worker'lar isi is sinirinda birakmali; sert oldurme son care."""
    denetci.tur()
    surec = sahte_popen[0]
    surec.bitir(kod=0)              # bayragi gorup cikmis gibi

    denetci.kapat(sure=1)

    assert surec.oldurumu is False
    assert denetci.isciler == []


def test_cikmayan_worker_sure_dolunca_oldurulur(denetci, sahte_popen):
    denetci.tur()
    surec = sahte_popen[0]          # hic bitmiyor

    denetci.kapat(sure=0)

    assert surec.oldurumu is True


def test_kapanis_dur_bayragini_temizler(denetci, store, sahte_popen):
    """Bayrak kalirsa bir sonraki denetci actigi worker'lar aninda olur."""
    denetci.tur()
    sahte_popen[0].bitir(kod=0)
    denetci.kapat(sure=1)

    assert store.dur_mu() is False


# --- yapilandirma ----------------------------------------------------------

def test_maks_minden_kucuk_olamaz(store):
    with pytest.raises(ValueError, match="maks_isci"):
        Denetci(store=store, min_isci=3, maks_isci=2)


def test_min_en_az_bir_olmali(store):
    with pytest.raises(ValueError, match="min_isci"):
        Denetci(store=store, min_isci=0)
