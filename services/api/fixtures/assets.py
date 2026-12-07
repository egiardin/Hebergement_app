"""Ressources binaires du corpus de test, générées sans dépendance externe.

Le corpus T02 exige une image intégrée et un PDF. Plutôt que d'embarquer des
binaires opaques, on les fabrique ici (PNG banner, PDF d'une page) : reproductible,
lisible et sans ajouter de dépendance (ni Pillow, ni reportlab).
"""

from __future__ import annotations

import struct
import zlib

# Charte Pierre : vert principal et vert sombre (voir docs/DESIGN_TOKENS.css).
_TOP = (86, 139, 71)      # #568B47
_BOTTOM = (16, 61, 44)    # #103d2c


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    )


def banner_png(width: int = 320, height: int = 96) -> bytes:
    """Bannière PNG (dégradé vertical vert → vert sombre) pour l'image intégrée."""
    if width < 1 or height < 1:
        raise ValueError("Dimensions PNG invalides")

    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filtre « None » sur chaque ligne d'octets bruts
        ratio = y / (height - 1) if height > 1 else 0.0
        pixel = bytes(
            round(top + (bottom - top) * ratio)
            for top, bottom in zip(_TOP, _BOTTOM)
        )
        raw += pixel * width

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # RVB 8 bits
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", header)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + _png_chunk(b"IEND", b"")
    )


def _pdf_escape(text: str) -> str:
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def contract_pdf(
    title: str = "Contrat de séjour - Hôtel A",
    lines: tuple[str, ...] = (
        "Ce document est une pièce de test générée par le jeu de données.",
        "Séjour du 12 au 15 décembre 2026.",
        "Chambre 12 - deux personnes - petit-déjeuner inclus.",
        "Montant total : 486,00 € TTC.",
    ),
) -> bytes:
    """PDF minimal d'une page (police Helvetica standard, encodage Latin-1)."""
    body = [f"BT /F1 16 Tf 72 780 Td ({_pdf_escape(title)}) Tj ET"]
    y = 750
    for line in lines:
        body.append(f"BT /F1 11 Tf 72 {y} Td ({_pdf_escape(line)}) Tj ET")
        y -= 20
    # Latin-1 = encodage des polices standard du PDF ; hors jeu, on substitue.
    stream = "\n".join(body).encode("latin-1", errors="replace")

    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf += f"{number} 0 obj\n".encode("ascii") + obj + b"\nendobj\n"

    start_xref = len(pdf)
    pdf += f"xref\n0 {len(objects) + 1}\n".encode("ascii")
    pdf += b"0000000000 65535 f \n"
    for offset in offsets:
        pdf += f"{offset:010d} 00000 n \n".encode("ascii")
    pdf += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{start_xref}\n%%EOF\n"
    ).encode("ascii")
    return bytes(pdf)


INLINE_IMAGE_NAME = "plan-acces.png"
INLINE_IMAGE_CID = "plan-acces.png@pierre.localhost"
CONTRACT_NAME = "contrat-sejour.pdf"


__all__ = [
    "banner_png",
    "contract_pdf",
    "INLINE_IMAGE_NAME",
    "INLINE_IMAGE_CID",
    "CONTRACT_NAME",
]
