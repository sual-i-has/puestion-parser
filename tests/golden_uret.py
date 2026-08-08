r"""Golden (referans) ciktiyi uretir.

Refactor ONCESI bir kez calistirilir; sonrasinda test_pipeline.py bu dosyayla
karsilastirir. Davranis KASITLI degistiyse yeniden calistirilir ve git diff'i
gozle incelenir.

    .\.venv\Scripts\python.exe tests\golden_uret.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJ))

from tests.yardimci import karsilastirilabilir, sonucu_calistir  # noqa: E402

HEDEF = Path(__file__).parent / "golden" / "ayt_11_14.json"


def main() -> int:
    HEDEF.parent.mkdir(parents=True, exist_ok=True)
    sonuc = karsilastirilabilir(sonucu_calistir())
    HEDEF.write_text(json.dumps(sonuc, ensure_ascii=False, indent=2, sort_keys=True),
                     encoding="utf-8")
    gorsel_adet = sum(len(q["gorseller"]) for q in sonuc["sorular"])
    gorsel_adet += sum(len(s["gorseller"])
                       for q in sonuc["sorular"] for s in q["secenekler"])
    print(f"{HEDEF} yazildi")
    print(f"  {len(sonuc['testler'])} test, {len(sonuc['sorular'])} soru, "
          f"{gorsel_adet} gorsel, {len(sonuc['uyarilar'])} uyari")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
