"""Builds the header of a JPEG file: enough for the reader, which stops at the frame header."""
import struct


def build(width, height, components=3, exif_orientation=None, jfif_density=None, little_endian_exif=True, precision=8):
    out = bytearray(b"\xFF\xD8")

    if jfif_density is not None:
        units, x, y = jfif_density
        _segment(out, 0xE0, b"JFIF\0" + bytes([1, 2, units]) + struct.pack(">HH", x, y) + b"\0\0")

    if exif_orientation is not None:
        order = "<" if little_endian_exif else ">"
        tiff = (b"II" if little_endian_exif else b"MM") + struct.pack(order + "HI", 42, 8)
        tiff += struct.pack(order + "H", 1)                                      # one directory entry
        tiff += struct.pack(order + "HHIHH", 0x0112, 3, 1, exif_orientation, 0)  # orientation, SHORT, count 1
        tiff += struct.pack(order + "I", 0)                                      # no further directory
        _segment(out, 0xE1, b"Exif\0\0" + tiff)

    frame = struct.pack(">BHHB", precision, height, width, components)
    frame += b"".join(bytes([c, 0x11, 0]) for c in range(1, components + 1))
    _segment(out, 0xC0, frame)

    out += b"\xFF\xD9"
    return bytes(out)


def _segment(out, marker, payload):
    out += bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload
