"""Redis tabanli is deposu: kuyruk + durum + sayfa checkpoint'leri.

Onceki bellek ici kuyrugun yerini alir. Uc sorunu cozer:
sunucu yeniden baslayinca isler kaybolmaz, worker cokerse is baska bir
worker tarafindan devralinir, ve yarida kesilen is bastan degil kaldigi
sayfadan devam eder.

Redis'te tutulan yapilar
------------------------
    {p}:isler                  Stream — is dagitimi (consumer group: worker)
    {p}:is:{id}                Hash   — durum, pdf_key, ilerleme, zamanlar
    {p}:is:{id}:sayfalar       Hash   — sayfa_no -> sayfa sonucu JSON (checkpoint)
    {p}:is:{id}:sonuc          String — montaj cikti JSON'u (is bitince)

Neden Stream (liste degil): LPUSH/BRPOP ile bir worker isi alip cokerse is
kaybolur. Stream + consumer group'ta mesaj "teslim edildi ama onaylanmadi"
durumunda bekler; devral() onu baska bir worker'a aktarir. Kuyrugun tum
amaci kesintide is kaybetmemek oldugu icin dogru primitif budur.

Gorseller Redis'e KONULMAZ. Sayfa checkpoint'i yalnizca metin tasir; PNG'ler
R2'ye yazilir, burada sadece anahtarlari durur (bkz. storage.py).

YAZMA SIRASI (cokme guvenligi): once gorseller R2'ye, depo onayladiktan
SONRA sayfa_kaydet(). Ters sirada cokulurse Redis "sayfa bitti" der ama
gorsel ortada olmaz — devam eden worker o sayfayi atlar ve cikti sessizce
eksik kalir. Dogru sirada en kotu ihtimalle sayfa iki kez islenir, o da
zararsizdir (ayni anahtarin uzerine yazilir).
"""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Optional

import redis

GRUP = "worker"

# is bittikten sonra Redis kaydi bu sure kadar durur; kalici kayit MSSQL'e
# gectikten sonra buradaki kopya yalnizca hizli yol icindir
BITEN_IS_TTL = 24 * 3600

DURUMLAR = ("kuyrukta", "isleniyor", "tamamlandi", "hata", "iptal")

# Worker'in kuyrukta bekleme suresi ve soket zaman asimi.
#
# redis-py 8 varsayilan olarak 5 sn'lik bir soket zaman asimi koyar. BLOCK'lu
# bir komutta soket zaman asimi blok suresinden BUYUK olmalidir; esit ya da
# kucukse istemci sunucunun cevabini beklemeden TimeoutError firlatir.
VARSAYILAN_BLOK_MS = 5000
SOKET_ZAMAN_ASIMI = VARSAYILAN_BLOK_MS / 1000 + 5


class JobStore:
    """Redis is deposu. prefix testlerde ayri bir alan acmak icin degistirilir."""

    def __init__(self, url: Optional[str] = None, prefix: str = "qparser"):
        self.prefix = prefix
        self.r = redis.from_url(
            url or os.getenv("REDIS_URL", "redis://localhost:6379/0"),
            decode_responses=True,
            socket_timeout=SOKET_ZAMAN_ASIMI,
            health_check_interval=30,  # olu baglantiyi fark et
        )
        self._grup_kur()

    # --- anahtarlar --------------------------------------------------------

    @property
    def stream(self) -> str:
        return f"{self.prefix}:isler"

    def _is(self, is_id: str) -> str:
        return f"{self.prefix}:is:{is_id}"

    def _sayfalar(self, is_id: str) -> str:
        return f"{self.prefix}:is:{is_id}:sayfalar"

    def _sonuc(self, is_id: str) -> str:
        return f"{self.prefix}:is:{is_id}:sonuc"

    def _grup_kur(self) -> None:
        try:
            self.r.xgroup_create(self.stream, GRUP, id="0", mkstream=True)
        except redis.ResponseError as e:
            if "BUSYGROUP" not in str(e):  # zaten var
                raise

    # --- is yasam dongusu --------------------------------------------------

    def gonder(self, pdf_key: str, dosya_adi: str = "girdi.pdf",
               params: Optional[dict] = None) -> str:
        """Yeni is kaydeder ve kuyruga atar; is id'sini dondurur."""
        is_id = uuid.uuid4().hex
        simdi = time.time()
        self.r.hset(self._is(is_id), mapping={
            "id": is_id,
            "durum": "kuyrukta",
            "pdf_key": pdf_key,
            "dosya_adi": dosya_adi,
            "params": json.dumps(params or {}, ensure_ascii=False),
            "sayfa_toplam": 0,
            "sayfa_islenen": 0,
            "iptal_istendi": 0,
            "hata": "",
            "olusturma": simdi,
        })
        # once is kaydi, SONRA kuyruga at: ters sirada worker isi kaydi
        # olusmadan alabilir
        self.r.xadd(self.stream, {"is_id": is_id})
        return is_id

    def durum(self, is_id: str) -> Optional[dict]:
        """Is ozeti; is yoksa None."""
        h = self.r.hgetall(self._is(is_id))
        if not h:
            return None
        toplam = int(h.get("sayfa_toplam", 0) or 0)
        islenen = int(h.get("sayfa_islenen", 0) or 0)
        return {
            "is_id": h["id"],
            "durum": h["durum"],
            "dosya_adi": h.get("dosya_adi"),
            "pdf_key": h.get("pdf_key"),
            "sayfa_toplam": toplam,
            "sayfa_islenen": islenen,
            "yuzde": round(100 * islenen / toplam, 1) if toplam else None,
            "iptal_istendi": h.get("iptal_istendi") == "1",
            "hata": h.get("hata") or None,
            "olusturma": float(h["olusturma"]),
            "baslama": float(h["baslama"]) if h.get("baslama") else None,
            "bitis": float(h["bitis"]) if h.get("bitis") else None,
        }

    def basladi(self, is_id: str, sayfa_toplam: int) -> None:
        self.r.hset(self._is(is_id), mapping={
            "durum": "isleniyor",
            "sayfa_toplam": sayfa_toplam,
            "baslama": time.time(),
        })

    def tamamlandi(self, is_id: str, sonuc: dict) -> None:
        self.r.set(self._sonuc(is_id),
                   json.dumps(sonuc, ensure_ascii=False), ex=BITEN_IS_TTL)
        self.r.hset(self._is(is_id), mapping={
            "durum": "tamamlandi", "bitis": time.time()})
        self._ttl_uygula(is_id)

    def hata_verdi(self, is_id: str, mesaj: str) -> None:
        self.r.hset(self._is(is_id), mapping={
            "durum": "hata", "hata": mesaj[:2000], "bitis": time.time()})
        self._ttl_uygula(is_id)

    def sonuc(self, is_id: str) -> Optional[dict]:
        ham = self.r.get(self._sonuc(is_id))
        return json.loads(ham) if ham else None

    def _ttl_uygula(self, is_id: str) -> None:
        """Biten isin kayitlarini TTL'e baglar — Redis calisan isin defteridir,
        kalici depo degil."""
        for k in (self._is(is_id), self._sayfalar(is_id), self._sonuc(is_id)):
            self.r.expire(k, BITEN_IS_TTL)

    # --- iptal (kooperatif) ------------------------------------------------

    def iptal_iste(self, is_id: str) -> bool:
        """Iptal bayragini basar. Worker SAYFA SINIRINDA bakar; yani iptal
        anlik degil, en fazla bir sayfa gecikmelidir (~30 sn) — devam eden
        LLM cagrisi disaridan temiz sekilde durdurulamaz."""
        if not self.r.exists(self._is(is_id)):
            return False
        self.r.hset(self._is(is_id), "iptal_istendi", 1)
        return True

    def iptal_mi(self, is_id: str) -> bool:
        return self.r.hget(self._is(is_id), "iptal_istendi") == "1"

    def iptal_edildi(self, is_id: str) -> None:
        self.r.hset(self._is(is_id), mapping={
            "durum": "iptal", "bitis": time.time()})
        self._ttl_uygula(is_id)

    # --- sayfa checkpoint'leri ---------------------------------------------

    def sayfa_kaydet(self, is_id: str, sayfa_no: int, sayfa_sonucu: dict) -> None:
        """Bir sayfanin sonucunu kalicilastirir ve ilerlemeyi gunceller.

        DIKKAT: cagrilmadan ONCE sayfanin gorselleri R2'ye yazilmis ve
        sayfa_sonucu icindeki gorseller anahtarlara donusmus olmalidir.
        """
        self.r.hset(self._sayfalar(is_id), str(sayfa_no),
                    json.dumps(sayfa_sonucu, ensure_ascii=False))
        # islenen sayisi kayitli sayfa sayisindan turetilir: ayni sayfa iki kez
        # islenirse sayac sismez (HSET idempotent)
        self.r.hset(self._is(is_id), "sayfa_islenen",
                    self.r.hlen(self._sayfalar(is_id)))

    def kaydedilmis_sayfalar(self, is_id: str) -> dict[int, dict]:
        ham = self.r.hgetall(self._sayfalar(is_id))
        return {int(k): json.loads(v) for k, v in ham.items()}

    def kaydedilmis_sayfa_nolari(self, is_id: str) -> set[int]:
        """Devam ederken hangi sayfalarin atlanacagini belirler."""
        return {int(k) for k in self.r.hkeys(self._sayfalar(is_id))}

    # --- kuyruk (worker tarafi) --------------------------------------------

    def is_al(self, tuketici: str,
              blok_ms: int = VARSAYILAN_BLOK_MS) -> Optional[tuple[str, str]]:
        """Kuyruktan bir is alir: (mesaj_id, is_id). Yoksa None.

        Mesaj onaylanana (onayla) kadar "teslim edildi" durumunda kalir;
        worker cokerse devral() ile baska bir worker'a gecebilir.
        """
        if blok_ms / 1000 >= SOKET_ZAMAN_ASIMI:
            raise ValueError(
                f"blok_ms ({blok_ms}) soket zaman asimindan ({SOKET_ZAMAN_ASIMI} sn) "
                "kucuk olmali, yoksa istemci cevabi beklemeden zaman asimina ugrar")
        try:
            cevap = self.r.xreadgroup(GRUP, tuketici, {self.stream: ">"},
                                      count=1, block=blok_ms)
        except redis.TimeoutError:
            return None  # bekleme suresi doldu, is gelmedi
        if not cevap:
            return None
        _, mesajlar = cevap[0]
        mesaj_id, alanlar = mesajlar[0]
        return mesaj_id, alanlar["is_id"]

    def onayla(self, mesaj_id: str) -> None:
        self.r.xack(self.stream, GRUP, mesaj_id)

    def devral(self, tuketici: str, bosta_ms: int = 60_000) -> list[tuple[str, str]]:
        """Olmus worker'larda kalmis isleri devralir.

        bosta_ms'den uzun suredir onaylanmamis mesajlar bu tuketiciye gecer.
        """
        _, mesajlar, _ = self.r.xautoclaim(
            self.stream, GRUP, tuketici, min_idle_time=bosta_ms, count=10)
        return [(mid, alanlar["is_id"]) for mid, alanlar in mesajlar if alanlar]

    def bekleyen_sayisi(self) -> int:
        """Alinmis ama onaylanmamis mesaj sayisi (islenmekte olan isler)."""
        return self.r.xpending(self.stream, GRUP)["pending"]

    def isleri_listele(self, limit: int = 50) -> list[dict]:
        """Kayitli isleri (yenisi once) dondurur. SCAN kullanir — gelistirme
        araci icindir, yuksek hacimde kullanilmamali."""
        ozetler = []
        for anahtar in self.r.scan_iter(match=f"{self.prefix}:is:*", count=500):
            if anahtar.endswith((":sayfalar", ":sonuc")):
                continue
            ozet = self.durum(anahtar.rsplit(":", 1)[1])
            if ozet:
                ozetler.append(ozet)
        ozetler.sort(key=lambda o: o["olusturma"], reverse=True)
        return ozetler[:limit]

    # --- bakim -------------------------------------------------------------

    def temizle(self) -> None:
        """Bu prefix'e ait TUM anahtarlari siler. Sadece testler icin."""
        anahtarlar = list(self.r.scan_iter(match=f"{self.prefix}:*", count=500))
        if anahtarlar:
            self.r.delete(*anahtarlar)
