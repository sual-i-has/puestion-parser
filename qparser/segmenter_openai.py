"""OpenAI backend'i: segmenter.py ile ayni prompt ve semayi kullanir.

Sadece tasima katmani farklidir; girdiler (sayfa goruntusu + blok listesi)
ve cikti sozlesmesi (OUTPUT_SCHEMA) birebir aynidir.
"""

from __future__ import annotations

import base64
import json

from openai import OpenAI

from .segmenter import OUTPUT_SCHEMA, SYSTEM_PROMPT, _blocks_payload

DEFAULT_MODEL = "gpt-5-mini"

# Bu gorev derin muhakemeden cok algi + yapisal cikarim; dusuk muhakeme
# seviyesi sayfa basi latency'i ciddi dusurur, kaliteyi (test edildi) korur.
# minimal | low | medium | high
REASONING_EFFORT = "low"


def segment_page_openai(
    client: OpenAI,
    page_data,
    model: str = DEFAULT_MODEL,
) -> dict:
    """Bir sayfayi ayristirir, OUTPUT_SCHEMA'ya uyan dict dondurur."""
    image_b64 = base64.standard_b64encode(page_data.render_png).decode("ascii")

    user_content = [
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{image_b64}"},
        },
        {
            "type": "text",
            "text": (
                f"Sayfa {page_data.page_number} "
                f"(genislik {page_data.width:.0f}pt, yukseklik {page_data.height:.0f}pt).\n\n"
                + _blocks_payload(page_data)
            ),
        },
    ]

    resp = client.chat.completions.create(
        model=model,
        reasoning_effort=REASONING_EFFORT,
        max_completion_tokens=32000,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "sinav_sayfasi",
                "strict": True,
                "schema": OUTPUT_SCHEMA,
            },
        },
    )

    choice = resp.choices[0]
    if choice.finish_reason == "length":
        raise RuntimeError(
            f"Sayfa {page_data.page_number}: cikti token sinirina takildi."
        )
    if choice.message.refusal:
        raise RuntimeError(
            f"Sayfa {page_data.page_number}: model reddetti: {choice.message.refusal}"
        )
    return json.loads(choice.message.content)
