# Контрольные вопросы

Вопросы составлены до прогона базового и агентского режимов, по 3 каждого типа. Пути указаны относительно `corpus/`.

## q01. Какие условия сравнения умеет обрабатывать hash-индекс?

Тип: прямой. Ожидаемый статус: `answered`.

Ожидаемые факты:

- hash-индекс хранит 32-битный хеш-код значения столбца
- поэтому он подходит только для простого сравнения на равенство (оператор =)

Источники:

- `docs/indexes/index-types.md`, раздел 11.2.2. Hash (https://www.postgresql.org/docs/17/indexes-types.html#INDEXES-TYPES-HASH)

## q02. Сколько столбцов максимум может быть в индексе и какие типы индексов допускают несколько ключевых столбцов?

Тип: прямой. Ожидаемый статус: `answered`.

Ожидаемые факты:

- до 32 столбцов, включая столбцы INCLUDE
- лимит можно изменить при сборке PostgreSQL (pg_config_manual.h)
- несколько ключевых столбцов поддерживают только B-tree, GiST, GIN и BRIN

Источники:

- `docs/indexes/multicolumn-indexes.md`, раздел 11.3. Multicolumn Indexes (https://www.postgresql.org/docs/17/indexes-multicolumn.html#INDEXES-MULTICOLUMN)

## q03. Что меняется, если выполнить EXPLAIN с опцией ANALYZE?

Тип: прямой. Ожидаемый статус: `answered`.

Ожидаемые факты:

- запрос действительно выполняется
- для каждого узла плана выводятся фактическое число строк и фактическое время рядом с оценками
- actual time в миллисекундах, а cost в условных единицах
- loops - сколько раз выполнялся узел

Источники:

- `docs/query-plans/using-explain.md`, раздел 14.1.2. EXPLAIN ANALYZE (https://www.postgresql.org/docs/17/using-explain.html#USING-EXPLAIN-ANALYZE)

## q04. Как СУБД выполняет условие с OR по двум разным столбцам, если у каждого столбца есть свой отдельный индекс?

Тип: перефразированный. Ожидаемый статус: `answered`.

Ожидаемые факты:

- PostgreSQL может объединять несколько индексов
- по каждому индексу в памяти строится битовая карта (bitmap) расположения подходящих строк
- карты объединяются через AND/OR, затем строки таблицы читаются в физическом порядке
- порядок индекса теряется, для ORDER BY нужна отдельная сортировка

Источники:

- `docs/indexes/combining-multiple-indexes.md`, раздел 11.5. Combining Multiple Indexes (https://www.postgresql.org/docs/17/indexes-bitmap-scans.html#INDEXES-BITMAP-SCANS)

## q05. Можно ли проиндексировать не всю таблицу, а только часто запрашиваемые строки, например неоплаченные заказы?

Тип: перефразированный. Ожидаемый статус: `answered`.

Ожидаемые факты:

- да, это частичный индекс (partial index) с условием WHERE (предикатом)
- пример: CREATE INDEX orders_unbilled_index ON orders (order_nr) WHERE billed is not true
- такой индекс меньше и быстрее обновляется
- индекс используется, если условие запроса соответствует предикату индекса

Источники:

- `docs/indexes/partial-indexes.md`, раздел 11.8. Partial Indexes (https://www.postgresql.org/docs/17/indexes-partial.html#INDEXES-PARTIAL)

## q06. Можно ли ускорить поиск без учета регистра букв, если в условии запроса к столбцу применяется функция?

Тип: перефразированный. Ожидаемый статус: `answered`.

Ожидаемые факты:

- можно построить индекс по выражению (index on expression)
- пример: CREATE INDEX test1_lower_col1_idx ON test1 (lower(col1)) для условия WHERE lower(col1) = 'value'
- выражение вычисляется при вставке и обновлении строк, поэтому такой индекс дороже поддерживать
- при поиске по индексу выражение заново не вычисляется

Источники:

- `docs/indexes/indexes-on-expressions.md`, раздел 11.7. Indexes on Expressions (https://www.postgresql.org/docs/17/indexes-expressional.html#INDEXES-EXPRESSIONAL)

## q07. Как построить покрывающий индекс, чтобы запрос обходился без чтения таблицы, и какой узел плана EXPLAIN это показывает?

Тип: по нескольким источникам. Ожидаемый статус: `answered`.

Ожидаемые факты:

- неключевые столбцы добавляются через INCLUDE, например CREATE INDEX tab_x_y ON tab(x) INCLUDE (y)
- тип индекса должен поддерживать index-only scan (B-tree всегда, GiST и SP-GiST частично), а запрос должен использовать только столбцы из индекса
- выигрыш есть, если у большинства страниц таблицы установлен бит all-visible в карте видимости
- в плане это узел Index Only Scan (пример: Index Only Scan using onek_unique1)

Источники:

- `docs/indexes/index-only-scans-and-covering-indexes.md`, раздел 11.9. Index-Only Scans and Covering Indexes (https://www.postgresql.org/docs/17/indexes-index-only-scans.html#INDEXES-INDEX-ONLY-SCANS)
- `docs/query-plans/using-explain.md`, раздел 14.1.1. EXPLAIN Basics (https://www.postgresql.org/docs/17/using-explain.html#USING-EXPLAIN-BASICS)

## q08. Как PostgreSQL объединяет несколько индексов в одном запросе и как это выглядит в плане EXPLAIN?

Тип: по нескольким источникам. Ожидаемый статус: `answered`.

Ожидаемые факты:

- по каждому индексу строится bitmap, карты объединяются через AND/OR
- в плане: Bitmap Heap Scan над узлом BitmapAnd (или BitmapOr) с несколькими Bitmap Index Scan
- пример из документации: условия unique1 < 100 AND unique2 > 9000 по индексам tenk1_unique1 и tenk1_unique2

Источники:

- `docs/indexes/combining-multiple-indexes.md`, раздел 11.5. Combining Multiple Indexes (https://www.postgresql.org/docs/17/indexes-bitmap-scans.html#INDEXES-BITMAP-SCANS)
- `docs/query-plans/using-explain.md`, раздел 14.1.1. EXPLAIN Basics (https://www.postgresql.org/docs/17/using-explain.html#USING-EXPLAIN-BASICS)

## q09. Зачем перед анализом использования индексов выполнять ANALYZE и как по EXPLAIN ANALYZE сравнить оценки планировщика с фактическими значениями?

Тип: по нескольким источникам. Ожидаемый статус: `answered`.

Ожидаемые факты:

- ANALYZE собирает статистику распределения значений, без нее оценки числа строк неточны
- EXPLAIN ANALYZE выполняет запрос и показывает фактические rows и time рядом с оценками
- actual time в миллисекундах, cost в условных единицах, поэтому напрямую их не сравнивают
- при loops > 1 значения указаны в среднем на одно выполнение

Источники:

- `docs/indexes/examining-index-usage.md`, раздел 11.12. Examining Index Usage (https://www.postgresql.org/docs/17/indexes-examine.html#INDEXES-EXAMINE)
- `docs/query-plans/using-explain.md`, раздел 14.1.2. EXPLAIN ANALYZE (https://www.postgresql.org/docs/17/using-explain.html#USING-EXPLAIN-ANALYZE)

## q10. Сколько оперативной памяти нужно серверу, чтобы все индексы моей базы помещались в кэш?

Тип: без ответа в корпусе. Ожидаемый статус: `insufficient_context`.

Чего нет в корпусе: в корпусе нет сведений о настройке памяти и кэша сервера (shared_buffers и т.п.) и нет данных о базе пользователя.

## q11. Сколько места на диске займет B-tree индекс на таблице из 50 миллионов строк?

Тип: без ответа в корпусе. Ожидаемый статус: `insufficient_context`.

Чего нет в корпусе: в корпусе нет формул или оценок размера индексов; размер зависит от типов данных и в разделах 11.1-11.12 и 14.1 не описан.

## q12. Какое значение fillfactor по умолчанию у B-tree индекса и как его изменить?

Тип: без ответа в корпусе. Ожидаемый статус: `insufficient_context`.

Чего нет в корпусе: параметр fillfactor описан в справке по CREATE INDEX, которая не входит в корпус; в выбранных страницах он не упоминается.
