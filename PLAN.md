# TRACE Lite — Architecture and Design Notes

**QUATATHON 2026 · Follow the money. Reveal the network. Protect the people.**

This document describes the product architecture, deterministic scoring contract and design system. User-facing setup and usage are documented in `README.md`.

## 1. Product architecture

```text
CSV bytes
  └─ core.loader.load_csv()          validation, normalisation, report
      └─ core.scoring.score_transactions()   deterministic 0–100 transaction scores
          ├─ core.scoring.score_accounts()   deterministic account scores
          ├─ core.graph.build_graph()        directed account network
          └─ core.graph.find_mule_chains()   candidate intermediary chains
              ├─ core.export.write_results() → results.csv (CLI)
              └─ app.py (Streamlit)          Data / Analysis / Graph / Chains
                  ├─ charts.py               Plotly visuals
                  ├─ components.py           shared UI primitives
                  └─ core.assistant.py       optional AI explanations (isolated)
```

Business logic stays in `core/`. `app.py` handles rendering and session state; `generate_results.py` is the CLI wrapper around the same scoring engine. Heavy work is cached by uploaded-file bytes. The AI assistant reads prepared results and never participates in scoring.

### Public interfaces

- `core.loader.load_csv(src) -> (DataFrame, report)`
- `core.features.build_features(df) -> dict[account, profile]`
- `core.rules.build_rule_flags(df, features) -> DataFrame`
- `core.scoring.score_transactions(df) -> DataFrame(transaction_id, score, level, reasons, rules, risk_score)`
- `core.scoring.score_accounts(df, tx_scores) -> DataFrame(account_id, score, level, reasons)`
- `core.graph.build_graph(df, tx_scores=None) -> nx.DiGraph`
- `core.graph.build_period_graph(...)`, `neighbors_subgraph(...)`, `chain_subgraph(...)`
- `core.graph.find_mule_chains(df) -> list[dict]`, `enrich_chains(...)`
- `core.graph.find_communities(G) -> list[set[str]]`
- `core.export.write_results(df, tx_scores, path) -> Path`
- `core.export.results_csv_bytes(df, tx_scores) -> bytes`
- `core.export.account_report_csv(...) -> bytes`
- `core.assistant.get_config()`, `is_enabled()`, `prepare_context(...)`, `ask(...)`

## 2. Data contract

### Input columns

| Column | Type | Notes |
|---|---|---|
| `transaction_id` | string | unique identifier |
| `timestamp` | datetime/string | local naive time; ISO and `DD.MM.YYYY` supported |
| `sender_account` | string | sender identifier |
| `receiver_account` | string | receiver identifier |
| `amount` | float | greater than zero |
| `channel` | string | optional; default `unknown` |
| `city` | string | optional; default `unknown` |
| `sender_account_age_days` | number | optional; unknown if missing/invalid |

The loader accepts UTF-8 (with or without BOM), UTF-16 with BOM and delimiters `, ; \t |`. Invalid rows are excluded with a report; duplicate transaction IDs keep the first row. Self-transfers are excluded.

### Export contract

`results.csv` has the header `transaction_id,risk_score`, one row per valid transaction, ascending `transaction_id`, integer scores 0–100, no NaN and no index.

## 3. Deterministic scoring contract

- Transaction score: `min(100, sum of triggered rule weights)`.
- Rules: outlier 30, time 20, transit 30, new account 25, geographic jump 25, round-below amplifier +10.
- Thresholds and windows: 5× median; 00:00–05:00 or 4 transfers in 10 minutes; 60-minute transit with 90% forwarded; age below 30 days with 100,000 KZT sent in first day; different known cities within 3 hours; amounts at 97–99.9% of 50k/100k/200k.
- Levels: low 0–39, medium 40–69, high 70–100. Suspicion threshold: 70.
- Account score: `min(100, max outgoing score + 10 × (high-risk incoming senders after the first) + 20 × (≥5 distinct senders in 24 hours))`.
- Deterministic ordering uses `(timestamp, transaction_id)`; window calculations use sorting and `searchsorted`.

## 4. Graph and chains

- Edges aggregate transfers between an ordered account pair with total amount, transaction count, period and transaction IDs.
- Subgraphs support depth 1 or 2, period and amount filters, risk-level filtering and a `GRAPH_MAX_NODES` readability cap. Truncation is recorded on the subgraph.
- Chains require at least 3 transfers, each within 60 minutes of the previous one, with amounts at 70–105% of the previous transfer. Candidates are ranked and enriched with step timelines.
- Louvain communities are deterministic (`seed=42`) and reported as analytical context.
- The graph is rendered in monochrome via Plotly, with pyvis available as a compact render.

## 5. Optional AI Analyst Assistant

`core/assistant.py` is isolated from scoring and export. Configuration resolves from Streamlit Secrets (`.streamlit/secrets.toml` locally, App settings → Secrets on Streamlit Cloud):

`TRACE_LLM_API_KEY`, `TRACE_LLM_BASE_URL`, `TRACE_LLM_MODEL`, `TRACE_LLM_TIMEOUT`, `TRACE_LLM_REASONING_EFFORT`.

The provider interface is OpenAI-compatible Chat Completions, implemented with `urllib` only. Context preparation replaces raw account/transaction IDs with deterministic pseudonyms, redacts identifiers from questions and history, removes cities/channels/exact timestamps/raw reason strings, rounds amounts, caps list sizes and limits total serialised context length. The UI renders answers with the label "Черновик для аналитика" and the mandatory disclaimer. Missing configuration and provider errors return clear messages; no exception reaches the UI.

## 6. Design system

- Monochrome tokens in `assets/style.css`: background `#0A0A0A`, panel `#141414`, border `#2A2A2A`, primary text `#F5F5F5`, secondary `#8F8F8F`, accent `#FFFFFF`.
- IBM Plex Sans for interface text and IBM Plex Mono with tabular numbers for data.
- Risk levels are encoded by form and density (filled, outlined, muted badges), not colour.
- No gradients, glows, glassmorphism, emoji, rounded chat bubbles or decorative distraction.
- Content max width 1280 px; spacing on a 4 px grid; transitions limited to short colour/border changes.
- The winter layer adds a two-layer CSS snowfall (64 SVG flakes behind content plus 16 sparse foreground flakes, three shapes, varied size/speed/opacity/drift/sway, compositor-only transforms, `pointer-events: none`, fewer flakes on mobile, disabled under `prefers-reduced-motion: reduce`), a compact sidebar signature and a restrained cool palette. It is toggleable in the sidebar; no holiday banners or festive ornaments are shown.
- All styles live in `assets/style.css`; Streamlit theme settings live in `.streamlit/config.toml`.

## 7. Session state and safety boundaries

Session state stores only lightweight UI state: review marks, filters, selected transaction/account/chain, AI chat messages, assistant context selector values and the winter toggle. Uploaded file bytes are the cache key for the analysis pipeline.

TRACE Lite does not block accounts, accuse individuals or produce final AML decisions. Marking an item for review is a personal analyst checklist stored in the current session. AI outputs are drafts for analyst review and never modify deterministic results.
