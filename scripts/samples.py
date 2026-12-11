"""Small real files for the dev seed, made with the standard library only.

Each one says it is a demo file, so a screenshot of it can never pass for a student's own.
"""

import struct
import zipfile
import zlib
from io import BytesIO
from xml.sax.saxutils import escape

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

LINES = (
    "This is a sample file made for the SHELF demo.",
    "In the real product, this is the file the student forwarded on WhatsApp,",
    "filed here by the assistant under the subject and shelf it belongs to.",
)


def make(mime: str, title: str, where: str) -> bytes | None:
    """Bytes for this mime type, or None when there is no generator for it."""
    if mime == "application/pdf":
        return pdf(title, where)
    if mime == "image/png":
        return png()
    if mime == DOCX:
        return docx(title, where)
    return None


def pdf(title: str, where: str) -> bytes:
    def text(value: str) -> str:
        return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    ops = ["BT", "/F1 24 Tf", "72 740 Td", f"({text(title)}) Tj", "/F1 12 Tf"]
    ops += ["0 -30 Td", f"({text(where)}) Tj", "0 -12 Td"]
    for line in LINES:
        ops += ["0 -20 Td", f"({text(line)}) Tj"]
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
        b" /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


def png(width: int = 480, height: int = 640) -> bytes:
    """A photographed page: header band, then grey lines where text would be."""
    paper, ink, band = b"\xfa\xf7\xf0", b"\xc9\xc2\xb4", b"\x2f\x5d\x50"
    rows = []
    for y in range(height):
        if y < 70:
            row = band * width
        elif y >= 110 and (y - 110) % 34 < 10 and y < height - 60:
            length = width - 80 - ((y // 34) % 3) * 60
            row = paper * 40 + ink * length + paper * (width - 40 - length)
        else:
            row = paper * width
        rows.append(b"\x00" + row)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(
            ">I", zlib.crc32(kind + data)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
        + chunk(b"IEND", b"")
    )


def docx(title: str, where: str) -> bytes:
    paragraphs = "".join(
        f"<w:p><w:r><w:t>{escape(line)}</w:t></w:r></w:p>" for line in (where, "", *LINES)
    )
    bold = '<w:rPr><w:b/><w:sz w:val="40"/></w:rPr>'
    heading = f"<w:p><w:r>{bold}<w:t>{escape(title)}</w:t></w:r></w:p>"
    parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/'
            'vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/'
            '2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>'
        ),
        "word/document.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{heading}{paragraphs}</w:body></w:document>"
        ),
    }
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in parts.items():
            archive.writestr(name, body)
    return buffer.getvalue()
