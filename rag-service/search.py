"""Hybrid search: keywords (BM25) and embeddings, merged by rank."""
import collections
import json
import math
import pathlib
import re

import numpy as np
from fastembed import TextEmbedding

HERE = pathlib.Path(__file__).parent


def tokens(text):
    """Words, plus the parts of snake_case and CamelCase names."""
    out = []
    for word in re.findall(r"[A-Za-z][A-Za-z0-9_]+", text):
        parts = [p.lower() for p in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", word)]
        out += parts + ([word.lower()] if len(parts) > 1 else [])
    return out


class Index:
    def __init__(self):
        self.chunks = json.loads((HERE / "chunks.json").read_text())
        self.vectors = np.load(HERE / "vectors.npy")
        self.model = TextEmbedding("BAAI/bge-small-en-v1.5", cache_dir=str(HERE / "models"), threads=4,
                                   local_files_only=True)
        counts = [collections.Counter(tokens(f"{path}\n{text}")) for path, _, text in self.chunks]
        self.lengths = np.array([sum(c.values()) for c in counts])
        self.postings = collections.defaultdict(list)  # term -> [(chunk, count)]
        for i, c in enumerate(counts):
            for term, n in c.items():
                self.postings[term].append((i, n))

    def keyword_scores(self, query, k=1.2, b=0.75):
        scores, total, average = np.zeros(len(self.chunks)), len(self.chunks), self.lengths.mean()
        for term in set(tokens(query)):
            found = self.postings.get(term)
            if not found:
                continue
            ids, tf = map(np.array, zip(*found))
            idf = math.log(1 + (total - len(found) + 0.5) / (len(found) + 0.5))
            scores[ids] += idf * tf * (k + 1) / (tf + k * (1 - b + b * self.lengths[ids] / average))
        return scores

    def search(self, query, limit=8):
        """The best files, each with its best chunk: [{path, line, text}]."""
        meaning = self.vectors @ next(iter(self.model.query_embed(query)))
        files, best = collections.defaultdict(float), collections.defaultdict(float)
        for scores in (self.keyword_scores(query), meaning):
            order = np.argsort(-scores)
            ranked = dict.fromkeys(self.chunks[i][0] for i in order)  # a file ranks by its best chunk
            for rank, path in enumerate(ranked):
                files[path] += 1 / (60 + rank)
            for rank, i in enumerate(order):
                best[int(i)] += 1 / (60 + rank)
        results = []
        for path in sorted(files, key=files.get, reverse=True)[:limit]:
            i = max((i for i in best if self.chunks[i][0] == path), key=best.get)
            results.append(dict(zip(("path", "line", "text"), self.chunks[i])))
        return results
