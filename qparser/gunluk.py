"""Gunlukleme: TEK dosya, JSONL, olay tabanli.

Butun surecler (grpc, denetci, worker'lar) ayni dosyaya yazar:

    logs/qparser-2026-08-09.jsonl

Neden JSONL
-----------
Bu dosya ileride gorsellestirilecek. Serbest metin olsaydi ayristirmak icin
duzenli ifade yazmak gerekirdi ve her mesaj degisikliginde kirilirdi. Satir
basina bir JSON nesnesi dogrudan okunur.

Isin puf noktasi "olay" alanidir: mesaj metni degil, SABIT bir olay adi.
Ancak boyle grafik cizilebilir:

    olay=llm_bitti      -> sure_sn ciz  = sayfa basina LLM suresi
    olay=yeniden_deneme -> say         = rate limit'e kac kez takildik
    is_id'ye gore grupla -> tek isin zaman cizelgesi

Her satirda ortak alanlar: ts, seviye, surec, pid, tuketici, is_id, olay.

Neden yeniden adlandirma yok
----------------------------
RotatingFileHandler cok surecli DEGILDIR: dondurme ani bir rename'dir ve
baska bir surec dosyayi acik tutarken Windows'ta PermissionError verir,
gunluk sessizce kesilir.

Burada dondurme YOK. Dosya adi tarihten uretilir; gun degisince surecler
yeni dosyayi acar. Rename olmadigi icin surecler birbirini beklemez.
Yazmalar "append" modundadir ve her kayit tek bir write ile gider (satirlar
kisa), yani satirlar birbirine karismaz.

Eskiler LOG_GUN_SAYISI kadar tutulur, gerisi silinir.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import sys
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

IS_ID: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "is_id", default=None)

VARSAYILAN_DIZIN = "logs"
VARSAYILAN_SEVIYE = "INFO"
VARSAYILAN_GUN_SAYISI = 30
DOSYA_ONEKI = "qparser"

# Tek write ile gitmesi icin satir, akis tamponundan (8 KB) kucuk kalmali.
MAKS_SATIR = 6000

# Bu kutuphaneler INFO'da her HTTP istegini yazar; gercek gunlugu bogarlar.
GURULTULU = ("boto3", "botocore", "urllib3", "s3transfer",
             "openai", "anthropic", "httpx", "httpcore")

# kur() ile belirlenen surec kimligi — her satira eklenir
_SUREC = "?"
_TUKETICI: Optional[str] = None


# --- bicimlendiriciler ------------------------------------------------------

class JsonlBicimi(logging.Formatter):
    """Kaydi tek satirlik JSON nesnesine cevirir."""

    def format(self, kayit: logging.LogRecord) -> str:
        satir: dict[str, Any] = {
            "ts": datetime.fromtimestamp(
                kayit.created, timezone.utc).isoformat(timespec="milliseconds"),
            "seviye": kayit.levelname,
            "surec": getattr(kayit, "surec", _SUREC),
            "pid": kayit.process,
            "olay": getattr(kayit, "olay", None) or kayit.getMessage(),
        }
        tuketici = getattr(kayit, "tuketici", _TUKETICI)
        if tuketici:
            satir["tuketici"] = tuketici
        is_id = getattr(kayit, "is_id", None)
        if is_id:
            satir["is_id"] = is_id

        for anahtar, deger in (getattr(kayit, "alanlar", None) or {}).items():
            if anahtar not in satir:            # ortak alanlar ezilmesin
                satir[anahtar] = deger

        if kayit.exc_info:
            satir["traceback"] = self.formatException(kayit.exc_info)

        metin = json.dumps(satir, ensure_ascii=False, default=str)
        if len(metin) > MAKS_SATIR:             # uzun traceback satiri sismesin
            satir["traceback"] = (satir.get("traceback", "") or "")[:1500] + "...(kisaltildi)"
            metin = json.dumps(satir, ensure_ascii=False, default=str)[:MAKS_SATIR]
        return metin


class KonsolBicimi(logging.Formatter):
    """Terminalde okunakli tek satir — dosyaya giden JSONL ile ayni kayittan."""

    def format(self, kayit: logging.LogRecord) -> str:
        parcalar = [
            time.strftime("%H:%M:%S", time.localtime(kayit.created)),
            f"{kayit.levelname:<7}",
            getattr(kayit, "surec", _SUREC),
        ]
        tuketici = getattr(kayit, "tuketici", _TUKETICI)
        if tuketici:
            parcalar[-1] += f"/{tuketici}"
        is_id = getattr(kayit, "is_id", None)
        parcalar.append(f"[{is_id[:12]}]" if is_id else "[-]")
        parcalar.append(getattr(kayit, "olay", None) or kayit.getMessage())

        alanlar = getattr(kayit, "alanlar", None) or {}
        parcalar += [f"{a}={d}" for a, d in alanlar.items()]

        metin = " ".join(parcalar)
        if kayit.exc_info:
            metin += "\n" + self.formatException(kayit.exc_info)
        return metin


# --- dosya --------------------------------------------------------------

class GunlukDosyaHandler(logging.FileHandler):
    """Tarih adli dosyaya EKLER; gun degisince yenisini acar.

    Yeniden adlandirma yapmaz — cok surecli guvenligin dayandigi nokta budur.
    """

    def __init__(self, klasor: Path, onek: str = DOSYA_ONEKI):
        self.klasor = klasor
        self.onek = onek
        self._gun = self._bugun()
        super().__init__(self._yol(), mode="a", encoding="utf-8")

    @staticmethod
    def _bugun() -> str:
        return date.today().isoformat()

    def _yol(self) -> Path:
        return self.klasor / f"{self.onek}-{self._gun}.jsonl"

    def emit(self, kayit: logging.LogRecord) -> None:
        bugun = self._bugun()
        if bugun != self._gun:          # gun donduse yeni dosyaya gec
            self._gun = bugun
            self.close()
            self.baseFilename = str(self._yol().resolve())
            self.stream = self._open()
        super().emit(kayit)


def eskileri_sil(klasor: Optional[str] = None,
                 gun_sayisi: Optional[int] = None) -> int:
    """gun_sayisi'ndan eski gunluk dosyalarini siler; silinen sayisini dondurur."""
    yol = Path(klasor or os.getenv("LOG_DIZIN", VARSAYILAN_DIZIN))
    gun = gun_sayisi if gun_sayisi is not None else int(
        os.getenv("LOG_GUN_SAYISI", VARSAYILAN_GUN_SAYISI))
    if not yol.is_dir():
        return 0
    sinir = date.today() - timedelta(days=gun)
    silinen = 0
    for dosya in yol.glob(f"{DOSYA_ONEKI}-*.jsonl"):
        try:
            dosya_gunu = date.fromisoformat(dosya.stem[len(DOSYA_ONEKI) + 1:])
        except ValueError:
            continue                     # adi bize ait degil, dokunma
        if dosya_gunu < sinir:
            try:
                dosya.unlink()
                silinen += 1
            except OSError:
                pass                     # baska surec silmis olabilir
    return silinen


# --- kurulum ----------------------------------------------------------------

class _OrtakAlanFiltresi(logging.Filter):
    """Her kayda surec kimligini ve is_id'yi ekler."""

    def filter(self, kayit: logging.LogRecord) -> bool:
        if not hasattr(kayit, "surec"):
            kayit.surec = _SUREC
        if not hasattr(kayit, "tuketici"):
            kayit.tuketici = _TUKETICI
        if not hasattr(kayit, "is_id"):
            kayit.is_id = IS_ID.get()
        return True


def kur(surec: str, *, tuketici: Optional[str] = None,
        seviye: Optional[str] = None, dizin: Optional[str] = None,
        gun_sayisi: Optional[int] = None, konsol: bool = True) -> Path:
    """Kok logger'i yapilandirir; yazilan dosyanin yolunu dondurur.

    surec: "grpc" | "denetci" | "worker" — her satira yazilir, kaynagi ayirir.
    """
    global _SUREC, _TUKETICI
    _SUREC, _TUKETICI = surec, tuketici

    seviye = (seviye or os.getenv("LOG_SEVIYE", VARSAYILAN_SEVIYE)).upper()
    klasor = Path(dizin or os.getenv("LOG_DIZIN", VARSAYILAN_DIZIN))
    klasor.mkdir(parents=True, exist_ok=True)

    kok = logging.getLogger()
    kok.setLevel(seviye)
    for eski in list(kok.handlers):     # tekrar cagrilirsa cift yazmasin
        eski.close()
        kok.removeHandler(eski)

    filtre = _OrtakAlanFiltresi()

    dosyaya = GunlukDosyaHandler(klasor)
    dosyaya.setFormatter(JsonlBicimi())
    dosyaya.addFilter(filtre)
    kok.addHandler(dosyaya)

    if konsol:
        ekrana = logging.StreamHandler(sys.stdout)
        ekrana.setFormatter(KonsolBicimi())
        ekrana.addFilter(filtre)
        kok.addHandler(ekrana)

    kutuphane_seviyesi = logging.DEBUG if seviye == "DEBUG" else logging.WARNING
    for kutuphane in GURULTULU:
        logging.getLogger(kutuphane).setLevel(kutuphane_seviyesi)

    eskileri_sil(str(klasor), gun_sayisi)

    dosya = Path(dosyaya.baseFilename)
    al("gunluk").olay("gunluk_basladi", dosya=str(dosya), ayar_seviye=seviye)
    return dosya


# --- olay yazma -------------------------------------------------------------

class Gunlukcu:
    """Olay tabanli ince sarmalayici.

        gun = gunluk.al("worker")
        gun.olay("llm_bitti", sayfa=11, sure_sn=24.1, soru=5)

    Serbest metin yerine sabit olay adi + adlandirilmis alanlar yazilir;
    gorsellestirmeyi mumkun kilan sey budur.
    """

    def __init__(self, ad: str):
        self._log = logging.getLogger(f"qparser.{ad}")

    # Ilk uc parametre KONUMSAL-YALNIZ (/): boylece cagiran "seviye" ya da
    # "olay" adinda bir alan gecerse cakisma olmaz. Bir gunluk cagrisi alan
    # adi yuzunden asla patlamamali.
    def _yaz(self, seviye: int, olay: str, exc_info=None, /, **alanlar) -> None:
        self._log.log(seviye, olay, exc_info=exc_info,
                      extra={"olay": olay, "alanlar": alanlar})

    # Olay adi da konumsal-yalniz: "olay" adinda bir alan gecirmek serbest.
    def ayrinti(self, olay: str, /, **alanlar) -> None:
        self._yaz(logging.DEBUG, olay, None, **alanlar)

    def olay(self, olay: str, /, **alanlar) -> None:
        self._yaz(logging.INFO, olay, None, **alanlar)

    def uyari(self, olay: str, /, **alanlar) -> None:
        self._yaz(logging.WARNING, olay, None, **alanlar)

    def hata(self, olay: str, /, **alanlar) -> None:
        """izle=True verilirse yigin izi (traceback) satira eklenir."""
        self._yaz(logging.ERROR, olay, alanlar.pop("izle", False), **alanlar)


def al(ad: str) -> Gunlukcu:
    return Gunlukcu(ad)


# --- is baglami -------------------------------------------------------------

@contextmanager
def is_baglami(is_id: str):
    """Blok icindeki TUM kayitlar bu is_id ile etiketlenir."""
    jeton = IS_ID.set(is_id)
    try:
        yield
    finally:
        IS_ID.reset(jeton)


def baglamli(fn: Callable) -> Callable:
    """Fonksiyonu o anki is kimligiyle sarar — thread havuzlari icin.

    ThreadPoolExecutor yeni thread'i BOS bir contextvar baglamiyla baslatir;
    sarilmazsa paralel islenen sayfalarin satirlarinda is_id bos cikar ve tam
    da en cok gerektigi yerde iz kaybolur.

    Neden Context nesnesi tasinmiyor: copy_context() ile alinan bir baglam
    ayni anda tek bir yerde "girilebilir". Sarmalayici birden fazla thread'de
    es zamanli calistigi icin paylasilan baglam "cannot enter context: ...
    is already entered" ile patlar. O yuzden nesne degil DEGER tasiniyor.
    """
    is_id = IS_ID.get()

    def sarmal(*a, **kw):
        jeton = IS_ID.set(is_id)
        try:
            return fn(*a, **kw)
        finally:
            IS_ID.reset(jeton)

    return sarmal
