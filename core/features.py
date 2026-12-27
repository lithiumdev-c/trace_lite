"""Агрегаты по счетам из одного DataFrame (векторно, без квадратичных обходов).

build_features(df) -> {account_id: {...}} — профиль каждого счёта для правил
и объяснений. Все агрегаты считаются pandas-группировками.
"""

from __future__ import annotations

import pandas as pd

NIGHT_MAX_HOUR = 5  # ночь = 00:00–05:00 (часы [0..4])


def build_features(df: pd.DataFrame) -> dict[str, dict]:
    """Профиль счёта: объёмы, медианы, ночные операции, возраст, окно активности.

    Ключи профиля:
      out_count, out_sum            — исходящие переводы (счёт как отправитель)
      median_out, std_out           — медиана/std исходящих; None, если исходящих < 3
      in_count, in_sum              — входящие (счёт как получатель)
      unique_senders, unique_receivers
      night_out_count               — исходящие в 00:00–05:00
      age_days                      — max sender_account_age_days по строкам отправителя
      first_ts, last_ts             — первая/последняя активность (вход + выход)
      first_out_ts, first_day_out_sum — первые сутки исходящей активности и сумма за них
    """
    if df.empty:
        return {}

    tx_ts = df["timestamp"]
    is_night = tx_ts.dt.hour < NIGHT_MAX_HOUR

    out = df.groupby("sender_account", sort=True).agg(
        out_count=("amount", "size"),
        out_sum=("amount", "sum"),
        median_out=("amount", "median"),
        std_out=("amount", "std"),
        unique_receivers=("receiver_account", "nunique"),
        first_out_ts=("timestamp", "min"),
        last_out_ts=("timestamp", "max"),
    )
    # Возраст счёта есть только в колонке sender_account_age_days; если её нет,
    # он считается неизвестным (раньше сюда ошибочно подставлялось число строк).
    if "sender_account_age_days" in df.columns:
        out["age_days"] = df.groupby("sender_account", sort=True)["sender_account_age_days"].max()
    else:
        out["age_days"] = float("nan")
    night_by_sender = is_night.groupby(df["sender_account"]).sum()
    out["night_out_count"] = night_by_sender

    inc = df.groupby("receiver_account", sort=True).agg(
        in_count=("amount", "size"),
        in_sum=("amount", "sum"),
        unique_senders=("sender_account", "nunique"),
        first_in_ts=("timestamp", "min"),
        last_in_ts=("timestamp", "max"),
    )

    # Сумма исходящих за первые сутки активности счёта (для правила 4).
    first_out = out["first_out_ts"]
    window_end = first_out + pd.Timedelta(hours=24)
    early_mask = df["timestamp"] <= df["sender_account"].map(window_end)
    early_mask &= df["timestamp"] >= df["sender_account"].map(first_out)
    first_day_out_sum = (
        df.loc[early_mask].groupby("sender_account")["amount"].sum().rename("first_day_out_sum")
    )
    out = out.join(first_day_out_sum)
    out["first_day_out_sum"] = out["first_day_out_sum"].fillna(0.0)

    all_accounts = sorted(set(out.index) | set(inc.index))
    out_d = out.to_dict("index")
    inc_d = inc.to_dict("index")

    features: dict[str, dict] = {}
    for acc in all_accounts:
        o = out_d.get(acc, {})
        i = inc_d.get(acc, {})
        out_count = int(o.get("out_count", 0))
        enough_history = out_count >= 3
        ts_candidates = [x for x in (o.get("first_out_ts"), i.get("first_in_ts")) if pd.notna(x)]
        end_candidates = [x for x in (o.get("last_out_ts"), i.get("last_in_ts")) if pd.notna(x)]
        features[acc] = {
            "out_count": out_count,
            "out_sum": float(o.get("out_sum", 0.0)),
            "median_out": float(o["median_out"]) if enough_history and pd.notna(o.get("median_out")) else None,
            "std_out": float(o["std_out"]) if enough_history and pd.notna(o.get("std_out")) else None,
            "in_count": int(i.get("in_count", 0)),
            "in_sum": float(i.get("in_sum", 0.0)),
            "unique_senders": int(i.get("unique_senders", 0)),
            "unique_receivers": int(o.get("unique_receivers", 0)),
            "night_out_count": int(o.get("night_out_count", 0)),
            "age_days": int(o["age_days"]) if pd.notna(o.get("age_days")) else None,
            "first_ts": min(ts_candidates) if ts_candidates else pd.NaT,
            "last_ts": max(end_candidates) if end_candidates else pd.NaT,
            "first_out_ts": o.get("first_out_ts"),
            "first_day_out_sum": float(o.get("first_day_out_sum", 0.0)),
        }
    return features
