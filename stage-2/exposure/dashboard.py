"""The dashboard page of `GET /dashboard`: one self-contained document (stage 2, "Dashboard").

The style and script are written as their own files and put into the page here, so one
request brings everything and nothing is loaded from any other host.
"""
from __future__ import annotations

from pathlib import Path

_STATIC = Path(__file__).with_name("static")


def _read(name: str) -> str:
    return (_STATIC / name).read_text(encoding="utf-8")


PAGE = _read("dashboard.html") \
    .replace("/*{css}*/", _read("dashboard.css")) \
    .replace("/*{js}*/", _read("dashboard.js")) \
    .encode("utf-8")

CONTENT_TYPE = "text/html; charset=utf-8"

# The policy lets the page use what it carries and call its own service, and nothing else.
HEADERS = (
    ("Content-Security-Policy",
     "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
     "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
     "frame-ancestors 'none'"),
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
)
