"""Scores RapidOCR on the benchmark pages, with the same measures as OcrBench (Program.cs).

Usage: python rapidocr_bench.py <pages folder> <output folder>
"""
import re
import sys
import time
from collections import Counter
from pathlib import Path

from rapidocr import RapidOCR


def normalize(text: str) -> str:
    for fancy, plain in (("‘", "'"), ("’", "'"), ("“", '"'), ("”", '"'), ("–", "-"), ("—", "-")):
        text = text.replace(fancy, plain)
    return re.sub(r"\s+", " ", text).strip()


def edit_distance(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j - 1] + (ca != cb), previous[j] + 1, current[j - 1] + 1))
        previous = current
    return previous[-1]


def words_found(truth: str, read: str) -> tuple[int, int]:
    available = Counter(read.split())
    wanted = truth.split()
    found = 0
    for word in wanted:
        if available[word] > 0:
            available[word] -= 1
            found += 1
    return found, len(wanted)


def natural_key(path: Path):
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", path.name)]


def configurations():
    """The default models (Chinese + English), and the English-only recogniser when this version offers it."""
    yield "rapidocr", None
    try:
        from rapidocr import LangRec
        yield "rapidocr-en", {"Rec.lang_type": LangRec.EN}
    except Exception as error:  # the option is version-dependent; the default run still stands
        print(f"rapidocr-en: skipped ({type(error).__name__})", file=sys.stderr)


def main() -> int:
    pages_folder, output_folder = Path(sys.argv[1]), Path(sys.argv[2])
    output_folder.mkdir(parents=True, exist_ok=True)
    pages = sorted(pages_folder.glob("*.jpg"), key=natural_key)

    print("page | engine | char errors % | words found % | ms")
    print("---|---|---|---|---")
    for name, params in configurations():
        try:
            engine = RapidOCR(params=params)
            engine(str(pages[0]))  # untimed pass, so model loading is not charged to the first page
        except Exception as error:
            print(f"{name}: could not start ({type(error).__name__}: {error})", file=sys.stderr)
            continue

        errors = chars = found_all = words_all = 0
        elapsed_all = 0.0
        for page in pages:
            truth = normalize(page.with_suffix(".txt").read_text(encoding="utf-8"))
            started = time.perf_counter()
            result = engine(str(page))
            elapsed = (time.perf_counter() - started) * 1000
            raw = "\n".join(result.txts or ())
            (output_folder / f"{page.stem}.{name}.txt").write_text(raw, encoding="utf-8")
            read = normalize(raw)

            distance = edit_distance(truth, read)
            found, words = words_found(truth, read)
            errors, chars, found_all, words_all = errors + distance, chars + len(truth), found_all + found, words_all + words
            elapsed_all += elapsed
            print(f"{page.stem} | {name} | {100 * distance / len(truth):.1f} | {100 * found / words:.1f} | {elapsed:.0f}")

        print(f"ALL | {name} | {100 * errors / chars:.1f} | {100 * found_all / words_all:.1f} | {elapsed_all / len(pages):.0f} avg")
    return 0


if __name__ == "__main__":
    sys.exit(main())
