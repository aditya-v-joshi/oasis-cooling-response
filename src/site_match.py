"""Match a site name, as a person wrote it, to the known sites. No AI."""
import math
import re
from collections import Counter
from difflib import SequenceMatcher

SYNONYMS = {"philly": "philadelphia", "phila": "philadelphia", "rec": "recreation", "ctr": "center",
            "centre": "center", "st": "street", "lib": "library", "libraries": "library", "ave": "avenue",
            "ne": "northeast", "senior": "older", "seniors": "older", "centers": "center",
            "playgrounds": "playground"}
STOP = {"the", "and", "at", "of", "for", "site", "sites", "free", "cooling", "in", "on", "our", "s",
        "a", "to", "over", "by", "branch", "location"}
CATEGORY_WORDS = {"library": "library", "recreation_center": "recreation center playground",
                  "older_adult_center": "older adult center", "pha_community_center": "pha community center",
                  "community_partner": "", "wellness_center": "wellness center"}
TYPE_WORDS = {"library", "recreation", "playground", "older", "wellness", "pha"}
GENERIC = TYPE_WORDS | {"center", "adult", "community"}


def tokens(text):
    text = text.lower().replace("’", "'").replace("'s", "").replace("martin luther king", "mlk")
    return [SYNONYMS.get(w, w) for w in re.findall(r"[a-z0-9]+", text.replace("'", ""))
            if SYNONYMS.get(w, w) not in STOP]


def similar(a, b):
    if a == b:
        return 1.0
    if min(len(a), len(b)) < 4 or a[0].isdigit() or b[0].isdigit():
        return 0.0
    ratio = SequenceMatcher(None, a, b).ratio()
    return 0.95 if ratio >= 0.8 else 0.0


class SiteMatcher:
    def __init__(self, rows):
        self.names = {r["id"]: r["name"] for r in rows}
        self.words = {r["id"]: set(tokens(r["name"] + " " + CATEGORY_WORDS[r["category"]])) for r in rows}
        count = Counter(w for words in self.words.values() for w in words)
        self.weight = {w: math.log(1 + len(rows) / n) for w, n in count.items()}
        self.unknown = math.log(1 + len(rows))

    def known(self, word):
        """The site word this most resembles, or None."""
        best = max(self.weight, key=lambda w: similar(word, w))
        return best if similar(word, best) else None

    def match(self, text):
        """Ids of every site the text could mean. One id = a clear match."""
        words = [self.known(w) or w for w in dict.fromkeys(tokens(text))]
        if not words:
            return []
        total = sum(self.weight.get(w, self.unknown) for w in words)
        scores = {}
        for site, has in self.words.items():
            if any(w in TYPE_WORDS and w not in has for w in words):
                continue  # "Kensington library" is not Kensington Wellness Center
            hit = [w for w in words if w in has]
            if hit and (set(hit) - GENERIC or set(words) <= GENERIC):
                scores[site] = sum(self.weight[w] for w in hit) / total
        best = max(scores.values(), default=0)
        return sorted(s for s, v in scores.items() if v >= 0.6 and v >= best - 0.05)
