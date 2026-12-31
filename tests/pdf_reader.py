"""Read the text back out of a reportlab PDF, for the export tests.

No PDF reader is installed in this project and none is added for the tests:
the files reportlab writes are simple enough to decode with the standard
library. Each page stream is ASCII85 + zlib, and text is drawn by ``( ) Tj``.
"""

from __future__ import annotations

import base64
import re
import zlib
from pathlib import Path

_ESCAPES = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}


def _unescape(match: "re.Match[bytes]") -> bytes:
    """One PDF string escape: ``\\(``, ``\\)``, ``\\\\``, ``\\n`` or octal ``\\227``."""
    code = match.group(1)
    if code[:1].isdigit():
        return bytes([int(code, 8)])
    return _ESCAPES.get(code, code)


def pdf_text(path: Path) -> str:
    """Every piece of text drawn in the PDF, joined in drawing order.

    A Paragraph draws "F&O" as three pieces (F, &, O), so pieces are joined
    with nothing between them; runs of spaces are collapsed to one. Bytes are
    WinAnsi, read as cp1252, so the em dash arrives as a real em dash.
    """
    pieces: list[str] = []
    for stream in re.finditer(rb"stream\r?\n(.*?)endstream", path.read_bytes(), re.S):
        body = stream.group(1).strip()
        try:
            if body.endswith(b"~>"):
                body = base64.a85decode(body[:-2])
            body = zlib.decompress(body)
        except Exception:
            continue                       # not a page stream
        for raw in re.findall(rb"\((?:\\.|[^\\()])*\)\s*Tj", body):
            raw = raw[1:raw.rindex(b")")]
            raw = re.sub(rb"\\([0-7]{1,3}|.)", _unescape, raw)
            pieces.append(raw.decode("cp1252", errors="replace"))
    return re.sub(r" +", " ", "".join(pieces))
