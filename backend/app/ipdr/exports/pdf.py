"""Minimal PDF 1.4 writer for tabular reports (standard library only; see docs/dependency-review/exports.md).

* Pages: A4 landscape (842 × 595 pt). Fonts: built-in Helvetica / Helvetica-Bold, ``WinAnsiEncoding``.
  Characters outside Windows-1252 are written as ``?`` (exports are mostly ASCII: identifiers, IPs,
  domains, ISO times).
* Content streams are Flate-compressed (``zlib``). Document information: Title, Author, Subject,
  Keywords, Creator, Producer, CreationDate.
* Layout is two-pass: drawing operations are collected per page, then rendered once the page count is
  known, so each page can show "page n of N".

Only what the export reports need: text, horizontal rules and simple tables with truncation.
"""
from __future__ import annotations

import zlib
from datetime import datetime, timezone

PAGE_W, PAGE_H = 842.0, 595.0
MARGIN = 36.0
CHAR_W = 0.53            # average Helvetica glyph width as a fraction of the font size (truncation estimate)


def _escape(s: str) -> bytes:
    b = str(s).encode("cp1252", errors="replace")
    out = bytearray()
    for ch in b:
        if ch in (0x28, 0x29, 0x5C):          # ( ) \
            out += b"\\" + bytes([ch])
        elif ch < 0x20:
            out += b" "
        else:
            out.append(ch)
    return bytes(out)


def _pdf_string(s: str) -> bytes:
    return b"(" + _escape(s) + b")"


def fit(s: str, width: float, size: float) -> str:
    """Truncate ``s`` (with '…' → '~') so it fits ``width`` points at ``size``."""
    s = "" if s is None else str(s)
    max_chars = max(1, int(width / (size * CHAR_W)))
    return s if len(s) <= max_chars else s[:max(1, max_chars - 1)] + "~"


class PdfDocument:
    def __init__(self, title: str, author: str = "", subject: str = "", keywords: str = "",
                 created: datetime | None = None, size: tuple[float, float] = (PAGE_W, PAGE_H)):
        self.size = size                      # (width, height) in points; default A4 landscape (E18: portrait reports)
        self.info = {"Title": title, "Author": author, "Subject": subject, "Keywords": keywords,
                     "Creator": "IPDR Analysis Module 3 (Stage 1 prototype)", "Producer": "app.exports.pdf"}
        self.created = (created or datetime.now(timezone.utc)).astimezone(timezone.utc)
        self.pages: list[list[tuple]] = []
        self.header_fn = None                 # callable(page_no, page_count) -> list of ops

    # ------------------------------------------------------------------ drawing (collected per page)
    def new_page(self) -> None:
        self.pages.append([])

    def text(self, x: float, y: float, s: str, size: float = 9, bold: bool = False) -> None:
        self.pages[-1].append(("text", x, y, s, size, bold))

    def rule(self, x1: float, y: float, x2: float, width: float = 0.5) -> None:
        self.pages[-1].append(("rule", x1, y, x2, width))

    # ------------------------------------------------------------------ rendering
    @staticmethod
    def _ops(ops: list[tuple]) -> bytes:
        out = bytearray()
        for op in ops:
            if op[0] == "text":
                _, x, y, s, size, bold = op
                out += b"BT /" + (b"F2" if bold else b"F1") + f" {size:.2f} Tf {x:.2f} {y:.2f} Td ".encode() \
                    + _pdf_string(s) + b" Tj ET\n"
            else:
                _, x1, y, x2, width = op
                out += f"{width:.2f} w {x1:.2f} {y:.2f} m {x2:.2f} {y:.2f} l S\n".encode()
        return bytes(out)

    def to_bytes(self) -> bytes:
        if not self.pages:
            self.new_page()
        n = len(self.pages)
        objects: list[bytes] = []          # object i+1

        def add(body: bytes) -> int:
            objects.append(body)
            return len(objects)

        catalog = add(b"")                  # placeholder, filled below
        pages_obj = add(b"")
        f1 = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
        f2 = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
        kids = []
        for i, ops in enumerate(self.pages, start=1):
            all_ops = list(self.header_fn(i, n) if self.header_fn else []) + ops
            stream = zlib.compress(self._ops(all_ops), 9)
            content = add(b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream) + stream + b"\nendstream")
            kids.append(add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %d %d] /Contents %d 0 R "
                            b"/Resources << /Font << /F1 %d 0 R /F2 %d 0 R >> >> >>"
                            % (pages_obj, self.size[0], self.size[1], content, f1, f2)))
        objects[catalog - 1] = b"<< /Type /Catalog /Pages %d 0 R >>" % pages_obj
        objects[pages_obj - 1] = (b"<< /Type /Pages /Count %d /Kids [" % n
                                  + b" ".join(b"%d 0 R" % k for k in kids) + b"] >>")
        date = self.created.strftime("D:%Y%m%d%H%M%SZ")
        info = add(b"<< " + b" ".join(b"/" + k.encode() + b" " + _pdf_string(v) for k, v in self.info.items())
                   + b" /CreationDate " + _pdf_string(date) + b" >>")

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for i, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
        xref = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
        for off in offsets:
            out += b"%010d 00000 n \n" % off
        out += (b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n"
                % (len(objects) + 1, catalog, info, xref))
        return bytes(out)


def table_pages(doc: PdfDocument, title: str, columns: list[str], rows: list[list], *, size: float = 6.5,
                top: float = PAGE_H - 72, max_widths: dict[str, float] | None = None) -> None:
    """Lay out ``rows`` under a bold header across as many pages as needed (repeating the header)."""
    usable = PAGE_W - 2 * MARGIN
    lens = [max([len(c)] + [len("" if r[i] is None else str(r[i])) for r in rows[:500]]) for i, c in enumerate(columns)]
    weights = [min(max(n, 4), 40) for n in lens]
    total = sum(weights)
    widths = [usable * w / total for w in weights]
    line_h = size * 1.45

    def header(y):
        doc.text(MARGIN, y + line_h * 1.2, title, size=9, bold=True)
        x = MARGIN
        for c, w in zip(columns, widths):
            doc.text(x, y, fit(c, w - 3, size), size=size, bold=True)
            x += w
        doc.rule(MARGIN, y - 2.5, PAGE_W - MARGIN)
        return y - line_h

    doc.new_page()
    y = header(top)
    for r in rows:
        if y < MARGIN + line_h:
            doc.new_page()
            y = header(top)
        x = MARGIN
        for v, w in zip(r, widths):
            doc.text(x, y, fit("" if v is None else v, w - 3, size), size=size)
            x += w
        y -= line_h
    if not rows:
        doc.text(MARGIN, y, "(no rows)", size=size)
