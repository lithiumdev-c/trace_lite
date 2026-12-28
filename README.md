# TRACE Lite

**Follow the money. Reveal the network. Protect the people.**

TRACE Lite is an explainable Anti-Money Laundering (AML) investigation workspace for bank analysts. It turns a CSV of transactions into deterministic, explainable 0–100 risk scores, an interactive account network, candidate money-mule chains and ready-to-export results.

The deterministic scoring engine is the foundation of the product. An optional AI Analyst Assistant can help interpret the results in plain language, but it never changes scores, rules, transactions or decisions.

> A risk score is a prioritisation signal, not proof of wrongdoing. TRACE Lite does not block accounts or accuse individuals; the analyst makes the final decision.

---

## Product purpose

TRACE Lite is designed for the first pass of an AML investigation: understanding which transactions deserve attention, why they were flagged, how accounts are connected and where money may be moving through intermediaries. Every score can be traced back to a small set of transparent rules with human-readable explanations.

## Main capabilities

- CSV validation with clear reports for malformed rows, duplicates and encoding issues.
- Deterministic transaction and account risk scoring with human-readable reasons.
- Investigation workspace with risk distribution, rule breakdown, transaction filters and account profiles.
- Account network graph with period, amount, risk-level and depth controls.
- Candidate money-mule chain detection with chronological step-by-step timelines.
- CSV exports: transaction scores (`results.csv`) and per-account investigation reports.
- Session-scoped review list ("mark for review") that never blocks an account.
- Optional, privacy-safe AI Analyst Assistant with a session chat and anonymised analytical context.
- Restrained winter/New Year visual layer that can be switched off in the sidebar.

## Deterministic AML scoring

Scoring is deterministic and independent of any AI provider. Each transaction score is `min(100, sum of triggered rule weights)`, where every rule triggers at most once per transaction.

| Rule | Condition | Weight |
|---|---|---:|
| Large amount | `amount >= 5 ×` sender's median outgoing transfer (median requires at least 3 outgoing transfers) | 30 |
| Night or burst | Transfer between 00:00–05:00 **or** at least the 4th sender transfer within 10 minutes | 20 |
| Transit of funds | Receiver receives funds and forwards at least 90% within 60 minutes | 30 |
| New account | Account age below 30 days and at least 100,000 KZT sent during its first active day | 25 |
| Geographic jump | Two account operations in different known cities less than 3 hours apart; the later operation is flagged | 25 |
| Round-below amplifier | Amount within 97–99.9% of a round threshold of 50,000 / 100,000 / 200,000 KZT | +10 |

Risk levels: **low** 0–39, **medium** 40–69, **high** 70–100. The attention threshold is **70**.

Account score:

`min(100, max(outgoing transaction score) + 10 × (high-risk incoming senders beyond the first) + 20 × (five or more distinct senders within 24 hours))`

Implementation notes:

- Sliding windows use sorting with `searchsorted` and prefix sums, avoiding quadratic aggregation.
- Deterministic ordering uses full `(timestamp, transaction_id)` keys; results do not depend on input row order.
- The UI and the CLI both call the same `core.scoring.score_transactions` function, so their scores cannot diverge.
- The text loader normalises dates, amounts, encodings and delimiters before scoring.

On the bundled synthetic demo dataset (`data/transactions.csv`, 1,000 transactions, 205 accounts, November 2026): 10 high-risk transactions (1.0%), 28 medium-risk, 962 low-risk, 11 high-risk accounts and 5 candidate chains.

## Explainable risk assessment

Every triggered rule produces a reason with concrete numbers, and the transaction detail view shows the rule label, explanation and score contribution. Account profiles show which outgoing transaction and incoming high-risk transfers determined the account score. The graph and chain views explain relationships and patterns in plain language next to the underlying data.

## Account network visualization

The **Account graph** tab builds a focused network around a selected account:

- depth 1 or 2 with a readability cap for dense graphs;
- period, minimum amount and neighbour risk-level filters;
- click a node to make it the new centre; click an edge to inspect transfers between a pair;
- suspicious connections and high-risk nodes are visually distinguished in monochrome;
- a counterparty table provides a compact alternative for dense networks;
- chains can be highlighted in the graph and opened directly from the chain view.

The primary graph is rendered with Plotly; a compact pyvis render is also available in `core/graph.py`.

## Money-mule chain detection

The chain detector looks for sequences of at least 3 transfers where each next transfer occurs within 60 minutes after the previous one and amounts remain within 70–105% of the previous transfer. Up to 20 candidates are ranked by entry volume, with greedy continuation selection.

Each candidate includes the account route, transaction IDs, duration, leakage percentage, maximum score, a plain-language explanation and a chronological step timeline with delays and score contributions. Chains are analytical signals for review, never proof of illegal activity.

## AI Analyst Assistant

The assistant is an optional explanatory layer below the main tabs. It helps analysts:

- explain why a transaction received its risk score;
- summarise suspicious transaction patterns;
- explain relationships between accounts;
- interpret candidate money-flow chains;
- summarise an account's activity;
- answer questions about the currently selected transaction, account or chain;
- prepare preliminary investigation drafts;
- explain analytical terms in plain language.

The panel supports a session-scoped chat history, suggested questions, clear input/send action, loading state only during an active request, clear error messages and a clear-conversation action. Selection defaults follow the transaction, account and chain currently selected in the workspace, and can be changed in the panel.

The integration uses an **OpenAI-compatible** Chat Completions API with configurable base URL, API key, model, timeout and optional reasoning effort. It is provider-independent and uses only the Python standard library for HTTP.

Every AI answer is visibly labeled:

**Черновик для аналитика**

and includes the disclaimer:

*Ответ сформирован ИИ на основе предоставленных аналитических данных. Требует проверки аналитиком и не является доказательством противоправной деятельности.*

If no API key is configured, the assistant shows a clear setup message and the rest of TRACE Lite works normally. Provider, authentication, rate-limit, timeout and malformed-response errors are reported without breaking the application.

## Privacy and responsible AI principles

The AI assistant operates outside the deterministic scoring pipeline. It cannot change risk scores, trigger or suppress rules, modify transaction records, mark accounts guilty, block accounts or make final AML decisions.

Context is prepared locally before any request:

- raw account and transaction identifiers are replaced with deterministic pseudonyms;
- identifiers typed into a question or chat history are redacted using the same local mapping;
- cities, channels, exact timestamps and raw reason strings are excluded;
- money amounts are rounded and only aggregated/capped details are sent;
- the context is size-limited and never includes an entire CSV file;
- API keys and secrets are never sent to the AI provider or included in responses.

Conversation state lives only in the Streamlit session and is cleared when a different dataset is loaded. The assistant is not a mandatory service and adds no required paid dependency.

## Technology stack

- Python 3.10+
- Streamlit (interface)
- Plotly (charts and interactive graph)
- pandas, NumPy (data processing and sliding windows)
- NetworkX (graph, chains, Louvain communities)
- pyvis (optional compact network render)
- Standard-library `urllib` for the AI provider request

No FastAPI, Docker, database or separate frontend framework is required.

## Installation

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Configuration

TRACE Lite works with no AI configuration. To enable the AI Analyst Assistant, provide an OpenAI-compatible endpoint using environment variables, a local `.env` file (git-ignored) or Streamlit secrets in `.streamlit/secrets.toml` (also git-ignored).

| Variable | Required | Description | Default |
|---|---|---|---|
| `TRACE_LLM_API_KEY` | for AI | API key for the OpenAI-compatible provider | — |
| `TRACE_LLM_BASE_URL` | no | Base URL of the OpenAI-compatible API (without `/chat/completions`) | `https://api.openai.com/v1` |
| `TRACE_LLM_MODEL` | no | Model name supported by the provider | `gpt-4o-mini` |
| `TRACE_LLM_TIMEOUT` | no | Request timeout in seconds (1–300) | `30` |
| `TRACE_LLM_REASONING_EFFORT` | no | Optional provider-specific reasoning effort; leave empty if unsupported | — |

Example `.env` (placeholders only, never commit real credentials):

```dotenv
TRACE_LLM_API_KEY=your-api-key
TRACE_LLM_BASE_URL=https://provider.example/v1
TRACE_LLM_MODEL=your-model-name
TRACE_LLM_TIMEOUT=30
TRACE_LLM_REASONING_EFFORT=
```

`.env.example` is included as a template. Streamlit secrets can use flat keys or a structured section:

```toml
[llm]
api_key = "your-api-key"
base_url = "https://provider.example/v1"
model = "your-model-name"
timeout = 30
```

Environment variables take precedence over Streamlit secrets. Never commit `.env` or `.streamlit/secrets.toml`.

## Application startup

```bash
streamlit run app.py
```

Then open `http://localhost:8501`. The demo dataset loads automatically; upload your own CSV on the **Данные (Data)** tab. A different dataset can be scored from the CLI with the same engine:

```bash
python generate_results.py data/transactions.csv
```

## CSV input format

Required columns:

`transaction_id, timestamp, sender_account, receiver_account, amount`

Optional columns:

`channel, city, sender_account_age_days`

The loader accepts UTF-8 (with or without BOM), UTF-16 with BOM, delimiters `, ; \t |`, amounts with spaces/commas/currency symbols, and ISO or `DD.MM.YYYY` dates. Missing optional columns are filled with `unknown` / empty values.

Validation reports:

- empty files or header-only files;
- missing required columns;
- non-UTF-8 or binary files;
- rows with invalid dates, non-numeric/non-positive amounts, empty accounts or self-transfers (excluded with counts and examples);
- duplicate `transaction_id` values (the first row is kept);
- invalid account age values (age becomes unknown; the row is kept).

The application never invents or "fixes" financial records.

## Export functionality

- **`results.csv`** from the sidebar or CLI has the exact header `transaction_id,risk_score`, sorted ascending by `transaction_id`, integer scores 0–100, no NaN and no index. Both UI and CLI use the same scoring function.
- **Account report CSV** from an account profile contains the account score and reasons, all of its transactions and chain participation details.

The repository's `results.csv` matches the bundled demo dataset and is deterministic across repeated runs.

## Limitations and analytical disclaimer

- The bundled dataset is synthetic. Scoring rules, chains and graph insights are heuristic prioritisation signals, not legally conclusive findings.
- The AI Assistant is optional and requires a configured external provider; response quality depends on the selected provider/model and should always be reviewed by an analyst.
- Account search in profile fields applies on Enter, following standard Streamlit text-input behaviour.
- Depth-2 graphs on very dense datasets are capped for readability; the counterparty table is provided for dense cases.
- Seasonal decorations are subtle by default, can be disabled in the sidebar, and animation is disabled when the operating system requests reduced motion.

## QUATATHON 2026

TRACE Lite is a QUATATHON 2026 project. It uses only synthetic demonstration data, contains no real personal data and is intended as an analytical decision-support prototype. Do not commit secrets or real customer data to the repository.

## Repository structure

```text
trace_lite/
├── app.py                  # Streamlit UI and workspace orchestration
├── charts.py               # Plotly charts and interactive graph
├── components.py           # Reusable UI primitives and seasonal accents
├── generate_results.py     # CLI scoring entry point
├── requirements.txt
├── results.csv             # Demo results: transaction_id,risk_score
├── data/transactions.csv   # Synthetic demo dataset
├── core/
│   ├── loader.py           # CSV validation and normalisation
│   ├── features.py         # Account profiles
│   ├── rules.py            # Five rules, amplifier, weights and thresholds
│   ├── scoring.py          # Deterministic transaction/account scoring
│   ├── graph.py            # Graph, subgraphs, chains, communities, pyvis
│   ├── export.py           # CSV exports
│   └── assistant.py        # Optional AI Analyst Assistant
├── assets/
│   ├── style.css           # Single centralised stylesheet
│   ├── logo.svg            # TRACE wordmark
│   └── favicon.svg
├── static/fonts/           # Local IBM Plex woff2 fonts
├── tests/                  # Unit and mock-provider integration tests
├── .streamlit/config.toml  # Dark theme and upload settings
├── .env.example            # Environment template without credentials
├── README.md
└── PLAN.md                 # Architecture and design notes
```

## Tests

```bash
# Core and assistant tests (no external network; AI provider is mocked locally)
.venv/bin/python -m unittest discover -s tests -v

# Deterministic CLI output
python generate_results.py data/transactions.csv
```

Real-provider checks can be run locally with valid credentials in `.env`; they are separate from the mock-provider test suite.
