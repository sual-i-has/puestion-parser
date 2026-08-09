"""Test ortami: .env'i yukler (pytest kendiliginden yuklemez).

load_dotenv konum bagimli calistigi icin mutlak yol verilir.
"""

from pathlib import Path

from dotenv import load_dotenv

PROJ = Path(__file__).resolve().parents[1]
load_dotenv(PROJ / ".env")
