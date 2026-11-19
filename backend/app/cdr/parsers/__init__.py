"""Parser registry, keyed by `source_files.file_format`.

Only formats with a real implementation are registered. ASN.1 is schema-driven (needs
a team-supplied profile); IPDR covers IPDR/XML documents (not IPDR/XDR).
See `base_parser` for how to add a format.
"""

from app.cdr.parsers.asn1_parser import Asn1Parser
from app.cdr.parsers.base_parser import Parser, UnsupportedFormatError
from app.cdr.parsers.csv_parser import CsvParser
from app.cdr.parsers.excel_parser import XlsParser, XlsxParser
from app.cdr.parsers.ipdr_parser import IpdrParser
from app.cdr.parsers.xml_parser import XmlParser

PARSERS: dict[str, Parser] = {
    "csv": CsvParser(),
    "xlsx": XlsxParser(),
    "xls": XlsParser(),
    "xml": XmlParser(),
    "asn1": Asn1Parser(),
    "ipdr": IpdrParser(),
}


def get_parser(file_format: str) -> Parser:
    try:
        return PARSERS[file_format]
    except KeyError:
        raise UnsupportedFormatError(file_format) from None
