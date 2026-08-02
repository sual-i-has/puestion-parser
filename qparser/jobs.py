"""Bellek ici is kuyrugu (prototip).

Harici bagimlilik yok: isler bir ThreadPoolExecutor'da calisir, durumlari
bellekte tutulur. Sunucu yeniden baslarsa isler kaybolur — uretimde bunun
yerine kalici bir kuyruk (ör. Redis + worker) kullanilmalidir.
"""

from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Optional

import pymupdf

from .pipeline import parse_pages_spec, parse_pdf

# durumlar: kuyrukta -> isleniyor -> tamamlandi | hata


@dataclass
class Job:
    id: str
    dosya_adi: str
    params: dict
    pdf_bytes: bytes
    durum: str = "kuyrukta"
    olusturulma: float = field(default_factory=time.time)
    baslama: Optional[float] = None
    bitis: Optional[float] = None
    sayfa_toplam: int = 0
    sayfa_islenen: int = 0
    hata: Optional[str] = None
    sonuc: Optional[dict] = None

    def ozet(self) -> dict:
        d = {
            "is_id": self.id,
            "dosya_adi": self.dosya_adi,
            "durum": self.durum,
            "sayfa_toplam": self.sayfa_toplam,
            "sayfa_islenen": self.sayfa_islenen,
        }
        if self.baslama and self.bitis:
            d["sure_sn"] = round(self.bitis - self.baslama, 1)
        if self.hata:
            d["hata"] = self.hata
        return d


class JobStore:
    def __init__(self, max_workers: int = 2):
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=max_workers)

    def submit(self, pdf_bytes: bytes, dosya_adi: str, params: dict) -> Job:
        job = Job(
            id=uuid.uuid4().hex[:12],
            dosya_adi=dosya_adi,
            params=params,
            pdf_bytes=pdf_bytes,
        )
        with self._lock:
            self._jobs[job.id] = job
        self._pool.submit(self._run, job)
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self) -> list[dict]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j.olusturulma,
                          reverse=True)
        return [j.ozet() for j in jobs]

    def _run(self, job: Job) -> None:
        job.durum = "isleniyor"
        job.baslama = time.time()
        try:
            doc = pymupdf.open(stream=job.pdf_bytes, filetype="pdf")
            try:
                job.sayfa_toplam = len(
                    parse_pages_spec(job.params.get("pages"), doc.page_count))

                def on_page(_msg: str) -> None:
                    job.sayfa_islenen += 1

                job.sonuc = parse_pdf(
                    doc,
                    pdf_name=job.dosya_adi,
                    pages=job.params.get("pages"),
                    backend=job.params.get("backend", "openai"),
                    model=job.params.get("model"),
                    use_mathpix=job.params.get("use_mathpix", False),
                    progress=on_page,
                )
            finally:
                doc.close()
            job.durum = "tamamlandi"
        except Exception as e:  # isci thread'i — hatayi is kaydina yaz
            job.durum = "hata"
            job.hata = f"{type(e).__name__}: {e}"
        finally:
            job.bitis = time.time()
            job.pdf_bytes = b""  # islenen PDF'i bellekte tutma
