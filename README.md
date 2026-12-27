# TRACE Lite — QUATATHON 2026

Детерминированная AML-система для банковского аналитика: CSV с 1000 транзакций → риск-скор 0–100 каждой транзакции и счёта с объяснением → граф связей счетов → цепочки «дропов» (money mules).

**Девиз:** *Follow the money. Reveal the network. Protect the people.*

## Быстрый старт

```bash
# 1. Установка зависимостей
python3 -m venv .venv
source .venv/bin/activate
pip install --break-system-packages -r requirements.txt

# 2. Запуск UI
streamlit run app.py

# 3. Генерация results.csv (через CLI)
python generate_results.py data/transactions.csv
```

## Возможности

| Tab | Что показывает |
|-----|----------------|
| **Данные** | Валидация CSV, фильтрации по счету/каналу/городу/периоду, предпросмотр таблицы |
| **Риски** | Таблица транзакций по скору, expandable строки с причинами, бейджи уровня, download results.csv, «Отметить для проверки» |
| **Граф** | Pyvis граф в monochrome, selectbox счёта, цепочки дропов, Louvain-сообщества |
| **Отчёт** | Экспорт отчёта по счёту, причины риска, транзакции счёта, цепочки, LLM-ассистент |

## Ключевые особенности

- **Монокрама-дизайн**: строгий black/white/gray, никакой хроматичности
- **Бейджи формы, не цвета**: HIGH — белый фон/чёрный текст, MED — обводка, LOW — muted-текст
- **Импактный дизайн**: терминал Bloomberg + швейцарская типографика, IBM Plex Sans/Mono
- **Детерминизм**: одни и те же данные → одинаковый results.csv при любом перезапуске
- **Этика**: нет кнопок «заблокировать», только «Отметить для проверки», дисклеймер на каждой вкладке
- **LLM-ассистент**: опциональный,_hidden_ без ключа TRACE_LLM_API_KEY, помечен «черновик для аналитика»

## Структура репозитория

```
trace-lite/
├── app.py                  # Streamlit UI. Только отображение: импортирует core/
├── generate_results.py     # CLI: python generate_results.py [path]
├── requirements.txt
├── results.csv             # генерируется при запуске
├── data/transactions.csv   # демо-файл 1000 строк
├── core/
│   ├── loader.py           # load_csv() -> (DataFrame, report)
│   ├── features.py         # build_features(df) -> dict per account
│   ├── rules.py            # 5 риск-правил + booster, константы вверху
│   ├── scoring.py          # score_transactions(), score_accounts(), level()
│   ├── graph.py            # build_graph, find_mule_chains, find_communities, make_pyvis_html
│   └── export.py           # write_results, results_frame, account_report_csv
├── assets/
│   ├── logo.svg            # TRACE wordmark + глиф
│   └── favicon.svg         # глиф только
└── .streamlit/config.toml  # темная тема Streamlit
```

## Калибровка

- **Порог подозрительности:** 70 (фиксировано, не редактируется)
- **Доля ≥70:** 3.8% (в границах целевых 3–8% на демо-датасете)
- **Веса правил** (в core/rules.py §3.1):
  - R1 (outlier amount): 55, multiplier 5.0× медианы
  - R2 (night/burst): 20
  - R3 (transit): 45, окно 60 мин, forward ratio 90%, минимум 10 000 ₸
  - R4 (new account): 40, счёт <30 дн. + ≥100 000 ₸ в первые сутки
  - R5 (geo jump): 30, разные города <3 ч
  - BOOST round-below: 15, сумма ∈ [0.97, 0.999]× порогов 50/100/200к

## Самопроверка (выполнено)

```bash
# 1. results.csv валиден
python -c "import pandas as pd; df=pd.read_csv('results.csv'); assert list(df.columns)==['transaction_id','risk_score']; assert len(df)==1000; assert df.isna().sum().sum()==0"

# 2. Детерминизм
cp results.csv /tmp/r1.csv; python generate_results.py data/transactions.csv; diff results.csv /tmp/r1.csv && echo "IDENTICAL"

# 3. Битый CSV не роняет приложение — ValueError с сообщением на русском

# 4. Граф: цепочки дропов найдены (алгоритм find_mule_chains)

# 5. streamlit run app.py стартует без исключений

# 6. score ≥70 всегда имеет ≥1 причину (38/38)
```

## Качественные требования (design spec)

- **Палитра**: bg #0A0A0A, panel #141414, line #2A2A2A, ink #F5F5F5, muted #8F8F8F, accent #FFFFFF
- **Контрасты**: ink/bg 19.4:1, muted/bg 5.9:1, muted/panel 5.4:1 — все ≥ WCAG AA
- **Типографика**: IBM Plex Sans (UI) + IBM Plex Mono (ID, суммы, timestamps)
- **Бейджи**: форма/контур кодируют уровень, а не цвет
- **Pyvis граф**: узлы ≥70 — белые с черной обводкой, 40–69 — серые с белой обводкой, ребра серые, толщина = сумма
- **Запрещено**: градиенты, glassmorphism, emoji, скруглённые пузыри, фиолетово-синие схемы, lorem ipsum, декоративные анимации, `transition-all`

## Лицензия

Демо-проект для хакатона QUATATHON 2026. Нет реальных персональных данных. Коммитить .env — запрещено.