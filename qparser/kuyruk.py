r"""Kuyruk komut satiri araci — is gonder, durum sor, sonucu indir.

gRPC gelene kadar kuyruga is koymanin yolu budur; sonrasinda da gelistirme
araci olarak kalir (Postman'a 6 milyon karakterlik base64 yapistirmaktan
kolaydir).

    # 1. terminal: worker
    .\.venv\Scripts\python.exe -m qparser.worker

    # 2. terminal: is gonder ve takip et
    .\.venv\Scripts\python.exe -m qparser.kuyruk gonder sample\ayt.pdf --pages 11-14
    .\.venv\Scripts\python.exe -m qparser.kuyruk bekle <is_id>
    .\.venv\Scripts\python.exe -m qparser.kuyruk sonuc <is_id> -o cikti

    # digerleri
    .\.venv\Scripts\python.exe -m qparser.kuyruk isler
    .\.venv\Scripts\python.exe -m qparser.kuyruk iptal <is_id>
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from . import storage
from .jobstore import JobStore


def _saat(zaman: float | None) -> str:
    return datetime.fromtimestamp(zaman).strftime("%H:%M:%S") if zaman else "-"


def _durum_yaz(d: dict) -> None:
    satir = f"{d['is_id']}  {d['durum']:<11}"
    if d["sayfa_toplam"]:
        satir += f"  {d['sayfa_islenen']}/{d['sayfa_toplam']} sayfa"
        if d["yuzde"] is not None:
            satir += f"  (%{d['yuzde']})"
    if d["baslama"] and d["bitis"]:
        satir += f"  {d['bitis'] - d['baslama']:.1f} sn"
    if d["iptal_istendi"] and d["durum"] not in ("iptal", "tamamlandi"):
        satir += "  [iptal istendi]"
    print(satir)
    if d["hata"]:
        print(f"    HATA: {d['hata']}")


def komut_gonder(store: JobStore, args) -> int:
    pdf = Path(args.pdf)
    if not pdf.exists():
        print(f"Hata: {pdf} bulunamadi", file=sys.stderr)
        return 1

    baytlar = pdf.read_bytes()
    # Ada rastgele onek: ayni adli iki PDF birbirinin uzerine yazmasin
    # (bir is calisirken girdisi degisirse checkpoint yanlis dosyayi okur)
    pdf_key = storage.put_pdf(f"{uuid.uuid4().hex[:12]}_{pdf.name}", baytlar)
    print(f"PDF yuklendi: {pdf_key} ({len(baytlar) / 1024:.0f} KB)")

    is_id = store.gonder(pdf_key, dosya_adi=pdf.name, params={
        "pages": args.pages,
        "backend": args.backend,
        "model": args.model,
        "zoom": args.zoom,
    })
    print(f"is_id: {is_id}")
    print(f"takip: python -m qparser.kuyruk bekle {is_id}")
    return 0


def komut_durum(store: JobStore, args) -> int:
    d = store.durum(args.is_id)
    if d is None:
        print("Is bulunamadi", file=sys.stderr)
        return 1
    _durum_yaz(d)
    return 0


def komut_bekle(store: JobStore, args) -> int:
    onceki = None
    while True:
        d = store.durum(args.is_id)
        if d is None:
            print("Is bulunamadi", file=sys.stderr)
            return 1
        imza = (d["durum"], d["sayfa_islenen"])
        if imza != onceki:
            _durum_yaz(d)
            onceki = imza
        if d["durum"] in ("tamamlandi", "hata", "iptal"):
            return 0 if d["durum"] == "tamamlandi" else 1
        time.sleep(args.aralik)


def komut_sonuc(store: JobStore, args) -> int:
    d = store.durum(args.is_id)
    if d is None:
        print("Is bulunamadi", file=sys.stderr)
        return 1
    if d["durum"] != "tamamlandi":
        print(f"Is henuz bitmedi (durum: {d['durum']})", file=sys.stderr)
        return 1

    sonuc = store.sonuc(args.is_id)
    out = Path(args.out)
    img_dir = out / "gorseller"
    img_dir.mkdir(parents=True, exist_ok=True)

    def indir(gorseller: list[dict]) -> list[str]:
        yollar = []
        for g in gorseller:
            (img_dir / g["ad"]).write_bytes(storage.get(g["key"]))
            yollar.append(f"gorseller/{g['ad']}")
        return yollar

    adet = 0
    for q in sonuc["sorular"]:
        q["gorseller"] = indir(q["gorseller"])
        adet += len(q["gorseller"])
        for s in q["secenekler"]:
            s["gorseller"] = indir(s["gorseller"])
            adet += len(s["gorseller"])

    hedef = out / "sorular.json"
    hedef.write_text(json.dumps(sonuc, ensure_ascii=False, indent=2),
                     encoding="utf-8")
    print(f"{hedef}  ({len(sonuc['sorular'])} soru, {adet} gorsel indirildi)")
    for u in sonuc["uyarilar"]:
        print(f"UYARI: {u}", file=sys.stderr)
    return 0


def komut_iptal(store: JobStore, args) -> int:
    if not store.iptal_iste(args.is_id):
        print("Is bulunamadi", file=sys.stderr)
        return 1
    print("Iptal istendi. Worker sayfa sinirinda duracak (anlik degil).")
    return 0


def komut_isler(store: JobStore, args) -> int:
    isler = store.isleri_listele(limit=args.limit)
    if not isler:
        print("(kayitli is yok)")
        return 0
    for d in isler:
        print(f"{_saat(d['olusturma'])}  ", end="")
        _durum_yaz(d)
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    p = argparse.ArgumentParser(prog="qparser.kuyruk",
                                description="qparser is kuyrugu araci")
    alt = p.add_subparsers(dest="komut", required=True)

    g = alt.add_parser("gonder", help="PDF'i depoya yukle ve kuyruga at")
    g.add_argument("pdf")
    g.add_argument("--pages", default=None, help="ör. 11-14 veya 1,3,7")
    g.add_argument("--backend", default="openai", choices=["openai", "claude"])
    g.add_argument("--model", default=None)
    g.add_argument("--zoom", type=float, default=2.5)
    g.set_defaults(fn=komut_gonder)

    d = alt.add_parser("durum", help="tek seferlik durum")
    d.add_argument("is_id")
    d.set_defaults(fn=komut_durum)

    b = alt.add_parser("bekle", help="bitene kadar ilerlemeyi izle")
    b.add_argument("is_id")
    b.add_argument("--aralik", type=float, default=2.0)
    b.set_defaults(fn=komut_bekle)

    s = alt.add_parser("sonuc", help="sonucu ve gorselleri diske indir")
    s.add_argument("is_id")
    s.add_argument("-o", "--out", default="cikti")
    s.set_defaults(fn=komut_sonuc)

    i = alt.add_parser("iptal", help="iptal bayragini bas")
    i.add_argument("is_id")
    i.set_defaults(fn=komut_iptal)

    l = alt.add_parser("isler", help="kayitli isleri listele")
    l.add_argument("--limit", type=int, default=20)
    l.set_defaults(fn=komut_isler)

    args = p.parse_args(argv)
    return args.fn(JobStore(), args)


if __name__ == "__main__":
    raise SystemExit(main())
