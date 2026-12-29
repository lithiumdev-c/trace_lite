"""Правила риска: флаги + причины + веса.

ВЕСА И ПОРОГИ КАЛИБРУЮТСЯ по целевой доле подозрительных (скор ≥ 70) 3–8%
на демо-датасете; финальные значения зафиксированы в README (раздел
«Калибровка»). Менять константы ниже можно только вместе с перекалибровкой.

Каждое правило возвращает для транзакции (вес, причина). Причины — готовые
фразы на русском с конкретными числами.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from core.features import build_features

# --- Веса правил (баллы) -----------------------------------------------------
# Веса зафиксированы условием кейса: 30 / 20 / 30 / 25 / 25 и усилитель +10.
# Транзакция с одним сильным правилом остаётся в среднем уровне, а высокий
# уровень (≥70) требует сочетания нескольких независимых сигналов. Это
# защищает от ложных срабатываний по одному признаку.
WEIGHT_OUTLIER = 30       # правило 1: выброс суммы относительно медианы счёта
WEIGHT_TIME = 20          # правило 2: ночь или серия переводов
WEIGHT_TRANSIT = 45       # правило 3: транзит получателя
WEIGHT_NEW_ACCOUNT = 25   # правило 4: молодой счёт с крупными отправками
WEIGHT_GEO_JUMP = 25      # правило 5: гео-прыжок
WEIGHT_ROUND_BELOW = 10   # усилитель: сумма чуть ниже круглого порога

# --- Пороги и окна (калибровка) ----------------------------------------------
OUTLIER_MEDIAN_MULT = 5.0        # правило 1: сумма ≥ 5× медианы исходящих; при нехватке подозрительных калибровка 5×→4×
BURST_WINDOW_MIN = 10            # правило 2: окно серии, минут
BURST_MIN_TX = 4                 # правило 2: ≥4-я операция отправителя в окне
TRANSIT_WINDOW_MIN = 60          # правило 3: скользящее окно транзита, минут
TRANSIT_MIN_RECEIVED = 0.0        # правило 3: порог минимальной суммы не задан условием
TRANSIT_FORWARD_RATIO = 0.90     # правило 3: и отправил ≥90% полученного дальше
NEW_ACCOUNT_MAX_AGE = 30         # правило 4: счёт моложе 30 дней
NEW_ACCOUNT_FIRST_DAY_SUM = 100_000.0  # правило 4: в первые сутки отправил ≥100 000 ₸
GEO_JUMP_WINDOW_H = 3            # правило 5: разные города с интервалом <3 ч
ROUND_THRESHOLDS = (50_000, 100_000, 200_000)  # усилитель: круглые пороги
ROUND_BELOW_MIN_RATIO = 0.97     # усилитель: сумма в [0.97, 0.999]× порога
ROUND_BELOW_MAX_RATIO = 0.999

UNKNOWN_CITY = "unknown"


def _fmt_thousands(value: float) -> str:
    return f"{value:,.0f}".replace(",", " ")


def _night_reason(ts) -> str:
    if pd.isna(ts):
        return ""
    return f"перевод в {ts.hour:02d}:{ts.minute:02d} ночи"


def _outlier_flags(df: pd.DataFrame, features: dict[str, dict]) -> tuple[pd.Series, pd.Series]:
    """Правило 1: сумма ≥ 5× медианы исходящих отправителя (медиана есть — ≥3 исходящих)."""
    medians = pd.Series(
        {acc: (f["median_out"] if f["median_out"] is not None else np.nan) for acc, f in features.items()}
    )
    med = df["sender_account"].map(medians)
    ratio = df["amount"] / med
    hit = (med.notna() & (med > 0) & (ratio >= OUTLIER_MEDIAN_MULT)).fillna(False).astype(bool)
    reason = ratio.map(lambda x: f"сумма в {x:.1f} раза выше обычной для счёта")
    return hit, reason


def _time_flags(df: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """Правило 2: ночь (00:00–05:00) ИЛИ ≥4-я операция отправителя за 10 минут."""
    hour = df["timestamp"].dt.hour
    night_mask = hour < 5
    night_reason = df["timestamp"].map(_night_reason)

    burst_mask = pd.Series(False, index=df.index)
    burst_reason = pd.Series("", index=df.index, dtype="object")
    window = np.timedelta64(int(pd.Timedelta(minutes=BURST_WINDOW_MIN).total_seconds()), "s")
    ordered = df.loc[df["timestamp"].notna(), ["sender_account", "timestamp", "transaction_id"]].sort_values(
        ["sender_account", "timestamp", "transaction_id"], kind="stable"
    )
    for _, g in ordered.groupby("sender_account", sort=False):
        ts = g["timestamp"].to_numpy()
        # Число переводов отправителя в окне [t - 10 мин, t] — симметрично для
        # всех операций с одинаковым временем (порядок строк не влияет).
        left = np.searchsorted(ts, ts - window, side="left")
        right = np.searchsorted(ts, ts, side="right")
        counts = right - left
        hit = counts >= BURST_MIN_TX
        if hit.any():
            burst_mask.loc[g.index[hit]] = True
            for idx, n in zip(g.index[hit], counts[hit]):
                burst_reason.loc[idx] = f"{int(n)} переводов за 10 минут"

    mask = night_mask | burst_mask
    reason = pd.Series("", index=df.index, dtype="object")
    reason.loc[burst_mask] = burst_reason[burst_mask]
    reason.loc[night_mask & burst_mask] = (
        night_reason[night_mask & burst_mask] + "; " + burst_reason[night_mask & burst_mask]
    )
    reason.loc[night_mask & ~burst_mask] = night_reason[night_mask & ~burst_mask]
    return mask, reason


def _transit_flags(df: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """Правило 3: транзит получателя.

    Для перевода (S→R, t) смотрим поведение ПОЛУЧАТЕЛЯ R в будущем окне
    [t, t+60 мин]: R получил ≥10 000 ₸ и отправил ≥90% полученного дальше.
    Считается по уже агрегированным событиям R (суммы и времена, без скоров) —
    скор транзакции никогда не входит в вычисление, поэтому утечки
    «сам себе транзит» нет: перевод S→R не может быть учтён как «отправленный
    дальше» (это исходящие самого R в строго будущем времени).
    """
    mask = pd.Series(False, index=df.index)
    reason = pd.Series("", index=df.index, dtype="object")

    send_events: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    valid_sent = df["timestamp"].notna() & df["amount"].notna()
    ordered_sent = df.loc[valid_sent, ["sender_account", "timestamp", "amount", "transaction_id"]].sort_values(
        ["sender_account", "timestamp", "transaction_id"], kind="stable"
    )
    for sender, g in ordered_sent.groupby("sender_account", sort=False):
        ts = g["timestamp"].to_numpy()
        amounts = g["amount"].to_numpy(dtype=float)
        send_events[sender] = (ts, amounts, np.concatenate([[0.0], np.cumsum(amounts)]))

    win = np.timedelta64(int(pd.Timedelta(minutes=TRANSIT_WINDOW_MIN).total_seconds()), "s")

    valid_recv = df["timestamp"].notna() & df["amount"].notna()
    ordered_recv = df.loc[valid_recv, ["receiver_account", "timestamp", "amount", "transaction_id"]].sort_values(
        ["receiver_account", "timestamp", "transaction_id"], kind="stable"
    )
    for receiver, g_in in ordered_recv.groupby("receiver_account", sort=False):
        recv_ts = g_in["timestamp"].to_numpy()
        recv_amt = g_in["amount"].to_numpy(dtype=float)
        recv_cum = np.concatenate([[0.0], np.cumsum(recv_amt)])
        send = send_events.get(receiver)
        for i, t in enumerate(recv_ts):
            end = t + win
            lo = np.searchsorted(recv_ts, t, side="left")
            hi = np.searchsorted(recv_ts, end, side="right")
            inflow = recv_cum[hi] - recv_cum[lo]
            if inflow < TRANSIT_MIN_RECEIVED:
                continue
            if send is None:
                continue
            s_ts, _, s_cum = send
            slo = np.searchsorted(s_ts, t, side="right")   # строго после получения
            shi = np.searchsorted(s_ts, end, side="right")
            outflow = s_cum[shi] - s_cum[slo]
            if outflow < TRANSIT_FORWARD_RATIO * inflow:
                continue
            # момент, когда ушла 90% суммы — для «за M мин»
            # s_cum[k] = сумма отправок[0..k-1], т.е. 90% добивает отправка с индексом j-1
            need = s_cum[slo] + TRANSIT_FORWARD_RATIO * inflow
            j = int(np.searchsorted(s_cum, need, side="left"))
            j = max(min(j - 1, shi - 1), slo)
            minutes = max(int(round((s_ts[j] - t) / np.timedelta64(1, "m"))), 1)
            pct = int(round(outflow / inflow * 100))
            text = f"деньги прошли насквозь за {minutes} мин ({pct}% суммы)"
            for idx in g_in.index[lo:hi]:
                mask.loc[idx] = True
                if not reason.loc[idx]:
                    reason.loc[idx] = text
    return mask, reason


def _new_account_flags(df: pd.DataFrame, features: dict[str, dict]) -> tuple[pd.Series, pd.Series]:
    """Правило 4: счёт моложе 30 дней и в первые сутки отправил ≥100 000 ₸."""
    row_age = df["sender_account_age_days"] if "sender_account_age_days" in df.columns else pd.Series(np.nan, index=df.index)
    acc_age = df["sender_account"].map({a: (f["age_days"] if f["age_days"] is not None else np.nan) for a, f in features.items()})
    age = row_age.where(row_age.notna(), acc_age)

    first_out = df["sender_account"].map({a: f["first_out_ts"] for a, f in features.items()})
    first_sum = df["sender_account"].map({a: f["first_day_out_sum"] for a, f in features.items()})
    window_end = first_out + pd.Timedelta(hours=24)

    hit = (
        age.notna()
        & (age < NEW_ACCOUNT_MAX_AGE)
        & (first_sum >= NEW_ACCOUNT_FIRST_DAY_SUM)
        & (df["timestamp"] >= first_out)
        & (df["timestamp"] <= window_end)
    )
    reason = pd.Series("", index=df.index, dtype="object")
    for idx in df.index[hit]:
        d = int(age.loc[idx]) if pd.notna(age.loc[idx]) else 0
        s = _fmt_thousands(float(first_sum.loc[idx]))
        reason.loc[idx] = f"счёту {d} дн., сразу отправил {s} ₸"
    return hit, reason


def _geo_jump_flags(df: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """Правило 5: у отправителя операции из разных городов с интервалом <3 ч.

    Операции счёта — все строки, где счёт участвует (отправка И получение:
    город в строке — город проведения операции). Сравниваем каждую операцию с
    предыдущей операцией в ДРУГОМ известном городе (события с городом «unknown»
    не сбрасывают последнюю известную локацию). Если разница меньше 3 часов —
    флагаем ПОЗДНЮЮ отправку этого счёта: перемещение физически невозможно.
    Город «unknown» не считается доказательством. O(n) на отсортированных событиях.
    """
    mask = pd.Series(False, index=df.index)
    reason = pd.Series("", index=df.index, dtype="object")
    if "city" not in df.columns:
        return mask, reason

    out_part = df[["timestamp", "sender_account", "city", "transaction_id"]].copy()
    out_part.columns = ["ts", "acc", "city", "tid"]
    out_part["is_out"] = True
    in_part = df[["timestamp", "receiver_account", "city", "transaction_id"]].copy()
    in_part.columns = ["ts", "acc", "city", "tid"]
    in_part["is_out"] = False
    out_part["row"] = df.index
    in_part["row"] = df.index

    ev = pd.concat([out_part, in_part], ignore_index=True)
    ev = ev.loc[ev["ts"].notna()].sort_values(["acc", "ts", "tid"], kind="stable")
    window = pd.Timedelta(hours=GEO_JUMP_WINDOW_H)
    seen_tx: set = set()
    for acc, g in ev.groupby("acc", sort=False):
        last_city = None
        last_ts = None
        for tid, row_idx, ts, city, is_out in zip(
            g["tid"].tolist(), g["row"].tolist(), g["ts"].tolist(),
            g["city"].tolist(), g["is_out"].tolist()
        ):
            if not isinstance(city, str) or not city or city == UNKNOWN_CITY:
                continue
            if (
                is_out
                and last_city is not None
                and city != last_city
                and (ts - last_ts) < window
            ):
                if tid not in seen_tx:
                    seen_tx.add(tid)
                    mask.loc[row_idx] = True
                    h = (ts - last_ts).total_seconds() / 3600.0
                    reason.loc[row_idx] = (
                        f"операции в городах {last_city} и {city} с разницей {h:.1f} ч"
                    )
            last_city = city
            last_ts = ts
    return mask, reason


def _round_below_flags(df: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """Усилитель: сумма в [0.97, 0.999]× круглого порога (50 000/100 000/200 000)."""
    mask = pd.Series(False, index=df.index)
    for p in ROUND_THRESHOLDS:
        mask |= (df["amount"] >= ROUND_BELOW_MIN_RATIO * p) & (df["amount"] <= ROUND_BELOW_MAX_RATIO * p)
    reason = pd.Series("", index=df.index, dtype="object")
    reason.loc[mask] = "сумма чуть ниже круглого порога"
    return mask, reason


RULE_NAMES = ("outlier", "time", "transit", "new_account", "geo_jump", "round_below")

#: Человекочитаемая карточка каждого правила (для UI, отчётов и документации).
#: Веса берутся из констант выше — это единственный источник истины.
RULE_META: dict[str, dict] = {
    "outlier": {
        "label": "Крупная сумма",
        "short": "Сумма",
        "weight": WEIGHT_OUTLIER,
        "description": (
            "Сумма перевода не меньше чем в "
            f"{OUTLIER_MEDIAN_MULT:g} раз превышает обычный (медианный) исходящий "
            "перевод этого счёта. Медиана считается, когда у счёта есть хотя бы 3 исходящих."
        ),
    },
    "time": {
        "label": "Ночь или серия переводов",
        "short": "Время",
        "weight": WEIGHT_TIME,
        "description": (
            f"Перевод совершён ночью (00:00–05:00) или стал "
            f"{BURST_MIN_TX}-м и более переводом отправителя за {BURST_WINDOW_MIN} минут."
        ),
    },
    "transit": {
        "label": "Транзит средств",
        "short": "Транзит",
        "weight": WEIGHT_TRANSIT,
        "description": (
            "Получатель получил средства и в течение "
            f"{TRANSIT_WINDOW_MIN} минут отправил дальше не менее "
            f"{int(TRANSIT_FORWARD_RATIO * 100)}% поступившей суммы."
        ),
    },
    "new_account": {
        "label": "Новый счёт",
        "short": "Новый счёт",
        "weight": WEIGHT_NEW_ACCOUNT,
        "description": (
            f"Счёт моложе {NEW_ACCOUNT_MAX_AGE} дней и в первые сутки активности "
            f"отправил не менее {_fmt_thousands(NEW_ACCOUNT_FIRST_DAY_SUM)} ₸."
        ),
    },
    "geo_jump": {
        "label": "Смена города",
        "short": "Гео",
        "weight": WEIGHT_GEO_JUMP,
        "description": (
            "Две соседние операции счёта проведены в разных городах с интервалом "
            f"менее {GEO_JUMP_WINDOW_H} часов. Город «unknown» не учитывается."
        ),
    },
    "round_below": {
        "label": "Чуть ниже круглого порога",
        "short": "Порог",
        "weight": WEIGHT_ROUND_BELOW,
        "description": (
            "Сумма находится в диапазоне "
            f"{int(ROUND_BELOW_MIN_RATIO * 100)}–{int(ROUND_BELOW_MAX_RATIO * 1000) / 10:g}% "
            "от круглого порога 50 000, 100 000 или 200 000 ₸ — типичный признак "
            "попытки обойти порог контроля."
        ),
    },
}


def build_rule_flags(df: pd.DataFrame, features: dict[str, dict] | None = None) -> pd.DataFrame:
    """Считает все правила векторно; возвращает DataFrame с колонками
    `<rule>_weight`, `<rule>_reason` (пустая строка, если правило не сработало)."""
    if features is None:
        features = build_features(df)

    if df.empty:
        flags = pd.DataFrame(index=df.index)
        for name in RULE_NAMES:
            flags[f"{name}_weight"] = pd.Series(dtype=int)
            flags[f"{name}_reason"] = pd.Series(dtype=object)
        return flags

    parts = {}
    hit, reason = _outlier_flags(df, features)
    parts["outlier"] = (WEIGHT_OUTLIER, hit, reason)
    hit, reason = _time_flags(df)
    parts["time"] = (WEIGHT_TIME, hit, reason)
    hit, reason = _transit_flags(df)
    parts["transit"] = (WEIGHT_TRANSIT, hit, reason)
    hit, reason = _new_account_flags(df, features)
    parts["new_account"] = (WEIGHT_NEW_ACCOUNT, hit, reason)
    hit, reason = _geo_jump_flags(df)
    parts["geo_jump"] = (WEIGHT_GEO_JUMP, hit, reason)
    hit, reason = _round_below_flags(df)
    parts["round_below"] = (WEIGHT_ROUND_BELOW, hit, reason)

    flags = pd.DataFrame(index=df.index)
    for name, (weight, hit, reason) in parts.items():
        hit = hit.fillna(False).astype(bool)  # pandas 3 (pyarrow) может вернуть NA вместо False
        flags[f"{name}_weight"] = np.where(hit, weight, 0)
        flags[f"{name}_reason"] = np.where(hit, reason.fillna(""), "")
    return flags
