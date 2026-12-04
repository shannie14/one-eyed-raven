"""Text matching: which region(s), which incident type(s), and noise filters."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass

from .config import Config

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[a-z0-9']+")

STOPWORDS = {
    "the", "and", "for", "with", "from", "after", "into", "that", "this", "were",
    "have", "has", "been", "near", "over", "says", "said", "police", "news",
    "officials", "update", "live", "watch", "video", "photos", "breaking",
    "what", "know", "york", "city", "michigan", "county", "township",
}


def clean_text(s: str | None) -> str:
    """Strip HTML, decode entities, normalize quotes/whitespace."""
    if not s:
        return ""
    s = html.unescape(_TAG_RE.sub(" ", s))
    s = s.replace("’", "'").replace("‘", "'").replace("–", "-").replace("—", "-")
    return _WS_RE.sub(" ", s).strip()


def phrase_regex(phrase: str) -> re.Pattern[str]:
    """Whole-phrase, case-insensitive; spaces/hyphens/commas are flexible."""
    parts = [re.escape(p) for p in re.split(r"[\s,]+", phrase.strip()) if p]
    body = r"[\s,\-]+".join(parts)
    return re.compile(rf"(?<![\w]){body}(?![\w])", re.IGNORECASE)


def tokens(text: str) -> set[str]:
    return {w for w in _WORD_RE.findall(text.lower()) if len(w) >= 4 and w not in STOPWORDS}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


@dataclass
class _Region:
    name: str
    aliases: list[re.Pattern[str]]
    exclude: list[re.Pattern[str]]


class Classifier:
    def __init__(self, cfg: Config):
        self.regions = [
            _Region(
                name=r["name"],
                aliases=[phrase_regex(a) for a in r["aliases"]],
                exclude=[phrase_regex(e) for e in (r.get("exclude") or [])],
            )
            for r in cfg.regions
        ]
        self._region_by_name = {r.name: r for r in self.regions}
        self.categories: dict[str, list[re.Pattern[str]]] = {
            key: [re.compile(p, re.IGNORECASE) for p in c["patterns"]]
            for key, c in cfg.categories.items()
        }
        self.labels = {key: c.get("label", key) for key, c in cfg.categories.items()}
        self.exclusions = [re.compile(p, re.IGNORECASE) for p in cfg.exclusions]

    def _strip_excluded(self, region: _Region, text: str) -> str:
        for ex in region.exclude:
            text = ex.sub(" ", text)
        return text

    def regions_for(self, text: str) -> list[str]:
        found = []
        for region in self.regions:
            t = self._strip_excluded(region, text)
            if any(a.search(t) for a in region.aliases):
                found.append(region.name)
        return found

    def region_excluded(self, region_name: str, text: str) -> bool:
        """True if text contains one of the region's exclude phrases (e.g. 'Brooklyn Nets')."""
        region = self._region_by_name.get(region_name)
        return bool(region and any(ex.search(text) for ex in region.exclude))

    def categories_for(self, text: str) -> list[str]:
        return [key for key, pats in self.categories.items() if any(p.search(text) for p in pats)]

    def is_excluded(self, text: str) -> bool:
        return any(p.search(text) for p in self.exclusions)

    def label(self, category: str) -> str:
        return self.labels.get(category, category)
