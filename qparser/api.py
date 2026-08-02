"""HTTP API: PDF'i POST et, ayristirilmis sorulari JSON olarak al.

Calistirma:
    .\\.venv\\Scripts\\python.exe -m uvicorn qparser.api:app --port 8000

Kullanim (asenkron kuyruk):
    curl -X POST "http://localhost:8000/jobs?pages=1-10" -F "file=@sinav.pdf"
      -> {"is_id": "...", "durum": "kuyrukta"}
    curl http://localhost:8000/jobs/{is_id}            # durum + ilerleme
    curl http://localhost:8000/jobs/{is_id}/sonuc      # bitince JSON sonuc
"""

from __future__ import annotations

import base64

import pymupdf
from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware

from .jobs import JobStore

load_dotenv()

app = FastAPI(
    title="qparser API",
    description="Sinav PDF'lerinden soru ayristirma servisi (prototip)",
    version="0.2.0",
)

# yerel gelistirme: tarayicidan (test.html, file:// dahil) erisim icin
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

jobs = JobStore(max_workers=2)


def _encode_images(result: dict, gorsel_base64: bool) -> dict:
    """PNG bytes'lari JSON'a uygun hale getirir; kaynak sozlugu degistirmez
    (ayni is sonucu birden fazla kez sorgulanabilir)."""

    def kodla(gorseller: list[dict]) -> list[dict]:
        donusmus = []
        for g in gorseller:
            item = {"ad": g["ad"], "boyut_bayt": len(g["png"])}
            if gorsel_base64:
                item["png_base64"] = base64.standard_b64encode(
                    g["png"]).decode("ascii")
            donusmus.append(item)
        return donusmus

    out = {**result, "sorular": []}
    for q in result["sorular"]:
        out["sorular"].append({
            **q,
            "gorseller": kodla(q["gorseller"]),
            "secenekler": [
                {**s, "gorseller": kodla(s["gorseller"])}
                for s in q["secenekler"]
            ],
        })
    return out


async def _read_pdf(file: UploadFile) -> bytes:
    if file.content_type not in ("application/pdf", "application/octet-stream", None):
        raise HTTPException(415, f"PDF bekleniyor, gelen: {file.content_type}")
    content = await file.read()
    try:
        pymupdf.open(stream=content, filetype="pdf").close()
    except Exception as e:
        raise HTTPException(400, f"PDF acilamadi: {e}") from e
    return content


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


# --- Asenkron kuyruk --------------------------------------------------------

@app.post("/jobs", status_code=202)
async def create_job(
    file: UploadFile = File(..., description="Islenecek sinav PDF'i"),
    pages: str | None = Query(None, description="Sayfa araligi, ör. 1-5 veya 1,3,7"),
    backend: str = Query("openai", pattern="^(openai|claude)$"),
    model: str | None = Query(None, description="Model ID (bos: backend varsayilani)"),
    use_mathpix: bool = Query(False, description="Mathpix OCR destegi"),
) -> dict:
    content = await _read_pdf(file)
    job = jobs.submit(
        content,
        dosya_adi=file.filename or "upload.pdf",
        params={
            "pages": pages,
            "backend": backend,
            "model": model,
            "use_mathpix": use_mathpix,
        },
    )
    return {
        "is_id": job.id,
        "durum": job.durum,
        "takip": f"/jobs/{job.id}",
        "sonuc": f"/jobs/{job.id}/sonuc",
    }


@app.get("/jobs")
def list_jobs() -> list[dict]:
    return jobs.list()


@app.get("/jobs/{is_id}")
def job_status(is_id: str) -> dict:
    job = jobs.get(is_id)
    if job is None:
        raise HTTPException(404, "Is bulunamadi")
    return job.ozet()


@app.get("/jobs/{is_id}/sonuc")
def job_result(
    is_id: str,
    gorsel_base64: bool = Query(True, description="Gorselleri base64 olarak gom"),
) -> dict:
    job = jobs.get(is_id)
    if job is None:
        raise HTTPException(404, "Is bulunamadi")
    if job.durum == "hata":
        raise HTTPException(502, f"Is hata ile bitti: {job.hata}")
    if job.durum != "tamamlandi":
        raise HTTPException(
            409, f"Is henuz bitmedi (durum: {job.durum}, "
                 f"{job.sayfa_islenen}/{job.sayfa_toplam} sayfa)")
    return _encode_images(job.sonuc, gorsel_base64)
