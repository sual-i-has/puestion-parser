r"""proto/ altindaki .proto dosyalarindan Python kodunu uretir.

.proto degistiginde calistir:

    .\.venv\Scripts\python.exe scripts\proto_uret.py

Uretilen dosyalar qparser/pb/ altina duser ve git'e girer (istemcinin
grpcio-tools kurmasina gerek kalmasin diye).

Not: .proto'nun proto/qparser/pb/ altinda durmasinin sebebi, uretilen
_pb2_grpc.py dosyasinin "from qparser.pb import service_pb2" seklinde DOGRU
mutlak import yazmasidir. Duz bir dizinde uretilirse "import service_pb2"
yazar ve paket icinden calismaz.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

PROJ = Path(__file__).resolve().parents[1]
PROTO_DIR = PROJ / "proto"
CIKTI = PROJ / "qparser" / "pb"


def main() -> int:
    protolar = sorted(PROTO_DIR.rglob("*.proto"))
    if not protolar:
        print(f"Hata: {PROTO_DIR} altinda .proto yok", file=sys.stderr)
        return 1

    CIKTI.mkdir(parents=True, exist_ok=True)
    init = CIKTI / "__init__.py"
    if not init.exists():
        init.write_text('"""Uretilmis gRPC kodu — elle duzenleme, '
                        'scripts/proto_uret.py calistir."""\n', encoding="utf-8")

    komut = [
        sys.executable, "-m", "grpc_tools.protoc",
        f"-I{PROTO_DIR}",
        f"--python_out={PROJ}",
        f"--pyi_out={PROJ}",
        f"--grpc_python_out={PROJ}",
        *[str(p) for p in protolar],
    ]
    sonuc = subprocess.run(komut, cwd=PROJ)
    if sonuc.returncode != 0:
        return sonuc.returncode

    for p in protolar:
        print(f"uretildi: {p.relative_to(PROJ)}")
    for f in sorted(CIKTI.glob("*_pb2*.py*")):
        print(f"  -> {f.relative_to(PROJ)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
