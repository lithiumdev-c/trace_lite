"""Экспорт: results.csv (контракт кейса) и CSV-отчёт по счёту."""

from __future__ import annotations

import io
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
RESULTS_PATH = ROOT / "results.csv"


def results_frame(df: pd.DataFrame, tx_scores: pd.DataFrame) -> pd.DataFrame:
    """Ровно 2 колонки: transaction_id, risk_score (int), порядок — по ID.

    Контракт results.csv: заголовок ``transaction_id,risk_score``, строки
    отсортированы по возрастанию ``transaction_id``, скор — целое 0–100.
    """
    score_by_id = tx_scores.set_index("transaction_id")["score"]
    frame = pd.DataFrame(
        {
            "transaction_id": df["transaction_id"].astype(str),
            "risk_score": df["transaction_id"].map(score_by_id).astype(int),
        }
    )
    return frame.sort_values("transaction_id", kind="stable").reset_index(drop=True)


def write_results(df: pd.DataFrame, tx_scores: pd.DataFrame, path: Path | str | None = None) -> Path:
    """Пишет results.csv в корень репозитория. Возвращает путь."""
    frame = results_frame(df, tx_scores)
    path = Path(path) if path is not None else RESULTS_PATH
    frame.to_csv(path, index=False)
    return path


def results_csv_bytes(df: pd.DataFrame, tx_scores: pd.DataFrame) -> bytes:
    """Тот же results.csv, но байтами — для st.download_button."""
    return results_frame(df, tx_scores).to_csv(index=False).encode("utf-8")


def account_report_csv(
    df: pd.DataFrame,
    tx_scores: pd.DataFrame,
    acc_scores: pd.DataFrame,
    chains: list[dict] | None,
    account_id: str,
) -> bytes:
    """CSV-отчёт по счёту: скор счёта, причины, его транзакции с скорами,
    участие в цепочках посредников. Кодировка utf-8-sig (открывается в Excel)."""
    score_row = acc_scores.loc[acc_scores["account_id"] == account_id]
    score = int(score_row["score"].iloc[0]) if len(score_row) else 0
    lvl = score_row["level"].iloc[0] if len(score_row) else "низкий"

    tx_scores_idx = tx_scores.set_index("transaction_id")
    df_idx = df.set_index("transaction_id")

    rows: list[tuple[str, str, str, str]] = [("СЧЁТ", account_id, f"{score} ({lvl})", "")]
    for i, reason in enumerate(score_row["reasons"].iloc[0] if len(score_row) else [], start=1):
        rows.append(("ПРИЧИНА", str(i), "", reason))

    mask = (df["sender_account"] == account_id) | (df["receiver_account"] == account_id)
    acc_tx = df.loc[mask].sort_values("timestamp")
    for tid in acc_tx["transaction_id"]:
        s = int(tx_scores_idx.at[tid, "score"])
        lv = tx_scores_idx.at[tid, "level"]
        detail = "; ".join(tx_scores_idx.at[tid, "reasons"]) or "причин нет"
        role = "отправка" if df_idx.at[tid, "sender_account"] == account_id else "получение"
        rows.append(("ТРАНЗАКЦИЯ", tid, f"{s} ({lv})", f"{role}: {detail}"))

    if chains:
        for n, chain in enumerate(chains, start=1):
            if account_id in chain["accounts"]:
                rows.append(("ЦЕПОЧКА", f"#{n}", "", " → ".join(chain["accounts"])))

    buf = io.StringIO()
    frame = pd.DataFrame(rows, columns=["section", "item", "score", "detail"])
    frame.to_csv(buf, index=False)
    return buf.getvalue().encode("utf-8-sig")
