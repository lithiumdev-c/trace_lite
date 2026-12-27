"""Граф связей счетов: построение, соседи, цепочки дропов, сообщества, pyvis.

Публичный API (см. PLAN.md §1.3):
    build_graph(df) -> nx.DiGraph
    neighbors_subgraph(G, account, ...) -> nx.DiGraph
    find_mule_chains(df) -> list[dict]
    find_communities(G) -> list[list[str]]
    make_pyvis_html(subgraph, scores) -> str

Дополнительно (для UI):
    enrich_chains(...)        — пошаговые карточки цепочек с объяснениями
    explain_relations(...)    — связи счёта обычным языком
    counterparties_table(...) — ранжированная таблица контрагентов
    edge_transactions(...)    — переводы между парой счетов
"""

from __future__ import annotations

import numpy as np
import networkx as nx
import pandas as pd
from pyvis.network import Network

from core.scoring import THRESHOLD_SUSPICIOUS, level

CHAIN_WINDOW_MIN = 60       # следующий перевод — в течение 60 мин после получения
CHAIN_RATIO_LOW = 0.70      # сумма следующего ≥70% предыдущего
CHAIN_RATIO_HIGH = 1.05     # …и ≤105% (остаток на комиссию/мелочь)
CHAIN_MIN_LEN = 3           # цепочка — минимум 3 перевода
CHAIN_MAX = 20              # сколько цепочек показывать

#: Сколько соседей максимум показывать на графе (защита от «волосатого» клубка).
GRAPH_MAX_NODES = 36


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


# ---------------------------------------------------------------------------
# Построение графа
# ---------------------------------------------------------------------------


def build_graph(df: pd.DataFrame, tx_scores: pd.DataFrame | None = None) -> nx.DiGraph:
    """Узлы — счета; рёбра — переводы, агрегированные по паре счетов.

    Атрибуты узла: ``score`` (если передан tx_scores или выставлен позже).
    Атрибуты ребра: ``amount`` (сумма по паре), ``n_tx``, ``first_ts``,
    ``last_ts``, ``tx_ids`` (список transaction_id), ``max_score`` (если
    передан tx_scores). Петли (S→S) исключаются.
    """
    G = nx.DiGraph()
    accounts = sorted(set(df["sender_account"]) | set(df["receiver_account"]))
    G.add_nodes_from(accounts)
    G.graph["created_from_rows"] = int(len(df))

    score_by_id = None
    if tx_scores is not None:
        score_by_id = tx_scores.set_index("transaction_id")["score"]

    grouped = df.groupby(["sender_account", "receiver_account"], sort=True)
    agg = grouped.agg(
        amount=("amount", "sum"),
        n_tx=("amount", "size"),
        first_ts=("timestamp", "min"),
        last_ts=("timestamp", "max"),
    )
    ids = grouped["transaction_id"].apply(list)
    for (s, r), row in agg.iterrows():
        if s == r:
            continue
        tx_ids = list(ids[(s, r)])
        attrs = {
            "amount": float(row["amount"]),
            "n_tx": int(row["n_tx"]),
            "first_ts": row["first_ts"],
            "last_ts": row["last_ts"],
            "tx_ids": tx_ids,
        }
        if score_by_id is not None:
            attrs["max_score"] = int(max((score_by_id.get(t, 0) for t in tx_ids), default=0))
        G.add_edge(s, r, **attrs)
    return G


def filter_transactions(
    df: pd.DataFrame,
    start=None,
    end=None,
    min_amount: float = 0.0,
) -> pd.DataFrame:
    """Срез транзакций по периоду дат (включительно) и минимальной сумме.

    ``start`` / ``end`` — дата или timestamp; границы включают весь день ``end``.
    Скоринг при этом не меняется: фильтр влияет только на то, какие переводы
    попадают в граф и таблицы связей.
    """
    mask = pd.Series(True, index=df.index)
    if start is not None:
        mask &= df["timestamp"] >= pd.Timestamp(start)
    if end is not None:
        mask &= df["timestamp"] < pd.Timestamp(end) + pd.Timedelta(days=1)
    if min_amount and float(min_amount) > 0:
        mask &= df["amount"] >= float(min_amount)
    return df.loc[mask]


def build_period_graph(
    df: pd.DataFrame,
    tx_scores: pd.DataFrame,
    score_map: dict[str, tuple[int, list[str]]],
    start=None,
    end=None,
    min_amount: float = 0.0,
) -> tuple[nx.DiGraph, pd.DataFrame]:
    """Граф переводов за выбранный период/сумму + сам срез транзакций.

    Риски счетов берутся из ``score_map`` (посчитаны по всему датасету), риски
    рёбер — из ``tx_scores``. Возвращает ``(graph, filtered_df)``.
    """
    part = filter_transactions(df, start=start, end=end, min_amount=min_amount)
    graph = build_graph(part, tx_scores)
    apply_scores_to_graph(graph, score_map)
    return graph, part


def apply_scores_to_graph(G: nx.DiGraph, score_map: dict[str, tuple[int, list[str]]]) -> nx.DiGraph:
    """Проставляет узлам ``score`` и ``reasons`` из score_map (in-place, возвращает G)."""
    for node in G.nodes:
        score, reasons = score_map.get(node, (0, []))
        G.nodes[node]["score"] = int(score)
        G.nodes[node]["level"] = level(int(score))
        G.nodes[node]["reasons"] = list(reasons)
    return G


def neighbors_subgraph(
    G: nx.DiGraph,
    account: str,
    depth: int = 1,
    min_amount: float = 0.0,
    risk_filter: set[str] | tuple[str, ...] | None = None,
    score_map: dict[str, tuple[int, list[str]]] | None = None,
    max_nodes: int | None = GRAPH_MAX_NODES,
) -> nx.DiGraph:
    """Подграф счёта и его соседей на глубину 1 или 2 (входящие + исходящие).

    * ``min_amount`` — оставить только рёбра с суммой ≥ порога;
    * ``risk_filter`` — набор уровней ('низкий'|'средний'|'высокий'): сосед
      включается, только если его уровень входит в набор (центр остаётся всегда);
    * ``max_nodes`` — предохранитель читаемости: если соседей больше, остаются
      центр, самые значимые прямые соседи и самые рискованные/крупные счета
      второго шага. Сколько было до ограничения — в ``sub.graph["total_nodes"]``.
    """
    if depth not in (1, 2):
        depth = 1
    if account not in G:
        empty = nx.DiGraph()
        empty.graph["total_nodes"] = 0
        empty.graph["truncated"] = False
        return empty
    scores = score_map or {}
    allowed_levels = set(risk_filter) if risk_filter is not None else None

    def allowed(node: str) -> bool:
        if allowed_levels is None:
            return True
        return level(int(scores.get(node, (0, []))[0])) in allowed_levels

    nodes = {account}
    frontier = {account}
    for _ in range(depth):
        nxt: set[str] = set()
        for n in frontier:
            candidates = set(G.successors(n)) | set(G.predecessors(n))
            nxt |= {m for m in candidates if allowed(m)}
        frontier = nxt - nodes
        if not frontier:
            break
        nodes |= frontier

    sub = G.subgraph(nodes).copy()
    if min_amount > 0:
        drop = [(u, v) for u, v, d in sub.edges(data=True) if float(d.get("amount", 0)) < min_amount]
        sub.remove_edges_from(drop)
        sub.remove_nodes_from([n for n in list(sub.nodes) if n != account and sub.degree(n) == 0])

    total_nodes = sub.number_of_nodes()
    sub.graph["total_nodes"] = total_nodes
    sub.graph["truncated"] = False

    if max_nodes is not None and total_nodes > max_nodes:
        def node_weight(n: str) -> float:
            inc = sum(float(d.get("amount", 0.0)) for _, _, d in sub.in_edges(n, data=True))
            out = sum(float(d.get("amount", 0.0)) for _, _, d in sub.out_edges(n, data=True))
            return inc + out

        direct = (set(G.predecessors(account)) | set(G.successors(account))) & set(sub.nodes) - {account}
        ranked_direct = sorted(
            direct,
            key=lambda n: (
                -int(scores.get(n, (0, []))[0]),
                -node_weight(n),
                n,
            ),
        )
        keep = {account}
        keep |= set(ranked_direct[: max(max_nodes - 1, 0)])
        remaining = [n for n in sub.nodes if n not in keep and n != account]
        remaining.sort(
            key=lambda n: (
                -int(scores.get(n, (0, []))[0]),
                -node_weight(n),
                n,
            )
        )
        keep |= set(remaining[: max(max_nodes - len(keep), 0)])
        sub = sub.subgraph(keep).copy()
        sub.remove_nodes_from([n for n in list(sub.nodes) if n != account and sub.degree(n) == 0])
        sub.graph["truncated"] = True
    return sub


def chain_subgraph(
    G: nx.DiGraph,
    chain_accounts: list[str],
    max_nodes: int = GRAPH_MAX_NODES,
) -> nx.DiGraph:
    """Подграф для просмотра цепочки: все её счета + ближайший контекст.

    Участники цепочки сохраняются всегда. Дополнительно добавляются прямые
    контрагенты (по убыванию скора и объёма связей), пока не достигнут
    ``max_nodes``. Петли и изолированные счета не появляются.
    """
    chain = [a for a in chain_accounts if a in G]
    keep = set(chain)
    extras: list[str] = []
    for a in chain:
        for n in set(G.successors(a)) | set(G.predecessors(a)):
            if n not in keep and n not in extras:
                extras.append(n)

    def weight(n: str) -> float:
        return sum(float(d.get("amount", 0.0)) for _, _, d in G.in_edges(n, data=True)) + sum(
            float(d.get("amount", 0.0)) for _, _, d in G.out_edges(n, data=True)
        )

    extras.sort(
        key=lambda n: (
            -int(G.nodes[n].get("score", 0) or 0),
            -weight(n),
            n,
        )
    )
    keep |= set(extras[: max(max_nodes - len(keep), 0)])
    sub = G.subgraph(keep).copy()
    sub.remove_nodes_from([n for n in list(sub.nodes) if sub.degree(n) == 0 and n not in chain])
    sub.graph["total_nodes"] = len(keep)
    sub.graph["truncated"] = len(extras) > max(max_nodes - len(chain), 0)
    return sub


# ---------------------------------------------------------------------------
# Таблицы и объяснения
# ---------------------------------------------------------------------------


def edge_transactions(
    df: pd.DataFrame,
    tx_scores: pd.DataFrame,
    source: str,
    target: str,
) -> pd.DataFrame:
    """Переводы между парой счетов (в направлении source → target), свежие сверху."""
    part = df.loc[
        (df["sender_account"] == source) & (df["receiver_account"] == target)
    ].copy()
    if part.empty:
        return pd.DataFrame(
            columns=[
                "transaction_id", "timestamp", "amount", "channel", "city",
                "score", "level", "reasons",
            ]
        )
    scores = tx_scores.set_index("transaction_id")
    part["score"] = part["transaction_id"].map(scores["score"]).fillna(0).astype(int)
    part["level"] = part["transaction_id"].map(scores["level"]).fillna("низкий")
    part["reasons"] = part["transaction_id"].map(scores["reasons"]).apply(
        lambda value: list(value) if isinstance(value, (list, tuple)) else []
    )
    part = part.sort_values(
        ["timestamp", "transaction_id"], ascending=[False, True], kind="stable"
    )
    return part[
        ["transaction_id", "timestamp", "amount", "channel", "city", "score", "level", "reasons"]
    ].reset_index(drop=True)


def counterparties_table(
    df: pd.DataFrame,
    account: str,
    tx_scores: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Ранжированная таблица контрагентов счёта — альтернатива графу, когда тот
    становится плотным. Колонки: account, direction, n_tx, total, last_ts,
    max_score, score (скор счёта-контрагента, если передан)."""
    score_by_id = tx_scores.set_index("transaction_id")["score"] if tx_scores is not None else None

    out_part = df.loc[
        df["sender_account"] == account, ["receiver_account", "transaction_id", "amount", "timestamp"]
    ].copy()
    out_part.columns = ["other", "transaction_id", "amount", "timestamp"]
    out_part["direction"] = "исходящий"
    in_part = df.loc[
        df["receiver_account"] == account, ["sender_account", "transaction_id", "amount", "timestamp"]
    ].copy()
    in_part.columns = ["other", "transaction_id", "amount", "timestamp"]
    in_part["direction"] = "входящий"

    ev = pd.concat([out_part, in_part], ignore_index=True)
    if ev.empty:
        return pd.DataFrame(
            columns=["account", "direction", "n_tx", "total", "last_ts", "max_score"]
        )

    if score_by_id is not None:
        ev["tx_score"] = ev["transaction_id"].map(score_by_id).fillna(0).astype(int)
    else:
        ev["tx_score"] = 0

    grouped = ev.groupby("other", sort=False).agg(
        n=("amount", "size"),
        total=("amount", "sum"),
        last=("timestamp", "max"),
        max_score=("tx_score", "max"),
    )
    out_sum = ev[ev["direction"] == "исходящий"].groupby("other")["amount"].sum()
    in_sum = ev[ev["direction"] == "входящий"].groupby("other")["amount"].sum()
    grouped["out_sum"] = out_sum.reindex(grouped.index).fillna(0.0)
    grouped["in_sum"] = in_sum.reindex(grouped.index).fillna(0.0)
    grouped["direction"] = np.where(grouped["out_sum"] >= grouped["in_sum"], "исходящий", "входящий")
    grouped = grouped.reset_index().sort_values(
        ["total", "other"], ascending=[False, True], kind="stable"
    )

    return pd.DataFrame(
        {
            "account": grouped["other"],
            "direction": grouped["direction"],
            "n_tx": grouped["n"].astype(int),
            "total": grouped["total"].astype(float),
            "last_ts": grouped["last"].dt.strftime("%d.%m.%Y %H:%M"),
            "max_score": grouped["max_score"].astype(int),
        }
    )


def explain_relations(
    df: pd.DataFrame,
    account: str,
    tx_scores: pd.DataFrame | None = None,
    graph: nx.DiGraph | None = None,
    marked_accounts: set[str] | None = None,
) -> list[str]:
    """Объяснение связей счёта обычным языком — для аналитика без графовой теории.

    Только факты из данных: сколько входящих, что происходит с деньгами дальше,
    связи с высокорисковыми и отмеченными счетами, короткие интервалы.
    Никаких обвинений и терминов вроде «центральность» или «степень вершины».
    """
    explanations: list[str] = []
    if graph is None:
        graph = build_graph(df)

    incoming = df[df["receiver_account"] == account]
    outgoing = df[df["sender_account"] == account]
    n_senders = int(incoming["sender_account"].nunique())
    n_receivers = int(outgoing["receiver_account"].nunique())

    if n_senders:
        explanations.append(
            f"Этот счёт получает деньги от {n_senders} "
            f"{'разных счетов' if n_senders > 1 else 'счёта'} "
            f"({len(incoming)} {_plural(len(incoming), 'входящий перевод', 'входящих перевода', 'входящих переводов')})."
        )
    else:
        explanations.append("У счёта нет входящих переводов в этом датасете.")

    if n_receivers:
        explanations.append(
            f"Счёт отправляет деньги {n_receivers} "
            f"{'разным счетам' if n_receivers > 1 else 'счёту'} "
            f"({len(outgoing)} {_plural(len(outgoing), 'исходящий перевод', 'исходящих перевода', 'исходящих переводов')})."
        )
    else:
        explanations.append("Счёт не отправлял переводов другим счетам.")

    # Связанность в графе — без терминов теории графов.
    if account in graph:
        partners = set(graph.successors(account)) | set(graph.predecessors(account))
        deg = len(partners)
        if deg >= 12:
            explanations.append(
                f"Счёт напрямую связан с {deg} другими счетами — это один из самых "
                "активных участников сети по числу контрагентов."
            )

        partner_scores: dict[str, int] = {}
        for p in partners:
            partner_scores[p] = int(graph.nodes[p].get("score", 0) or 0)
        if tx_scores is not None:
            ts_score = tx_scores.set_index("transaction_id")["score"]
            mask = (df["sender_account"] == account) | (df["receiver_account"] == account)
            for r in df.loc[mask].itertuples(index=False):
                other = r.receiver_account if r.sender_account == account else r.sender_account
                s = int(ts_score.get(r.transaction_id, 0))
                partner_scores[other] = max(partner_scores.get(other, 0), s)
        risky = sorted(a for a, s in partner_scores.items() if s >= THRESHOLD_SUSPICIOUS)
        if risky:
            shown = ", ".join(risky[:4]) + (f" и ещё {len(risky) - 4}" if len(risky) > 4 else "")
            explanations.append(
                f"Счёт связан с {len(risky)} {_plural(len(risky), 'контрагентом', 'контрагентами', 'контрагентами')} "
                f"высокого риска: {shown}."
            )
        marked = sorted(p for p in partners if marked_accounts and p in marked_accounts)
        if marked:
            shown = ", ".join(marked[:4]) + (f" и ещё {len(marked) - 4}" if len(marked) > 4 else "")
            explanations.append(
                f"Среди контрагентов есть {len(marked)} "
                f"{_plural(len(marked), 'счёт, отмеченный', 'счёта, отмеченных', 'счетов, отмеченных')} "
                f"для проверки: {shown}."
            )

    # Дальнейшая судьба полученных денег: как быстро уходят.
    if len(incoming) and len(outgoing):
        in_sorted = incoming.sort_values(["timestamp", "transaction_id"], kind="stable")
        out_ts = np.sort(outgoing["timestamp"].to_numpy())
        within = 0
        for t in in_sorted["timestamp"]:
            hi = np.searchsorted(out_ts, t + pd.Timedelta(minutes=60), side="right")
            lo = np.searchsorted(out_ts, t, side="right")
            if hi > lo:
                within += 1
        share = within / len(incoming)
        if share >= 0.9:
            explanations.append(
                f"В {int(round(share * 100))}% случаев полученные средства уходят дальше "
                "в течение 60 минут — это похоже на транзит через счёт."
            )
        elif share >= 0.5:
            explanations.append(
                "Больше половины полученных средств уходит дальше в течение 60 минут "
                f"({within} из {len(incoming)} входящих переводов)."
            )

    if len(outgoing) >= 3:
        ts = outgoing.sort_values(["timestamp", "transaction_id"], kind="stable")["timestamp"].to_numpy()
        gaps = np.diff(ts) / np.timedelta64(1, "m")
        if int((gaps < 10).sum()) >= 2:
            explanations.append(
                "Несколько переводов происходят с интервалом менее 10 минут — "
                "стоит проверить, не выводятся ли средства серией."
            )

    return explanations


# ---------------------------------------------------------------------------
# Цепочки посредников (money mules)
# ---------------------------------------------------------------------------


def find_mule_chains(
    df: pd.DataFrame,
    window_min: int = CHAIN_WINDOW_MIN,
    ratio_low: float = CHAIN_RATIO_LOW,
    ratio_high: float = CHAIN_RATIO_HIGH,
    min_len: int = CHAIN_MIN_LEN,
    max_chains: int = CHAIN_MAX,
) -> list[dict]:
    """Цепочки дропов: ≥3 переводов, каждый следующий отправлен в течение
    ``window_min`` минут после получения предыдущего, сумма в
    ``[ratio_low, ratio_high]`` × предыдущего. Одно входящее продолжает только
    одну цепочку (жадный выбор: ближайшая к 100% сумма, затем раннее время).

    Возвращает список словарей (``chain_id``, ``accounts``, ``transaction_ids``,
    ``hours``, ``leakage_pct``, ``amount``, ``total_transferred``,
    ``intermediaries``), отсортированный по объёму первого перевода (desc).
    """
    ordered = df.sort_values(["timestamp", "transaction_id"], kind="stable").reset_index(drop=True)
    by_sender: dict[str, list[tuple[pd.Timestamp, float, str, str]]] = {}
    for row in ordered.itertuples(index=False):
        by_sender.setdefault(row.sender_account, []).append(
            (row.timestamp, float(row.amount), row.transaction_id, row.receiver_account)
        )
    sender_ts = {acc: np.array([x[0] for x in items], dtype="datetime64[ns]") for acc, items in by_sender.items()}
    tx_by_id = {
        row.transaction_id: (row.timestamp, float(row.amount), row.sender_account, row.receiver_account)
        for row in ordered.itertuples(index=False)
    }

    used: set[str] = set()
    raw_chains: list[dict] = []
    window = pd.Timedelta(minutes=window_min)

    def candidates(receiver: str, t0: pd.Timestamp, amount: float) -> list[tuple[pd.Timestamp, float, str, str]]:
        out = by_sender.get(receiver)
        if not out:
            return []
        ts_arr = sender_ts[receiver]
        lo = int(np.searchsorted(ts_arr, np.datetime64(t0), side="right"))
        hi = int(np.searchsorted(ts_arr, np.datetime64(t0 + window), side="right"))
        res = []
        for ts, amt, tid, recv in out[lo:hi]:
            if tid in used:
                continue
            if ratio_low * amount <= amt <= ratio_high * amount:
                res.append((ts, amt, tid, recv))
        return res

    for row in ordered.itertuples(index=False):
        tid = row.transaction_id
        if tid in used:
            continue
        chain_ids = [tid]
        cur_ts, cur_amt = row.timestamp, float(row.amount)
        cur_receiver = row.receiver_account
        while True:
            cands = candidates(cur_receiver, cur_ts, cur_amt)
            if not cands:
                break
            best = min(cands, key=lambda c: (abs(c[1] / cur_amt - 1.0), c[0]))
            chain_ids.append(best[2])
            used.add(best[2])
            cur_ts, cur_amt, _, cur_receiver = best
        if len(chain_ids) >= min_len:
            used.add(tid)
            accounts = [tx_by_id[t][2] for t in chain_ids] + [cur_receiver]
            hours = round((cur_ts - row.timestamp).total_seconds() / 3600.0, 2)
            leakage = round(cur_amt / float(row.amount) * 100.0, 1)
            raw_chains.append({
                "accounts": accounts,
                "transaction_ids": chain_ids,
                "hours": hours,
                "leakage_pct": leakage,
                "amount": float(row.amount),
                "total_transferred": float(sum(tx_by_id[t][1] for t in chain_ids)),
                "intermediaries": max(len(accounts) - 2, 0),
            })
            if len(raw_chains) >= max_chains:
                break

    raw_chains.sort(key=lambda c: (-c["amount"], c["accounts"][0], c["transaction_ids"][0]))
    for n, chain in enumerate(raw_chains, start=1):
        chain["chain_id"] = f"CHAIN-{n:02d}"
    return raw_chains


def enrich_chains(
    df: pd.DataFrame,
    chains: list[dict],
    tx_scores: pd.DataFrame,
    score_map: dict[str, tuple[int, list[str]]],
) -> list[dict]:
    """Добавляет к цепочкам пошаговую ленту, скоры и объяснения на простом языке.

    Возвращает новые словари (входные не изменяются). Каждый шаг содержит
    transaction_id, timestamp, sender, receiver, amount, city, channel, score,
    level, reasons, rules, gap_min, pct_prev, share_of_start.
    """
    if not chains:
        return []
    df_idx = df.set_index("transaction_id")
    tx_idx = tx_scores.set_index("transaction_id")
    enriched: list[dict] = []

    for chain in chains:
        steps: list[dict] = []
        prev_row = None
        for n, tid in enumerate(chain["transaction_ids"]):
            row = df_idx.loc[tid]
            sc = tx_idx.loc[tid]
            prev_amt = float(prev_row["amount"]) if prev_row is not None else None
            gap_min = (
                max(int(round((row["timestamp"] - prev_row["timestamp"]).total_seconds() / 60.0)), 0)
                if prev_row is not None
                else None
            )
            pct_prev = int(round(float(row["amount"]) / prev_amt * 100.0)) if prev_amt else None
            steps.append({
                "index": n + 1,
                "transaction_id": str(tid),
                "timestamp": row["timestamp"],
                "sender": str(row["sender_account"]),
                "receiver": str(row["receiver_account"]),
                "amount": float(row["amount"]),
                "city": str(row["city"]),
                "channel": str(row["channel"]),
                "score": int(sc["score"]),
                "level": str(sc["level"]),
                "reasons": list(sc["reasons"]) if isinstance(sc["reasons"], (list, tuple)) else [],
                "rules": list(sc["rules"]) if "rules" in tx_idx.columns and isinstance(sc["rules"], (list, tuple)) else [],
                "gap_min": gap_min,
                "pct_prev": pct_prev,
                "share_of_start": round(float(row["amount"]) / float(chain["amount"]) * 100.0, 1),
            })
            prev_row = row

        step_scores = [s["score"] for s in steps]
        account_scores = [int(score_map.get(a, (0, []))[0]) for a in chain["accounts"]]
        gaps = [s["gap_min"] for s in steps if s["gap_min"] is not None]
        n_high_accounts = sum(1 for s in account_scores if s >= THRESHOLD_SUSPICIOUS)
        n_high_steps = sum(1 for s in step_scores if s >= THRESHOLD_SUSPICIOUS)
        max_score = max(step_scores) if step_scores else 0
        max_account_score = max(account_scores) if account_scores else 0
        inter = chain["accounts"][1:-1]

        why: list[str] = [
            f"Деньги прошли по цепочке из {len(steps)} "
            f"{_plural(len(steps), 'перевода', 'переводов', 'переводов')} и {len(chain['accounts'])} счетов: "
            f"{len(inter)} {_plural(len(inter), 'промежуточный счёт', 'промежуточных счёта', 'промежуточных счетов')} "
            "приняли средства и почти сразу отправили их дальше.",
        ]
        if gaps:
            why.append(
                f"Каждый следующий перевод отправлен в течение {CHAIN_WINDOW_MIN} минут после предыдущего; "
                f"фактические интервалы — от {min(gaps)} до {max(gaps)} мин, вся цепочка заняла {chain['hours']:g} ч."
            )
        why.append(
            f"Сумма каждого следующего перевода составляла от {int(CHAIN_RATIO_LOW * 100)}% до "
            f"{int(CHAIN_RATIO_HIGH * 100)}% предыдущей; до конечного получателя дошло "
            f"{chain['leakage_pct']:g}% стартовой суммы ({chain['amount']:,.0f} ₸).".replace(",", " ")
        )
        why.append(
            f"Высокий риск (скор ≥ {THRESHOLD_SUSPICIOUS}): у {n_high_accounts} из {len(chain['accounts'])} "
            f"счетов-участников и у {n_high_steps} из {len(steps)} переводов; "
            f"максимальный скор транзакции в цепочке — {max_score}."
        )

        item = dict(chain)
        item.update({
            "steps": steps,
            "max_score": max_score,
            "max_account_score": max_account_score,
            "risk_accounts": n_high_accounts,
            "risk_steps": n_high_steps,
            "min_gap_min": min(gaps) if gaps else 0,
            "max_gap_min": max(gaps) if gaps else 0,
            "why": why,
        })
        enriched.append(item)
    return enriched


# ---------------------------------------------------------------------------
# Сообщества (Louvain, бонус)
# ---------------------------------------------------------------------------


def find_communities(
    G: nx.DiGraph,
    min_size: int = 3,
    min_suspicious: int = 2,
) -> list[list[str]]:
    """Сообщества Louvain (seed=42 — детерминизм): группы ≥``min_size`` счетов,
    в которых ≥``min_suspicious`` узлов со скором ≥70 (атрибут узла ``score``).

    Возвращает отсортированные списки счетов, отсортированные по убыванию
    размера (и по первому счёту — для полной детерминированности).
    """
    und = nx.Graph()
    for n, data in G.nodes(data=True):
        und.add_node(n, **data)
    for u, v, data in G.edges(data=True):
        w = float(data.get("amount", 0.0))
        if und.has_edge(u, v):
            und[u][v]["weight"] += w
        else:
            und.add_edge(u, v, weight=w)
    communities = nx.community.louvain_communities(und, weight="weight", seed=42)
    result: list[list[str]] = []
    for c in communities:
        if len(c) < min_size:
            continue
        sus = sum(1 for n in c if int(G.nodes[n].get("score", 0) or 0) >= THRESHOLD_SUSPICIOUS)
        if sus >= min_suspicious:
            result.append(sorted(c))
    result.sort(key=lambda c: (-len(c), c[0]))
    return result


# ---------------------------------------------------------------------------
# Pyvis-рендер (публичный контракт; основной UI использует Plotly)
# ---------------------------------------------------------------------------

FONT_INJECT = (
    '<link rel="preconnect" href="https://fonts.googleapis.com">'
    '<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;600&display=swap" '
    'rel="stylesheet">'
)


def make_pyvis_html(
    subgraph: nx.DiGraph,
    scores: dict[str, tuple[int, list[str]]],
    selected: str | None = None,
    highlight_accounts: set[str] | None = None,
    show_amount_labels: bool = True,
    height: int = 540,
) -> str:
    """HTML графа (pyvis/vis-network, inline CDN): монохром по дизайн-спеке.

    Узлы ≥70 — белая заливка + толстая светлая обводка; 40–69 — серая заливка;
    <40 — тёмно-серые. Размер узла — активность (ограничен сверху). Рёбра
    серые, толщина ~ объёму, стрелки показывают направление.
    """
    highlight_accounts = highlight_accounts or set()
    activity = {n: subgraph.degree(n) for n in subgraph.nodes}
    deg_max = max(activity.values()) if activity else 1

    net = Network(
        height=f"{height}px", width="100%", directed=True,
        bgcolor="#0A0A0A", font_color="#8F8F8F",
        select_menu=False, filter_menu=False, cdn_resources="in_line",
    )
    net.toggle_physics(True)
    for node in subgraph.nodes:
        score, reasons = scores.get(node, (0, []))
        is_sel = node == selected
        is_hl = node in highlight_accounts
        size = 10 + 10 * (activity.get(node, 1) / deg_max) ** 0.5
        if score >= THRESHOLD_SUSPICIOUS:
            fill, border, width = "#FFFFFF", "#FFFFFF", 3.0
        elif score >= 40:
            fill, border, width = "#8F8F8F", "#F5F5F5", 1.5
        else:
            fill, border, width = "#2A2A2A", "#5A5A5A", 1.0
        if is_sel:
            border, width = ("#8F8F8F" if score >= THRESHOLD_SUSPICIOUS else "#FFFFFF"), 4.0
            size = max(size, 19)
        elif is_hl:
            border, width = ("#BDBDBD" if score >= THRESHOLD_SUSPICIOUS else "#FFFFFF"), 3.5
            size = max(size, 15)
        size = round(float(size), 1)

        tip_lines = [f"Счёт {node}", f"Риск: {score} · {level(score)}"]
        tip_lines += [f"• {r}" for r in reasons[:3]]
        label = node if (is_sel or is_hl or score >= 40 or subgraph.number_of_nodes() <= 24) else ""
        net.add_node(
            node, label=label, title="\n".join(tip_lines),
            color={
                "border": border, "background": fill,
                "highlight": {"border": "#FFFFFF", "background": fill},
                "hover": {"border": "#FFFFFF", "background": fill},
            },
            borderWidth=width, size=size, shape="dot",
            font={
                "color": "#F5F5F5" if (is_sel or is_hl or score >= THRESHOLD_SUSPICIOUS) else "#8F8F8F",
                "size": 12 if (is_sel or is_hl) else 11, "face": "IBM Plex Mono",
            },
        )
    for u, v, data in subgraph.edges(data=True):
        amount = float(data.get("amount", 0.0))
        n_tx = int(data.get("n_tx", 1))
        last_ts = data.get("last_ts")
        max_score = int(data.get("max_score", 0) or 0)
        label = ""
        if show_amount_labels and amount >= 1000:
            label = f"{amount / 1000:,.0f}k".replace(",", " ")
        tip = (
            f"{u} → {v}\nПереводов: {n_tx} · сумма {amount:,.0f} ₸".replace(",", " ")
            + (f"\nмакс. скор: {max_score}" if max_score else "")
            + (f"\nпоследний: {last_ts:%d.%m.%Y %H:%M}" if last_ts is not None else "")
        )
        thickness = max(1.0, min(5.0, 1.0 + (amount / 1000) ** 0.4))
        is_suspicious = max_score >= THRESHOLD_SUSPICIOUS
        is_hl_edge = u in highlight_accounts and v in highlight_accounts
        edge_color = "#F5F5F5" if (is_suspicious or is_hl_edge) else "#4A4A4A"
        net.add_edge(
            u, v, title=tip, label=label,
            font={"color": "#B5B5B5" if is_hl_edge else "#8F8F8F", "size": 10,
                  "face": "IBM Plex Mono", "strokeWidth": 0},
            color={"color": edge_color, "highlight": "#FFFFFF", "hover": "#BDBDBD"},
            arrows={"to": {"enabled": True, "scaleFactor": 0.5}},
            width=round(thickness, 1), hoverWidth=1.5, selectionWidth=1.5,
        )
    net.set_options("""
    {
      "physics": {
        "barnesHut": {"gravitationalConstant": -7000, "springLength": 105, "springConstant": 0.06,
                       "avoidOverlap": 0.2},
        "stabilization": {"iterations": 140, "fit": true}
      },
      "interaction": {"hover": true, "tooltipDelay": 100, "navigationButtons": false,
                       "keyboard": false, "zoomSpeed": 0.8},
      "nodes": {"borderWidthSelected": 4}
    }
    """)
    html = net.generate_html(notebook=False)
    inject = (
        FONT_INJECT
        + "<style>"
        + "html,body{margin:0!important;padding:0!important;background:#0A0A0A!important;overflow:hidden!important}"
        + ".card{background:transparent!important;border:none!important;box-shadow:none!important}"
        + ".card-body{padding:0!important;background:#0A0A0A!important}"
        + f"#mynetwork{{width:100%!important;height:{height}px!important;border:none!important}}"
        + "</style>"
    )
    html = html.replace("</head>", inject + "</head>")
    fit_script = (
        "<script>(function(){"
        "function freeze(){try{if(window.network){network.setOptions({physics:false});"
        "network.fit({animation:false});}}catch(e){}}"
        "function hook(){if(!window.network){return false;}"
        "network.once('stabilizationIterationsDone',freeze);"
        "network.once('stabilized',freeze);"
        "setTimeout(freeze,700);setTimeout(freeze,1500);return true;}"
        "var tries=0;(function wait(){if(!hook()&&tries++<40){setTimeout(wait,50);}})();"
        "window.addEventListener('resize',function(){setTimeout(function(){"
        "try{network.fit({animation:false});}catch(e){}},60);});"
        "})();</script>"
    )
    return html.replace("</body>", fit_script + "</body>")
