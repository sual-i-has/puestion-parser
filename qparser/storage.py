"""Cloudflare R2 (S3 uyumlu) nesne deposu.

Iki tur nesne saklanir ve OMURLERI FARKLIDIR:

    temporary/{yukleme_id}/{dosya}          girdi PDF'i — is bitince gereksiz.
                                            Yasam dongusu kurali ile otomatik
                                            silinir (scripts/r2_lifecycle.py);
                                            kodun silmeyi hatirlamasina
                                            guvenilmez.

    question_image/{is_id}/{ad}.png         kesilmis soru gorselleri — URUNUN
                                            KENDISI, kalicidir.

Ad neden rastgele DEGIL: checkpoint'ten devam ederken bir sayfa yeniden
islenebilir. Ad deterministik oldugu icin ayni gorsel ayni anahtarin uzerine
yazilir. UUID kullanilsaydi her yeniden islemede kopya birikirdi.

Iki taraftaki id ayni DEGILDIR: PDF is kaydindan once yuklendigi icin is_id
henuz yoktur, klasor adi yukleyenin sectigi keyfi bir etikettir. Gorsellerin
klasoru ise gercek is id'sidir (worker yazarken is bellidir).

PDF'in saklanmasinin sebebi checkpoint: is yarida kesilirse yeni worker PDF'i
buradan cekip kalan sayfalardan devam eder. Sayfa render'lari SAKLANMAZ —
PDF'ten saniyenin onda birinde, bedavaya, birebir yeniden uretilebilirler.

Ortam degiskenleri: R2_ENDPOINT, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY,
R2_BUCKET_NAME, R2_PUBLIC_URL (istege bagli, herkese acik URL uretmek icin).
"""

from __future__ import annotations

import os
import threading

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

PDF_PREFIX = "temporary"          # yasam dongusu kurali bu prefix'i temizler
GORSEL_PREFIX = "question_image"  # kalici

_client = None
_lock = threading.Lock()


def is_configured() -> bool:
    return all(os.getenv(k) for k in (
        "R2_ENDPOINT", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET_NAME"))


def bucket() -> str:
    return os.environ["R2_BUCKET_NAME"]


def client():
    """Paylasilan boto3 istemcisi (thread-guvenli; gorseller paralel yazilir)."""
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                if not is_configured():
                    raise RuntimeError(
                        "R2 ayarlari eksik: R2_ENDPOINT / R2_ACCESS_KEY_ID / "
                        "R2_SECRET_ACCESS_KEY / R2_BUCKET_NAME (.env dosyasina ekleyin).")
                _client = boto3.client(
                    "s3",
                    endpoint_url=os.environ["R2_ENDPOINT"],
                    aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
                    aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
                    region_name="auto",
                    config=Config(signature_version="s3v4",
                                  retries={"max_attempts": 3, "mode": "standard"}),
                )
    return _client


# --- anahtar semasi --------------------------------------------------------

def pdf_key(yukleme_id: str, dosya_adi: str = "girdi.pdf") -> str:
    return f"{PDF_PREFIX}/{yukleme_id}/{dosya_adi}"


def gorsel_key(is_id: str, ad: str) -> str:
    return f"{GORSEL_PREFIX}/{is_id}/{ad}"


def is_gorsel_oneki(is_id: str) -> str:
    """Bir isin tum gorsellerini listelemek/silmek icin kullanilacak onek."""
    return f"{GORSEL_PREFIX}/{is_id}/"


# --- temel islemler --------------------------------------------------------

def put(key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
    client().put_object(Bucket=bucket(), Key=key, Body=data, ContentType=content_type)
    return key


def get(key: str) -> bytes:
    return client().get_object(Bucket=bucket(), Key=key)["Body"].read()


def exists(key: str) -> bool:
    try:
        client().head_object(Bucket=bucket(), Key=key)
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def delete(key: str) -> None:
    client().delete_object(Bucket=bucket(), Key=key)


def delete_prefix(prefix: str) -> int:
    """Prefix altindaki tum nesneleri siler, silinen sayisini dondurur."""
    s3 = client()
    silinen = 0
    token = None
    while True:
        kwargs = {"Bucket": bucket(), "Prefix": prefix}
        if token:
            kwargs["ContinuationToken"] = token
        resp = s3.list_objects_v2(**kwargs)
        nesneler = [{"Key": o["Key"]} for o in resp.get("Contents", [])]
        if nesneler:
            s3.delete_objects(Bucket=bucket(), Delete={"Objects": nesneler})
            silinen += len(nesneler)
        if not resp.get("IsTruncated"):
            return silinen
        token = resp.get("NextContinuationToken")


# --- ise ozel yardimcilar --------------------------------------------------

def put_pdf(yukleme_id: str, data: bytes, dosya_adi: str = "girdi.pdf") -> str:
    return put(pdf_key(yukleme_id, dosya_adi), data, "application/pdf")


def get_pdf(key: str) -> bytes:
    """PDF'i anahtariyla ceker. Anahtar disaridan (ana servisten) gelebilecegi
    icin bizim sema disinda da olabilir — bilerek serbest birakildi."""
    return get(key)


def put_gorsel(is_id: str, ad: str, png: bytes) -> str:
    return put(gorsel_key(is_id, ad), png, "image/png")


def public_url(key: str) -> str | None:
    """R2_PUBLIC_URL tanimliysa herkese acik URL, degilse None."""
    taban = os.getenv("R2_PUBLIC_URL")
    return f"{taban.rstrip('/')}/{key}" if taban else None
