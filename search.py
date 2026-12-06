# загрузка индексов и поиск, векторный через faiss, полнотекстовый через bm25, связь фрагментов с файлами
import bisect
import json
import re
from functools import lru_cache

import numpy as np
import snowballstemmer

from settings import CORPUS_DIR, CORPUS_META, EMBED_MODEL, INDEX_DIR

_en = snowballstemmer.stemmer("english")
_ru = snowballstemmer.stemmer("russian")

STOPWORDS = set("""
a an the and or of to in on for by with is are be as at it its this that these those from can not no
if then than which what when how into such will would may also only other there their they we you your
и в во на по с со к ко о об от до за из у а но или ли же не что как для это при
""".split())


def tokenize(text: str) -> list[str]:
    tokens = []
    for word in re.findall(r"[a-zA-Z_][a-zA-Z0-9_]*|[а-яёА-ЯЁ]+|\d+", text.lower()):
        if word in STOPWORDS:
            continue
        if re.match(r"[а-яё]", word):
            tokens.append(_ru.stemWord(word))
        else:
            tokens.append(_en.stemWord(word))
    return tokens


@lru_cache(maxsize=1)
def corpus_meta() -> dict:
    return json.loads(CORPUS_META.read_text(encoding="utf-8"))


def load_chunks(variant: str) -> list[dict]:
    path = INDEX_DIR / variant / "chunks.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@lru_cache(maxsize=1)
def get_encoder():
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(EMBED_MODEL)


def embed(texts: list[str], batch_size: int = 8) -> np.ndarray:
    vectors = get_encoder().encode(texts, batch_size=batch_size, normalize_embeddings=True,
                                   convert_to_numpy=True, show_progress_bar=False)
    return vectors.astype("float32")


class VectorIndex:
    def __init__(self, variant: str):
        import faiss

        self.variant = variant
        self.chunks = load_chunks(variant)
        self.index = faiss.read_index(str(INDEX_DIR / variant / "vectors.faiss"))
        assert self.index.ntotal == len(self.chunks)

    def search(self, query: str, k: int) -> list[dict]:
        scores, ids = self.index.search(embed([query]), k)
        return [{**self.chunks[i], "score": round(float(s), 4)} for s, i in zip(scores[0], ids[0]) if i >= 0]


class FulltextIndex:
    def __init__(self):
        from rank_bm25 import BM25Okapi

        data = json.loads((INDEX_DIR / "fulltext" / "bm25.json").read_text(encoding="utf-8"))
        self.variant = data["variant"]
        chunks = {c["id"]: c for c in load_chunks(self.variant)}
        self.chunks = [chunks[i] for i in data["ids"]]
        self.bm25 = BM25Okapi(data["tokens"], k1=data["k1"], b=data["b"])

    def search(self, query: str, k: int) -> list[dict]:
        tokens = tokenize(query)
        if not tokens:
            return []
        scores = self.bm25.get_scores(tokens)
        order = np.argsort(-scores)[:k]
        return [{**self.chunks[i], "score": round(float(scores[i]), 3)} for i in order if scores[i] > 0]


# обратное отображение, по пути и номерам строк находит id фрагментов
class LineMap:

    def __init__(self, chunks: list[dict]):
        self.by_id = {c["id"]: c for c in chunks}
        self.by_path: dict[str, list[dict]] = {}
        for c in chunks:
            self.by_path.setdefault(c["path"], []).append(c)
        for items in self.by_path.values():
            items.sort(key=lambda c: c["line_start"])
        self._starts = {p: [c["line_start"] for c in items] for p, items in self.by_path.items()}

    def ids_for_lines(self, path: str, start: int, end: int | None = None) -> list[str]:
        end = start if end is None else end
        items = self.by_path.get(path, [])
        hi = bisect.bisect_right(self._starts.get(path, []), end)
        return [c["id"] for c in items[:hi] if c["line_end"] >= start]


def read_lines(path: str, start: int, end: int) -> str:
    lines = (CORPUS_DIR / path).read_text(encoding="utf-8").split("\n")
    return "\n".join(lines[start - 1:end])


# по записи индекса открывает диапазон строк локального файла
def open_chunk(chunk: dict) -> dict:
    text = read_lines(chunk["path"], chunk["line_start"], chunk["line_end"])
    return {"id": chunk["id"], "file": str(CORPUS_DIR / chunk["path"]),
            "lines": f"{chunk['line_start']}-{chunk['line_end']}", "url": chunk["url"], "text": text}
