"""Keyword (BM25) ranking for the tool and skill search.

Tools (~30 descriptors) and skills (a few thousand chunks) are searched by
keyword, not embeddings: on the queries the model actually issues, BM25 over the
same chunks matched the embedding index's quality (it also fixed a class of
misses, e.g. "extract text from PDF" ranking prompt-engineering first), builds in
~0.1 s, and needs no model. Embeddings stay for ``search_rag`` over user
documents, where queries rarely reuse the documents' words. Stdlib only.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from typing import Generic, TypeVar

T = TypeVar("T")

_TOKEN = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    """Lowercase alphanumeric runs; ``run_shell`` and ``one-page`` split into words."""
    return _TOKEN.findall(text.lower())


class BM25Index(Generic[T]):
    """Okapi BM25 over ``items``, each scored by the tokens of its paired text."""

    def __init__(
        self, items: Sequence[T], texts: Sequence[str], k1: float = 1.5, b: float = 0.75
    ) -> None:
        self._items = list(items)
        self._docs = [Counter(tokenize(t)) for t in texts]
        self._lens = [sum(c.values()) for c in self._docs]
        n = len(self._docs)
        self._avg = (sum(self._lens) / n) if n else 0.0
        df = Counter(w for c in self._docs for w in c)
        self._idf = {w: math.log(1 + (n - m + 0.5) / (m + 0.5)) for w, m in df.items()}
        self._k1, self._b = k1, b

    def __len__(self) -> int:
        return len(self._items)

    def search(self, query: str, k: int) -> list[T]:
        """Top ``k`` items with a positive score, best first (ties keep input order)."""
        return [item for item, _ in self.search_scored(query, k)]

    def search_scored(self, query: str, k: int) -> list[tuple[T, float]]:
        """Top ``k`` items and their positive BM25 scores, best first."""
        terms = [w for w in tokenize(query) if w in self._idf]
        if not terms or not self._items:
            return []
        scored: list[tuple[float, int]] = []
        for i, (counts, length) in enumerate(zip(self._docs, self._lens)):
            s = 0.0
            for w in terms:
                f = counts.get(w, 0)
                if f:
                    norm = self._k1 * (1 - self._b + self._b * length / self._avg)
                    s += self._idf[w] * f * (self._k1 + 1) / (f + norm)
            if s > 0:
                scored.append((s, i))
        scored.sort(key=lambda p: (-p[0], p[1]))
        return [(self._items[i], score) for score, i in scored[:k]]
