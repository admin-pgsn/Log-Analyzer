"""Lightweight content checks: does a file's content match its extension?

This guards against renamed or disguised files at intake. It does not validate the
file's structure; the parsers do that later.
"""

import re
import zipfile
from typing import BinaryIO

ZIP_MAGIC = b"PK\x03\x04"
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # legacy .xls (Compound File)
UTF8_BOM = b"\xef\xbb\xbf"
UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")

MEDIA_TYPES = {
    "csv": "text/plain",  # only "looks like text" can be detected
    "xml": "application/xml",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "xls": "application/x-ole-storage",
    # ASN.1 encodings are not self-identifying across codecs (BER/PER/OER/XER/...): the
    # profile chosen at processing decides; intake only rejects other containers.
    "asn1": "application/octet-stream",
    "ipdr": "application/xml",
}


def _as_text(head: bytes) -> str | None:
    """Decode the first bytes as text, or None if they look binary."""
    if head.startswith(UTF16_BOMS):
        try:
            return head.decode("utf-16", errors="strict")
        except UnicodeDecodeError:
            # The chunk may end mid-character; retry with an even length.
            try:
                return head[: len(head) // 2 * 2].decode("utf-16", errors="strict")
            except UnicodeDecodeError:
                return None
    if b"\x00" in head:
        return None
    return head.removeprefix(UTF8_BOM).decode("utf-8", errors="replace")


def is_xlsx_package(stream: BinaryIO) -> bool:
    """True if the stream is a ZIP archive containing an Excel workbook part.
    Reads only the ZIP directory; nothing is decompressed."""
    try:
        with zipfile.ZipFile(stream) as archive:
            return "xl/workbook.xml" in archive.namelist()
    except (zipfile.BadZipFile, OSError):
        return False


_IPDR_ROOT = re.compile(r"<(?:[A-Za-z_][\w.-]*:)?IPDRDoc[\s>/]")


def detect_media_type(extension: str, head: bytes) -> str | None:
    """Detected media type if the leading bytes are consistent with `extension`,
    otherwise None. XLSX additionally needs `is_xlsx_package` on the full file."""
    if extension == "xlsx":
        return MEDIA_TYPES["xlsx"] if head.startswith(ZIP_MAGIC) else None
    if extension == "xls":
        return MEDIA_TYPES["xls"] if head.startswith(OLE2_MAGIC) else None
    if head.startswith((ZIP_MAGIC, OLE2_MAGIC)):
        return None  # binary container renamed to a text extension
    if extension == "asn1":
        return MEDIA_TYPES["asn1"]
    text = _as_text(head)
    if text is None:
        return None
    if extension == "xml":
        return MEDIA_TYPES["xml"] if text.lstrip().startswith("<") else None
    if extension == "csv":
        return MEDIA_TYPES["csv"]
    if extension == "ipdr":  # IPDR/XML: root element IPDRDoc (any namespace prefix)
        return MEDIA_TYPES["ipdr"] if _IPDR_ROOT.search(text) else None
    return None
