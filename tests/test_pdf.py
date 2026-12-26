"""PDF loading: pages whose text runs sideways (a landscape table on a portrait page) are turned upright."""

from __future__ import annotations

import pytest

from app.extract.pdf import group_lines, load_pdf


def _pdf(content: str) -> bytes:
    """A minimal one-page A4 portrait PDF with the given content stream (Helvetica as /F1)."""
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


@pytest.mark.parametrize("content", [
    # text runs upwards (GHK Eisenstadt Mensa KW50): the first line is the leftmost one on the page
    "BT /F1 12 Tf 0 1 -1 0 100 200 Tm (Montag Dienstag) Tj 0 1 -1 0 130 200 Tm (Suppe Salat) Tj ET",
    # text runs downwards: the first line is the rightmost one
    "BT /F1 12 Tf 0 -1 1 0 400 600 Tm (Montag Dienstag) Tj 0 -1 1 0 370 600 Tm (Suppe Salat) Tj ET",
], ids=["bottom-to-top", "top-to-bottom"])
def test_sideways_page_is_turned_upright(content):
    page = load_pdf(_pdf(content)).pages[0]
    assert (page.width, page.height) == (842, 595)  # landscape once upright
    assert [line.text for line in group_lines(page.words)] == ["Montag Dienstag", "Suppe Salat"]
    assert {w.size for w in page.words} == {12}  # font size, not the glyph widths pdfminer reports


def test_upright_page_ignores_a_sideways_label():
    content = ("BT /F1 12 Tf 1 0 0 1 100 700 Tm (Montag Dienstag) Tj 1 0 0 1 100 680 Tm (Suppe Salat) Tj ET "
               "BT /F1 8 Tf 0 1 -1 0 40 300 Tm (Stamp) Tj ET")
    page = load_pdf(_pdf(content)).pages[0]
    assert (page.width, page.height) == (595, 842)
    assert [line.text for line in group_lines(page.words)] == ["Montag Dienstag", "Suppe Salat"]
