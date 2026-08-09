r"""Denetci: worker sureclerini otomatik acar, ayakta tutar ve olcekler.

    .\.venv\Scripts\python.exe -m qparser.denetci

Tek komut. Elle terminal acmak, worker saymak, coken worker'i fark edip
yeniden baslatmak yok.

Ne yapar
--------
1. TABAN worker'lar (WORKER_MIN) her zaman ayakta tutulur; biri cokerse
   yeniden baslatilir.
2. Kuyrukta kimsenin bakmadigi is birikince (kuyruk_derinligi > 0) WORKER_MAX
   sinirina kadar GECICI worker acilir.
3. Gecici worker'lar isi bitip bir sure bos kalinca KENDILERI cikar
   (--bosta-cikis). Denetci onlari oldurmez, sadece defterden duser.

Neden gecici worker kendi kendine cikiyor
-----------------------------------------
Yuk dusunce fazla sureci disaridan oldurmek gerekirdi; Windows'ta alt surece
SIGTERM gonderilemez (terminate() sert oldurur, isleyen is yarida kalir).
Worker'in kendi dongusunde cikmasi hem tasinabilir hem de cikisin her zaman
IS SINIRINDA olmasini garanti eder.

Olceklemenin gercek tavani
--------------------------
Es zamanli LLM istegi = worker sayisi x pipeline paralelligi (OBEK=5).
WORKER_MAX'i CPU'ya gore degil, LLM saglayicisinin dakikalik istek/token
limitine gore sec. Asarsan is kaybolmaz — 429 gecici sayilir, is kuyrukta
kalir ve checkpoint'ten devam eder — ama isler surunur. Fazla worker isi
hizlandirmaz, sadece herkesi yavaslatir.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

from dotenv import load_dotenv

from . import gunluk
from .jobstore import JobStore

gun = gunluk.al("denetci")

VARSAYILAN_MIN = 1
VARSAYILAN_MAKS = 4
VARSAYILAN_BOSTA_CIKIS = 120.0   # gecici worker bu kadar bos kalirsa cikar
VARSAYILAN_ARALIK = 5.0          # kuyruk kac saniyede bir yoklanir
YENIDEN_BASLATMA_BEKLEMESI = 5.0  # hemen coken worker icin spawn firtinasi engeli
KAPANIS_SURESI = 300.0           # toplu duruşta islerin bitmesi icin taninan sure


@dataclass
class Isci:
    """Denetcinin actigi bir worker sureci."""
    surec: subprocess.Popen
    ad: str
    kalici: bool                 # taban worker mi, gecici mi
    baslama: float = field(default_factory=time.time)

    @property
    def yasiyor(self) -> bool:
        return self.surec.poll() is None


class Denetci:

    def __init__(self, store: Optional[JobStore] = None,
                 min_isci: int = VARSAYILAN_MIN,
                 maks_isci: int = VARSAYILAN_MAKS,
                 bosta_cikis: float = VARSAYILAN_BOSTA_CIKIS,
                 aralik: float = VARSAYILAN_ARALIK):
        if min_isci < 1:
            raise ValueError("min_isci en az 1 olmali")
        if maks_isci < min_isci:
            raise ValueError("maks_isci, min_isci'den kucuk olamaz")
        self.store = store or JobStore()
        self.min_isci = min_isci
        self.maks_isci = maks_isci
        self.bosta_cikis = bosta_cikis
        self.aralik = aralik
        self.isciler: list[Isci] = []
        self._son_cokme = 0.0

    # --- surec yonetimi ----------------------------------------------------

    def _baslat(self, kalici: bool) -> Isci:
        ad = f"{'taban' if kalici else 'gecici'}-{uuid.uuid4().hex[:8]}"
        komut = [sys.executable, "-m", "qparser.worker", "--tuketici", ad]
        if not kalici:
            komut += ["--bosta-cikis", str(self.bosta_cikis)]
        # stdout/stderr devralinir: tum worker ciktisi bu terminale duser
        isci = Isci(subprocess.Popen(komut), ad, kalici)
        self.isciler.append(isci)
        gun.olay("worker_acildi", tuketici=ad, alt_pid=isci.surec.pid,
                 kalici=kalici, mevcut=len(self.isciler))
        return isci

    def _olenleri_topla(self) -> None:
        """Biten surecleri defterden duser; coken TABAN worker'i geri getirir."""
        for isci in [i for i in self.isciler if not i.yasiyor]:
            self.isciler.remove(isci)
            kod = isci.surec.returncode
            if not isci.kalici:
                # bosta kalip kendi cikti — normal olcek asagi
                gun.olay("worker_kapandi", tuketici=isci.ad, sebep="bosta",
                         mevcut=len(self.isciler))
                continue
            gun.hata("taban_worker_oldu", tuketici=isci.ad, cikis_kodu=kod,
                     yasadi_sn=round(time.time() - isci.baslama, 1))
            self._son_cokme = time.time()

    def _tabani_tamamla(self) -> None:
        kalici_sayisi = sum(1 for i in self.isciler if i.kalici)
        if kalici_sayisi >= self.min_isci:
            return
        # arka arkaya coken worker'da spawn firtinasi olmasin
        if time.time() - self._son_cokme < YENIDEN_BASLATMA_BEKLEMESI:
            return
        for _ in range(self.min_isci - kalici_sayisi):
            self._baslat(kalici=True)

    def _olcekle(self) -> None:
        """Kimsenin bakmadigi is varsa tavan sinirina kadar worker ekler."""
        bos_yer = self.maks_isci - len(self.isciler)
        if bos_yer <= 0:
            return
        derinlik = self.store.kuyruk_derinligi()
        if derinlik <= 0:
            return
        acilacak = min(derinlik, bos_yer)
        gun.olay("olcek_yukari", derinlik=derinlik, mevcut=len(self.isciler),
                 acilacak=acilacak, tavan=self.maks_isci)
        for _ in range(acilacak):
            self._baslat(kalici=False)

    # --- dongu -------------------------------------------------------------

    def tur(self) -> None:
        """Tek denetim turu — testler bunu dogrudan cagirir."""
        self._olenleri_topla()
        self._tabani_tamamla()
        self._olcekle()

    def calis(self, dur_bayragi=None) -> None:
        self.store.dur_temizle()  # onceki kapanistan kalan bayrak yeni worker'lari oldurmesin
        gun.olay("denetci_basladi", min=self.min_isci, maks=self.maks_isci,
                 bosta_cikis_sn=self.bosta_cikis, kuyruk=self.store.stream)
        try:
            while not (dur_bayragi and dur_bayragi()):
                self.tur()
                time.sleep(self.aralik)
        finally:
            self.kapat()

    def kapat(self, sure: float = KAPANIS_SURESI) -> None:
        """Tum worker'lara "isini bitir ve cik" der, sonra bekler.

        Sert oldurme yalnizca sure dolarsa devreye girer: bir worker'i is
        ortasinda oldurmek isi kaybettirmez (mesaj onaylanmadigi icin baska
        worker devralir) ama o ana kadarki LLM harcamasini bosa cikarir.
        """
        if not self.isciler:
            return
        gun.olay("denetci_kapaniyor", worker=len(self.isciler), sure_sn=sure)
        self.store.dur_iste()
        bitis = time.time() + sure
        for isci in self.isciler:
            kalan = max(0.0, bitis - time.time())
            try:
                isci.surec.wait(timeout=kalan)
            except subprocess.TimeoutExpired:
                gun.uyari("worker_sert_kapatildi", tuketici=isci.ad)
                isci.surec.kill()
        self.isciler.clear()
        self.store.dur_temizle()
        gun.olay("denetci_kapandi")


def _ortamdan_int(ad: str, varsayilan: int) -> int:
    return int(os.getenv(ad, varsayilan))


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    load_dotenv()
    ap = argparse.ArgumentParser(
        description="qparser denetcisi: worker'lari acar, ayakta tutar, olcekler.")
    ap.add_argument("--min", type=int, default=_ortamdan_int("WORKER_MIN", VARSAYILAN_MIN),
                    help=f"her zaman ayakta tutulacak worker (varsayilan {VARSAYILAN_MIN})")
    ap.add_argument("--maks", type=int, default=_ortamdan_int("WORKER_MAKS", VARSAYILAN_MAKS),
                    help=f"tavan worker sayisi (varsayilan {VARSAYILAN_MAKS})")
    ap.add_argument("--bosta-cikis", type=float,
                    default=float(os.getenv("WORKER_BOSTA_CIKIS", VARSAYILAN_BOSTA_CIKIS)),
                    help="gecici worker kac saniye bos kalinca cikar")
    ap.add_argument("--aralik", type=float, default=VARSAYILAN_ARALIK,
                    help="kuyruk kac saniyede bir yoklanir")
    args = ap.parse_args(argv)
    gunluk.kur("denetci")

    durduruldu = False

    def dur(_signum, _frame):
        nonlocal durduruldu
        durduruldu = True
        gun.olay("kapatma_isareti_alindi")

    signal.signal(signal.SIGINT, dur)
    signal.signal(signal.SIGTERM, dur)

    Denetci(min_isci=args.min, maks_isci=args.maks,
            bosta_cikis=args.bosta_cikis, aralik=args.aralik).calis(
        dur_bayragi=lambda: durduruldu)
    return 0


if __name__ == "__main__":
    sys.exit(main())
