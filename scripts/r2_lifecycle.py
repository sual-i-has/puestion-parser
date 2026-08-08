r"""R2 bucket'ina yasam dongusu kurali kurar: gecici/ altindaki nesneler
7 gun sonra otomatik silinir.

Girdi PDF'leri is bitince gereksizdir. Silmeyi koda birakmak riskli — worker
cokerse dosya sonsuza kadar kalir. Kural depo tarafinda oldugu icin kod
calismasa bile isler.

Bir kez calistirilir, kalicidir:

    .\.venv\Scripts\python.exe scripts\r2_lifecycle.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from dotenv import load_dotenv

PROJ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJ))
load_dotenv(PROJ / ".env")

from qparser import storage  # noqa: E402

GUN = 7
KURAL_ID = "gecici-pdf-temizligi"


def main() -> int:
    if not storage.is_configured():
        print("R2 ayarlari eksik (.env)", file=sys.stderr)
        return 1

    s3 = storage.client()
    kural = {
        "ID": KURAL_ID,
        "Status": "Enabled",
        "Filter": {"Prefix": f"{storage.GECICI_PREFIX}/"},
        "Expiration": {"Days": GUN},
    }
    s3.put_bucket_lifecycle_configuration(
        Bucket=storage.bucket(),
        LifecycleConfiguration={"Rules": [kural]},
    )
    print(f"Kural kuruldu: '{storage.GECICI_PREFIX}/' altindaki nesneler "
          f"{GUN} gun sonra silinecek")

    mevcut = s3.get_bucket_lifecycle_configuration(Bucket=storage.bucket())
    for r in mevcut.get("Rules", []):
        print(f"  dogrulama -> id={r['ID']} durum={r['Status']} "
              f"prefix={r.get('Filter', {}).get('Prefix')!r} "
              f"gun={r.get('Expiration', {}).get('Days')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
