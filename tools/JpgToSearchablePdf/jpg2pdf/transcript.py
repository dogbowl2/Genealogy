"""Uses a transcript made elsewhere as a page's text, placed on the lines the engine found.

A transcript is a plain UTF-8 text file with one manuscript line per line. For an open book, a
line holding only ``===RIGHT PAGE===`` separates the left page's lines from the right page's.
``[?]`` after a word marks an uncertain reading, ``[illegible]`` marks writing that cannot be
read, ``[struck through: ...]`` marks struck-through text that can still be read, and ``[blank]``
alone marks a page with no text. The PDF's text layer leaves ``[?]`` and ``[illegible]`` out and
keeps the struck-through wording; the ``.txt`` from ``--text`` keeps every marker.

The engine's own reading of handwriting is poor but its line boxes are good, so each transcript
line is matched to the engine line it most resembles, keeping both in reading order. A transcript
line with no match is placed between its matched neighbours, so every line stays searchable and
lands near where it is written. The result is deterministic.

A transcript can also be running text: the whole image as one long line, with no line breaks and
no page separator, the way FamilySearch's full-text transcripts are downloaded. Lines cannot be
matched then, so its words are matched to the engine's words instead, in reading order, and each
takes the place of the engine word it matches. Words with no match go between their matched
neighbours. See ``is_running_text`` for when this applies and ``running_words`` for what is
taken out of such a transcript first.
"""
import math
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import List, Optional, Sequence, Tuple

from .text import RecognizedLine, RecognizedPage, RecognizedWord

RIGHT_PAGE_MARKER = "===RIGHT PAGE==="
UNCERTAIN_MARKER = "[?]"
ILLEGIBLE_MARKER = "[illegible]"
BLANK_MARKER = "[blank]"
_STRUCK = re.compile(r"\[struck through:\s*(.*?)\]", re.IGNORECASE | re.DOTALL)

_MATCH_THRESHOLD = 0.3   # similarity (0..1) a pair of lines needs before matching them is worth it
_BAND = 0.3              # how far, as a fraction of the page, a line may sit from its expected place

_RUNNING_LINE_WORDS = 40      # no manuscript line holds more words than this: a longer one is running text
_RUNNING_MEAN_WORDS = 15      # mean words per line from which a transcript with few lines counts as running text
_RUNNING_LINE_RATIO = 4       # ... when the engine found at least this many times as many lines
_WORD_MATCH_THRESHOLD = 0.5   # similarity (0..1) a pair of words needs before matching them is worth it
_WORD_BAND = 0.2              # how far, as a fraction of the page's words, a word may sit from its expected place
_MIN_RUN_FIT = 0.4            # unmatched words need this share of their natural width between their neighbours
_FALLBACK_LINE_WORDS = 10     # words per made-up line when the engine found no lines at all

_LEADING_PAGE_NUMBER = re.compile(r"^\d{1,4}$")
_NAVIGATION_TAIL = re.compile(r"\s*\bMissing\s+to\s+Page\s+\d+\s*$", re.IGNORECASE)
_DASH_RUN = re.compile(r"^[-\u2010-\u2015_]{2,}$")


@dataclass(frozen=True)
class Transcript:
    """The lines of each side: one side for a single page, two for an open book."""
    sides: Sequence[Sequence[str]]

    @property
    def lines(self) -> List[str]:
        return [line for side in self.sides for line in side]


def parse_transcript(text: str) -> Transcript:
    sides: List[List[str]] = [[]]
    for raw in text.lstrip("﻿").splitlines():
        line = " ".join(raw.split())
        if line == RIGHT_PAGE_MARKER:
            sides.append([])
        elif line and line.lower() != BLANK_MARKER:
            sides[-1].append(line)
    return Transcript([side for side in sides if side] or [[]])


def searchable(line: str) -> str:
    """A transcript line as it goes into the text layer: without unreadability markers.

    Struck-through wording stays searchable. ``[?]`` and ``[illegible]`` do not.
    """
    line = line.replace(UNCERTAIN_MARKER, " ")
    line = re.sub(r"\[illegible\]", " ", line, flags=re.IGNORECASE)
    line = _STRUCK.sub(r" \1 ", line)
    return " ".join(line.split())


Box = Tuple[float, float, float, float]  # left, top, right, bottom


def _box(line: RecognizedLine) -> Box:
    return (min(w.x for w in line.words), min(w.y for w in line.words),
            max(w.x + w.width for w in line.words), max(w.y + w.height for w in line.words))


def _similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower(), b.lower(), autojunk=False).ratio()


def _match(transcript: Sequence[str], engine: Sequence[str]) -> List[Optional[int]]:
    """For each transcript line, the index of the engine line it matches, or None. Order-preserving."""
    n, m = len(transcript), len(engine)
    if n == 0 or m == 0:
        return [None] * n
    band = max(8, int(_BAND * max(n, m)))
    score = [[0.0] * (m + 1) for _ in range(n + 1)]
    step = [[0] * (m + 1) for _ in range(n + 1)]  # 1 = matched, 2 = transcript line skipped, 3 = engine line skipped
    for i in range(1, n + 1):
        expected = i * m / n
        for j in range(1, m + 1):
            best, how = score[i - 1][j], 2
            if score[i][j - 1] > best:
                best, how = score[i][j - 1], 3
            if abs(j - expected) <= band:
                gain = _similarity(transcript[i - 1], engine[j - 1]) - _MATCH_THRESHOLD
                if gain > 0 and score[i - 1][j - 1] + gain > best:
                    best, how = score[i - 1][j - 1] + gain, 1
            score[i][j], step[i][j] = best, how
    matches: List[Optional[int]] = [None] * n
    i, j = n, m
    while i > 0 and j > 0:
        if step[i][j] == 1:
            matches[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif step[i][j] == 3:
            j -= 1
        else:
            i -= 1
    return matches


def _words_in_box(text: str, box: Box) -> RecognizedLine:
    """Spreads a line's words across a box in proportion to their lengths."""
    left, top, right, bottom = box
    words = text.split()
    units = sum(len(word) for word in words) + max(0, len(words) - 1)  # one unit per character and per gap
    unit = (right - left) / units if units else 0.0
    placed, x = [], left
    for word in words:
        width = len(word) * unit
        placed.append(RecognizedWord(word, x, top, width, bottom - top))
        x += width + unit
    return RecognizedLine(placed)


def _place_unmatched(boxes: List[Optional[Box]], side: Tuple[int, int], area: Box) -> None:
    """Gives every unmatched line of one side a box between its matched neighbours, in place."""
    start, end = side
    matched = [i for i in range(start, end) if boxes[i] is not None]
    if not matched:
        left, top, right, bottom = area
        pitch = (bottom - top) / max(1, end - start)
        for k, i in enumerate(range(start, end)):
            boxes[i] = (left, top + k * pitch, right, top + (k + 0.8) * pitch)
        return
    heights = sorted(boxes[i][3] - boxes[i][1] for i in matched)
    height = heights[len(heights) // 2]
    _, area_top, _, area_bottom = area
    for i in range(start, end):
        if boxes[i] is not None:
            continue
        before = max((k for k in matched if k < i), default=None)
        after = min((k for k in matched if k > i), default=None)
        if before is not None and after is not None and boxes[after][1] > boxes[before][1]:
            share = (i - before) / (after - before)
            top = boxes[before][1] + share * (boxes[after][1] - boxes[before][1])
            left, right = boxes[before][0], boxes[before][2]
        elif before is not None:
            top = boxes[before][1] + (i - before) * height * 1.2
            left, right = boxes[before][0], boxes[before][2]
        else:
            top = boxes[after][1] - (after - i) * height * 1.2
            left, right = boxes[after][0], boxes[after][2]
        top = min(max(top, area_top), max(area_top, area_bottom - height))
        boxes[i] = (left, top, right, top + height)


def is_running_text(transcript: Transcript, engine_line_count: int) -> bool:
    """True when the transcript is one stream of words rather than one manuscript line per line.

    That is so when it has no page separator and either some line is longer than any manuscript
    line, or it has long lines and far fewer of them than the engine found on the page.
    """
    sides = [side for side in transcript.sides if side]
    if len(sides) != 1:
        return False
    counts = [len(searchable(line).split()) for line in sides[0]]
    if max(counts) > _RUNNING_LINE_WORDS:
        return True
    mean = sum(counts) / len(counts)
    return mean >= _RUNNING_MEAN_WORDS and len(counts) * _RUNNING_LINE_RATIO <= engine_line_count


def running_words(transcript: Transcript) -> List[str]:
    """The words of a running-text transcript, without what FamilySearch adds around the page's text.

    Left out: a bare page number at the very start and a closing "Missing to Page N". A run of
    dashes, which stands for a gap or a ruled leader, becomes a single "-" so the text stays readable.
    """
    text = _NAVIGATION_TAIL.sub("", " ".join(searchable(line) for line in transcript.lines))
    words = text.split()
    if len(words) > 1 and _LEADING_PAGE_NUMBER.match(words[0]):
        words = words[1:]
    return ["-" if _DASH_RUN.match(word) else word for word in words]


def _key(word: str) -> str:
    """A word as compared: lower case letters and digits only. Empty for punctuation and dashes."""
    return "".join(ch for ch in word.lower() if ch.isalnum())


def _match_words(transcript: Sequence[str], engine: Sequence[str]) -> Tuple[List[Optional[int]], float]:
    """For each transcript word, the index of the engine word it matches, or None; and the total score.

    Order-preserving, like ``_match``. Words without a letter or digit never match, so dashes and
    punctuation are placed from their neighbours.
    """
    n, m = len(transcript), len(engine)
    if n == 0 or m == 0:
        return [None] * n, 0.0
    a, b = [_key(word) for word in transcript], [_key(word) for word in engine]
    known = {}

    def gain(x: str, y: str) -> float:
        if not x or not y:
            return 0.0
        if x == y:
            return 1.0 - _WORD_MATCH_THRESHOLD
        if (x, y) not in known:
            longer, shorter = max(len(x), len(y)), min(len(x), len(y))
            if 2.0 * shorter / (longer + shorter) <= _WORD_MATCH_THRESHOLD:  # the most the ratio could be
                known[(x, y)] = 0.0
            else:
                known[(x, y)] = max(0.0, SequenceMatcher(None, x, y, autojunk=False).ratio() - _WORD_MATCH_THRESHOLD)
        return known[(x, y)]

    band = max(30, int(_WORD_BAND * max(n, m)))
    previous = [0.0] * (m + 1)
    steps = []  # per transcript word: 1 = matched, 2 = transcript word skipped, 3 = engine word skipped
    for i in range(1, n + 1):
        expected = i * m / n
        low, high = max(1, int(expected - band)), min(m, int(expected + band) + 1)
        current, step = [0.0] * (m + 1), bytearray(m + 1)
        for j in range(1, m + 1):
            best, how = previous[j], 2
            if current[j - 1] > best:
                best, how = current[j - 1], 3
            if low <= j <= high:
                g = gain(a[i - 1], b[j - 1])
                if g > 0 and previous[j - 1] + g > best:
                    best, how = previous[j - 1] + g, 1
            current[j], step[j] = best, how
        steps.append(step)
        previous = current
    matches: List[Optional[int]] = [None] * n
    i, j = n, m
    while i > 0 and j > 0:
        how = steps[i - 1][j]
        if how == 1:
            matches[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif how == 3:
            j -= 1
        else:
            i -= 1
    return matches, previous[m]


def _left_page_first(lines: Sequence[RecognizedLine], width: float) -> List[RecognizedLine]:
    """The lines of an open book in reading order: those on the left half, then those on the right."""
    def on_left(line: RecognizedLine) -> bool:
        left, _, right, _ = _box(line)
        return (left + right) / 2 < width / 2
    return [line for line in lines if on_left(line)] + [line for line in lines if not on_left(line)]


def _share_out(lengths: Sequence[int], weights: Sequence[float]) -> List[int]:
    """For each word (by its length), which of the weighted slots it falls in, filling them in order."""
    total_weight = sum(weights)
    total_length = sum(lengths) + len(lengths)
    if total_weight <= 0 or len(weights) == 1:
        return [len(weights) - 1 if total_weight <= 0 else 0] * len(lengths)
    slots, done, slot, upto = [], 0.0, 0, weights[0]
    for length in lengths:
        middle = (done + (length + 1) / 2) / total_length * total_weight
        while slot < len(weights) - 1 and middle > upto:
            slot += 1
            upto += weights[slot]
        slots.append(slot)
        done += length + 1
    return slots


def _lines_for_words(words: Sequence[str], matches: Sequence[Optional[int]], line_of: Sequence[int],
                     engine_words: Sequence[RecognizedWord], boxes: List[Box], page_height: float) -> List[int]:
    """The line each transcript word belongs on: its match's line, or one between its neighbours'.

    Words before the first match or after the last go on the lines above or below it, as many as
    they need. When the engine found too few lines there, lines are made up above or below, as far
    as the page allows, and added to ``boxes``; made-up lines above get numbers below zero.
    """
    matched = [i for i, j in enumerate(matches) if j is not None]
    widths = sorted(engine_words[matches[i]].width / max(1, len(words[i])) for i in matched)
    per_character = max(widths[len(widths) // 2], 1e-6)
    heights = sorted(box[3] - box[1] for box in boxes)
    height = max(heights[len(heights) // 2], 1.0)
    engine_line_count = len(boxes)
    area = {number: box for number, box in enumerate(boxes)}
    lines: List[Optional[int]] = [None if j is None else line_of[j] for j in matches]

    def room(line: int, after: Optional[int], before: Optional[int]) -> float:
        left, _, right, _ = area[line]
        if after is not None and lines[after] == line:
            left = max(left, engine_words[matches[after]].x + engine_words[matches[after]].width)
        if before is not None and lines[before] == line:
            right = min(right, engine_words[matches[before]].x)
        return max(0.0, right - left)

    def made_up(beside: int, step: int) -> Optional[int]:
        """A new line under (step 1) or over (step -1) the line ``beside``, or None at the page's edge."""
        left, top, right, bottom = area[beside]
        new_top = bottom + 0.3 * height if step > 0 else top - 1.3 * height
        if new_top < 0.02 * page_height or new_top + height > 0.98 * page_height:
            return None
        number = max(area) + 1 if step > 0 else min(min(area), 0) - 1
        area[number] = (left, new_top, right, new_top + height)
        return number

    def fill(first: int, last: int, after: Optional[int], before: Optional[int]) -> None:
        lengths = [len(words[i]) for i in range(first, last + 1)]
        needed = (sum(lengths) + len(lengths)) * per_character
        if after is not None and before is not None:
            candidates = list(range(lines[after], lines[before] + 1))
        else:
            step = 1 if after is not None else -1
            line = lines[after] if after is not None else lines[before]
            candidates, have = [], 0.0
            while line is not None:
                candidates.append(line)
                have += room(line, after, before)
                if have >= needed:
                    break
                following = line + step
                line = following if 0 <= following < engine_line_count else made_up(line, step)
            candidates.sort()
        weights = [room(line, after, before) for line in candidates]
        for i, slot in zip(range(first, last + 1), _share_out(lengths, weights)):
            lines[i] = candidates[slot]

    i = 0
    while i < len(words):
        if lines[i] is not None:
            i += 1
            continue
        end = i
        while end + 1 < len(words) and lines[end + 1] is None:
            end += 1
        fill(i, end, i - 1 if i > 0 else None, end + 1 if end + 1 < len(words) else None)
        i = end + 1
    boxes[:] = [area[number] for number in sorted(area)]
    shift = -min(area)
    return [line + shift for line in lines]


def _lay_out_line(words: Sequence[str], engine: Sequence[Optional[RecognizedWord]], box: Box) -> RecognizedLine:
    """One line of transcript words: matched ones on their engine word, the others between them.

    Falls back to spreading every word across the line when the matched words are out of order or
    leave the others too little room, so no word ends up with next to no width.
    """
    left, top, right, bottom = box
    units = sum(len(word) for word in words) + max(0, len(words) - 1)
    unit = (right - left) / units if units else 0.0
    placed: List[RecognizedWord] = []
    edge, i = left, 0
    while i < len(words):
        if engine[i] is not None:
            found = engine[i]
            if found.x < edge - 0.5 * unit or found.width <= 0:
                return _words_in_box(" ".join(words), box)
            placed.append(RecognizedWord(words[i], found.x, found.y, found.width, found.height))
            edge = found.x + found.width
            i += 1
            continue
        end = i
        while end + 1 < len(words) and engine[end + 1] is None:
            end += 1
        limit = engine[end + 1].x if end + 1 < len(words) else right
        run = words[i:end + 1]
        run_units = sum(len(word) for word in run) + len(run) + (1 if placed and end + 1 < len(words) else 0)
        if limit - edge < _MIN_RUN_FIT * run_units * unit:
            return _words_in_box(" ".join(words), box)
        gap = (limit - edge) / run_units
        start = edge + (gap if placed else 0.0)
        end_x = limit - (gap if end + 1 < len(words) else 0.0)
        placed.extend(_words_in_box(" ".join(run), (start, top, end_x, bottom)).words)
        edge = limit
        i = end + 1
    return RecognizedLine(placed)


def _made_up_boxes(word_count: int, width: float, height: float) -> List[Box]:
    """Line boxes down the page (down each half of an open book) for when the engine found none."""
    if width > height:
        areas = [(0.05 * width, 0.05 * height, 0.48 * width, 0.95 * height),
                 (0.52 * width, 0.05 * height, 0.95 * width, 0.95 * height)]
    else:
        areas = [(0.05 * width, 0.05 * height, 0.95 * width, 0.95 * height)]
    rows = max(1, math.ceil(word_count / (_FALLBACK_LINE_WORDS * len(areas))))
    boxes = []
    for left, top, right, bottom in areas:
        pitch = (bottom - top) / rows
        boxes.extend((left, top + k * pitch, right, top + (k + 0.8) * pitch) for k in range(rows))
    return boxes


def _apply_running_text(page: RecognizedPage, words: Sequence[str],
                        engine_lines: Sequence[RecognizedLine]) -> RecognizedPage:
    """The page with a running-text transcript's words on the engine's lines, matched word by word."""
    width, height = float(page.pixel_width), float(page.pixel_height)
    if not words:
        return RecognizedPage(page.pixel_width, page.pixel_height, [])

    orders = [list(engine_lines)]
    if width > height:  # perhaps an open book, which the transcript reads left page first
        facing = _left_page_first(engine_lines, width)
        if facing != orders[0]:
            orders.append(facing)
    best = None
    for order in orders:
        engine_words = [word for line in order for word in line.words]
        matches, score = _match_words(words, [word.text for word in engine_words])
        if best is None or score > best[0]:
            best = (score, order, engine_words, matches)
    _, order, engine_words, matches = best

    lengths = [len(word) for word in words]
    engine_of = [None if match is None else engine_words[match] for match in matches]
    if any(match is not None for match in matches):
        boxes = [_box(line) for line in order]
        line_of = [number for number, line in enumerate(order) for _ in line.words]
        lines = _lines_for_words(words, matches, line_of, engine_words, boxes, height)
    else:  # nothing to go by: fill the engine's lines, or made-up ones, in order
        boxes = [_box(line) for line in order] or _made_up_boxes(len(words), width, height)
        lines = _share_out(lengths, [box[2] - box[0] for box in boxes])

    result = []
    for number, box in enumerate(boxes):
        here = [i for i, line in enumerate(lines) if line == number]
        if here:
            result.append(_lay_out_line([words[i] for i in here], [engine_of[i] for i in here], box))
    return RecognizedPage(page.pixel_width, page.pixel_height, result)


def apply_transcript(page: RecognizedPage, transcript: Transcript) -> RecognizedPage:
    """The page with the transcript's words in place of the engine's, on the engine's lines.

    A transcript of running text (see ``is_running_text``) is matched word by word instead of
    line by line.
    """
    engine_lines = [line for line in page.lines if line.words]
    if is_running_text(transcript, len(engine_lines)):
        return _apply_running_text(page, running_words(transcript), engine_lines)
    texts = [searchable(line) for line in transcript.lines]
    engine_texts = [" ".join(word.text for word in line.words) for line in engine_lines]
    matches = _match(texts, engine_texts)
    boxes: List[Optional[Box]] = [None if j is None else _box(engine_lines[j]) for j in matches]

    width, height = float(page.pixel_width), float(page.pixel_height)
    sides = [side for side in transcript.sides if side]
    start = 0
    for number, side in enumerate(sides):
        if len(sides) == 2:  # an open book: each side falls back to its own half of the image
            area = (0.05 * width, 0.05 * height, 0.48 * width, 0.95 * height) if number == 0 else (
                0.52 * width, 0.05 * height, 0.95 * width, 0.95 * height)
        else:
            area = (0.05 * width, 0.05 * height, 0.95 * width, 0.95 * height)
        _place_unmatched(boxes, (start, start + len(side)), area)
        start += len(side)

    lines = [_words_in_box(text, box) for text, box in zip(texts, boxes) if text]
    return RecognizedPage(page.pixel_width, page.pixel_height, lines)
