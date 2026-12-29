"""Local two-tier search; only strong and medium surname matches select scans."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from functools import lru_cache


HIT_COLUMNS = ("page", "file", "term", "tier", "strength", "snippet")
SELECTING = {"strong", "medium"}
POLICIES = ("economical", "balanced", "thorough")
SOUNDS = {letter: str(code) for code, group in enumerate(
    ("bfpv", "cgjkqsxz", "dt", "l", "mn", "r"), 1) for letter in group}


def soundex(word):
    result = word[0].upper()
    last = SOUNDS.get(word[0])
    for letter in word[1:]:
        if letter in "hw":
            continue
        code = SOUNDS.get(letter)
        if code and code != last:
            result += code
        last = code
    return (result + "000")[:4]


def near(word, target, limit):
    if abs(len(word) - len(target)) > limit:
        return False
    previous = list(range(len(target) + 1))
    for i, a in enumerate(word, 1):
        row = [i]
        for j, b in enumerate(target, 1):
            row.append(min(previous[j] + 1, row[-1] + 1, previous[j-1] + (a != b)))
        if min(row) > limit:
            return False
        previous = row
    return previous[-1] <= limit


def _without_markers(text):
    """Keep struck-through wording; drop [?], [illegible] and the page separator."""
    text = text.replace("===RIGHT PAGE===", " ").replace("[?]", "")
    text = re.sub(r"\[illegible\]", " ", text, flags=re.I)
    return re.sub(r"\[struck through:\s*(.*?)\]", r" \1 ", text, flags=re.I | re.S)


def join_breaks(text):
    """Rejoin words split at a line end by a hyphen or "=", which may be repeated on the next line."""
    return re.sub(r"(?<=[A-Za-z])[-=\u00ad\u2010][ \t]*\r?\n[ \t]*[-=\u00ad\u2010]?(?=[a-z])", "", text)


def join_hyphens(text):
    """The earlier rule, only for recognizing assemblies made with it."""
    return re.sub(r"(?<=[A-Za-z])[-\u00ad\u2010][ \t]*\r?\n[ \t]*(?=[a-z])", "", text)


class Search:
    def __init__(self, profile, policy="balanced"):
        self.profile = profile
        self.policy = policy
        for key in ("exact", "fragments", "patterns", "ordinary", "review_only", "soundex",
                    "first_names", "families", "places"):
            if not isinstance(profile[key], list) or not all(
                    isinstance(x, str) and x.strip() for x in profile[key]):
                raise ValueError(f"Expected a list of nonempty strings: {key}")
        for key in ("window", "distance", "min_words", "min_letters"):
            if type(profile[key]) is not int or profile[key] < (1 if key.startswith("min_") else 0):
                raise ValueError(f"Invalid profile number: {key}")
        if not isinstance(profile["surname"], str) or not profile["surname"].isalpha():
            raise ValueError("Expected a surname word")
        self.surname = profile["surname"].lower()
        self.exact = {self.surname, *(x.lower() for x in profile["exact"])}
        self.fragments = [x.lower() for x in profile["fragments"]]
        self.patterns = [re.compile(x, re.I) for x in profile["patterns"]]
        self.ordinary = [re.compile(x, re.I) for x in profile["ordinary"]]
        self.review_only = {x.lower() for x in profile["review_only"]}
        noise = profile.get("balanced_review_only", [])
        if not isinstance(noise, list) or not all(isinstance(x, str) and x.strip() for x in noise):
            raise ValueError("Expected a list of words: balanced_review_only")
        if policy == "balanced":
            self.review_only.update(x.lower() for x in noise)
        self.confirm = defaultdict(set)
        for group in ("first_names", "families", "places"):
            for phrase in profile[group]:
                words = tuple(phrase.lower().split())
                self.confirm[words[0]].add(words)
        self.classify = lru_cache(maxsize=65536)(self._classify)

    def _classify(self, word):
        if word in self.exact or any(f in word for f in self.fragments):
            return "strong"
        word = word.lstrip("?")
        if word in self.review_only:
            return "review"
        if any(rx.fullmatch(word) for rx in self.ordinary):
            return "ordinary"
        if any(rx.fullmatch(word) for rx in self.patterns) or near(
                word, self.surname, self.profile["distance"]):
            return "medium"
        if soundex(word) in self.profile["soundex"]:
            return "sound-alike"
        return None

    def search(self, page, filename, text):
        text = join_breaks(_without_markers(text))
        tokens = []
        for token in re.findall(r"\??[a-z]+(?:['\u2019]s)?|\d+", text, flags=re.I):
            # Recognize splits even when the download flattened a line-end hyphen.
            if tokens and (tokens[-1] + token).lower().removesuffix("'s") in self.exact:
                tokens[-1] += token
            else:
                tokens.append(token)
        words = [t.lower().replace("\u2019", "'") for t in tokens]
        hits, anchors, confirmations = [], [], []
        sound = False
        skipped = Counter()

        def record(index, length, tier, strength):
            term = " ".join(tokens[index:index + length])
            snippet = " ".join(tokens[max(0, index-7):index + length+7])
            hits.append((page, filename, term, tier, strength, snippet))

        for i, token in enumerate(words):
            if token.isdigit():
                continue
            key = token.replace("'", "")
            for phrase in sorted(self.confirm.get(key, ())):
                if tuple(w.replace("'", "") for w in words[i:i+len(phrase)]) == phrase:
                    confirmations.append((i, len(phrase)))
            word = token.removesuffix("'s")
            strength = self.classify(word)
            if strength == "ordinary":
                skipped[word] += 1
            elif strength:
                record(i, 1, 1, strength)
                if strength in SELECTING:
                    anchors.append(i)
                elif strength == "sound-alike":
                    sound = True
        for i, length in confirmations:
            if any(abs(anchor - i) <= self.profile["window"] for anchor in anchors):
                record(i, length, 2, "confirm")
        alone = set()
        if not anchors and not sound:
            alone = {" ".join(words[i:i+length]) for i, length in confirmations}
        return hits, alone, skipped


def scan_texts(search, pages):
    hits, tier2_only = [], []
    terms = defaultdict(list)
    ordinary = Counter()
    for page, name, text in pages:
        rows, alone, skipped = search.search(page, name, text)
        hits.extend(rows)
        ordinary.update(skipped)
        if alone:
            tier2_only.append(page)
            for term in sorted(alone):
                terms[term].append(page)
    groups = defaultdict(set)
    for page, _, _, _, strength, _ in hits:
        groups[strength].add(page)
    strong = groups["strong"]
    medium = groups["medium"] - strong
    repeated = Counter(row[2].lower() for row in hits if row[4] in ("medium", "review"))
    reasons = defaultdict(list)
    for page, _, term, _, strength, _ in hits:
        if strength in ("strong", "medium", "review"):
            reason = f"{strength}: {term}"
            if reason not in reasons[page]:
                reasons[page].append(reason)
    return hits, {
        "policy": search.policy, "reasons": reasons,
        "strong": sorted(strong), "medium": sorted(medium),
        "sound_only": sorted(groups["sound-alike"] - strong - medium),
        "tier2_only": tier2_only, "tier2_only_by_term": terms,
        "review_only_terms": sorted(groups["review"]),
        "repeated_candidates": {k: n for k, n in repeated.most_common() if n > 1},
        "common_exclusions": dict(ordinary.most_common(15)),
    }
