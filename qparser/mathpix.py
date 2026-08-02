"""Mathpix v3/text istemcisi (istege bagli katman).

MATHPIX_APP_ID ve MATHPIX_APP_KEY ortam degiskenleri tanimliysa kullanilir.
Sayfa goruntusunu LaTeX'li metne cevirir; segmenter'a referans olarak verilir.
"""

from __future__ import annotations

import base64
import os

import requests

API_URL = "https://api.mathpix.com/v3/text"


def is_configured() -> bool:
    return bool(os.getenv("MATHPIX_APP_ID") and os.getenv("MATHPIX_APP_KEY"))


def ocr_image(png_bytes: bytes, timeout: float = 60.0) -> str:
    """PNG goruntuyu Mathpix'e gonderir, LaTeX'li duz metin dondurur."""
    if not is_configured():
        raise RuntimeError(
            "MATHPIX_APP_ID / MATHPIX_APP_KEY tanimli degil (.env dosyasina ekleyin)."
        )
    resp = requests.post(
        API_URL,
        headers={
            "app_id": os.environ["MATHPIX_APP_ID"],
            "app_key": os.environ["MATHPIX_APP_KEY"],
        },
        json={
            "src": "data:image/png;base64,"
                   + base64.standard_b64encode(png_bytes).decode("ascii"),
            "formats": ["text"],
            "math_inline_delimiters": ["$", "$"],
            "math_display_delimiters": ["$$", "$$"],
            "rm_spaces": True,
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    if "error" in data:
        raise RuntimeError(f"Mathpix hatasi: {data['error']}")
    return data.get("text", "")
