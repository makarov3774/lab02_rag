# часть 1.1 и 1.2, скачивание страниц документации postgresql 17 и перевод в markdown
# python prepare_corpus.py скачивает страницы и собирает corpus
# python prepare_corpus.py --offline собирает corpus из уже скачанного html
# исходные страницы и manifest.json с url, датой загрузки и sha256 сохраняются в sources/html,
# markdown по одному файлу на страницу в corpus/docs, заголовки разделов со строками и якорями в indexes/corpus_meta.json
import argparse
import hashlib
import json
import re
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup, NavigableString, Tag

from settings import CORPUS_DIR, CORPUS_META, DOCS_BASE, HTML_DIR

# страница документации и путь к файлу в дереве корпуса
PAGES = [
    ("indexes-intro.html", "docs/indexes/introduction.md"),
    ("indexes-types.html", "docs/indexes/index-types.md"),
    ("indexes-multicolumn.html", "docs/indexes/multicolumn-indexes.md"),
    ("indexes-ordering.html", "docs/indexes/indexes-and-order-by.md"),
    ("indexes-bitmap-scans.html", "docs/indexes/combining-multiple-indexes.md"),
    ("indexes-unique.html", "docs/indexes/unique-indexes.md"),
    ("indexes-expressional.html", "docs/indexes/indexes-on-expressions.md"),
    ("indexes-partial.html", "docs/indexes/partial-indexes.md"),
    ("indexes-index-only-scans.html", "docs/indexes/index-only-scans-and-covering-indexes.md"),
    ("indexes-opclass.html", "docs/indexes/operator-classes-and-families.md"),
    ("indexes-collations.html", "docs/indexes/indexes-and-collations.md"),
    ("indexes-examine.html", "docs/indexes/examining-index-usage.md"),
    ("using-explain.html", "docs/query-plans/using-explain.md"),
]

HEADING_LEVEL = {"h2": 1, "h3": 2, "h4": 3, "h5": 4}
ADMONITIONS = {"note": "Note", "tip": "Tip", "warning": "Warning", "caution": "Caution", "important": "Important"}


# перевод html в markdown

# текст строчного элемента, code оборачивается в обратные кавычки, остальная разметка снимается
def inline(node) -> str:
    if isinstance(node, NavigableString):
        return str(node)
    if not isinstance(node, Tag):
        return ""
    cls = node.get("class") or []
    if node.name == "a" and ("indexterm" in cls or "id_link" in cls):
        return ""
    if node.name == "br":
        return "\n"
    text = "".join(inline(ch) for ch in node.children)
    if node.name == "code":
        text = re.sub(r"\s+", " ", text).strip()
        return f"`{text}`" if text else ""
    if node.name == "span" and "quote" in cls:
        return text  # кавычки уже есть в самом тексте
    return text


def clean(text: str) -> str:
    return re.sub(r"[ \t\r\n]+", " ", text.replace("\u200b", "").replace("\xa0", " ")).strip()


class Converter:
    def __init__(self):
        self.lines: list[str] = []
        self.sections: list[dict] = []  # строка, уровень, заголовок и якорь каждого раздела

    def blank(self):
        if self.lines and self.lines[-1] != "":
            self.lines.append("")

    def add(self, text: str):
        self.lines.extend(text.split("\n"))

    def heading(self, tag: Tag, anchor: str | None):
        level = HEADING_LEVEL[tag.name]
        title = clean(inline(tag)).replace("`", "")
        self.blank()
        self.sections.append({"line": len(self.lines) + 1, "level": level, "title": title, "anchor": anchor})
        self.add("#" * level + " " + title)
        self.blank()

    # обходит блочные элементы и пишет markdown
    def block(self, el: Tag, anchor: str | None = None, prefix: str = ""):
        for ch in el.children:
            if isinstance(ch, NavigableString):
                if ch.strip():
                    self.blank()
                    self.add(prefix + clean(ch))
                    self.blank()
                continue
            if not isinstance(ch, Tag):
                continue
            cls = ch.get("class") or []
            name = ch.name

            if name == "div" and ("toc" in cls or "navheader" in cls or "navfooter" in cls):
                continue
            if name == "a":  # якоря indexterm
                continue
            if name == "div" and "titlepage" in cls:
                h = ch.find(re.compile(r"^h[2-5]$"))
                if h:
                    self.heading(h, anchor)
                continue
            if name == "div" and any(c.startswith("sect") for c in cls):
                self.block(ch, ch.get("id"), prefix)
                continue
            if name == "p":
                text = clean(inline(ch))
                if text:
                    self.blank()
                    self.add(prefix + text)
                    self.blank()
                continue
            if name == "pre":
                lang = "sql" if "programlisting" in cls else ""
                body = ch.get_text().replace("\u200b", "").replace("\xa0", " ").strip("\n")
                self.blank()
                self.add("\n".join(prefix + line for line in [f"```{lang}", *body.split("\n"), "```"]))
                self.blank()
                continue
            if name in ("ul", "ol"):
                self.list(ch, prefix, ordered=name == "ol")
                continue
            if name == "dl":
                self.dlist(ch, prefix)
                continue
            if name == "table":
                self.table(ch, prefix)
                continue
            if name == "div" and set(cls) & ADMONITIONS.keys():
                kind = ADMONITIONS[next(c for c in cls if c in ADMONITIONS)]
                self.blank()
                self.add(f"{prefix}> **{kind}**")
                self.add(f"{prefix}>")
                inner = Converter()
                inner.block(ch, anchor)
                body = [ln for ln in inner.lines if not ln.startswith("#") and clean(ln) != kind]
                while body and body[0] == "":
                    body.pop(0)
                self.add("\n".join(f"{prefix}> {ln}".rstrip() for ln in body).rstrip())
                self.blank()
                continue
            if name in ("div", "blockquote", "span", "section"):
                if name == "div" and ("example" in cls or "table" in cls):
                    title = ch.find("p", class_="title")
                    if title:
                        self.blank()
                        self.add(prefix + "**" + clean(inline(title)) + "**")
                        self.blank()
                        title.extract()
                self.block(ch, anchor, prefix)
                continue
            if name in HEADING_LEVEL:
                self.heading(ch, anchor)
                continue
            text = clean(inline(ch))
            if text:
                self.blank()
                self.add(prefix + text)
                self.blank()

    def list(self, el: Tag, prefix: str, ordered: bool):
        self.blank()
        for i, li in enumerate(el.find_all("li", recursive=False), start=1):
            marker = f"{i}. " if ordered else "- "
            inner = Converter()
            inner.block(li)
            body = [ln for ln in inner.lines]
            while body and body[0] == "":
                body.pop(0)
            while body and body[-1] == "":
                body.pop()
            # пустые строки внутри пункта убираем, чтобы список был компактным
            body = [ln for ln in body if ln != ""]
            for j, ln in enumerate(body):
                self.add(prefix + (marker if j == 0 else " " * len(marker)) + ln)
        self.blank()

    def dlist(self, el: Tag, prefix: str):
        self.blank()
        for dt in el.find_all("dt", recursive=False):
            dd = dt.find_next_sibling("dd")
            self.add(prefix + "- **" + clean(inline(dt)) + "**")
            if dd:
                inner = Converter()
                inner.block(dd)
                for ln in inner.lines:
                    if ln:
                        self.add(prefix + "  " + ln)
        self.blank()

    def table(self, el: Tag, prefix: str):
        rows = []
        for tr in el.find_all("tr"):
            rows.append([clean(inline(td)).replace("|", "\\|") for td in tr.find_all(["th", "td"])])
        rows = [r for r in rows if r]
        if not rows:
            return
        width = max(len(r) for r in rows)
        rows = [r + [""] * (width - len(r)) for r in rows]
        self.blank()
        self.add(prefix + "| " + " | ".join(rows[0]) + " |")
        self.add(prefix + "|" + "---|" * width)
        for r in rows[1:]:
            self.add(prefix + "| " + " | ".join(r) + " |")
        self.blank()


def html_to_markdown(html: str) -> tuple[str, list[dict], str]:
    soup = BeautifulSoup(html, "html.parser")
    sect1 = soup.select_one("div.sect1")
    conv = Converter()
    conv.block(sect1, sect1.get("id"))
    lines = conv.lines
    while lines and lines[-1] == "":
        lines.pop()
    title = conv.sections[0]["title"]
    return "\n".join(lines) + "\n", conv.sections, title


# загрузка страниц

def download(offline: bool) -> dict:
    HTML_DIR.mkdir(parents=True, exist_ok=True)
    manifest_path = HTML_DIR / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    if offline:
        return manifest
    session = requests.Session()
    session.headers["User-Agent"] = "pg-docs-fetcher/1.0"
    for page, _ in PAGES:
        url = DOCS_BASE + page
        resp = session.get(url, timeout=30)
        resp.raise_for_status()
        resp.encoding = "utf-8"
        (HTML_DIR / page).write_text(resp.text, encoding="utf-8")
        manifest[page] = {
            "url": url,
            "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sha256": hashlib.sha256(resp.content).hexdigest(),
            "bytes": len(resp.content),
        }
        print(f"скачано {url} ({len(resp.content)} байт)")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def build(offline: bool = False):
    manifest = download(offline)
    meta = {}
    for page, rel in PAGES:
        html = (HTML_DIR / page).read_text(encoding="utf-8")
        body, sections, title = html_to_markdown(html)
        url = DOCS_BASE + page
        front = [
            "---",
            f'title: "{title}"',
            f"url: {url}",
            f"fetched_at: {manifest[page]['downloaded_at']}",
            "---",
            "",
        ]
        offset = len(front) - 1  # последний пустой элемент шапки дает только перевод строки
        text = "\n".join(front) + body
        path = CORPUS_DIR / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        for s in sections:
            s["line"] += offset
            s["url"] = url + (f"#{s['anchor']}" if s["anchor"] else "")
        meta[rel] = {
            "title": title,
            "url": url,
            "downloaded_at": manifest[page]["downloaded_at"],
            "body_start": offset + 1,
            "n_lines": text.count("\n"),
            "sections": sections,
        }
        print(f"{rel:<58} строк: {meta[rel]['n_lines']:>4}  разделов: {len(sections)}")
    CORPUS_META.parent.mkdir(parents=True, exist_ok=True)
    CORPUS_META.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print("метаданные:", CORPUS_META)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true")
    build(parser.parse_args().offline)
