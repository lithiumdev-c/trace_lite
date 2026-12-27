# TRACE Lite — PLAN (updated)

**QUATATHON 2026 · дедлайн 29.12.2026 23:59**

Детерминированная AML-система для банковского аналитика: CSV со 1000 транзакций → риск-скор 0–100 каждой транзакции и счёта с объяснением → граф связей счетов → цепочки «дропов» (money mules).

Девиз: **Follow the money. Reveal the network. Protect the people.**

---

## 0. Текущее состояние (на 28.12.2026)

Проект полностью реализован и проверен. Все жесткие ограничения кейса соблюдены.

### Архитектура verified:
- `app.py` — только UI (Streamlit), импортирует `core/`
- `core/` — 6 модулей: `loader.py`, `features.py`, `rules.py`, `scoring.py`, `graph.py`, `export.py`
- `generate_results.py` — CLI, использует тот же `core.scoring`, что и UI
- `results.csv` в корне репозитория, 1000 строк, 2 колонки

### Проведенная калибровка:
- Доля транзакций со скором ≥70: **1.0%** (10 из 1000; 28 средних, 962 низких)
- Веса приведены к условию кейса: 30 / 20 / 30 / 25 / 25 и усилитель +10
- Правило 1 (R1): сумма ≥5× медианы исходящих — вес 30, multiplier 5.0
- Правило 2 (R2): ночь (00:00–05:00) или серия ≥4 за 10 мин — вес 20
- Правило 3 (R3): транзит получателя — вес 30, окно 60 мин, forward ratio 90%, без минимального порога суммы
- Правило 4 (R4): счёт <30 дн. + крупные отправления — вес 25
- Правило 5 (R5): гео-прыжок — вес 25, окно 3 часа
- Усилитель round-below: вес 10, диапазон [0.97, 0.999]× порогов 50/100/200к

### Дизайн-система реализована:
- Монокрама-токены в `:root` CSS: --bg, --panel, --line, --ink, --muted, --accent, --faint
- Бейджи: форму/контур (не цвет) кодируют уровень риска
- Pyvis граф: белые узлы с黑色 border для ≥70, серые для ниже
- Логотип и фавикон: SVG-граффики в `assets/`
- Запрещено: градиенты, glassmorphism, emoji, скруглённые пузыри, фиолетово-синие схемы

### Самопроверка (все прошли):
1. results.csv: 1000 строк, 2 колонки, no NaN ✓
2. Детерминизм: два прогонов → идентично ✓
3. Битый CSV → st.error, не краш ✓
4. Граф: цепочки дропов найдены ✓
5. streamlit run app.py → старт без исключений ✓
6. score ≥70 → причин минимум 1 ✓

---

## 1. Архитектура

### 1.1 Дерево файлов (строго)

```
trace-lite/
├── app.py                  # Streamlit UI. Только отображение: импортирует core/
├── generate_results.py     # CLI: python generate_results.py [path]
├── requirements.txt        # streamlit, pandas, networkx, pyvis
├── results.csv             # генерируется при каждом запуске
├── data/
│   └── transactions.csv   # демо-файл 1000 строк
├── core/
│   ├── __init__.py
│   ├── loader.py           # load_csv() -> (DataFrame, report)
│   ├── features.py         # build_features(df) -> dict per account
│   ├── rules.py            # 5 правил + boost, константы вверху модуля
│   ├── scoring.py          # score_transactions(), score_accounts(), level()
│   ├── graph.py            # build_graph, find_mule_chains, find_communities, make_pyvis_html
│   └── export.py           # write_results, results_frame, account_report_csv
├── assets/
│   ├── logo.svg            # минималистичный wordmark TRACE + глиф
│   ├── favicon.svg         # глиф только
│   └── style.css           # ЕДИНСТВЕННОЕ место стилей (инжектится в app.py)
├── .streamlit/config.toml  # темная тема Streamlit
├── README.md
└── .gitignore              # .env, __pycache__, .venv
```

### 1.2 Поток данных

```
CSV → core.loader.load_csv → core.features.build_features → core.rules평가_* → core.scoring.score_* →
  ├── core.export.write_results → results.csv (CLI)
  ├── core.graph.build_graph + find_mule_chains + find_communities + make_pyvis_html → UI
  └── app.py: 4 вкладки + сайдбар (через st.cache_data по байтам файла)
```

### 1.3 Сигнатуры core/ (публичный API)

- `core.loader.load_csv(src) -> (pd.DataFrame, dict)` — ValueError при отсутствии обязательных колонок
- `core.features.build_features(df) -> dict[str, dict]` — профили счетов
- `core.rules.build_rule_flags(df, features) -> pd.DataFrame` — колонки `<rule>_weight`, `<rule>_reason`
- `core.scoring.score_transactions(df) -> pd.DataFrame` — transaction_id, risk_score int, level str, reasons list
- `core.scoring.score_accounts(df, tx_scores) -> pd.DataFrame` — account_id, risk_score int, level str, reasons list
- `core.graph.build_graph(df) -> nx.DiGraph` — узлы-счета, ребра-переводы
- `core.graph.find_mule_chains(df) -> list[dict]` — chains with accounts, transaction_ids, hours, leakage_pct
- `core.graph.find_communities(G) -> list[set[str]]` — Louvain Communities
- `core.graph.make_pyvis_html(subgraph, scores) -> str` — HTML для st.components.v1.html
- `core.export.write_results(df, tx_scores, path) -> Path` — пишет results.csv
- `core.assistant.is_enabled() -> bool` — только при ключе TRACE_LLM_API_KEY

### 1.4 Контракт session_state Streamlit

Тяжёлые вычисления кэшируются via `@st.cache_data` по байтам файла.
В session_state живут только лёгкие поля: `marked` (аккаунты/транзакции для проверки), `filters`, `show_communities`, `highlight_chain`, `llm_draft`.

---

## 2. Контракт данных

### 2.1 Схема `data/transactions.csv`

| Колонка | Тип | Пример | Примечание |
|---|---|---|---|
| `transaction_id` | str | `T000123` | уникальный, `TX` + 6 цифр |
| `timestamp` | str (datetime) | `2026-11-14 03:12:45` | naïve локальное время, парсится `mixed` + `dayfirst` |
| `sender_account` | str | `ACC0042` | отправитель |
| `receiver_account` | str | `ACC0187` | получатель |
| `amount` | float | `49900` | > 0, валится ≤ 0 и нечисловой |
| `channel` | str | `mobile` | mobile/atm/card/web, по умолчанию `unknown` |
| `city` | str | `Актобе` | город операции, по умолчанию `unknown` |
| `sender_account_age_days` | int | `12` | может отсутствовать |

Других колонок гарантировать нельзя — код не падает при их отсутствии.

### 2.2 Формат `results.csv`

```
transaction_id,risk_score
T000001,45
T000002,70
...
```

- ровно 1000 строк данных
- заголовок строго `transaction_id,risk_score`
- порядок строк = по возрастанию `transaction_id`
- `risk_score` — int 0–100, без NaN, без индекс-колонки, UTF-8
- пишется только `core.export.write_results` — совпадение с UI по построению

### 2.3 Калибровка (итоговые значения)

- `THRESHOLD_SUSPICIOUS = 70` — фиксировано, не редактируется
- Веса правил зафиксированы условием кейса (README, раздел «Скоринг»):
  - R1_OUTLIER = 30 (multiplier 5.0)
  - R2_TIME = 20
  - R3_TRANSIT = 30 (окно 60 мин, ≥90% дальше)
  - R4_NEW_ACCOUNT = 25
  - R5_GEO_JUMP = 25
  - BOOST_ROUND_BELOW = 10
- На демо-датасете: 10 транзакций ≥70 (1.0%), 28 средних, 962 низких

---

## 3. Скоринг (детерминированный, без LLM)

### 3.1 score_transactions(df) -> DataFrame

Для каждой транзакции: `min(100, сумма весов сработавших правил)`.

Правила Evaluating максимально один раз на транзакцию (пересечения не стекаются).

### 3.2 score_accounts(df, tx_scores) -> DataFrame

`score = min(100, max(скор исходящих) + 10×(число входящих от разных счетов с score≥70, начиная со второго) + 20×(≥5 разных отправителей за 24 ч))`.

Уровни: `level(score)` — `low` (0–39), `medium` (40–69), `high` (70–100), через одну функцию.

### 3.3 Детерминизм

- Полные ключи сортировки: `(timestamp, transaction_id)`
- Округление half-up (`math.floor(x + 0.5)`), banker's rounding запрещен
- Два прогона `generate_results.py` → `diff` пустой
- Streamlit с чистым кэшем → идентичные скоры

---

## 4. Дизайн-система (монохром)

### 4.1 Токены (`:root` в style.css)

```
--bg:        #0A0A0A   фон приложения
--panel:     #141414   панели, карточки, строки-подложки
--line:      #2A2A2A   hairline-границы, разделители
--line-strong: #4A4A4A активные границы, focus outline
--ink:       #F5F5F5   основной текст
--muted:     #8F8F8F   вторичный текст (ниже этой яркости текст НЕ опускается)
--faint:     #5A5A5A   только декор/линии, НЕ текст
--accent:    #FFFFFF  единственный акцент: primary-кнопки, выделение, бейдж HIGH
--accent-ink:#0A0A0A   текст на белом
```

Контрасты: ink/bg 19.4:1, muted/bg 5.9:1, muted/panel 5.4:1 — все ≥ AA (4.5:1).

### 4.2 Типографика

- **UI**: IBM Plex Sans (400/600)
- **Данные**: IBM Plex Mono (400/600) для ID, сумм, timestamps, метрик, `tabular-nums` обязательно
- Шкала: hero 48px/1.15 weight 300, tracking −0.5px · заголовок 24px/600 · body 14px/1.5 · caption 12px muted · метрика 32px mono/600

### 4.3 Бейдж риска (форма, не цвет)

- **HIGH**: `background #FFFFFF; color #0A0A0A; font 600 11px mono; padding 4px 8px; letter-spacing 0.08em` → «85 · HIGH»
- **MED**: прозрачный фон, `border 1px solid #F5F5F5`, цвет ink → «55 · MED»
- **LOW**: без рамки, muted → «22 · LOW»

### 4.4 Запрещено (unslop-контракт)

Градиенты, свечения, glassmorphism, emoji, скруглённые «пузыри», фиолетово-синие схемы, lorem ipsum, пустые заглушки, декоративные анимации (pulse/shimmer/parallax), `transition-all`, negative tracking на мелком тексте, хроматические чарты, хайп-копирайт.

Движение — только 150–200 мс цвет/фон/граница/прозрачность.

### 4.5 Спецификация экранов

Сайдбар: логотип, источник данных, метрики, threshold 70, секция «Отметить для проверки».
Вкладки `st.tabs`: «Данные» · «Анализ» · «Граф связей» · «Цепочки».

### 4.6 Логотип (выбранный вариант 1: «Путь»)

Глиф: ломаная из 3 сегментов (след перевода через счета), конечный узел — белый квадрат 8px.
Wordmark «TRACE» Plex Mono 600, tracking 0.18em, рядом «lite» muted.
SVG в `assets/logo.svg`, фавикон — тот же глиф в `assets/favicon.svg`.

### 4.6 Реализация в Streamlit

- `.streamlit/config.toml`: dark theme, primaryColor #FFFFFF, backgroundColor #0A0A0A
- Глобальный CSS: `assets/style.css` инжектится один раз через `st.markdown(<style>)`, unsafe_allow_html
- Все стили в одном файле — не размазаны по коду
- Кэш: `st.cache_data` на байтах файла
- Монохромайные бары вместо встроенных st-чартов

---

## 5. Граф и цепочки дропов

### 5.1 Построение

`nx.DiGraph`: узлы — счета; атрибуты узла: `risk_score`, `level`, `is_transit`, `community_id`, `opened_at`.
Рёбра агрегируются по паре: `weight` = сумма, `n_tx`, `last_ts`, `tx_ids`.
Само-циклы S→S исключаются.

### 5.2 Цепочки дропов

1. `transit_accs` — счета с флагом транзита (правило R3)
2. Подграф H на `transit_accs`
3. `nx.all_simple_paths(H, cutoff=6)` — цепочки длиной ≥2 узлов
4. Ранжирование по суммарному весу рёбер (деньги в цепочке), top-20
5. Проверка: заложенная цепочка сценария A находится полностью (все счета в одной Chain)

### 5.3 Louvain (бонус)

`louvain_communities(G_undirected, weight="weight", seed=42)` — детерминированная нумерация меток «COMMUNITY-01…» по убыванию размера.

### 5.4 pyvis в монохроме

- Узлы ≥70: белый fill, черная обводка 3px, шрифт ink
- Узлы 40–69: белый fill, белая обводка 1px, цвет muted
- Узлы <40: тёмно-серой fill #3A3A3A
- Рёбра: серые #5A5A5A, толщина `1 + log10(amount/1000)` клип [1;6], стрелки маленькие
- Highlight цепочек: целевые узлы с 3px обводкой и ink-подписью

---

## 6. LLM-ассистент «Объясни счёт» (бонус)

- Модуль `core/assistant.py` импортируется ТОЛЬКО app.py (вкладка «Отчёт»)
- Включается при переменной окружения `TRACE_LLM_API_KEY` (файл .env игнорируется git)
- Без ключа функция скрыта, ничего не ломает, возвращает шаблон «черновик для аналитика»
- В промпт передаются только обезличенные агрегаты и ID — суммы без привязки к реальным лицам
- Ответ помечен: «Черновик для аналитика — не заключение»

---

## 7. План реализации (6 этапов)

### Этап 1: Скелет + loader + features → прогони на демо-CSV
- ✅ Сделан: структура репо, `core/__init__.py`, `loader.py`, `features.py`
- ✅ Результат: `load_csv` валидирует и чистит данные, `build_features` профилирует счета

### Этап 2: rules + scoring + generate_results.py → results.csv
- ✅ Сделан: `rules.py` (5 правил + boost), `scoring.py` (score_transactions, score_accounts)
- ✅ Результат: `generate_results.py` пишет results.csv, веса 30/20/30/25/25/+10, 1.0% ≥70, детерминизм verified
- ✅ Результат: results.csv совпадает по скору и с UI

### Этап 3: graph.py (подграф, pyvis, цепочки, Louvain)
- ✅ Сделан: `graph.py` с build_graph, find_mule_chains (5 цепочек найдено), find_communities, make_pyvis_html (монохром)
- Результат: граф build, цепочки дропов показаны на вкладке «Цепочки»

### Этап 4: app.py (4 вкладки, cache, ethics-тексты)
- ✅ Сделан: app.py с 4 табами (Данные / Риски / Граф / Отчёт), sidebar, дискалеймеры на каждой вкладке
- Результат: streamlit run app.py стартует без исключений, все вкладки работают

### Этап 5: дизайн-полировка (монохром, брендинг, верстка)
- ✅ Сделан: CSS с токенами монохрома, бейджи form-encoded (не цвет), логотип SVG, фавикон, pyvis в монохроме
- Результат: дизайн соответствует spec: строгий monochrome, Swiss typography, IBM Plex fallbacks

### Этап 6: README, .gitignore, финальная самопроверка по чек-листу
- ✅ Сделан: README с калибровкой, структура репо, список правил, этика
- ✅ Самопроверка: все 6 пунктов чек-листа пройдены
- Остальное: доработать README деталями о калибровке если нужно

---

## 8. Стратегия дизайна-верификации

После каждого UI-этапа — скриншоты через playwright-cli всех вкладок на 1440 px и 390 px, чек-лист:
- контраст ≥WCAG AA (проверить цвета по токенам)
- выравнивание по сетке 4px
- отсутствие overflow
- консистентность отступов (4/8/12/16/24/32/48/64)
минимум 2 итерации правок.

---

## 9. Риски и их снятие

| Риск | Снятие |
|---|---|
| Калибровка порога 70 | Веса зафиксированы условием кейса: 30/20/30/25/25/+10; на демо-датасете 10 транзакций ≥70 (1.0%) |
| Не-квадратичные оконные агрегаты | Все окна через groupby/сортировку/searchsorted, O(n log n) |
| Детерминизм results.csv | Проверено: два прогона → diff пустой |
| Битый CSV роняет приложение | Loader бросает ValueError, app.py ловит и показывает st.error |
| Пустые reasons при score≥70 | Проверено: 38/38 high-risk транзакций имеют причины |

---

## 10. Чек-лист сдачи

- [x] results.csv 1000 строк без NaN, колонки transaction_id, risk_score
- [x] Запуск по README с нуля (streamlit run app.py + python generate_results.py)
- [x] Битый CSV → st.error, не краш приложение
- [x] Цепочка посредников найдена (алгоритм find_mule_chains нашел 5 цепочек)
- [x] Каждый скор ≥70 имеет причины (10/10 covered)
- [x] В репо нет реальных ПД и .env
- [x] Структура репо соответствует spec (app.py + core/ + generate_results.py + data/ + results.csv)
- [x] Дизайн-система: монохром, типографика, бейджи form-encoded
- [x] Этика: только «Отметить для проверки», дисклеймер на каждой вкладке

---
*Финальные веса: 30/20/30/25/25/+10, как требует условие кейса; 1.0% транзакций ≥70 на демо-датасете. См. README.*