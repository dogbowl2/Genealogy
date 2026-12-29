"""Reads what the PDF writer needs from a JPEG file's headers, without decoding the picture."""
import struct
from dataclasses import dataclass
from typing import Optional


class JpegError(ValueError):
    """The file is not a JPEG this tool can embed; the message says why."""


@dataclass(frozen=True)
class JpegMetadata:
    width: int                # stored pixel width, before the EXIF orientation is applied
    height: int               # stored pixel height, before the EXIF orientation is applied
    components: int           # 1 grey, 3 colour, 4 CMYK
    orientation: int = 1      # EXIF orientation 1-8; 1 when the file states none
    dpi_x: Optional[float] = None  # resolution from the JFIF header, or None when it states none
    dpi_y: Optional[float] = None

    @property
    def swaps_axes(self) -> bool:
        """True when the EXIF orientation turns the image a quarter turn."""
        return self.orientation >= 5


# SOF0-SOF15, minus DHT (C4), JPG (C8) and DAC (CC), which share the range but are not frame headers.
_START_OF_FRAME = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


def read_jpeg(data: bytes) -> JpegMetadata:
    if len(data) < 4 or data[0] != 0xFF or data[1] != 0xD8:
        raise JpegError("not a JPEG file (no start-of-image marker)")

    pos = 2
    orientation = 1
    dpi_x = dpi_y = None

    while True:
        if pos >= len(data) or data[pos] != 0xFF:
            raise JpegError("damaged JPEG header (segment marker expected)")
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos >= len(data):
            raise JpegError("JPEG file ends inside its header")

        marker = data[pos]
        pos += 1
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            continue  # markers that carry no payload
        if marker in (0xD9, 0xDA):
            raise JpegError("JPEG file has no frame header before its image data")

        if pos + 2 > len(data):
            raise JpegError("JPEG file ends inside its header")
        (length,) = struct.unpack_from(">H", data, pos)
        if length < 2 or pos + length > len(data):
            raise JpegError("JPEG file ends inside its header")
        segment = data[pos + 2:pos + length]

        if marker in _START_OF_FRAME:
            if len(segment) < 6:
                raise JpegError("damaged JPEG frame header")
            precision, height, width, components = struct.unpack_from(">BHHB", segment, 0)
            if precision != 8:
                raise JpegError(f"unsupported JPEG sample precision ({precision} bits; only 8 is supported)")
            if width == 0 or height == 0:
                raise JpegError("JPEG frame header states a zero width or height")
            if components not in (1, 3, 4):
                raise JpegError(f"unsupported JPEG component count ({components})")
            return JpegMetadata(width, height, components, orientation, dpi_x, dpi_y)

        if marker == 0xE0:
            density = _read_jfif_density(segment)
            if density:
                dpi_x, dpi_y = density
        elif marker == 0xE1:
            orientation = _read_exif_orientation(segment) or orientation

        pos += length


def _read_jfif_density(segment: bytes):
    if len(segment) < 12 or segment[:5] != b"JFIF\0":
        return None
    units, x, y = struct.unpack_from(">BHH", segment, 7)
    if x == 0 or y == 0:
        return None
    # Units: 1 = dots per inch, 2 = dots per centimetre, 0 = aspect ratio only (no resolution stated).
    factor = {1: 1.0, 2: 2.54}.get(units)
    if factor is None:
        return None
    return x * factor, y * factor


def _read_exif_orientation(segment: bytes) -> Optional[int]:
    if len(segment) < 14 or segment[:6] != b"Exif\0\0":
        return None
    tiff = segment[6:]
    if tiff[:2] == b"II":
        order = "<"
    elif tiff[:2] == b"MM":
        order = ">"
    else:
        return None
    if struct.unpack_from(order + "H", tiff, 2)[0] != 42:
        return None

    (ifd,) = struct.unpack_from(order + "I", tiff, 4)
    if ifd > len(tiff) - 2:
        return None
    (entry_count,) = struct.unpack_from(order + "H", tiff, ifd)
    for n in range(entry_count):
        entry = ifd + 2 + n * 12
        if entry + 12 > len(tiff):
            return None
        tag, kind = struct.unpack_from(order + "HH", tiff, entry)
        if tag != 0x0112:  # orientation
            continue
        if kind != 3:      # SHORT
            return None
        (value,) = struct.unpack_from(order + "H", tiff, entry + 8)
        return value if 1 <= value <= 8 else None
    return None
