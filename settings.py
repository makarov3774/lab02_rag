import os
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

load_dotenv(find_dotenv(usecwd=True))

ROOT = Path(__file__).resolve().parent

# по этому дереву ходит агент, файловые инструменты работают только внутри него
CORPUS_DIR = ROOT / "corpus"
# исходный html и индексы лежат отдельно от дерева корпуса
HTML_DIR = ROOT / "sources" / "html"
INDEX_DIR = ROOT / "indexes"
CORPUS_META = INDEX_DIR / "corpus_meta.json"
RESULTS_DIR = ROOT / "results"

DOCS_BASE = "https://www.postgresql.org/docs/17/"

EMBED_MODEL = os.getenv("EMBED_MODEL", "BAAI/bge-m3")
BASE_URL = os.getenv("LITELLM_BASE_URL", "http://10.32.2.11:35000/v1")
MODEL_NAME = os.getenv("MODEL_NAME", "qwen3.8-27b")

# одинаково для базового и агентского режимов
TOP_K = 6
CONTEXT_BUDGET = 8000  # максимум символов контекста в итоговом вызове llm

# разбиение
FIXED_SIZE = 800
FIXED_OVERLAP = 150
SECTION_MAX = 1600
SECTION_MIN = 300

# разбиение для обоих режимов, выбрано по сравнению в части 1 в ноутбуке
CHUNKING = "structural"
