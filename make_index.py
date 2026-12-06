# часть 1.3 и 1.4, два варианта разбиения, векторные индексы для обоих и bm25 для выбранного
# запускается после prepare_corpus.py командой python make_index.py
# в indexes/fixed окна фиксированного размера, в indexes/structural фрагменты по разделам,
# в обеих папках chunks.jsonl и vectors.faiss, в indexes/fulltext токены bm25 для разбиения CHUNKING
import json
import re
import time
from datetime import datetime, timezone

import faiss

from search import corpus_meta, embed, tokenize
from settings import CHUNKING, CORPUS_DIR, EMBED_MODEL, FIXED_OVERLAP, FIXED_SIZE, INDEX_DIR, SECTION_MAX, SECTION_MIN


# номер раздела из заголовка страницы, например 11.2
def page_number(info: dict) -> str:
    return re.match(r"(\d+(?:\.\d+)*)\.", info["title"]).group(1)


# цепочка заголовков, внутри которой находится строка
def section_at(sections: list[dict], line: int) -> list[dict]:
    path = []
    for s in sections:
        if s["line"] > line:
            break
        path = [p for p in path if p["level"] < s["level"]] + [s]
    return path


def make_chunk(cid, variant, rel, info, start, end, text):
    path = section_at(info["sections"], start)
    sec = path[-1] if path else {"title": info["title"], "url": info["url"]}
    breadcrumb = " > ".join(p["title"] for p in path) or info["title"]
    return {
        "id": cid,
        "variant": variant,
        "source_type": "docs",
        "path": rel,
        "line_start": start,
        "line_end": end,
        "title": info["title"],
        "section": sec["title"],
        "url": sec["url"],
        "text": text,
        "embed_text": f"{breadcrumb}\n{text}",
    }


# разбиение по фиксированному размеру

def fixed_chunks(rel: str, info: dict, lines: list[str]) -> list[dict]:
    first = info["body_start"]
    body = "\n".join(lines[first - 1:])
    # номер строки для каждого символа через начала строк
    line_starts = [0]
    for m in re.finditer("\n", body):
        line_starts.append(m.end())

    def line_of(pos):
        lo, hi = 0, len(line_starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if line_starts[mid] <= pos:
                lo = mid
            else:
                hi = mid - 1
        return first + lo

    chunks, pos, n = [], 0, 0
    num = page_number(info)
    while pos < len(body):
        end = min(pos + FIXED_SIZE, len(body))
        if end < len(body):  # не режем слово пополам
            space = body.rfind(" ", end - 60, end)
            nl = body.rfind("\n", end - 60, end)
            end = max(space, nl) if max(space, nl) > pos else end
        text = body[pos:end].strip()
        if text:
            n += 1
            start_line = line_of(pos + (len(body[pos:end]) - len(body[pos:end].lstrip())))
            chunks.append(make_chunk(f"fx-{num}-{n:02d}", "fixed", rel, info,
                                     start_line, line_of(max(end - 1, pos)), text))
        if end >= len(body):
            break
        pos = max(end - FIXED_OVERLAP, pos + 1)
        # начало следующего окна тоже по границе слова
        space = body.find(" ", pos)
        pos = space + 1 if 0 <= space < end else pos
    return chunks


# разбиение по структуре

# блоки внутри раздела, это абзац, список, таблица или целый блок кода, возвращает номера строк файла
def split_blocks(lines: list[str], start: int, end: int) -> list[tuple[int, int]]:
    blocks, i = [], start
    while i <= end:
        if lines[i - 1].strip() == "":
            i += 1
            continue
        j = i
        if lines[i - 1].startswith("```"):
            j += 1
            while j <= end and not lines[j - 1].startswith("```"):
                j += 1
        else:
            while j + 1 <= end and lines[j].strip() != "" and not lines[j].startswith("```"):
                j += 1
        blocks.append((i, min(j, end)))
        i = j + 1
    # абзац, который заканчивается двоеточием, склеиваем со следующим блоком, обычно это пример sql или план
    merged = []
    for b in blocks:
        if merged and lines[merged[-1][1] - 1].rstrip().endswith(":"):
            merged[-1] = (merged[-1][0], b[1])
        else:
            merged.append(b)
    return merged


def structural_chunks(rel: str, info: dict, lines: list[str]) -> list[dict]:
    sections = info["sections"]
    total = len(lines)
    bounds = []
    for k, s in enumerate(sections):
        end = sections[k + 1]["line"] - 1 if k + 1 < len(sections) else total
        bounds.append((s["line"], end))

    def size(a, b):
        return sum(len(lines[x - 1]) + 1 for x in range(a, b + 1))

    num = page_number(info)
    chunks, n = [], 0
    for sec_start, sec_end in bounds:
        groups = []  # номера первой и последней строки каждого фрагмента
        for a, b in split_blocks(lines, sec_start, sec_end):
            if groups and size(groups[-1][0], b) <= SECTION_MAX:
                groups[-1] = (groups[-1][0], b)
            else:
                groups.append((a, b))
        # маленький хвост раздела присоединяем к предыдущему фрагменту
        if len(groups) > 1 and size(*groups[-1]) < SECTION_MIN:
            last = groups.pop()
            groups[-1] = (groups[-1][0], last[1])
        for a, b in groups:
            text = "\n".join(lines[a - 1:b]).strip()
            n += 1
            chunks.append(make_chunk(f"pg-{num}-{n:02d}", "structural", rel, info, a, b, text))
    return chunks


SPLITTERS = {"fixed": fixed_chunks, "structural": structural_chunks}


def build_chunks(variant: str) -> list[dict]:
    chunks = []
    for rel, info in corpus_meta().items():
        lines = (CORPUS_DIR / rel).read_text(encoding="utf-8").split("\n")
        chunks += SPLITTERS[variant](rel, info, lines)
    ids = [c["id"] for c in chunks]
    assert len(ids) == len(set(ids)), "id фрагментов повторяются"
    return chunks


def build_vector_index(variant: str, chunks: list[dict]):
    out = INDEX_DIR / variant
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    vectors = embed([c["embed_text"] for c in chunks])
    index = faiss.IndexFlatIP(vectors.shape[1])  # векторы нормированы, поэтому скалярное произведение равно косинусной близости
    index.add(vectors)
    faiss.write_index(index, str(out / "vectors.faiss"))
    with open(out / "chunks.jsonl", "w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    sizes = [len(c["text"]) for c in chunks]
    info = {
        "variant": variant,
        "model": EMBED_MODEL,
        "dim": int(vectors.shape[1]),
        "n_chunks": len(chunks),
        "chars_min": min(sizes),
        "chars_avg": round(sum(sizes) / len(sizes)),
        "chars_max": max(sizes),
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "embed_seconds": round(time.perf_counter() - t0, 1),
    }
    (out / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    print(info)


def build_fulltext(variant: str, k1: float = 1.2, b: float = 0.75):
    chunks = [json.loads(x) for x in (INDEX_DIR / variant / "chunks.jsonl").read_text(encoding="utf-8").splitlines()]
    out = INDEX_DIR / "fulltext"
    out.mkdir(parents=True, exist_ok=True)
    data = {
        "variant": variant,
        "k1": k1,
        "b": b,
        "ids": [c["id"] for c in chunks],
        # заголовок раздела тоже индексируем, чтобы находились запросы по названию раздела
        "tokens": [tokenize(c["section"] + " " + c["text"]) for c in chunks],
    }
    (out / "bm25.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print(f"bm25: {len(chunks)} фрагментов ({variant})")


if __name__ == "__main__":
    for variant in SPLITTERS:
        build_vector_index(variant, build_chunks(variant))
    build_fulltext(CHUNKING)
