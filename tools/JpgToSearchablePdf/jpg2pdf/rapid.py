"""Text recognition with RapidOCR (PaddleOCR models on ONNX Runtime). Runs locally; nothing leaves the machine."""
import io
import logging

from .text import RecognizedLine, RecognizedPage, RecognizedWord


class RapidOcrRecognizer:
    def __init__(self):
        # Imported here so the rest of the package, and its tests, work without the OCR engine installed.
        from rapidocr import RapidOCR

        # RapidOCR reports every model file it opens, with full paths, and sets its own log level as it
        # starts; quieten it before (for the first messages) and after (to undo its reset).
        engine_log = logging.getLogger("RapidOCR")
        engine_log.setLevel(logging.WARNING)
        self._engine = RapidOCR()
        engine_log.setLevel(logging.WARNING)
        for handler in engine_log.handlers:
            handler.setLevel(logging.WARNING)

    def recognize(self, jpeg_bytes: bytes, quarter_turns: int = 0, flip_lines: bool = True) -> RecognizedPage:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(jpeg_bytes)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
        if quarter_turns % 4:
            image = image.rotate(-90 * (quarter_turns % 4), expand=True)  # Pillow turns anticlockwise

        result = self._engine(image, use_cls=flip_lines, return_word_box=True)

        lines = []
        texts = result.txts or ()
        word_results = getattr(result, "word_results", None) or ()
        for index, line_text in enumerate(texts):
            words = [
                _word(text, quad, score)
                for text, score, quad in (word_results[index] if index < len(word_results) else ())
                if text and text.strip()
            ]
            if not words:
                words = _split_line(line_text, result.boxes[index], float(result.scores[index]))
            if words:
                lines.append(RecognizedLine(words))

        return RecognizedPage(image.width, image.height, lines)


def _bounds(quad):
    """The upright box round a four-cornered, possibly tilted, region."""
    xs = [float(point[0]) for point in quad]
    ys = [float(point[1]) for point in quad]
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def _word(text: str, quad, score: float) -> RecognizedWord:
    x, y, width, height = _bounds(quad)
    return RecognizedWord(text.strip(), x, y, width, height, float(score))


def _split_line(line_text: str, quad, score: float):
    """Used when the engine gives no word boxes for a line: shares the line's box out by character count."""
    pieces = line_text.split()
    if not pieces:
        return []
    x, y, width, height = _bounds(quad)
    total = sum(len(piece) for piece in pieces) + len(pieces) - 1
    words, offset = [], 0
    for piece in pieces:
        words.append(RecognizedWord(piece, x + width * offset / total, y, width * len(piece) / total, height, score))
        offset += len(piece) + 1
    return words
