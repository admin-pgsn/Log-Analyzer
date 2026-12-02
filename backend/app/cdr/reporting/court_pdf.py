# ruff: noqa: E501  (report prose and layout constants; same exemption as renderers.py)
"""Dependency-free PDF writer for court-format reports (A4, Helvetica / Courier, no embedded fonts).

What it provides (everything a printed evidential report needs, nothing more):

* a cover page, a contents page with page numbers, numbered headings and PDF bookmarks (outline);
* wrapped paragraphs, bullet / numbered lists, boxed statements;
* real tables: grid lines, shaded header row that repeats on every page, rows never split across pages, long tokens such as
  SHA-256 values wrapped inside the cell (monospaced columns);
* a running header and a footer with "Page n of N" on every page after the cover;
* PDF metadata (title, author, creation date taken from the report, never from the clock) so the output is deterministic.

Text is encoded as Windows-1252 (WinAnsi). Characters outside it are written as "?" (same limitation as the simple renderer;
Devanagari needs an embedded-font renderer, DR-04). Text widths come from ``font_metrics`` so wrapping is exact.
Streams are not compressed on purpose: the text stays searchable in the raw file and is easy to inspect.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from app.cdr.reporting.font_metrics import HELVETICA_BOLD, HELVETICA_ITALIC, HELVETICA_REGULAR

PAGE_W, PAGE_H = 595, 842
MARGIN_X = 54
CONTENT_W = PAGE_W - 2 * MARGIN_X
BODY_TOP = PAGE_H - 66  # below the running header
BODY_BOTTOM = 58  # above the footer
MAX_CELL_LINES = 14

INK = (0.12, 0.14, 0.17)
NAVY = (0.149, 0.231, 0.322)
MUTED = (0.38, 0.42, 0.46)
GRID = (0.62, 0.67, 0.71)
SHADE = (0.89, 0.92, 0.94)
ZEBRA = (0.972, 0.980, 0.984)
WARN_FILL = (1.0, 0.969, 0.867)
WARN_LINE = (0.72, 0.53, 0.04)

_FONT_RES = {"R": "F1", "B": "F2", "I": "F3", "M": "F4"}
_FONT_NAME = {"R": "Helvetica", "B": "Helvetica-Bold", "I": "Helvetica-Oblique", "M": "Courier"}
_METRICS = {"R": HELVETICA_REGULAR, "B": HELVETICA_BOLD, "I": HELVETICA_ITALIC}


def _encode(text: str) -> bytes:
    cleaned = "".join(" " if ord(ch) < 32 else ch for ch in text)
    return cleaned.encode("cp1252", errors="replace")


def _escape(raw: bytes) -> bytes:
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def text_width(text: str, font: str, size: float) -> float:
    """Width of ``text`` in points."""
    raw = _encode(text)
    if font == "M":
        return len(raw) * 600 * size / 1000
    table = _METRICS[font]
    return sum(table[b - 32] if 32 <= b <= 255 else 556 for b in raw) * size / 1000


def wrap(text: str, font: str, size: float, max_width: float) -> list[str]:
    """Greedy word wrap; a single token wider than the line (a hash, an id) is split by characters."""
    lines: list[str] = []
    for paragraph in str(text).split("\n"):
        current = ""
        for word in paragraph.split(" "):
            candidate = word if not current else f"{current} {word}"
            if text_width(candidate, font, size) <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
                current = ""
            while text_width(word, font, size) > max_width and len(word) > 1:
                cut = len(word)
                while cut > 1 and text_width(word[:cut], font, size) > max_width:
                    cut -= 1
                # prefer a natural break (after . _ - / :) in the second half of the piece that fits
                natural = max(
                    (i + 1 for i, ch in enumerate(word[:cut]) if ch in "._-/:"), default=0
                )
                if natural > cut // 2 and natural < len(word):
                    cut = natural
                lines.append(word[:cut])
                word = word[cut:]
            current = word
        lines.append(current)
    return lines


class Mono(str):
    """A table cell written in the monospaced face (hashes, ids)."""


@dataclass(frozen=True)
class PdfMeta:
    title: str
    author: str
    subject: str
    keywords: str
    created: datetime  # taken from the report, never from the clock (deterministic output)
    header_left: str
    header_right: str
    footer_left: str


class Writer:
    """Immediate-mode page layout. A document is a function that calls these methods (see ``build_pdf``)."""

    def __init__(self, previous_headings: Sequence[tuple[int, str, int, float]] = ()) -> None:
        self.pages: list[list[bytes]] = []
        self.headings: list[tuple[int, str, int, float]] = []  # level, text, page index, y
        self.previous = list(previous_headings)
        self.y = 0.0
        self.new_page()

    # ---- pages and primitives -------------------------------------------------------------------------------------
    @property
    def page_index(self) -> int:
        return len(self.pages) - 1

    def new_page(self) -> None:
        self.pages.append([])
        self.y = BODY_TOP

    def ensure(self, height: float) -> bool:
        """Start a new page when ``height`` does not fit. Returns True when a page break happened."""
        if self.y - height < BODY_BOTTOM:
            self.new_page()
            return True
        return False

    def _op(self, data: bytes) -> None:
        self.pages[-1].append(data)

    @staticmethod
    def _rgb(color: tuple[float, float, float], stroke: bool = False) -> bytes:
        r, g, b = color
        return f"{r:.3f} {g:.3f} {b:.3f} {'RG' if stroke else 'rg'}".encode()

    def text_at(
        self, x: float, baseline: float, text: str, font: str = "R", size: float = 9.5, color=INK
    ) -> None:
        self._op(
            b"BT "
            + self._rgb(color)
            + f" /{_FONT_RES[font]} {size:g} Tf {x:.2f} {baseline:.2f} Td (".encode()
            + _escape(_encode(text))
            + b") Tj ET"
        )

    def rect(
        self, x: float, y: float, w: float, h: float, fill=None, stroke=None, line: float = 0.5
    ) -> None:
        parts = [b"q"]
        if fill is not None:
            parts.append(self._rgb(fill))
        if stroke is not None:
            parts.append(self._rgb(stroke, stroke=True))
            parts.append(f"{line:g} w".encode())
        parts.append(f"{x:.2f} {y:.2f} {w:.2f} {h:.2f} re".encode())
        parts.append(
            b"B" if fill is not None and stroke is not None else b"f" if fill is not None else b"S"
        )
        parts.append(b"Q")
        self._op(b" ".join(parts))

    def hline(self, x1: float, x2: float, y: float, color=GRID, width: float = 0.6) -> None:
        self._op(
            b"q "
            + self._rgb(color, stroke=True)
            + f" {width:g} w {x1:.2f} {y:.2f} m {x2:.2f} {y:.2f} l S Q".encode()
        )

    def space(self, points: float) -> None:
        self.y -= points

    # ---- text blocks ----------------------------------------------------------------------------------------------
    def paragraph(
        self,
        text: str,
        font: str = "R",
        size: float = 9.5,
        leading: float | None = None,
        indent: float = 0,
        color=INK,
        after: float = 6,
    ) -> None:
        lead = leading or size * 1.38
        for line in wrap(text, font, size, CONTENT_W - indent):
            self.ensure(lead)
            self.text_at(MARGIN_X + indent, self.y - size, line, font, size, color)
            self.y -= lead
        self.y -= after

    def bullets(
        self, items: Sequence[str], numbered: bool = False, size: float = 9.5, after: float = 6
    ) -> None:
        lead = size * 1.38
        for number, item in enumerate(items, start=1):
            label = f"{number}." if numbered else "-"
            lines = wrap(item, "R", size, CONTENT_W - 22)
            for k, line in enumerate(lines):
                self.ensure(lead)
                if k == 0:
                    self.text_at(MARGIN_X + 4, self.y - size, label, "R", size)
                self.text_at(MARGIN_X + 22, self.y - size, line, "R", size)
                self.y -= lead
            self.y -= 2
        self.y -= after

    def heading(self, text: str, level: int = 1) -> None:
        size = 13 if level == 1 else 10.5
        self.ensure(size + 40)
        self.y -= 10 if level == 1 else 6
        self.headings.append((level, text, self.page_index, self.y))
        self.text_at(MARGIN_X, self.y - size, text, "B", size, NAVY)
        self.y -= size + 4
        if level == 1:
            self.hline(MARGIN_X, PAGE_W - MARGIN_X, self.y, NAVY, 0.9)
            self.y -= 8
        else:
            self.y -= 3

    def heading_plain(self, text: str) -> None:
        """Level-1 look, but not listed in the contents or the bookmarks (used for the contents page itself)."""
        self.y -= 4
        self.text_at(MARGIN_X, self.y - 13, text, "B", 13, NAVY)
        self.y -= 17
        self.hline(MARGIN_X, PAGE_W - MARGIN_X, self.y, NAVY, 0.9)
        self.y -= 14

    def box(self, lines: Sequence[tuple[str, str, float]], fill=WARN_FILL, line=WARN_LINE) -> None:
        """A boxed statement; ``lines`` are (text, font, size)."""
        pad = 8
        rows: list[tuple[str, str, float]] = []
        for text, font, size in lines:
            rows += [(w, font, size) for w in wrap(text, font, size, CONTENT_W - 2 * pad)]
        height = sum(size * 1.4 for _, _, size in rows) + 2 * pad
        self.ensure(height)
        self.rect(MARGIN_X, self.y - height, CONTENT_W, height, fill=fill, stroke=line, line=1)
        y = self.y - pad
        for text, font, size in rows:
            self.text_at(MARGIN_X + pad, y - size, text, font, size)
            y -= size * 1.4
        self.y -= height + 8

    # ---- tables ---------------------------------------------------------------------------------------------------
    def table(
        self,
        headers: Sequence[str] | None,
        rows: Sequence[Sequence[object]],
        weights: Sequence[float],
        *,
        size: float = 8,
        mono: Sequence[int] = (),
        bold_first_col: bool = False,
        min_row_height: float = 0,
        shade_first_col: bool = False,
        after: float = 8,
    ) -> None:
        total = float(sum(weights))
        widths = [CONTENT_W * w / total for w in weights]
        pad = 4
        lead = size * 1.3

        def cells_of(row: Sequence[object], head: bool) -> tuple[list[list[str]], list[str]]:
            out: list[list[str]] = []
            fonts: list[str] = []
            for i, cell in enumerate(row):
                font = (
                    "B"
                    if head or (bold_first_col and i == 0)
                    else ("M" if i in mono or isinstance(cell, Mono) else "R")
                )
                fsize = size - 0.5 if font == "M" else size
                lines = wrap("" if cell is None else str(cell), font, fsize, widths[i] - 2 * pad)
                if len(lines) > MAX_CELL_LINES:
                    lines = lines[: MAX_CELL_LINES - 1] + [
                        f"... (+{len(lines) - MAX_CELL_LINES + 1} more lines)"
                    ]
                out.append(lines)
                fonts.append(font)
            return out, fonts

        def draw(row: Sequence[object], *, head: bool, zebra: bool) -> None:
            lines, fonts = cells_of(row, head)
            height = max(max(len(c) for c in lines) * lead + 2 * pad, min_row_height)
            if self.ensure(height) and headers and not head:
                draw(headers, head=True, zebra=False)  # repeat the header row on the new page
                self.ensure(height)
            x = MARGIN_X
            top = self.y
            for i, cell_lines in enumerate(lines):
                shade = SHADE if head or (shade_first_col and i == 0) else ZEBRA if zebra else None
                self.rect(x, top - height, widths[i], height, fill=shade, stroke=GRID)
                fsize = size - 0.5 if fonts[i] == "M" else size
                for k, line in enumerate(cell_lines):
                    self.text_at(
                        x + pad,
                        top - pad - k * lead - (lead - fsize) / 2 - fsize * 0.88,
                        line,
                        fonts[i],
                        fsize,
                        NAVY if head else INK,
                    )
                x += widths[i]
            self.y -= height

        if headers:
            # keep the header together with the first row
            first = cells_of(rows[0], False)[0] if rows else [[""]]
            self.ensure(max(len(c) for c in first) * lead + 4 * pad + lead)
            draw(headers, head=True, zebra=False)
        for index, row in enumerate(rows):
            draw(row, head=False, zebra=index % 2 == 1)
        self.y -= after

    # ---- contents -------------------------------------------------------------------------------------------------
    def contents(self) -> None:
        """Contents list from the previous layout pass (page numbers are exact on the second pass)."""
        size = 10
        lead = 16
        for level, text, page_index, _ in self.previous:
            self.ensure(lead)
            indent = 0 if level == 1 else 16
            font = "B" if level == 1 else "R"
            number = str(page_index + 1)
            left = MARGIN_X + indent
            right = PAGE_W - MARGIN_X
            self.text_at(left, self.y - size, text, font, size)
            self.text_at(right - text_width(number, font, size), self.y - size, number, font, size)
            dots_from = left + text_width(text, font, size) + 6
            dots_to = right - text_width(number, font, size) - 6
            dot = text_width(".", "R", size)
            if dots_to > dots_from:
                self.text_at(
                    dots_from,
                    self.y - size,
                    "." * int((dots_to - dots_from) / (dot + 1.2)),
                    "R",
                    size,
                    MUTED,
                )
            self.y -= lead

    # ---- running header / footer (needs the final page count) -----------------------------------------------------------
    def finish(self, meta: PdfMeta) -> None:
        total = len(self.pages)
        for index in range(1, total):
            self.pages[index] += self._chrome(meta, index + 1, total)

    def _chrome(self, meta: PdfMeta, number: int, total: int) -> list[bytes]:
        saved = self.pages
        self.pages = [[]]
        top = PAGE_H - 40
        self.text_at(MARGIN_X, top, meta.header_left, "B", 7.5, NAVY)
        self.text_at(
            PAGE_W - MARGIN_X - text_width(meta.header_right, "R", 7.5),
            top,
            meta.header_right,
            "R",
            7.5,
            MUTED,
        )
        self.hline(MARGIN_X, PAGE_W - MARGIN_X, top - 6, NAVY, 0.8)
        self.hline(MARGIN_X, PAGE_W - MARGIN_X, 44, GRID, 0.6)
        self.text_at(MARGIN_X, 32, meta.footer_left, "I", 7.5, MUTED)
        label = f"Page {number} of {total}"
        self.text_at(PAGE_W - MARGIN_X - text_width(label, "B", 8), 32, label, "B", 8, INK)
        ops = self.pages[0]
        self.pages = saved
        return ops


def build_pdf(meta: PdfMeta, compose: Callable[[Writer], None]) -> bytes:
    """Run ``compose`` until the contents page numbers are stable (at most 4 passes), then serialise."""
    previous: list[tuple[int, str, int, float]] = []
    writer = Writer(previous)
    for _ in range(4):
        writer = Writer(previous)
        compose(writer)
        if writer.headings == previous:
            break
        previous = list(writer.headings)
    writer.finish(meta)
    return _serialise(meta, writer)


def _literal(text: str) -> bytes:
    return b"(" + _escape(_encode(text)) + b")"


def _serialise(meta: PdfMeta, writer: Writer) -> bytes:
    pages = [b"\n".join(ops) for ops in writer.pages]
    outline = writer.headings
    first_outline = 9
    first_page_obj = first_outline + len(outline)
    objects: list[bytes] = []
    kids = " ".join(f"{first_page_obj + 2 * i + 1} 0 R" for i in range(len(pages)))
    objects.append(
        b"<< /Type /Catalog /Pages 2 0 R /Outlines 8 0 R /PageMode /UseOutlines /Lang (en-IN) "
        b"/ViewerPreferences << /DisplayDocTitle true >> >>"
    )
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    for key in ("R", "B", "I"):
        objects.append(
            f"<< /Type /Font /Subtype /Type1 /BaseFont /{_FONT_NAME[key]} /Encoding /WinAnsiEncoding >>".encode()
        )
    objects.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>"
    )
    # 7 info, 8 outline root
    created = meta.created.astimezone(UTC).strftime("D:%Y%m%d%H%M%SZ")
    objects.append(
        b"<< /Title "
        + _literal(meta.title)
        + b" /Author "
        + _literal(meta.author)
        + b" /Subject "
        + _literal(meta.subject)
        + b" /Keywords "
        + _literal(meta.keywords)
        + b" /Creator (CDR Analysis - D3 location investigation) "
        b"/Producer (D3 court-format PDF writer) /CreationDate (" + created.encode() + b") >>"
    )
    if outline:
        objects.append(
            f"<< /Type /Outlines /First {first_outline} 0 R /Last {first_outline + len(outline) - 1} 0 R /Count {len(outline)} >>".encode()
        )
    else:
        objects.append(b"<< /Type /Outlines /Count 0 >>")
    for i, (_, text, page_index, y) in enumerate(outline):
        item = b"<< /Title " + _literal(text) + b" /Parent 8 0 R"
        if i > 0:
            item += f" /Prev {first_outline + i - 1} 0 R".encode()
        if i < len(outline) - 1:
            item += f" /Next {first_outline + i + 1} 0 R".encode()
        item += (
            f" /Dest [{first_page_obj + 2 * page_index + 1} 0 R /XYZ 0 {y + 18:.0f} 0] >>".encode()
        )
        objects.append(item)
    for index, stream in enumerate(pages):
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        content_ref = first_page_obj + 2 * index
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] /Resources << /Font << "
            f"/F1 3 0 R /F2 4 0 R /F3 5 0 R /F4 6 0 R >> >> /Contents {content_ref} 0 R >>".encode()
        )
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 7 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return out.getvalue()
