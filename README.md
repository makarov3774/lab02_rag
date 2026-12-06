# Лаба 2. Базовый и агентский RAG

Макаров Ю.В.

Корпус: документация PostgreSQL 17, разделы 11.1-11.12 (Indexes) и 14.1 (Using EXPLAIN).

## Файлы

- `prepare_corpus.py` - скачивание страниц и перевод в Markdown (часть 1.1-1.2)
- `make_index.py` - два варианта разбиения, векторные индексы и BM25 (часть 1.3-1.4)
- `search.py` - загрузка индексов, поиск, связь фрагментов со строками файлов
- `assistant.py` - базовый RAG, схема ответа, проверки, инструменты и цикл агента
- `settings.py` - пути, модели, k, бюджет контекста, параметры разбиения
- `lab02_rag_postgres.ipynb` - ноутбук с решением (части 1-3)
- `questions.json`, `questions.md` - 12 контрольных вопросов с ожидаемыми фактами и источниками
- `report.md` - отчет
- `requirements.txt` - зависимости
- `.env.example` - пример переменных окружения
- `corpus/` - дерево Markdown, по которому ходит агент
- `sources/html/` - исходный HTML и `manifest.json` с URL, датой загрузки и sha256
- `indexes/` - фрагменты, векторные индексы, BM25 и `corpus_meta.json` с заголовками разделов
- `results/` - json с результатами запусков и ручной проверкой

## Источники

| Раздел | URL |
|---|---|
| 11.1. Introduction | https://www.postgresql.org/docs/17/indexes-intro.html |
| 11.2. Index Types | https://www.postgresql.org/docs/17/indexes-types.html |
| 11.3. Multicolumn Indexes | https://www.postgresql.org/docs/17/indexes-multicolumn.html |
| 11.4. Indexes and ORDER BY | https://www.postgresql.org/docs/17/indexes-ordering.html |
| 11.5. Combining Multiple Indexes | https://www.postgresql.org/docs/17/indexes-bitmap-scans.html |
| 11.6. Unique Indexes | https://www.postgresql.org/docs/17/indexes-unique.html |
| 11.7. Indexes on Expressions | https://www.postgresql.org/docs/17/indexes-expressional.html |
| 11.8. Partial Indexes | https://www.postgresql.org/docs/17/indexes-partial.html |
| 11.9. Index-Only Scans and Covering Indexes | https://www.postgresql.org/docs/17/indexes-index-only-scans.html |
| 11.10. Operator Classes and Operator Families | https://www.postgresql.org/docs/17/indexes-opclass.html |
| 11.11. Indexes and Collations | https://www.postgresql.org/docs/17/indexes-collations.html |
| 11.12. Examining Index Usage | https://www.postgresql.org/docs/17/indexes-examine.html |
| 14.1. Using EXPLAIN | https://www.postgresql.org/docs/17/using-explain.html |

## Запуск

Сервер модели `http://10.32.2.11:35000/v1`, модель `qwen3.8-27b`. Энкодер `BAAI/bge-m3` скачивается с Hugging Face при первом построении индексов, около 2.3 ГБ.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env  # добавить токен в LITELLM_API_KEY

python prepare_corpus.py  # скачать страницы и собрать corpus
python make_index.py      # разбиение, faiss и bm25
jupyter notebook lab02_rag_postgres.ipynb
```

`python prepare_corpus.py --offline` собирает Markdown из уже скачанного HTML.

Корпус и индексы собираются отдельно, ноутбук и `assistant.py` только читают готовые файлы.

Результаты запусков сохраняются в `results/`, при повторном запуске ноутбук берет их оттуда. Чтобы прогнать модель заново, в первой ячейке поставить `FORCE_RERUN = True`.

Один вопрос в обоих режимах:

```python
from assistant import Corpus, make_llm, run_basic, run_agent

kb, llm = Corpus(), make_llm()
q = "Какие условия сравнения умеет обрабатывать hash-индекс?"
print(run_basic(q, kb, llm, verbose=True)["answer"])
print(run_agent(q, kb, llm, verbose=True)["answer"])
```
