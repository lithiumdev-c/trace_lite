"""Optional AI Analyst Assistant for TRACE Lite.

This module is an analytical *support* layer. It is never imported by the
deterministic scoring, graph or export modules and it cannot change scores,
rules, transactions, `results.csv` or account decisions.

Design rules
------------
* OpenAI-compatible Chat Completions API, configured through environment
  variables, a local `.env` file (git-ignored) or Streamlit secrets.
* Only the Python standard library is used for HTTP (no extra dependency).
* Before a request the analytical context is anonymised and minimised:
  raw account and transaction identifiers become stable pseudonyms, cities,
  channels, exact timestamps and raw reason strings are excluded, money
  amounts are rounded, and the serialised context is size-limited.
* Every answer is wrapped with the visible label "Черновик для аналитика"
  and the mandatory analytical disclaimer.
* Missing configuration and provider/network errors return clear messages
  instead of raising into the UI.
"""

from __future__ import annotations

import json
import math
import os
import socket
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable
from urllib import error, request

ROOT = Path(__file__).resolve().parent.parent

# --- Public labels and limits -------------------------------------------------

DRAFT_LABEL = "Черновик для аналитика"
DRAFT_MARK = DRAFT_LABEL  # backward-compatible name
AI_DISCLAIMER = (
    "Ответ сформирован ИИ на основе предоставленных аналитических данных. "
    "Требует проверки аналитиком и не является доказательством противоправной "
    "деятельности."
)

ENV_KEY = "TRACE_LLM_API_KEY"
ENV_BASE_URL = "TRACE_LLM_BASE_URL"
ENV_MODEL = "TRACE_LLM_MODEL"
ENV_TIMEOUT = "TRACE_LLM_TIMEOUT"
ENV_REASONING_EFFORT = "TRACE_LLM_REASONING_EFFORT"

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_TIMEOUT_S = 30.0
MAX_CONTEXT_CHARS = 6000
MAX_QUESTION_CHARS = 1500
MAX_HISTORY_MESSAGES = 6
MAX_HISTORY_CHARS = 1500

MISSING_CONFIG_MESSAGE = (
    "ИИ-ассистент не настроен. Задайте ключ API в переменной окружения "
    f"{ENV_KEY} (или в .env / .streamlit/secrets.toml). Дополнительно можно "
    f"указать {ENV_BASE_URL}, {ENV_MODEL}, {ENV_TIMEOUT} и "
    f"{ENV_REASONING_EFFORT}. Детерминированный AML-анализ и скоринг полностью "
    "работают без ИИ."
)

#: Suggested questions shown in the assistant panel (the UI may append more).
SUGGESTED_QUESTIONS: tuple[str, ...] = (
    "Почему эта транзакция получила такой риск-скор?",
    "Что делает этот счёт подозрительным?",
    "Объясни цепочку переводов простыми словами.",
    "Куда в основном движутся деньги?",
    "Кратко опиши активность выбранного счёта.",
    "Что аналитику проверить в первую очередь?",
)

_SYSTEM_PROMPT = textwrap.dedent(
    """\
    Ты — ИИ-ассистент AML-аналитика в системе TRACE Lite. Ты помогаешь
    аналитику понять уже рассчитанные детерминированные результаты: риск-скоры,
    сработавшие правила, связи счетов и найденные цепочки переводов.

    Жёсткие границы:
    - Ты не пересчитываешь и не меняешь риск-скоры, правила и пороги.
    - Ты не выносишь вердикт о виновности, не называешь счета преступными и не
      предлагаешь автоматические блокировки. Любой вывод — повод для проверки.
    - Опирайся только на переданный обезличенный контекст. Если данных
      недостаточно, прямо скажи, чего не хватает для ответа.
    - Не пытайся восстановить скрытые персональные данные или реальные
      идентификаторы; используй только псевдонимы из контекста (например, A001,
      TX0001).
    - Отвечай по-русски, кратко и по делу: 2–5 предложений или короткий список.
      Объясняй термины простым языком, если аналитик спрашивает об их смысле.
    - В конце можешь коротко указать, что проверить далее, как гипотезу, а не
      как окончательное решение.
    """
)


@dataclass(frozen=True)
class AssistantResult:
    """Result of an assistant request. Errors are returned, never raised."""

    ok: bool
    text: str = ""
    error: str | None = None
    raw: str = ""


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _load_dotenv() -> None:
    """Minimal `.env` parser (KEY=VALUE) without third-party dependencies."""
    path = ROOT / ".env"
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return  # a broken .env must not break the application
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _read_secrets() -> dict[str, str]:
    """Read flat TRACE_LLM_* keys or an [llm] section from Streamlit secrets."""
    out: dict[str, str] = {}
    try:
        import streamlit as st  # imported lazily; module works without Streamlit runtime
        secrets = st.secrets
    except Exception:  # noqa: BLE001 — secrets may be absent or unreadable outside Streamlit
        return out
    try:
        # Flat keys (e.g. TRACE_LLM_API_KEY = "...")
        for key in (ENV_KEY, ENV_BASE_URL, ENV_MODEL, ENV_TIMEOUT, ENV_REASONING_EFFORT):
            try:
                value = secrets.get(key)
            except Exception:  # noqa: BLE001
                value = None
            if value is not None:
                out[key] = str(value)
        # Structured section [llm] with api_key / base_url / model / timeout / reasoning_effort
        for section_name in ("llm", "assistant"):
            try:
                section = secrets.get(section_name)
            except Exception:  # noqa: BLE001
                section = None
            if not section or not hasattr(section, "get"):
                continue
            mapping = {
                "api_key": ENV_KEY,
                "key": ENV_KEY,
                "base_url": ENV_BASE_URL,
                "model": ENV_MODEL,
                "timeout": ENV_TIMEOUT,
                "reasoning_effort": ENV_REASONING_EFFORT,
            }
            for alias, env_name in mapping.items():
                try:
                    value = section.get(alias)
                except Exception:  # noqa: BLE001
                    value = None
                if value is not None:
                    out[env_name] = str(value)
    except Exception:  # noqa: BLE001
        return out
    return out


def get_config() -> dict[str, Any]:
    """Resolve assistant configuration: env vars / .env take priority over secrets."""
    _load_dotenv()
    secrets = _read_secrets()

    def pick(name: str, default: str = "") -> str:
        value = os.environ.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
        sec = secrets.get(name)
        if sec is not None and str(sec).strip():
            return str(sec).strip()
        return default

    api_key = pick(ENV_KEY)
    base_url = pick(ENV_BASE_URL, DEFAULT_BASE_URL).rstrip("/")
    model = pick(ENV_MODEL, DEFAULT_MODEL)
    reasoning_effort = pick(ENV_REASONING_EFFORT)

    raw_timeout = pick(ENV_TIMEOUT, str(DEFAULT_TIMEOUT_S))
    try:
        timeout = float(raw_timeout)
        if not math.isfinite(timeout) or timeout <= 0:
            timeout = DEFAULT_TIMEOUT_S
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_S
    timeout = max(1.0, min(timeout, 300.0))

    return {
        "configured": bool(api_key),
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
        "timeout": timeout,
        "reasoning_effort": reasoning_effort,
    }


def is_enabled() -> bool:
    """Assistant is available only when an API key is configured."""
    return bool(get_config()["configured"])


def public_config() -> dict[str, Any]:
    """Configuration summary safe to show in the UI (never includes the key)."""
    cfg = get_config()
    return {
        "configured": cfg["configured"],
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "timeout": cfg["timeout"],
        "reasoning_effort": cfg["reasoning_effort"],
    }


# ---------------------------------------------------------------------------
# Privacy-safe context preparation
# ---------------------------------------------------------------------------


def _safe_str(value: Any) -> str:
    try:
        return str(value)
    except Exception:  # noqa: BLE001
        return ""


def _json_len(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def _approx_amount(value: Any) -> int:
    """Round amounts to an approximate value (never send exact transaction sums)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(number):
        return 0
    if number >= 100_000:
        step = 10_000
    elif number >= 10_000:
        step = 1_000
    else:
        step = 100
    return int(round(number / step) * step)


def _round_thousands(value: float) -> int:
    """Backward-compatible helper: round to thousands."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(number):
        return 0
    return int(round(number / 1000.0)) * 1000


def _rule_descriptors(keys: Iterable[str]) -> list[dict[str, Any]]:
    """Generic rule metadata only; never raw reason strings with cities/amounts/IDs."""
    from core.rules import RULE_META

    out = []
    seen: set[str] = set()
    for key in keys:
        if key in seen:
            continue
        seen.add(key)
        meta = RULE_META.get(key)
        if not meta:
            continue
        out.append({
            "key": key,
            "label": _safe_str(meta.get("label", key)),
            "weight": int(meta.get("weight", 0)),
            "definition": _safe_str(meta.get("description", "")),
        })
    return out


def _build_alias_maps(df) -> tuple[dict[str, str], dict[str, str]]:
    """Deterministic pseudonyms for every raw account and transaction identifier.

    The maps stay in memory for local redaction; they are never added to the
    context sent to the provider.
    """
    accounts: set[str] = set()
    tx_ids: set[str] = set()
    try:
        if "sender_account" in df.columns:
            accounts |= {str(x) for x in df["sender_account"].dropna().tolist()}
        if "receiver_account" in df.columns:
            accounts |= {str(x) for x in df["receiver_account"].dropna().tolist()}
        if "transaction_id" in df.columns:
            tx_ids |= {str(x) for x in df["transaction_id"].dropna().tolist()}
    except Exception:  # noqa: BLE001 — context builder is defensive
        pass
    acc_width = max(3, len(str(max(len(accounts), 1))))
    tx_width = max(4, len(str(max(len(tx_ids), 1))))
    acc_map = {acc: f"A{i:0{acc_width}d}" for i, acc in enumerate(sorted(accounts), start=1)}
    tx_map = {tid: f"TX{i:0{tx_width}d}" for i, tid in enumerate(sorted(tx_ids), start=1)}
    return acc_map, tx_map


def _redact_text(text: Any, redactions: dict[str, str] | None) -> str:
    value = _safe_str(text)
    if not redactions:
        return value
    # Replace longest identifiers first so one ID cannot partially corrupt another.
    for raw in sorted(redactions, key=len, reverse=True):
        if raw and raw in value:
            value = value.replace(raw, redactions[raw])
    return value


def _prune_context(ctx: dict[str, Any], max_chars: int) -> dict[str, Any]:
    """Drop optional detail blocks until the serialised context fits the limit."""
    if _json_len(ctx) <= max_chars:
        return ctx

    def drop(path: tuple[str, ...]) -> bool:
        node: Any = ctx
        for key in path[:-1]:
            if not isinstance(node, dict) or key not in node:
                return False
            node = node[key]
        if isinstance(node, dict) and path[-1] in node:
            node.pop(path[-1], None)
            return True
        return False

    optional_paths = (
        ("selected_chain", "steps"),
        ("selected_chain", "account_flow"),
        ("selected_account", "top_counterparties"),
        ("selected_transaction", "rule_descriptors"),
        ("selected_account", "rule_counts"),
        ("dataset", "top_high_risk_accounts"),
        ("dataset", "rule_frequencies"),
        ("selected_chain",),
        ("selected_account",),
        ("selected_transaction", "pair_context"),
        ("selected_transaction",),
    )
    for path in optional_paths:
        if _json_len(ctx) <= max_chars:
            break
        drop(path)

    # Hard guarantee: reduce the dataset summary if even the minimal context is large.
    if _json_len(ctx) > max_chars and isinstance(ctx.get("dataset"), dict):
        ds = ctx["dataset"]
        for key in ("top_high_risk_accounts", "rule_frequencies", "period_days"):
            if _json_len(ctx) <= max_chars:
                break
            ds.pop(key, None)
    return ctx


def prepare_context_bundle(
    df,
    tx_scores,
    acc_scores,
    chains: list[dict] | None = None,
    *,
    tx_id: str | None = None,
    account_id: str | None = None,
    chain_id: str | None = None,
    chain_details: dict[str, dict] | None = None,
    max_chars: int = MAX_CONTEXT_CHARS,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Build the anonymised, minimised analytical context and local redaction map.

    Returns ``(context, redactions)``. ``context`` contains pseudonyms only and
    is safe to serialise into a provider request; ``redactions`` maps raw
    identifiers to those pseudonyms and stays local (used to sanitise questions
    and conversation history).
    """
    import pandas as pd

    from core.scoring import THRESHOLD_SUSPICIOUS

    if df is None or getattr(df, "empty", True):
        return {"note": "Данные не загружены."}, {}

    acc_alias, tx_alias = _build_alias_maps(df)
    redactions: dict[str, str] = {**acc_alias, **tx_alias}

    def acc_a(raw: Any) -> str:
        return acc_alias.get(_safe_str(raw), "A?")

    def tx_a(raw: Any) -> str:
        return tx_alias.get(_safe_str(raw), "TX?")

    # Index helpers ---------------------------------------------------------
    tx_meta: dict[str, dict[str, Any]] = {}
    for row in tx_scores.itertuples(index=False):
        tid = _safe_str(getattr(row, "transaction_id", ""))
        rules = getattr(row, "rules", [])
        if not isinstance(rules, (list, tuple)):
            rules = []
        tx_meta[tid] = {
            "score": int(getattr(row, "score", 0) or 0),
            "level": _safe_str(getattr(row, "level", "")),
            "rules": [str(r) for r in rules],
        }

    acc_meta: dict[str, dict[str, Any]] = {}
    for row in acc_scores.itertuples(index=False):
        aid = _safe_str(getattr(row, "account_id", ""))
        acc_meta[aid] = {
            "score": int(getattr(row, "score", 0) or 0),
            "level": _safe_str(getattr(row, "level", "")),
        }

    df_idx = df.set_index("transaction_id") if "transaction_id" in df.columns else df

    # Dataset overview ------------------------------------------------------
    n_tx = int(len(df))
    n_acc = int(len(acc_scores)) if acc_scores is not None else 0
    scores = [int(v) for v in tx_scores.get("score", pd.Series(dtype=int)).tolist()]
    n_high = sum(1 for s in scores if s >= THRESHOLD_SUSPICIOUS)
    n_mid = sum(1 for s in scores if 40 <= s < THRESHOLD_SUSPICIOUS)
    n_low = sum(1 for s in scores if s < 40)
    n_acc_high = sum(1 for m in acc_meta.values() if m["score"] >= THRESHOLD_SUSPICIOUS)

    period_days = None
    try:
        ts = pd.to_datetime(df["timestamp"], errors="coerce").dropna()
        if not ts.empty:
            period_days = int((ts.max() - ts.min()).days) + 1
    except Exception:  # noqa: BLE001
        period_days = None

    rule_freq: dict[str, int] = {}
    for meta in tx_meta.values():
        for rule in meta["rules"]:
            rule_freq[rule] = rule_freq.get(rule, 0) + 1

    top_accounts = []
    if acc_scores is not None and not acc_scores.empty:
        for row in acc_scores.head(6).itertuples(index=False):
            aid = _safe_str(getattr(row, "account_id", ""))
            meta = acc_meta.get(aid, {"score": 0, "level": ""})
            if meta["score"] <= 0 and top_accounts:
                break
            top_accounts.append({
                "account": acc_a(aid),
                "score": meta["score"],
                "level": meta["level"],
            })

    dataset: dict[str, Any] = {
        "transactions": n_tx,
        "accounts": n_acc,
        "period_days": period_days,
        "volume_approx_kzt": _approx_amount(float(df["amount"].sum()) if "amount" in df.columns else 0),
        "risk_distribution_transactions": {"high": n_high, "medium": n_mid, "low": n_low},
        "high_risk_threshold": int(THRESHOLD_SUSPICIOUS),
        "high_risk_accounts": n_acc_high,
        "chains_found": len(chains or []),
        "rule_frequencies": dict(sorted(rule_freq.items(), key=lambda kv: (-kv[1], kv[0]))),
        "top_high_risk_accounts": top_accounts,
    }
    ctx: dict[str, Any] = {
        "note": (
            "Обезличенный аналитический контекст: псевдонимы счетов и транзакций, "
            "приблизительные суммы, баллы и классы правил. Персональные данные, "
            "города, каналы и точные даты не передаются."
        ),
        "dataset": dataset,
    }

    # Selected transaction --------------------------------------------------
    if tx_id and _safe_str(tx_id) in set(tx_meta):
        tid = _safe_str(tx_id)
        meta = tx_meta[tid]
        row = df_idx.loc[tid] if tid in getattr(df_idx.index, "values", []) else None
        if row is not None:
            # A duplicated index is impossible after validation, but be defensive.
            if isinstance(row, pd.DataFrame):
                row = row.iloc[0]
            sender = _safe_str(row.get("sender_account", ""))
            receiver = _safe_str(row.get("receiver_account", ""))
            pair = df[(df["sender_account"] == sender) & (df["receiver_account"] == receiver)]
            pair_meta = []
            for _, r in pair.head(8).iterrows():
                pmeta = tx_meta.get(_safe_str(r.get("transaction_id", "")))
                if pmeta:
                    pair_meta.append({
                        "tx": tx_a(r.get("transaction_id", "")),
                        "score": pmeta["score"],
                        "amount_approx_kzt": _approx_amount(r.get("amount", 0)),
                    })
            ctx["selected_transaction"] = {
                "tx": tx_a(tid),
                "score": meta["score"],
                "level": meta["level"],
                "amount_approx_kzt": _approx_amount(row.get("amount", 0)),
                "sender": acc_a(sender),
                "receiver": acc_a(receiver),
                "sender_score": acc_meta.get(sender, {}).get("score"),
                "receiver_score": acc_meta.get(receiver, {}).get("score"),
                "pair_tx_count": int(len(pair)),
                "pair_recent_or_top": pair_meta,
                "triggered_rules": _rule_descriptors(meta["rules"]),
            }

    # Selected account ------------------------------------------------------
    if account_id and _safe_str(account_id) in acc_meta:
        aid = _safe_str(account_id)
        meta = acc_meta[aid]
        out_df = df[df["sender_account"] == aid]
        in_df = df[df["receiver_account"] == aid]
        out_count, in_count = int(len(out_df)), int(len(in_df))

        try:
            ts_series = pd.to_datetime(
                df.loc[(df["sender_account"] == aid) | (df["receiver_account"] == aid), "timestamp"],
                errors="coerce",
            ).dropna()
            active_days = int((ts_series.max() - ts_series.min()).days) + 1 if not ts_series.empty else None
            night_out = 0
            if out_count and "timestamp" in out_df.columns:
                night_out = int((pd.to_datetime(out_df["timestamp"], errors="coerce").dt.hour < 5).sum())
            night_share = round(night_out / out_count, 2) if out_count else 0.0
        except Exception:  # noqa: BLE001
            active_days, night_share = None, 0.0

        # Counterparties (anonymised, aggregated) ---------------------------
        counterparties: dict[str, dict[str, Any]] = {}
        for _, r in out_df.iterrows():
            key = _safe_str(r["receiver_account"])
            rec = counterparties.setdefault(key, {
                "account": acc_a(key), "direction": "outgoing",
                "tx_count": 0, "amount_sum": 0.0, "max_score": 0,
            })
            rec["tx_count"] += 1
            rec["amount_sum"] += float(r.get("amount", 0) or 0)
            pm = tx_meta.get(_safe_str(r.get("transaction_id", "")), {})
            rec["max_score"] = max(rec["max_score"], int(pm.get("score", 0)))
        for _, r in in_df.iterrows():
            key = _safe_str(r["sender_account"])
            rec = counterparties.setdefault(key, {
                "account": acc_a(key), "direction": "incoming",
                "tx_count": 0, "amount_sum": 0.0, "max_score": 0,
            })
            # If the same counterparty appears in both directions keep both rows.
            if rec["direction"] != "incoming":
                rec = counterparties.setdefault(f"in:{key}", {
                    "account": acc_a(key), "direction": "incoming",
                    "tx_count": 0, "amount_sum": 0.0, "max_score": 0,
                })
            rec["tx_count"] += 1
            rec["amount_sum"] += float(r.get("amount", 0) or 0)
            pm = tx_meta.get(_safe_str(r.get("transaction_id", "")), {})
            rec["max_score"] = max(rec["max_score"], int(pm.get("score", 0)))
        top_cp = sorted(
            counterparties.values(),
            key=lambda x: (-float(x["amount_sum"]), str(x["account"])),
        )[:5]
        for item in top_cp:
            item["amount_approx_kzt"] = _approx_amount(item.pop("amount_sum"))

        # Rule classes on the account's own transactions --------------------
        acc_tx_ids = set(out_df.get("transaction_id", pd.Series(dtype=str)).tolist()) | set(
            in_df.get("transaction_id", pd.Series(dtype=str)).tolist()
        )
        acc_rule_counts: dict[str, int] = {}
        max_out_score = 0
        for tid_raw in acc_tx_ids:
            pm = tx_meta.get(_safe_str(tid_raw), {})
            for rule in pm.get("rules", []):
                acc_rule_counts[rule] = acc_rule_counts.get(rule, 0) + 1
        if out_count:
            out_ids = set(out_df.get("transaction_id", pd.Series(dtype=str)).tolist())
            max_out_score = max(
                (tx_meta.get(_safe_str(t), {}).get("score", 0) for t in out_ids), default=0
            )

        # High-risk incoming from distinct senders --------------------------
        high_senders: set[str] = set()
        for _, r in in_df.iterrows():
            pm = tx_meta.get(_safe_str(r.get("transaction_id", "")), {})
            if int(pm.get("score", 0)) >= THRESHOLD_SUSPICIOUS:
                high_senders.add(_safe_str(r.get("sender_account", "")))

        age_val = None
        if out_count and "sender_account_age_days" in out_df.columns:
            vals = pd.to_numeric(out_df["sender_account_age_days"], errors="coerce").dropna()
            if not vals.empty:
                age_val = int(vals.max())

        ctx["selected_account"] = {
            "account": acc_a(aid),
            "score": meta["score"],
            "level": meta["level"],
            "outgoing_count": out_count,
            "incoming_count": in_count,
            "unique_senders": int(in_df["sender_account"].nunique()) if in_count else 0,
            "unique_receivers": int(out_df["receiver_account"].nunique()) if out_count else 0,
            "night_outgoing_share": night_share,
            "age_days": age_val,
            "active_days": active_days,
            "outgoing_approx_kzt": _approx_amount(float(out_df["amount"].sum()) if out_count else 0),
            "incoming_approx_kzt": _approx_amount(float(in_df["amount"].sum()) if in_count else 0),
            "chains_joined": sum(1 for c in (chains or []) if aid in c.get("accounts", [])),
            "max_outgoing_tx_score": int(max_out_score),
            "incoming_high_risk_senders": len(high_senders),
            "account_rule_counts": dict(sorted(acc_rule_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
            "top_counterparties": top_cp,
        }

    # Selected chain --------------------------------------------------------
    if chain_id and chains:
        chain = next((c for c in chains if c.get("chain_id") == chain_id), None)
        if chain is not None:
            details = (chain_details or {}).get(chain_id, {})
            accounts = list(chain.get("accounts", []))
            tx_ids = list(chain.get("transaction_ids", []))
            steps_out = []
            raw_steps = details.get("steps") or []
            if raw_steps:
                for step in raw_steps[:12]:
                    steps_out.append({
                        "step": int(step.get("index", len(steps_out) + 1)),
                        "tx": tx_a(step.get("transaction_id", "")),
                        "from": acc_a(step.get("sender", "")),
                        "to": acc_a(step.get("receiver", "")),
                        "amount_approx_kzt": _approx_amount(step.get("amount", 0)),
                        "gap_min": step.get("gap_min"),
                        "pct_prev": step.get("pct_prev"),
                        "score": int(step.get("score", 0)),
                        "level": _safe_str(step.get("level", "")),
                        "rules": _rule_descriptors(step.get("rules", []) or []),
                    })
            chain_scores = [tx_meta.get(t, {}).get("score", 0) for t in tx_ids]
            ctx["selected_chain"] = {
                "chain": _safe_str(chain_id),
                "accounts": [acc_a(a) for a in accounts],
                "account_flow": f"{' -> '.join(acc_a(a) for a in accounts)}",
                "intermediaries": int(chain.get("intermediaries", max(len(accounts) - 2, 0))),
                "transfers": len(tx_ids),
                "entry_amount_approx_kzt": _approx_amount(chain.get("amount", 0)),
                "total_transferred_approx_kzt": _approx_amount(chain.get("total_transferred", 0)),
                "duration_hours": chain.get("hours"),
                "leakage_pct": chain.get("leakage_pct"),
                "max_tx_score": int(max(chain_scores) if chain_scores else details.get("max_score", 0)),
                "steps": steps_out,
            }

    ctx = _prune_context(ctx, max_chars=max(500, int(max_chars)))
    return ctx, redactions


def prepare_context(
    df,
    tx_scores,
    acc_scores,
    chains: list[dict] | None = None,
    *,
    tx_id: str | None = None,
    account_id: str | None = None,
    chain_id: str | None = None,
    chain_details: dict[str, dict] | None = None,
    max_chars: int = MAX_CONTEXT_CHARS,
) -> dict[str, Any]:
    """Return only the anonymised, size-limited context dictionary."""
    ctx, _ = prepare_context_bundle(
        df, tx_scores, acc_scores, chains,
        tx_id=tx_id, account_id=account_id, chain_id=chain_id,
        chain_details=chain_details, max_chars=max_chars,
    )
    return ctx


# ---------------------------------------------------------------------------
# Prompt wrapping and provider request
# ---------------------------------------------------------------------------


def wrap_draft(text: str) -> str:
    """Attach the mandatory draft label and disclaimer to any AI answer."""
    body = _safe_str(text).strip()
    return f"{DRAFT_LABEL}\n\n{body}\n\n{AI_DISCLAIMER}"


def _clean_history(history: list[dict[str, Any]] | None, redactions: dict[str, str] | None) -> list[dict[str, str]]:
    if not history:
        return []
    cleaned: list[dict[str, str]] = []
    for item in history[-MAX_HISTORY_MESSAGES:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        if role not in ("user", "assistant"):
            continue
        content = _redact_text(item.get("content", ""), redactions).strip()
        if not content:
            continue
        if len(content) > MAX_HISTORY_CHARS:
            content = content[:MAX_HISTORY_CHARS].rstrip() + "…"
        cleaned.append({"role": role, "content": content})
    return cleaned


def _provider_error_message(code: int, body: str) -> str:
    detail = ""
    try:
        parsed = json.loads(body)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict):
                detail = _safe_str(err.get("message", ""))
            elif isinstance(err, str):
                detail = err
        elif isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
            err = parsed[0].get("error")
            if isinstance(err, dict):
                detail = _safe_str(err.get("message", ""))
    except Exception:  # noqa: BLE001
        detail = ""
    detail = " ".join(detail.split())[:220]

    if code in (401, 403):
        base = f"ИИ-провайдер отклонил ключ API (HTTP {code}). Проверьте {ENV_KEY} и права доступа."
    elif code == 404:
        base = (
            f"Модель или endpoint не найдены (HTTP 404). Проверьте {ENV_BASE_URL} и {ENV_MODEL}."
        )
    elif code == 429:
        base = "ИИ-провайдер ограничил частоту запросов (HTTP 429). Повторите попытку позже."
    elif code >= 500:
        base = f"ИИ-провайдер временно недоступен (HTTP {code}). Повторите попытку позже."
    else:
        base = f"Ошибка ИИ-провайдера (HTTP {code})."
    if detail and code not in (401, 403):
        base += f" Детали: {detail}"
    return base


def _post_chat(payload: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """Perform the HTTP request. Kept as a separate function for mock tests."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    url = f"{config['base_url'].rstrip('/')}/chat/completions"
    req = request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {config['api_key']}",
        },
    )
    with request.urlopen(req, timeout=float(config["timeout"])) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("unexpected response shape")
    return parsed


def _extract_content(parsed: dict[str, Any]) -> str:
    choices = parsed.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("missing choices")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        raise ValueError("missing message")
    content = message.get("content")
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif isinstance(part, str):
                parts.append(part)
        content = "\n".join(parts)
    if not isinstance(content, str):
        raise ValueError("missing content")
    return content.strip()


def ask(
    question: str,
    context: dict[str, Any] | None = None,
    history: list[dict[str, Any]] | None = None,
    redactions: dict[str, str] | None = None,
) -> AssistantResult:
    """Ask the configured provider a question about the anonymised context.

    Never raises for configuration, network or provider failures; returns
    ``AssistantResult(ok=False, error=...)`` with a clear Russian message.
    The returned answer always includes the draft label and disclaimer.
    """
    cfg = get_config()
    if not cfg["configured"]:
        return AssistantResult(ok=False, error=MISSING_CONFIG_MESSAGE)

    q = _redact_text(question or "", redactions).strip()
    if not q:
        return AssistantResult(ok=False, error="Введите вопрос для ИИ-ассистента.")
    if len(q) > MAX_QUESTION_CHARS:
        q = q[:MAX_QUESTION_CHARS].rstrip() + "…"

    # Re-serialise via JSON round-trip to detach references and guarantee size.
    safe_context = json.loads(json.dumps(context or {}, ensure_ascii=False, default=str))
    context_json = json.dumps(safe_context, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(context_json) > MAX_CONTEXT_CHARS:
        safe_context = _prune_context(safe_context, MAX_CONTEXT_CHARS)
        context_json = json.dumps(safe_context, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    messages: list[dict[str, str]] = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {
            "role": "system",
            "content": "Обезличенный аналитический контекст (JSON):\n" + context_json,
        },
    ]
    messages.extend(_clean_history(history, redactions))
    messages.append({"role": "user", "content": q})

    payload: dict[str, Any] = {
        "model": cfg["model"],
        "messages": messages,
    }
    if cfg["reasoning_effort"]:
        payload["reasoning_effort"] = cfg["reasoning_effort"]

    try:
        parsed = _post_chat(payload, cfg)
        text = _extract_content(parsed)
    except error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            body = ""
        return AssistantResult(ok=False, error=_provider_error_message(int(exc.code), body))
    except (TimeoutError, socket.timeout):
        return AssistantResult(
            ok=False,
            error=(
                f"ИИ-провайдер не ответил за {cfg['timeout']:g} с. "
                f"Увеличьте {ENV_TIMEOUT} или повторите попытку."
            ),
        )
    except error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).lower():
            return AssistantResult(
                ok=False,
                error=(
                    f"ИИ-провайдер не ответил за {cfg['timeout']:g} с. "
                    f"Увеличьте {ENV_TIMEOUT} или повторите попытку."
                ),
            )
        return AssistantResult(
            ok=False,
            error=(
                "Не удалось подключиться к ИИ-провайдеру. Проверьте "
                f"{ENV_BASE_URL} и сетевой доступ."
            ),
        )
    except json.JSONDecodeError:
        return AssistantResult(
            ok=False,
            error=(
                "ИИ-провайдер вернул ответ не в формате JSON. Проверьте, что "
                f"{ENV_BASE_URL} указывает на OpenAI-совместимый API."
            ),
        )
    except (KeyError, IndexError, TypeError, ValueError):
        return AssistantResult(
            ok=False,
            error=(
                "ИИ-провайдер вернул неожиданный ответ. Проверьте, что "
                f"{ENV_BASE_URL} указывает на OpenAI-совместимый API и модель {cfg['model']} доступна."
            ),
        )
    except Exception as exc:  # noqa: BLE001 — optional feature must never crash the UI
        return AssistantResult(
            ok=False,
            error=f"Не удалось получить ответ ИИ-провайдера ({type(exc).__name__}).",
        )

    if not text:
        return AssistantResult(
            ok=False,
            error="ИИ-провайдер вернул пустой ответ. Повторите запрос или проверьте модель.",
        )
    return AssistantResult(ok=True, text=wrap_draft(text), raw=text)


# ---------------------------------------------------------------------------
# Backward-compatible single-account helper
# ---------------------------------------------------------------------------


def make_aggregates(account_id: str, score: int, level_name: str,
                    reasons: list[str], profile: dict, n_chains: int) -> dict:
    """Anonymised account aggregates for the legacy single-account explanation."""
    out_count = int(profile.get("out_count", 0))
    return {
        # Raw identifiers are deliberately not included: the provider sees only A1.
        "account": "A1",
        "score": int(score),
        "level": level_name,
        "rule_classes": [str(r) for r in reasons],
        "out_count": out_count,
        "in_count": int(profile.get("in_count", 0)),
        "unique_senders": int(profile.get("unique_senders", 0)),
        "unique_receivers": int(profile.get("unique_receivers", 0)),
        "night_share": round(int(profile.get("night_out_count", 0)) / out_count, 2) if out_count else 0.0,
        "age_days": profile.get("age_days"),
        "active_days": 1 + int((profile["last_ts"] - profile["first_ts"]).days)
        if profile.get("first_ts") is not None and profile.get("last_ts") is not None else None,
        "out_sum_approx_kzt": _approx_amount(profile.get("out_sum", 0.0)),
        "in_sum_approx_kzt": _approx_amount(profile.get("in_sum", 0.0)),
        "mule_chains_joined": int(n_chains),
    }


def explain_account(aggregates: dict) -> str:
    """Backward-compatible draft explanation for a single account's aggregates."""
    # Ensure the helper is not accidentally passed raw identifiers.
    safe = dict(aggregates or {})
    for key in ("account_id", "account_number", "sender_account", "receiver_account"):
        safe.pop(key, None)
    question = (
        "Объясни, что в поведении счёта настораживает и что аналитику проверить "
        "в первую очередь. Ответь по-русски, 3–5 предложениями."
    )
    result = ask(question, {"selected_account": safe})
    if result.ok:
        return result.text
    return f"{DRAFT_LABEL}\n\n{result.error}\n\n{AI_DISCLAIMER}"
