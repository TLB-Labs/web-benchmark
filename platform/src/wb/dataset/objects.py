from hashlib import sha256
import struct
import zlib

FORMATS = (
    ("txt", "text/plain"), ("png", "image/png"), ("pdf", "application/pdf"),
    ("csv", "text/csv"),
)
SITE_NOTES = (
    "Inspect emergency lighting and record battery readings.",
    "Verify replacement fittings and photograph the finished panel.",
    "Check the water pressure and inspect the isolation valve.",
    "Clean the unit, tighten fasteners and check vibration.",
    "Check sealant, measure clearance and record access arrangements.",
)


def text_file(label, size, stream, csv):
    output = bytearray(b"work_order,reading,note\r\n" if csv else b"Field service notes\n")
    while len(output) < size:
        average_reading = 10 + stream.below(981)
        note = stream.choice(SITE_NOTES)
        if csv:
            line = f'{label},{average_reading},"{note}"\r\n'
        else:
            line = f"{label}  Reading {average_reading}. {note}\n"
        output.extend(line.encode("ascii"))
    if csv:
        # Finish the file with a complete, fixed-width three-column row.
        end = output.rfind(b"\r\n", 0, size - len(label) - 5) + 2
        prefix = f"{label},0,".encode("ascii")
        return bytes(output[:end]) + prefix + b" " * (size - end - len(prefix) - 2) + b"\r\n"
    output[size - 1] = 10
    return bytes(output[:size])


def png_file(size, stream):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    width, height = 96, 64
    shade = 35 + stream.below(150)
    inspection_column = 10 + stream.below(width - 20)
    image = bytearray()
    for row in range(height):
        image.append(0)
        for column in range(width):
            # An inspection grid, with the marked area varying by attachment.
            value = 245 if row % 16 == 0 or column % 16 == 0 else shade
            if 10 < row < 50 and abs(column - inspection_column) < 5:
                value = 15
            image.append(value)
    prefix = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
    prefix += chunk(b"IDAT", zlib.compress(image, level=0))
    end = chunk(b"IEND", b"")
    # A private ancillary chunk carries deterministic opaque measurement samples.
    length = size - len(prefix) - len(end) - 12
    data = sha256(stream.digest()).digest()
    return prefix + chunk(b"wbDt", (data * ((length + 31) // 32))[:length]) + end


def pdf_file(label, size, stream):
    words = f"Service pack {label}. {stream.choice(SITE_NOTES)}".encode("ascii")
    page = b"BT /F1 11 Tf 44 790 Td (" + words + b") Tj ET\n"
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 5 0 R "
        b"/Resources << /Font << /F1 4 0 R >> >> >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    )
    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, item in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode() + item + b"\nendobj\n")
    offsets.append(len(output))
    output.extend(f"5 0 obj\n<< /Length {len(page):010d} >>\nstream\n".encode() + page + b"endstream\nendobj\n")
    xref = len(output)
    output.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    trailer = b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%010d\n%%%%EOF\n"
    padding = size - len(output) - len(trailer % xref)
    # Pad before the xref with PDF comments. All object offsets stay intact.
    line = b"% Field measurements retained in site notes.\n"
    comments = (line * (padding // len(line) + 1))[:padding - 1] + b"\n"
    return bytes(output[:xref]) + comments + bytes(output[xref:]) + trailer % (xref + padding)


def content(extension, label, size, stream):
    if extension == "png":
        return png_file(size, stream)
    if extension == "pdf":
        return pdf_file(label, size, stream)
    return text_file(label, size, stream, csv=extension == "csv")
