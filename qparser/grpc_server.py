r"""gRPC servisi: kuyruga is koyar, durum ve sonuc dondurur.

    .\.venv\Scripts\python.exe -m qparser.grpc_server

Isi BU SUREC ISLEMEZ — yalnizca kuyruga koyar. Isleme worker'da olur
(python -m qparser.worker). Ikisi ayri surectir: servis cokse bile isler
devam eder, worker sayisi ayri olceklenir.

Sunucu yansimasi (reflection) acik: Postman/grpcurl .proto dosyasina ihtiyac
duymadan servisi kesfeder.
"""

from __future__ import annotations

import os
import signal
import sys
import time
import uuid
from concurrent import futures
from typing import Iterator

import grpc
import pymupdf
from dotenv import load_dotenv
from grpc_reflection.v1alpha import reflection

from . import gunluk, storage
from .jobstore import JobStore
from .pb import service_pb2 as pb
from .pb import service_pb2_grpc as pb_grpc

gun = gunluk.al("grpc")

VARSAYILAN_PORT = 50051
MAKS_YUKLEME = 200 * 1024 * 1024  # 200 MB


# --- sozluk -> protobuf ----------------------------------------------------

def _durum_mesaji(d: dict) -> pb.JobStatus:
    return pb.JobStatus(
        is_id=d["is_id"],
        durum=d["durum"],
        dosya_adi=d.get("dosya_adi") or "",
        pdf_key=d.get("pdf_key") or "",
        sayfa_toplam=d["sayfa_toplam"],
        sayfa_islenen=d["sayfa_islenen"],
        yuzde=d["yuzde"] or 0.0,
        iptal_istendi=d["iptal_istendi"],
        hata=d.get("hata") or "",
        deneme=d.get("deneme", 0),
        tuketici=d.get("tuketici") or "",
        olusturma=d["olusturma"],
        baslama=d.get("baslama") or 0.0,
        bitis=d.get("bitis") or 0.0,
    )


def _gorsel_mesajlari(gorseller: list[dict]) -> list[pb.Gorsel]:
    return [
        pb.Gorsel(ad=g.get("ad", ""), key=g.get("key", ""),
                  url=g.get("url", ""), boyut_bayt=g.get("boyut_bayt", 0))
        for g in gorseller
    ]


def _sonuc_mesaji(is_id: str, sonuc: dict) -> pb.JobResult:
    mesaj = pb.JobResult(is_id=is_id, uyarilar=sonuc.get("uyarilar", []))

    for t in sonuc.get("testler", []):
        test = mesaj.testler.add(
            id=t["id"],
            test_no=t.get("test_no") or 0,
            test_adi=t.get("test_adi") or "",
            konu=t.get("konu") or "",
            unite=t.get("unite") or "",
            sayfalar=t.get("sayfalar", []),
        )
        # JSON'dan gelirken sozluk anahtarlari string olur
        for no, harf in (t.get("cevap_anahtari") or {}).items():
            test.cevap_anahtari[int(no)] = harf

    for p in sonuc.get("paragraflar", []):
        mesaj.paragraflar.add(id=p.get("id", ""), metin=p.get("metin", ""),
                              sayfa=p.get("sayfa") or 0)

    for q in sonuc.get("sorular", []):
        kaynak = q.get("kaynak") or {}
        soru = mesaj.sorular.add(
            soru_no=q["soru_no"],
            test_id=q.get("test_id") or "",
            metin=q.get("metin", ""),
            cevap=q.get("cevap") or "",
            ortak_paragraf_id=q.get("ortak_paragraf_id") or "",
            ders_tahmini=q.get("ders_tahmini") or "",
            gorseller=_gorsel_mesajlari(q.get("gorseller", [])),
            kaynak=pb.Kaynak(
                pdf=kaynak.get("pdf", ""),
                sayfa=kaynak.get("sayfa") or 0,
                bbox=kaynak.get("bbox") or [],
                devam_ediyor=kaynak.get("devam_ediyor", False),
            ),
        )
        for s in q.get("secenekler", []):
            soru.secenekler.add(
                harf=s.get("harf", ""),
                metin=s.get("metin", ""),
                gorseller=_gorsel_mesajlari(s.get("gorseller", [])),
            )
    return mesaj


# --- servis ----------------------------------------------------------------

class QParserServicer(pb_grpc.QParserServicer):

    def __init__(self, store: JobStore | None = None):
        self.store = store or JobStore()

    def _durum_ya_da_hata(self, is_id: str, context) -> dict:
        d = self.store.durum(is_id)
        if d is None:
            gun.uyari("bilinmeyen_is_sorgulandi", is_id=is_id)
            context.abort(grpc.StatusCode.NOT_FOUND, f"Is bulunamadi: {is_id}")
        return d

    def UploadPdf(self, request_iterator: Iterator[pb.UploadPdfRequest],
                  context) -> pb.UploadPdfResponse:
        dosya_adi = "girdi.pdf"
        parcalar: list[bytes] = []
        toplam = 0
        ilk = True

        for istek in request_iterator:
            alan = istek.WhichOneof("payload")
            if ilk:
                ilk = False
                if alan == "metadata":
                    dosya_adi = istek.metadata.dosya_adi or dosya_adi
                    continue
            if alan != "chunk":
                context.abort(grpc.StatusCode.INVALID_ARGUMENT,
                              "Ilk mesaj metadata, sonrakiler chunk olmali")
            toplam += len(istek.chunk)
            if toplam > MAKS_YUKLEME:
                context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED,
                              f"PDF cok buyuk (> {MAKS_YUKLEME // 1024 // 1024} MB)")
            parcalar.append(istek.chunk)

        icerik = b"".join(parcalar)
        if not icerik:
            gun.uyari("yukleme_reddedildi", sebep="bos", dosya=dosya_adi)
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Bos yukleme")
        try:
            pymupdf.open(stream=icerik, filetype="pdf").close()
        except Exception as e:
            gun.uyari("yukleme_reddedildi", sebep="bozuk_pdf",
                      dosya=dosya_adi, bayt=len(icerik), hata=str(e))
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, f"PDF acilamadi: {e}")

        t = time.time()
        # Ada rastgele onek: ayni adli iki yukleme birbirinin uzerine yazmasin
        key = storage.put_pdf(f"{uuid.uuid4().hex[:12]}_{dosya_adi}", icerik)
        gun.olay("pdf_yuklendi", pdf_key=key, bayt=len(icerik),
                 sure_sn=round(time.time() - t, 2))
        return pb.UploadPdfResponse(pdf_key=key, boyut_bayt=len(icerik))

    def SubmitJob(self, request: pb.SubmitJobRequest, context) -> pb.JobStatus:
        if not request.pdf_key:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "pdf_key zorunlu")
        if not storage.exists(request.pdf_key):
            gun.uyari("is_reddedildi", sebep="depoda_yok",
                      pdf_key=request.pdf_key)
            context.abort(grpc.StatusCode.NOT_FOUND,
                          f"Depoda yok: {request.pdf_key}")
        if request.backend and request.backend not in ("openai", "claude"):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT,
                          "backend 'openai' veya 'claude' olmali")

        is_id = self.store.gonder(
            request.pdf_key,
            dosya_adi=request.dosya_adi or "girdi.pdf",
            params={
                "pages": request.pages or None,
                "backend": request.backend or "openai",
                "model": request.model or None,
                "zoom": request.zoom or 2.5,
            },
        )
        gun.olay("is_kuyruga_girdi", is_id=is_id, pdf_key=request.pdf_key,
                 dosya=request.dosya_adi or "girdi.pdf",
                 sayfalar=request.pages or "hepsi",
                 backend=request.backend or "openai")
        return _durum_mesaji(self.store.durum(is_id))

    def GetStatus(self, request: pb.JobRef, context) -> pb.JobStatus:
        return _durum_mesaji(self._durum_ya_da_hata(request.is_id, context))

    def GetResult(self, request: pb.JobRef, context) -> pb.JobResult:
        d = self._durum_ya_da_hata(request.is_id, context)
        if d["durum"] == "hata":
            context.abort(grpc.StatusCode.ABORTED, f"Is hata ile bitti: {d['hata']}")
        if d["durum"] != "tamamlandi":
            context.abort(
                grpc.StatusCode.FAILED_PRECONDITION,
                f"Is henuz bitmedi (durum: {d['durum']}, "
                f"{d['sayfa_islenen']}/{d['sayfa_toplam']} sayfa)")
        sonuc = self.store.sonuc(request.is_id)
        if sonuc is None:
            context.abort(grpc.StatusCode.NOT_FOUND,
                          "Sonuc kaydi bulunamadi (TTL dolmus olabilir)")
        return _sonuc_mesaji(request.is_id, sonuc)

    def CancelJob(self, request: pb.JobRef, context) -> pb.JobStatus:
        self._durum_ya_da_hata(request.is_id, context)
        self.store.iptal_iste(request.is_id)
        gun.olay("iptal_istendi", is_id=request.is_id)
        return _durum_mesaji(self.store.durum(request.is_id))

    def ListJobs(self, request: pb.ListJobsRequest, context) -> pb.ListJobsResponse:
        isler = self.store.isleri_listele(limit=request.limit or 20)
        return pb.ListJobsResponse(isler=[_durum_mesaji(d) for d in isler])


# --- sunucu ----------------------------------------------------------------

def sunucu_kur(store: JobStore | None = None, port: int = VARSAYILAN_PORT,
               max_workers: int = 10) -> tuple[grpc.Server, int]:
    """Sunucuyu kurar (baslatmaz); (sunucu, gercek_port) dondurur.
    port=0 verilirse isletim sistemi bos bir port secer (testlerde kullanilir)."""
    sunucu = grpc.server(futures.ThreadPoolExecutor(max_workers=max_workers))
    pb_grpc.add_QParserServicer_to_server(QParserServicer(store), sunucu)

    reflection.enable_server_reflection(
        (pb.DESCRIPTOR.services_by_name["QParser"].full_name,
         reflection.SERVICE_NAME),
        sunucu,
    )
    gercek_port = sunucu.add_insecure_port(f"[::]:{port}")
    return sunucu, gercek_port


def main() -> int:
    load_dotenv()
    gunluk.kur("grpc")
    port = int(os.getenv("GRPC_PORT", VARSAYILAN_PORT))
    sunucu, gercek_port = sunucu_kur(port=port)
    sunucu.start()
    gun.olay("grpc_dinliyor", port=gercek_port, yansima=True)

    def dur(_signum, _frame):
        gun.olay("kapatma_isareti_alindi")
        sunucu.stop(grace=5)

    signal.signal(signal.SIGINT, dur)
    signal.signal(signal.SIGTERM, dur)
    sunucu.wait_for_termination()
    return 0


if __name__ == "__main__":
    sys.exit(main())
