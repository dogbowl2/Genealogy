"""PDF WinAnsiEncoding (Windows-1252) and the advance widths of the standard Helvetica font.

Together they place the invisible text layer without embedding a font.
"""

# Windows-1252 code points 0x80-0x9F, which differ from Unicode.
_HIGH_CODES = {
    "€": 0x80, "‚": 0x82, "ƒ": 0x83, "„": 0x84, "…": 0x85,
    "†": 0x86, "‡": 0x87, "ˆ": 0x88, "‰": 0x89, "Š": 0x8A,
    "‹": 0x8B, "Œ": 0x8C, "Ž": 0x8E, "‘": 0x91, "’": 0x92,
    "“": 0x93, "”": 0x94, "•": 0x95, "–": 0x96, "—": 0x97,
    "˜": 0x98, "™": 0x99, "š": 0x9A, "›": 0x9B, "œ": 0x9C,
    "ž": 0x9E, "Ÿ": 0x9F,
}

# Helvetica advance widths for codes 32-126, in thousandths of the font size (Adobe core font metrics).
_ASCII_WIDTHS = (
    278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278,  # space ! " # $ % & ' ( ) * + , - . /
    556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556,  # 0-9 : ; < = > ?
    1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,  # @ A-O
    667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556,  # P-Z [ \ ] ^ _
    333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556,  # ` a-o
    556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584,       # p-z { | } ~
)

# Used for codes above 126, where an exact width matters little: the text is invisible and each
# word is stretched to its own box anyway.
_DEFAULT_WIDTH = 556


def encode(text: str) -> bytes:
    """Encodes text for a WinAnsi font. Characters the encoding lacks become '?'; control characters are dropped."""
    out = bytearray()
    for char in text:
        code = ord(char)
        if code < 0x20 or 0x7F <= code <= 0x9F:
            continue
        if code <= 0x7E or 0xA0 <= code <= 0xFF:
            out.append(code)
        else:
            out.append(_HIGH_CODES.get(char, ord("?")))
    return bytes(out)


def measure_helvetica(encoded: bytes) -> int:
    """Width of encoded text in thousandths of the font size."""
    return sum(_ASCII_WIDTHS[b - 32] if 32 <= b <= 126 else _DEFAULT_WIDTH for b in encoded)
