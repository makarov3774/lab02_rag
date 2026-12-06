# базовый и агентский rag по документации postgresql 17
import os
import re
import time
from getpass import getpass
from pathlib import Path
from typing import Literal, Optional

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableLambda, RunnablePassthrough
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field, ValidationError, model_validator

from search import FulltextIndex, LineMap, VectorIndex, load_chunks
from settings import BASE_URL, CHUNKING, CONTEXT_BUDGET, CORPUS_DIR, MODEL_NAME, TOP_K

NO_THINKING = {"chat_template_kwargs": {"enable_thinking": False}}

# лимиты агента
MAX_TOOL_CALLS = 7      # вызовов инструментов поиска на один вопрос, finish_search не считается
MAX_LLM_STEPS = 10      # шагов модели в цикле агента
MAX_ANSWER_ATTEMPTS = 2  # попыток получить ответ, который проходит валидацию
TOOL_OUTPUT_CHARS = 4000
SNIPPET_CHARS = 600
GREP_MAX_MATCHES = 20
READ_MAX_LINES = 80
LIST_MAX_ENTRIES = 50


def make_llm():
    return ChatOpenAI(
        base_url=BASE_URL,
        api_key=os.getenv("LITELLM_API_KEY") or getpass("API key: "),
        model=MODEL_NAME,
        temperature=0,
        timeout=180,
        extra_body=NO_THINKING,
    )


class RunLog:
    def __init__(self, verbose=True):
        self.records = []
        self.verbose = verbose
        self._t0 = time.perf_counter()

    def write(self, step, **data):
        record = {"t": round(time.perf_counter() - self._t0, 3), "step": step, **data}
        self.records.append(record)
        if self.verbose:
            details = ", ".join(f"{k}={v}" for k, v in data.items())
            print(f"[{record['t']:7.3f}s] {step:<12} {details}")


# общие части, индексы, схема ответа и генерация

# индексы и метаданные выбранного разбиения
class Corpus:

    def __init__(self, variant=CHUNKING):
        self.variant = variant
        self.vector = VectorIndex(variant)
        self.fulltext = FulltextIndex()
        assert self.fulltext.variant == variant
        self.chunks = load_chunks(variant)
        self.by_id = {c["id"]: c for c in self.chunks}
        self.lines = LineMap(self.chunks)

    def search_docs(self, query: str, k: int = TOP_K) -> list[dict]:
        return self.vector.search(query, k)

    def search_fulltext(self, query: str, k: int = TOP_K) -> list[dict]:
        return self.fulltext.search(query, k)


class DocAnswer(BaseModel):
    status: Literal["answered", "partial", "insufficient_context"] = Field(
        description="answered - контекст полностью отвечает на вопрос; partial - подтверждена только часть ответа; "
                    "insufficient_context - в контексте нет ответа")
    answer: str = Field(description="ответ на русском; для insufficient_context - коротко, каких сведений не хватает")
    source_ids: list[str] = Field(default_factory=list,
                                  description="ID фрагментов из контекста, на которых основан ответ")
    not_covered: Optional[str] = Field(default=None,
                                       description="для partial: какая часть вопроса не подтверждается источниками")

    @model_validator(mode="after")
    def check_sources(self):
        if self.status in ("answered", "partial") and not self.source_ids:
            raise ValueError("для answered и partial нужна хотя бы одна ссылка в source_ids")
        if self.status == "partial" and not self.not_covered:
            raise ValueError("для partial нужно заполнить not_covered")
        return self


answer_parser = PydanticOutputParser(pydantic_object=DocAnswer)

ANSWER_RULES = """Ты отвечаешь на вопросы по документации PostgreSQL 17. Используй только фрагменты из контекста ниже,
ответ пиши по-русски. ID фрагмента указан в квадратных скобках перед его текстом.

Требования:
- любое утверждение ответа должно следовать из текста какого-то фрагмента, собственные знания не используй;
- source_ids - ID фрагментов, из которых взяты утверждения ответа; лишние ID не добавляй;
- status=answered, если фрагменты отвечают на вопрос целиком;
- status=partial, если подтверждается только часть ответа; тогда в not_covered опиши, что по фрагментам выяснить не удалось;
- status=insufficient_context, если ответа во фрагментах нет; тогда в answer кратко напиши, каких данных не хватает, а source_ids оставь пустым;
- команды, параметры и узлы плана называй так же, как в документации (например, Index Scan, EXPLAIN ANALYZE).

В ответе должен быть только JSON."""

answer_prompt = ChatPromptTemplate.from_messages([
    ("system", ANSWER_RULES + "\n\n{format_instructions}"),
    ("human", "Контекст:\n\n{context}\n\nВопрос: {question}"),
]).partial(format_instructions=answer_parser.get_format_instructions())


def format_chunk(c: dict) -> str:
    return f"[{c['id']}] {c['section']} ({c['path']}, строки {c['line_start']}-{c['line_end']})\n{c['text']}"


# фрагменты добавляются по порядку, пока помещаются в бюджет, повторы по id убираются
def build_context(chunks: list[dict], budget: int = CONTEXT_BUDGET) -> dict:
    parts, used, dropped, size, seen = [], [], [], 0, set()
    for c in chunks:
        if c["id"] in seen:
            continue
        seen.add(c["id"])
        block = format_chunk(c)
        if size + len(block) + 2 > budget:
            dropped.append(c["id"])
            continue
        parts.append(block)
        used.append(c["id"])
        size += len(block) + 2
    return {"text": "\n\n".join(parts), "ids": used, "dropped": dropped, "chars": size}


# ссылки берутся из метаданных программы, а не из текста модели
def source_refs(ids: list[str], by_id: dict) -> list[dict]:
    refs = []
    for i in ids:
        c = by_id[i]
        refs.append({"id": i, "section": c["section"], "url": c["url"],
                     "file": c["path"], "lines": f"{c['line_start']}-{c['line_end']}"})
    return refs


def generate_answer(question: str, chunks: list[dict], llm, by_id: dict, log: RunLog | None = None,
                    empty_answer: str = "По запросу не найдено ни одного фрагмента документации.") -> dict:
    log = log or RunLog(verbose=False)
    ctx = build_context(chunks)
    base = {"context_ids": ctx["ids"], "context_dropped": ctx["dropped"], "context_chars": ctx["chars"]}

    if not ctx["ids"]:
        log.write("empty", reason="нет фрагментов для контекста, LLM не вызывается")
        return {**base, "outcome": "empty_retrieval", "status": "insufficient_context",
                "answer": empty_answer, "source_ids": [],
                "not_covered": None, "sources": [], "llm_calls": 0, "validation": {"ok": False, "errors": ["empty"]}}

    messages = answer_prompt.invoke({"context": ctx["text"], "question": question}).to_messages()
    errors, llm_calls, parsed = [], 0, None
    for attempt in range(1, MAX_ANSWER_ATTEMPTS + 1):
        reply = llm.invoke(messages)
        llm_calls += 1
        try:
            parsed = answer_parser.invoke(reply)
            unknown_ids = [i for i in parsed.source_ids if i not in ctx["ids"]]
            if unknown_ids:
                raise ValueError(f"ID не из контекста: {unknown_ids}")
            log.write("answer", attempt=attempt, status=parsed.status, ids=parsed.source_ids)
            break
        except (OutputParserException, ValueError) as e:
            cause = e.__cause__ if isinstance(e, OutputParserException) and e.__cause__ else e
            msg = f"{type(cause).__name__}: {str(cause)[:300]}"
            errors.append(msg)
            log.write("invalid", attempt=attempt, error=msg)
            messages = messages + [reply, HumanMessage(
                f"Ответ не прошел проверку: {msg}. Исправь ответ. ID можно брать только из контекста. Верни только JSON.")]
    else:
        # после всех попыток оставляем только id из контекста, если ответ вообще разобрался
        if parsed is not None:
            kept = [i for i in parsed.source_ids if i in ctx["ids"]]
            if kept or parsed.status == "insufficient_context":
                parsed = parsed.model_copy(update={"source_ids": kept})
                errors.append("лишние ID удалены")
            else:
                parsed = None
        if parsed is None:
            return {**base, "outcome": "validation_error", "status": None,
                    "answer": "Не удалось получить ответ с корректными ссылками на источники.", "source_ids": [],
                    "not_covered": None, "sources": [], "llm_calls": llm_calls,
                    "validation": {"ok": False, "errors": errors}}

    return {**base, "outcome": "ok", "status": parsed.status, "answer": parsed.answer,
            "source_ids": parsed.source_ids, "not_covered": parsed.not_covered,
            "sources": source_refs(parsed.source_ids, by_id), "llm_calls": llm_calls,
            "validation": {"ok": not errors, "errors": errors, "attempts": llm_calls}}


# базовый rag

# вопрос, один векторный поиск top-k, контекст и вызов llm
def make_basic_chain(kb: Corpus, llm):
    return (
        RunnablePassthrough.assign(hits=RunnableLambda(lambda x: kb.search_docs(x["question"], TOP_K),
                                                       name="search_docs"))
        | RunnableLambda(lambda x: {"question": x["question"], "hits": x["hits"],
                                    **generate_answer(x["question"], x["hits"], llm, kb.by_id, x.get("log"))},
                         name="generate")
    )


def run_basic(question: str, kb: Corpus, llm, verbose=False) -> dict:
    log = RunLog(verbose)
    log.write("request", text=question)
    chain = make_basic_chain(kb, llm)
    t0 = time.perf_counter()
    out = chain.invoke({"question": question, "log": log})
    seconds = round(time.perf_counter() - t0, 2)
    log.write("done", status=out["status"], outcome=out["outcome"])
    return {
        "mode": "basic",
        "question": question,
        "retrieved": [{"id": h["id"], "score": h["score"]} for h in out["hits"]],
        "context_ids": out["context_ids"],
        "context_dropped": out["context_dropped"],
        "context_chars": out["context_chars"],
        "status": out["status"],
        "outcome": out["outcome"],
        "answer": out["answer"],
        "not_covered": out["not_covered"],
        "source_ids": out["source_ids"],
        "sources": out["sources"],
        "validation": out["validation"],
        "llm_calls": out["llm_calls"],
        "tool_calls": {"search_docs": 1},
        "seconds": seconds,
        "log": log.records,
    }


# агентский rag, инструменты

class ToolError(Exception):
    pass


def safe_path(rel: str) -> Path:
    rel = (rel or ".").strip().lstrip("/")
    if rel.startswith("corpus/"):
        rel = rel[len("corpus/"):]
    path = (CORPUS_DIR / rel).resolve()
    if not path.is_relative_to(CORPUS_DIR.resolve()):
        raise ToolError(f"путь {rel!r} вне корня корпуса")
    if not path.exists():
        raise ToolError(f"путь {rel!r} не существует")
    return path


def rel_path(path) -> str:
    return path.resolve().relative_to(CORPUS_DIR.resolve()).as_posix()


def front_title(path) -> str:
    m = re.search(r'^title: "(.*)"$', path.read_text(encoding="utf-8"), re.M)
    return m.group(1) if m else ""


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + " …"


class SearchState:
    def __init__(self):
        self.found: dict[str, dict] = {}   # фрагменты по id в порядке нахождения
        self.via: dict[str, list[str]] = {}
        self.tool_counts: dict[str, int] = {}
        self.used_calls = 0
        self.finished: dict | None = None

    def add(self, chunks: list[dict], tool_name: str) -> tuple[list[str], list[str]]:
        new, old = [], []
        for c in chunks:
            (old if c["id"] in self.found else new).append(c["id"])
            self.found.setdefault(c["id"], c)
            if tool_name not in self.via.setdefault(c["id"], []):
                self.via[c["id"]].append(tool_name)
        return new, old


def make_tools(kb: Corpus, state: SearchState):
    def hits_text(hits):
        rows = []
        for h in hits:
            rows.append(f"[{h['id']}] {h['section']} | {h['path']}:{h['line_start']}-{h['line_end']} | "
                        f"score={h['score']}\n{clip(h['text'], SNIPPET_CHARS)}")
        return "\n\n".join(rows)

    @tool
    def search_docs(query: str) -> str:
        """Семантический поиск по эмбеддингам фрагментов. Запрос можно формулировать по-русски. Возвращает top-k фрагментов документации с ID, разделом и строками."""
        if not query.strip():
            raise ToolError("пустой запрос")
        hits = kb.search_docs(query, TOP_K)
        return hits, hits_text(hits)

    @tool
    def search_fulltext(query: str, k: int = TOP_K) -> str:
        """Поиск по словам (BM25) в полнотекстовом индексе. Документация на английском, поэтому запрос составляй из английских терминов, например "partial index predicate". k - сколько фрагментов вернуть (1-10)."""
        if not query.strip():
            raise ToolError("пустой запрос")
        if not 1 <= k <= 10:
            raise ToolError("k должен быть в диапазоне 1-10")
        hits = kb.search_fulltext(query, k)
        return hits, hits_text(hits)

    @tool
    def grep_corpus(pattern: str, path: str = "docs", ignore_case: bool = True) -> str:
        """Ищет точную строку или регулярное выражение Python в markdown-файлах корпуса. Для каждого совпадения возвращает файл, номер строки, саму строку и ID фрагмента. path ограничивает поиск каталогом или файлом, например docs/query-plans."""
        if not pattern:
            raise ToolError("пустой шаблон")
        try:
            rx = re.compile(pattern, re.I if ignore_case else 0)
        except re.error as e:
            raise ToolError(f"ошибка в регулярном выражении: {e}")
        root = safe_path(path)
        files = [root] if root.is_file() else sorted(root.rglob("*.md"))
        matches, total = [], 0
        for f in files:
            rel = rel_path(f)
            for n, line in enumerate(f.read_text(encoding="utf-8").split("\n"), start=1):
                if rx.search(line):
                    total += 1
                    if len(matches) < GREP_MAX_MATCHES:
                        matches.append((rel, n, line))
        chunks, rows = [], []
        for rel, n, line in matches:
            ids = kb.lines.ids_for_lines(rel, n)
            chunks += [kb.by_id[i] for i in ids]
            rows.append(f"{rel}:{n}: {clip(line.strip(), 200)}  -> {', '.join(ids) or 'вне фрагментов'}")
        if total > len(matches):
            rows.append(f"... выведено {len(matches)} совпадений из {total}, сузьте шаблон или каталог")
        return chunks, "\n".join(rows), {"matches": [f"{r}:{n}" for r, n, _ in matches], "total": total}

    @tool
    def list_dir(path: str = ".") -> str:
        """Список подкаталогов и markdown-файлов в каталоге корпуса (для файлов показан заголовок страницы). "." - корень корпуса."""
        root = safe_path(path)
        if not root.is_dir():
            raise ToolError(f"{path!r} - это файл, используйте read_file")
        rows = []
        for p in sorted(root.iterdir())[:LIST_MAX_ENTRIES]:
            if p.name.startswith("."):
                continue
            if p.is_dir():
                rows.append(f"{rel_path(p)}/  (файлов: {len(list(p.rglob('*.md')))})")
            elif p.suffix == ".md":
                n_lines = p.read_text(encoding="utf-8").count("\n")
                rows.append(f"{rel_path(p)}  - {front_title(p)} ({n_lines} строк)")
        return [], "\n".join(rows) or "каталог пуст", {"entries": len(rows)}

    @tool
    def read_file(path: str, start_line: int = 1, end_line: Optional[int] = None) -> str:
        """Читает файл корпуса целиком или диапазон строк start_line..end_line (за один вызов до 80 строк). Строки выводятся с номерами, в заголовке перечислены ID фрагментов, к которым они относятся."""
        f = safe_path(path)
        if not f.is_file() or f.suffix != ".md":
            raise ToolError(f"{path!r} не markdown-файл")
        lines = f.read_text(encoding="utf-8").split("\n")
        if start_line < 1 or start_line > len(lines):
            raise ToolError(f"в файле {len(lines)} строк, start_line={start_line} вне диапазона")
        end = min(end_line or start_line + READ_MAX_LINES - 1, start_line + READ_MAX_LINES - 1, len(lines))
        if end < start_line:
            raise ToolError("end_line меньше start_line")
        rel = rel_path(f)
        ids = kb.lines.ids_for_lines(rel, start_line, end)
        body = "\n".join(f"{n:4d}| {lines[n - 1]}" for n in range(start_line, end + 1))
        more = f"\n... дальше есть строки {end + 1}-{len(lines)}" if end < len(lines) else ""
        text = f"{rel}, строки {start_line}-{end}, фрагменты: {', '.join(ids)}\n{body}{more}"
        return [kb.by_id[i] for i in ids], text, {"lines": f"{rel}:{start_line}-{end}"}

    @tool
    def finish_search(evidence_ids: list[str], reason: str) -> str:
        """Закончить поиск. evidence_ids - ID найденных фрагментов, на которых нужно строить ответ (до 6 штук, начиная с самых важных). reason - одной фразой, почему поиск остановлен: данных хватает или в документации их нет."""
        return [], "ok"

    return [search_docs, search_fulltext, grep_corpus, list_dir, read_file, finish_search]


AGENT_RULES = f"""Ты ищешь сведения в документации PostgreSQL 17 (документация на английском). Устройство корпуса:
- docs/indexes/ - глава 11 Indexes, разделы 11.1-11.12, по одному файлу на раздел;
- docs/query-plans/ - раздел 14.1 Using EXPLAIN: чтение планов, EXPLAIN ANALYZE.

Нужно собрать фрагменты, которые подтверждают ответ на вопрос пользователя. Отвечать на вопрос самому не нужно:
когда данных достаточно, вызови finish_search со списком ID этих фрагментов.

Какой инструмент когда брать:
- search_docs - поиск по смыслу, понимает русский; удобен, когда точные термины еще неизвестны;
- search_fulltext - поиск по словам (BM25), запрос только английскими терминами документации;
- grep_corpus - точное совпадение или регулярное выражение для имен команд, параметров и узлов плана ("EXPLAIN ANALYZE", "INCLUDE", "Bitmap Heap Scan");
- list_dir и read_file - зайти в тематическую папку и прочитать нужный файл или его часть.

Порядок работы:
- перед каждым вызовом инструмента одним предложением напиши, что хочешь найти и почему выбрал этот инструмент;
- после каждого результата реши, хватает ли данных, или запрос надо уточнить, или поменять инструмент; в новых запросах используй точные термины из уже найденных фрагментов;
- название файла в списке каталога ничего не подтверждает, подтверждает только прочитанный текст;
- если в вопросе несколько частей, найди источник для каждой;
- если в документации явно нет ответа (например, вопрос про сервер или данные пользователя), после 2-3 безуспешных попыток вызови finish_search с тем, что нашел, или с пустым списком;
- на один вопрос не больше {MAX_TOOL_CALLS} вызовов поисковых инструментов; в finish_search передавай только ID из результатов инструментов."""


def run_agent(question: str, kb: Corpus, llm, verbose=False, max_tool_calls=MAX_TOOL_CALLS) -> dict:
    state = SearchState()
    log = RunLog(verbose)
    log.write("request", text=question)
    tools = make_tools(kb, state)
    by_name = {t.name: t for t in tools}
    llm_tools = llm.bind_tools(tools)
    messages = [SystemMessage(AGENT_RULES), HumanMessage(question)]
    llm_calls, stop_reason = 0, None
    t0 = time.perf_counter()

    for step in range(1, MAX_LLM_STEPS + 1):
        ai = llm_tools.invoke(messages)
        llm_calls += 1
        messages.append(ai)
        thought = (ai.content or "").strip()
        if thought:
            log.write("thought", turn=step, text=clip(thought.replace("\n", " "), 300))
        if not ai.tool_calls:
            stop_reason = "no_tool_call"
            log.write("stop", reason="модель ответила без вызова инструмента")
            break

        for call in ai.tool_calls:
            name, args = call["name"], call["args"]
            if name == "finish_search":
                state.finished = args
                log.write("finish", turn=step, evidence_ids=args.get("evidence_ids"), reason=args.get("reason"))
                messages.append(ToolMessage("поиск завершен", tool_call_id=call["id"]))
                continue
            if name not in by_name:
                content = f"неизвестный инструмент {name}"
                log.write("tool_error", turn=step, tool=name, error=content)
            elif state.used_calls >= max_tool_calls:
                content = "вызовы инструментов закончились, вызови finish_search"
                log.write("tool_skip", turn=step, tool=name, reason="limit")
            else:
                state.used_calls += 1
                state.tool_counts[name] = state.tool_counts.get(name, 0) + 1
                try:
                    checked = by_name[name].args_schema.model_validate(args).model_dump()
                    out = by_name[name].func(**checked)
                    chunks, content = out[0], out[1]
                    extra = out[2] if len(out) > 2 else {}
                    new, old = state.add(chunks, name)
                    if not content.strip():
                        content = "ничего не найдено"
                    log.write("tool", turn=step, call=state.used_calls, tool=name, args=args,
                              new_ids=new, seen_ids=old, **extra)
                except ToolError as e:
                    content = f"ошибка: {e}"
                    log.write("tool_error", turn=step, call=state.used_calls, tool=name, args=args, error=str(e))
                except (TypeError, ValidationError) as e:
                    content = f"ошибка в аргументах: {e}"
                    log.write("tool_error", turn=step, call=state.used_calls, tool=name, args=args,
                              error=str(e)[:200])
                content = clip(content, TOOL_OUTPUT_CHARS)
            messages.append(ToolMessage(content, tool_call_id=call["id"]))

        if state.finished is not None:
            stop_reason = "finish_search"
            break
        if state.used_calls >= max_tool_calls:
            # лимит исчерпан, даем модели один шаг, чтобы выбрать фрагменты через finish_search
            messages.append(HumanMessage("Вызовы инструментов закончились. Вызови finish_search и передай ID фрагментов для ответа."))
            ai = llm.bind_tools([by_name["finish_search"]]).invoke(messages)
            llm_calls += 1
            calls = [c for c in ai.tool_calls if c["name"] == "finish_search"]
            if calls:
                state.finished = calls[0]["args"]
                log.write("finish", turn=step + 1, evidence_ids=state.finished.get("evidence_ids"),
                          reason=state.finished.get("reason"))
            stop_reason = "tool_limit"
            log.write("stop", reason=f"исчерпан лимит {max_tool_calls} вызовов")
            break
    else:
        stop_reason = "step_limit"
        log.write("stop", reason=f"исчерпан лимит {MAX_LLM_STEPS} шагов")

    # для итогового ответа берутся фрагменты, выбранные агентом, иначе все найденные по порядку
    selected, rejected = [], []
    if state.finished is not None:
        for i in state.finished.get("evidence_ids") or []:
            (selected if i in state.found else rejected).append(i)
    if rejected:
        log.write("evidence", rejected=rejected, reason="ID не встречались в результатах инструментов")
    if not selected and state.found and not (state.finished is not None and not state.finished.get("evidence_ids")):
        selected = list(state.found)
        log.write("evidence", fallback=True, reason="агент не выбрал фрагменты, берем все найденные")
    chunks = [state.found[i] for i in selected]

    empty_answer = "По запросу не найдено ни одного фрагмента документации."
    if state.finished is not None and not state.finished.get("evidence_ids"):
        # агент сам решил, что подходящих фрагментов нет, поэтому показываем его объяснение
        empty_answer = ("В документации не найдено сведений, которые отвечают на вопрос. "
                        f"Причина остановки поиска: {state.finished.get('reason') or 'не указана'}")
    result = generate_answer(question, chunks, llm, kb.by_id, log, empty_answer)
    seconds = round(time.perf_counter() - t0, 2)
    log.write("done", status=result["status"], outcome=result["outcome"], stop_reason=stop_reason)
    return {
        "mode": "agent",
        "question": question,
        "found_ids": list(state.found),
        "found_via": state.via,
        "selected_ids": selected,
        "context_ids": result["context_ids"],
        "context_dropped": result["context_dropped"],
        "context_chars": result["context_chars"],
        "status": result["status"],
        "outcome": result["outcome"],
        "answer": result["answer"],
        "not_covered": result["not_covered"],
        "source_ids": result["source_ids"],
        "sources": result["sources"],
        "validation": result["validation"],
        "llm_calls": llm_calls + result["llm_calls"],
        "tool_calls": state.tool_counts,
        "stop_reason": stop_reason,
        "seconds": seconds,
        "log": log.records,
    }
