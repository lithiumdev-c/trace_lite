"""ЕДИНСТВЕННЫЙ источник скоров: импортируется и из app.py, и из generate_results.py.

Дублирования логики скоров не существует — результаты UI и results.csv
физически не могут разойтись. Скор — детерминированная функция данных:
никакого random/LLM/времени здесь нет.
"""

from __future__ import annotations

import pandas as pd

from core.features import build_features
from core.rules import RULE_NAMES, build_rule_flags

THRESHOLD_SUSPICIOUS = 70  # порог подозрительности по условию кейса (менять нельзя)


def level(score: int) -> str:
    """Единая функция уровней: 0–39 низкий, 40–69 средний, 70–100 высокий."""
    if score >= THRESHOLD_SUSPICIOUS:
        return "высокий"
    if score >= 40:
        return "средний"
    return "низкий"


def score_transactions(df: pd.DataFrame) -> pd.DataFrame:
    """Скор каждой транзакции: min(100, сумма весов сработавших правил).

    Возвращает DataFrame: transaction_id, score (int), level, reasons (list[str]),
    rules (list[str] — ключи сработавших правил), risk_score (алиас score для
    внешнего контракта results.csv). Сумма весов детерминирована и не зависит
    от порядка строк входного DataFrame.
    """
    required = ("transaction_id", "timestamp", "sender_account", "receiver_account", "amount")
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError("Для скоринга не хватает обязательных колонок: " + ", ".join(missing))

    # Защитная нормализация: скоринг не должен падать на «сыром» DataFrame
    # с битыми датами, нечисловыми суммами или отсутствующими опциональными
    # колонками (UI и CLI дополнительно проходят через core.loader.load_csv).
    work = df.copy()
    work["timestamp"] = pd.to_datetime(work["timestamp"], errors="coerce")
    work["amount"] = pd.to_numeric(work["amount"], errors="coerce")
    if "city" not in work.columns:
        work["city"] = "unknown"
    if "sender_account_age_days" not in work.columns:
        work["sender_account_age_days"] = float("nan")

    features = build_features(work)
    flags = build_rule_flags(work, features)

    total = flags[[f"{n}_weight" for n in RULE_NAMES]].sum(axis=1).clip(upper=100).astype(int)

    reasons: list[list[str]] = []
    rule_keys: list[list[str]] = []
    for i in flags.index:
        row_reasons = []
        row_rules = []
        for name in RULE_NAMES:
            text = flags.at[i, f"{name}_reason"]
            if text:
                row_reasons.append(f"{text} (+{int(flags.at[i, f'{name}_weight'])})")
                row_rules.append(name)
        reasons.append(row_reasons)
        rule_keys.append(row_rules)

    return pd.DataFrame(
        {
            "transaction_id": df["transaction_id"].to_numpy(),
            "score": total.to_numpy(),
            "level": total.map(level).to_numpy(),
            "reasons": reasons,
            "rules": rule_keys,
            "risk_score": total.to_numpy(),
        },
        index=df.index,
    )


def _burst_senders(df: pd.DataFrame, window_hours: int = 24, min_senders: int = 5) -> dict[str, tuple[int, pd.Timestamp, str]]:
    """Для каждого счёта: максимум разных отправителей за скользящие 24 ч.

    Возвращает {receiver: (N, ts_пика, пример_tid)} для N ≥ min_senders.
    Скользящее окно на отсортированных событиях — O(n), не квадратично.
    """
    incoming = df.loc[
        df["timestamp"].notna(),
        ["receiver_account", "sender_account", "transaction_id", "timestamp"],
    ].sort_values(["receiver_account", "timestamp", "transaction_id"], kind="stable")
    result: dict[str, tuple[int, pd.Timestamp, str]] = {}
    window = pd.Timedelta(hours=window_hours)
    for receiver, g in incoming.groupby("receiver_account", sort=False):
        ts = g["timestamp"].tolist()
        senders = g["sender_account"].tolist()
        tids = g["transaction_id"].tolist()
        counts: dict[str, int] = {}
        j = 0
        best_n, best_ts, best_tid = 0, None, ""
        for i, t in enumerate(ts):
            counts[senders[i]] = counts.get(senders[i], 0) + 1
            while t - ts[j] > window:
                c = counts[senders[j]] - 1
                if c:
                    counts[senders[j]] = c
                else:
                    del counts[senders[j]]
                j += 1
            if len(counts) > best_n:
                best_n, best_ts, best_tid = len(counts), t, tids[i]
        if best_n >= min_senders:
            result[receiver] = (best_n, best_ts, best_tid)
    return result


def score_accounts(df: pd.DataFrame, tx_scores: pd.DataFrame) -> pd.DataFrame:
    """Скор счёта = min(100, max(скор его исходящих) + 10×(подозрительные входящие
    от разных счетов, начиная со второго) + 20×(≥5 разных отправителей за 24 ч)).

    Причины — 1–3 строки со ссылками на конкретные transaction_id.
    """
    if df.empty or tx_scores.empty:
        return pd.DataFrame(columns=["account_id", "score", "level", "reasons"])

    work = df.copy()
    work["timestamp"] = pd.to_datetime(work["timestamp"], errors="coerce")
    ts_score = tx_scores.set_index("transaction_id")["score"]

    sent = work[["sender_account", "transaction_id"]].copy()
    sent["score"] = sent["transaction_id"].map(ts_score)
    sent = sent.sort_values(["score", "transaction_id"], ascending=[False, True], kind="stable")
    base = sent.groupby("sender_account")["score"].max()
    base_tid = sent.drop_duplicates("sender_account").set_index("sender_account")["transaction_id"]

    incoming = work[["receiver_account", "sender_account", "transaction_id"]].copy()
    incoming["score"] = incoming["transaction_id"].map(ts_score)
    sus = incoming[incoming["score"] >= THRESHOLD_SUSPICIOUS].sort_values("transaction_id", kind="stable")
    sus_k = sus.groupby("receiver_account")["sender_account"].nunique()
    sus_examples = sus.groupby("receiver_account").head(2)

    bursts = _burst_senders(work)

    accounts = sorted(set(work["sender_account"].dropna()) | set(work["receiver_account"].dropna()))
    rows = []
    for acc in accounts:
        b = int(base.get(acc, 0))
        k = int(sus_k.get(acc, 0))
        bonus_in = max(k - 1, 0) * 10
        burst = bursts.get(acc)
        bonus_burst = 20 if burst else 0
        score = min(100, b + bonus_in + bonus_burst)

        reasons: list[str] = []
        if b > 0:
            tid = base_tid.get(acc, "")
            why = tx_scores.loc[tx_scores["transaction_id"] == tid, "reasons"].iloc[0]
            reasons.append(f"{tid} (скор {b}): " + "; ".join(why))
        if k >= 2:
            ex = sus_examples.loc[sus_examples["receiver_account"] == acc]
            pairs = ", ".join(f"{r.transaction_id} от {r.sender_account}" for r in ex.itertuples())
            reasons.append(f"{k} входящих с высоким скором от разных счетов ({pairs})")
        if burst:
            n, peak, tid = burst
            reasons.append(f"{n} разных отправителей за 24 ч (пик {peak:%d.%m %H:%M}, например {tid})")
        reasons = reasons[:3]

        rows.append({"account_id": acc, "score": score, "level": level(score), "reasons": reasons})

    out = pd.DataFrame(rows)
    return out.sort_values(["score", "account_id"], ascending=[False, True], kind="stable").reset_index(drop=True)
