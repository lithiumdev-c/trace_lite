"""Plotly-визуализации TRACE Lite: строгий монохром, только смысловые графики.

Все диаграммы строятся здесь (UI-слой). Скоринг и данные приходят из ``core``.
"""

from __future__ import annotations

import html
import math
from collections import defaultdict

import networkx as nx
import numpy as np
import pandas as pd
import plotly.graph_objects as go

from core.rules import RULE_META, RULE_NAMES
from core.scoring import THRESHOLD_SUSPICIOUS, level

# --- Токены дизайн-системы (дублируют :root в assets/style.css) ---------------
BG = "#0A0A0A"
PANEL = "#141414"
LINE = "#2A2A2A"
LINE_STRONG = "#4A4A4A"
INK = "#F5F5F5"
MUTED = "#8F8F8F"
FAINT = "#5A5A5A"
ACCENT = "#FFFFFF"

MONO = "IBM Plex Mono, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
SANS = "IBM Plex Sans, system-ui, -apple-system, Segoe UI, sans-serif"

STATS_CONFIG = {"displayModeBar": False, "displaylogo": False, "scrollZoom": False}
GRAPH_CONFIG = {
    "displayModeBar": False,
    "displaylogo": False,
    "scrollZoom": True,
    "doubleClick": "reset",
}


def _esc(value) -> str:
    return html.escape(str(value), quote=True)


def _fmt_int(value: float) -> str:
    return f"{value:,.0f}".replace(",", "\u202F")


def _short(value: float) -> str:
    value = float(value)
    if abs(value) >= 1_000_000:
        return f"{value / 1_000_000:.1f}".replace(".", ",").replace(",0", "") + " млн"
    if abs(value) >= 10_000:
        return f"{value / 1000:.0f} тыс."
    if abs(value) >= 1000:
        return f"{value / 1000:.1f}".replace(".", ",").replace(",0", "") + " тыс."
    return f"{value:.0f}"


# ===========================================================================
# Общая раскладка статистических графиков
# ===========================================================================


def _finish(
    fig: go.Figure,
    height: int,
    *,
    legend: bool = False,
    margin: dict | None = None,
    xgrid: bool = False,
    ygrid: bool = True,
    x_title: str = "",
    y_title: str = "",
) -> go.Figure:
    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family=MONO, size=11, color=MUTED),
        margin=margin or dict(l=4, r=8, t=30 if legend else 10, b=4),
        height=height,
        showlegend=legend,
        legend=dict(
            orientation="h", x=0, y=1.14, xanchor="left", yanchor="top",
            font=dict(size=10.5, color=MUTED), bgcolor="rgba(0,0,0,0)",
            itemsizing="constant", traceorder="normal",
        ),
        hoverlabel=dict(
            bgcolor=PANEL, bordercolor=LINE_STRONG,
            font=dict(family=MONO, size=11, color=INK),
        ),
        hovermode="closest",
        bargap=0.32,
        dragmode=False,
        separators=".,",
    )
    fig.update_xaxes(
        showgrid=xgrid, gridcolor="#1F1F1F", linecolor=LINE, zeroline=False,
        tickfont=dict(color=MUTED, size=10.5),
        title_font=dict(color=MUTED, size=10.5), title_standoff=8,
        automargin=True, fixedrange=True, title_text=x_title,
    )
    fig.update_yaxes(
        showgrid=ygrid, gridcolor="#1F1F1F", linecolor="rgba(0,0,0,0)", zeroline=False,
        tickfont=dict(color=MUTED, size=10.5),
        title_font=dict(color=MUTED, size=10.5), title_standoff=8,
        automargin=True, fixedrange=True, title_text=y_title, rangemode="tozero",
    )
    return fig


# ===========================================================================
# Вкладка «Анализ»: статистика риска
# ===========================================================================


def risk_distribution_fig(tx_scores: pd.DataFrame, height: int = 250) -> go.Figure:
    """Распределение риск-скоров по декадам; высокий риск (≥70) — белым."""
    bins = np.clip(tx_scores["score"].to_numpy(dtype=int) // 10, 0, 10)
    counts = np.bincount(bins, minlength=11)
    labels = [f"{i * 10}–{min(i * 10 + 9, 100)}" if i < 10 else "100" for i in range(11)]
    colors = ["#FFFFFF" if i >= 7 else ("#6E6E6E" if i >= 4 else "#333333") for i in range(11)]
    texts = [f"{int(c):,}".replace(",", " ") if c else "" for c in counts]
    fig = go.Figure(
        go.Bar(
            x=list(range(11)), y=counts,
            marker=dict(color=colors, line=dict(color=BG, width=1)),
            text=texts, textposition="outside", cliponaxis=False,
            textfont=dict(family=MONO, size=10, color=MUTED),
            customdata=labels,
            hovertemplate="Скор %{customdata}: %{y} транз.<extra></extra>",
        )
    )
    fig.update_xaxes(
        tickmode="array", tickvals=list(range(11)),
        ticktext=["0", "10", "20", "30", "40", "50", "60", "70", "80", "90", "100"],
        title_text="Риск-скор, баллы",
    )
    fig.update_yaxes(title_text="Транзакций", range=[0, max(int(counts.max()) * 1.2, 4)])
    fig.add_shape(
        type="line", x0=6.5, x1=6.5, y0=0, y1=1, yref="y domain",
        line=dict(color=MUTED, width=1, dash="dot"), layer="above",
    )
    fig.add_annotation(
        x=6.5, y=0.97, yref="y domain", xanchor="left", yanchor="top", xshift=6,
        text="порог 70", showarrow=False,
        font=dict(family=MONO, size=9.5, color=MUTED),
        bgcolor="rgba(10,10,10,0.75)", borderpad=2,
    )
    return _finish(fig, height, xgrid=False, ygrid=True)


def amount_profile_fig(df: pd.DataFrame, height: int = 250) -> go.Figure:
    """Распределение сумм переводов в логарифмической шкале.

    Белым выделены суммы от 100 000 ₸ — зона повышенного внимания; пунктир —
    медиана. Отвечает на вопрос «какие переводы вообще бывают в датасете».
    """
    amounts = df["amount"].to_numpy(dtype=float)
    amounts = amounts[np.isfinite(amounts) & (amounts > 0)]
    if len(amounts) == 0:
        return _finish(go.Figure(), height)
    lo = int(math.floor(math.log10(amounts.min())))
    hi = int(math.ceil(math.log10(amounts.max())))
    if hi <= lo:
        hi = lo + 1
    edges = np.logspace(lo, hi, 25)
    counts, _ = np.histogram(amounts, bins=edges)
    centers = np.sqrt(edges[:-1] * edges[1:])
    widths = edges[1:] - edges[:-1]
    colors = ["#FFFFFF" if c >= 100_000 else ("#6E6E6E" if c >= 20_000 else "#343434") for c in centers]
    texts = [f"{int(v)}" if v else "" for v in counts]
    fig = go.Figure(
        go.Bar(
            x=centers, y=counts, width=widths,
            marker=dict(color=colors, line=dict(color=BG, width=0.5)),
            text=texts, textposition="outside", cliponaxis=False,
            textfont=dict(family=MONO, size=9.5, color=MUTED),
            customdata=np.stack([edges[:-1], edges[1:]], axis=-1),
            hovertemplate="%{customdata[0]:,.0f} – %{customdata[1]:,.0f} ₸<br>%{y} транз.<extra></extra>",
        )
    )
    median = float(np.median(amounts))
    fig.add_vline(x=median, line=dict(color=MUTED, width=1, dash="dot"))
    fig.add_annotation(
        x=median, y=0.97, yref="y domain", xanchor="right", yanchor="top", xshift=-5,
        text=f"медиана {_short(median)} ₸", showarrow=False,
        font=dict(family=MONO, size=9.5, color=MUTED),
        bgcolor="rgba(10,10,10,0.75)", borderpad=2,
    )
    ticks = [10 ** k for k in range(lo, hi + 1)]
    fig.update_xaxes(
        type="log", tickvals=ticks, ticktext=[_short(t) for t in ticks],
        title_text="Сумма перевода, ₸", showgrid=False,
    )
    fig.update_yaxes(title_text="Транзакций", range=[0, max(int(counts.max()) * 1.22, 4)])
    return _finish(fig, height, xgrid=False, ygrid=True)


def score_amount_fig(
    df: pd.DataFrame, tx_scores: pd.DataFrame, height: int = 250,
) -> go.Figure:
    """Сумма перевода (лог. шкала) против риск-скора.

    Отвечает на вопрос «дают ли высокий скор именно крупные суммы или ещё
    что-то»: каждая точка — транзакция, белые — скор ≥ 70. Пунктиры — порог
    скора и ориентир суммы 100 000 ₸.
    """
    part = df[["transaction_id", "amount", "timestamp"]].copy()
    score = tx_scores.set_index("transaction_id")["score"]
    part["score"] = part["transaction_id"].map(score).fillna(0).astype(int)
    part = part[part["amount"] > 0]
    if part.empty:
        return _finish(go.Figure(), height)

    high = part["score"] >= THRESHOLD_SUSPICIOUS
    fig = go.Figure()
    for mask, name, color, size in (
        (~high, "ниже порога", "#4A4A4A", 5),
        (high, "≥ 70", "#FFFFFF", 8),
    ):
        sub = part[mask]
        fig.add_trace(
            go.Scatter(
                x=sub["amount"], y=sub["score"], mode="markers", name=name,
                marker=dict(size=size, color=color, opacity=0.9,
                            line=dict(color="#0A0A0A" if not mask.iloc[0] else "#FFFFFF", width=0.6)),
                customdata=sub["transaction_id"],
                hovertemplate=(
                    "<b>%{customdata}</b><br>Сумма: %{x:,.0f} ₸<br>"
                    "Скор: %{y}<extra></extra>"
                ),
            )
        )
    fig.add_hline(y=THRESHOLD_SUSPICIOUS, line=dict(color=MUTED, width=1, dash="dot"))
    fig.add_vline(x=100_000, line=dict(color=LINE_STRONG, width=1, dash="dot"))
    fig.add_annotation(
        x=0.01, y=THRESHOLD_SUSPICIOUS, xref="paper", yref="y", xanchor="left",
        yanchor="bottom", text="порог 70", showarrow=False,
        font=dict(family=MONO, size=9.5, color=MUTED),
    )
    fig.add_annotation(
        x=100_000, y=1.0, xref="x", yref="paper", xanchor="left", yanchor="top",
        text="100 тыс. ₸", showarrow=False, xshift=4,
        font=dict(family=MONO, size=9.5, color=MUTED),
    )
    fig.update_xaxes(type="log", title_text="Сумма перевода, ₸", showgrid=False)
    fig.update_yaxes(title_text="Риск-скор", range=[-4, 108])
    return _finish(fig, height, legend=True, margin=dict(l=4, r=8, t=30, b=4))


def top_accounts_fig(acc_scores: pd.DataFrame, top_n: int = 10, height: int = 250) -> go.Figure:
    """Счета с максимальным риском: горизонтальные полосы, форма и плотность вместо цвета."""
    top = acc_scores.head(top_n).iloc[::-1]
    labels = top["account_id"].astype(str).tolist()
    scores = top["score"].astype(int).tolist()
    levels = top["level"].astype(str).tolist()
    colors = ["#FFFFFF" if lv == "высокий" else ("#8F8F8F" if lv == "средний" else "#3A3A3A") for lv in levels]
    hovers = []
    for reasons in top["reasons"]:
        clean = []
        for r in list(reasons)[:2]:
            text = str(r)
            if "(+" in text and text.rstrip().endswith(")"):
                text = text.rsplit("(+", 1)[0].strip()
            clean.append(_esc(text))
        hovers.append("; ".join(clean) if clean else "правила не сработали")
    fig = go.Figure(
        go.Bar(
            y=labels, x=scores, orientation="h",
            marker=dict(color=colors, line=dict(color=BG, width=1)),
            text=[str(s) for s in scores], textposition="outside", cliponaxis=False,
            textfont=dict(family=MONO, size=10, color=MUTED),
            customdata=hovers,
            hovertemplate="<b>%{y}</b><br>Скор счёта: %{x}<br>%{customdata}<extra></extra>",
        )
    )
    fig.update_xaxes(range=[0, 116], showgrid=False, showticklabels=False)
    fig.update_yaxes(showgrid=False, tickfont=dict(family=MONO, size=10.5, color=INK))
    return _finish(fig, height, margin=dict(l=4, r=22, t=8, b=2), ygrid=False)


def account_flow_fig(
    df: pd.DataFrame, tx_scores: pd.DataFrame, account: str, height: int = 230,
) -> go.Figure:
    """Движение денег по счёту по дням: поступления вверх, исходящие вниз.

    Белым показаны исходящие переводы высокого риска — сразу видно день, когда
    счёт вывел подозрительную сумму.
    """
    part = df[(df["sender_account"] == account) | (df["receiver_account"] == account)].copy()
    if part.empty:
        return _finish(go.Figure(), height)
    score = tx_scores.set_index("transaction_id")["score"]
    part["score"] = part["transaction_id"].map(score).fillna(0).astype(int)
    part["day"] = part["timestamp"].dt.normalize()
    days = pd.date_range(df["timestamp"].min().normalize(), df["timestamp"].max().normalize(), freq="D")
    incoming = part[part["receiver_account"] == account].groupby("day")["amount"].sum().reindex(days, fill_value=0.0)
    out = part[part["sender_account"] == account]
    out_high = out[out["score"] >= THRESHOLD_SUSPICIOUS].groupby("day")["amount"].sum().reindex(days, fill_value=0.0)
    out_rest = out[out["score"] < THRESHOLD_SUSPICIOUS].groupby("day")["amount"].sum().reindex(days, fill_value=0.0)

    fig = go.Figure()
    for values, name, color, sign in (
        (incoming, "поступления", "#8F8F8F", 1.0),
        (out_rest, "исходящие", "#3A3A3A", -1.0),
        (out_high, "исходящие ≥ 70", "#FFFFFF", -1.0),
    ):
        fig.add_bar(
            x=days, y=values * sign, name=name,
            marker=dict(color=color, line=dict(color=BG, width=0.4)),
            customdata=(values * sign).abs(),
            hovertemplate="%{x|%d.%m} · " + name + ": %{customdata:,.0f} ₸<extra></extra>",
        )
    fig.update_layout(barmode="relative", bargap=0.38)
    fig.update_xaxes(tickformat="%d.%m", nticks=8, title_text="")
    fig.update_yaxes(tickformat="~s", title_text="₸ / день")
    return _finish(fig, height, legend=True, margin=dict(l=4, r=8, t=30, b=4))


def daily_volume_fig(df: pd.DataFrame, tx_scores: pd.DataFrame, height: int = 250) -> go.Figure:
    """Объём переводов по дням: низкий/средний серым, высокий риск — белым."""
    d = df[["timestamp", "amount", "transaction_id"]].copy()
    d["day"] = d["timestamp"].dt.normalize()
    score = tx_scores.set_index("transaction_id")["score"]
    d["score"] = d["transaction_id"].map(score).fillna(0).astype(int)
    d["cat"] = np.where(d["score"] >= THRESHOLD_SUSPICIOUS, "high", np.where(d["score"] >= 40, "mid", "low"))
    agg = d.pivot_table(index="day", columns="cat", values="amount", aggfunc="sum", fill_value=0.0)
    days = pd.date_range(df["timestamp"].min().normalize(), df["timestamp"].max().normalize(), freq="D")
    agg = agg.reindex(days).fillna(0.0)
    for col in ("low", "mid", "high"):
        if col not in agg.columns:
            agg[col] = 0.0

    fig = go.Figure()
    spec = [
        ("low", "низкий", "#2F2F2F", ""),
        ("mid", "средний", "#707070", ""),
        ("high", "высокий риск", "#FFFFFF", "rgba(255,255,255,0.55)"),
    ]
    for col, name, color, line_color in spec:
        fig.add_bar(
            x=agg.index, y=agg[col], name=name,
            marker=dict(color=color, line=dict(color=line_color or color, width=0.6)),
            hovertemplate="%{x|%d.%m}: %{y:,.0f} ₸<extra>" + name + "</extra>",
        )
    fig.update_layout(barmode="stack", bargap=0.35)
    fig.update_xaxes(tickformat="%d.%m", nticks=9, title_text="")
    fig.update_yaxes(tickformat="~s", title_text="Объём, ₸")
    return _finish(fig, height, legend=True, margin=dict(l=4, r=8, t=32, b=4))


def rule_breakdown_fig(tx_scores: pd.DataFrame, height: int = 250) -> go.Figure:
    """Какие правила чаще всего срабатывают и сколько из них дают высокий риск."""
    if "rules" not in tx_scores.columns:
        return go.Figure()
    counts: dict[str, list[int]] = {key: [0, 0] for key in RULE_NAMES}  # [high, other]
    for rules, sc in zip(tx_scores["rules"], tx_scores["score"].astype(int)):
        for key in rules:
            if key in counts:
                counts[key][0 if sc >= THRESHOLD_SUSPICIOUS else 1] += 1
    order = sorted(RULE_NAMES, key=lambda k: (-(counts[k][0] + counts[k][1]), k))
    labels = [RULE_META[k]["short"] for k in order]
    other = [counts[k][1] for k in order]
    high = [counts[k][0] for k in order]
    totals = [counts[k][0] + counts[k][1] for k in order]
    hover_labels = [RULE_META[k]["label"] for k in order]
    max_total = max(totals) if totals else 1

    fig = go.Figure()
    fig.add_bar(
        y=labels, x=other, orientation="h", name="ниже порога",
        marker=dict(color="#3A3A3A", line=dict(color=BG, width=1)),
        hovertemplate="%{customdata}: %{x} транз. ниже 70<extra></extra>",
        customdata=hover_labels,
    )
    fig.add_bar(
        y=labels, x=high, orientation="h", name="≥ 70",
        marker=dict(color="#FFFFFF", line=dict(color=BG, width=1)),
        hovertemplate="%{customdata}: %{x} транз. ≥ 70<extra></extra>",
        customdata=hover_labels,
    )
    for i, total in enumerate(totals):
        fig.add_annotation(
            x=total, y=labels[i], text=str(total), showarrow=False,
            xanchor="left", xshift=5, font=dict(family=MONO, size=10, color=MUTED),
        )
    fig.update_layout(barmode="stack", bargap=0.38)
    fig.update_xaxes(range=[0, max_total * 1.22 + 1], showticklabels=False, showgrid=False)
    fig.update_yaxes(showgrid=False, tickfont=dict(size=11, color=INK))
    return _finish(fig, height, legend=True, margin=dict(l=4, r=12, t=32, b=2), ygrid=False)


def hour_activity_fig(df: pd.DataFrame, tx_scores: pd.DataFrame, height: int = 250) -> go.Figure:
    """Активность по часам суток: ночное окно 00:00–05:00 выделено белым."""
    hours = df["timestamp"].dt.hour.to_numpy()
    counts = np.bincount(hours, minlength=24)
    vol = df.groupby(df["timestamp"].dt.hour)["amount"].sum().reindex(range(24), fill_value=0.0).to_numpy()
    colors = ["#FFFFFF" if h < 5 else "#3F3F3F" for h in range(24)]
    fig = go.Figure(
        go.Bar(
            x=list(range(24)), y=counts,
            marker=dict(color=colors, line=dict(color=BG, width=1)),
            customdata=vol,
            hovertemplate="%{x:02d}:00–%{x:02d}:59<br>%{y} транз. · %{customdata:,.0f} ₸<extra></extra>",
        )
    )
    fig.add_shape(
        type="rect", x0=-0.5, x1=4.5, y0=0, y1=1, yref="y domain",
        fillcolor="rgba(255,255,255,0.045)", line=dict(width=0), layer="below",
    )
    fig.update_xaxes(
        tickmode="array", tickvals=list(range(0, 24, 3)),
        ticktext=[f"{h:02d}" for h in range(0, 24, 3)], title_text="Час суток",
    )
    fig.update_yaxes(title_text="Транзакций")
    return _finish(fig, height, xgrid=False, ygrid=True)


def channel_profile_fig(df: pd.DataFrame, tx_scores: pd.DataFrame, height: int = 230) -> go.Figure:
    """Доля высокого/среднего/низкого риска внутри каждого канала."""
    d = df[["transaction_id", "channel"]].copy()
    score = tx_scores.set_index("transaction_id")["score"]
    d["score"] = d["transaction_id"].map(score).fillna(0).astype(int)
    d["cat"] = np.where(d["score"] >= THRESHOLD_SUSPICIOUS, "high", np.where(d["score"] >= 40, "mid", "low"))
    ct = pd.crosstab(d["channel"], d["cat"])
    for col in ("low", "mid", "high"):
        if col not in ct.columns:
            ct[col] = 0
    ct["total"] = ct[["low", "mid", "high"]].sum(axis=1)
    ct = ct.sort_values(["total", "channel"], ascending=[True, True], kind="stable")

    fig = go.Figure()
    for col, name, color, text_color in (
        ("low", "низкий", "#2F2F2F", MUTED),
        ("mid", "средний", "#707070", INK),
        ("high", "высокий", "#FFFFFF", BG),
    ):
        share = (ct[col] / ct["total"] * 100.0) if len(ct) else ct[col]
        text = [
            f"{int(c)}" if (col == "high" and c > 0) and s >= 9 else ""
            for c, s in zip(ct[col], share)
        ]
        fig.add_bar(
            y=ct.index, x=share, orientation="h", name=name,
            marker=dict(color=color, line=dict(color=BG, width=1)),
            text=text, textposition="inside", insidetextanchor="middle",
            textfont=dict(family=MONO, size=10, color=text_color),
            customdata=np.stack([ct[col].to_numpy(), ct["total"].to_numpy()], axis=-1),
            hovertemplate=(
                "Канал %{y} · " + name + ": %{customdata[0]} из %{customdata[1]} транз. "
                "(%{x:.0f}%)<extra></extra>"
            ),
        )
    for i, (_, row) in enumerate(ct.iterrows()):
        fig.add_annotation(
            x=101.5, y=row.name, text=f"{int(row['total'])}", xref="x", yref="y",
            showarrow=False, xanchor="left", font=dict(family=MONO, size=10, color=MUTED),
        )
    fig.update_layout(barmode="stack", bargap=0.4)
    fig.update_xaxes(range=[0, 114], tickvals=[0, 50, 100], ticktext=["0%", "50%", "100%"], showgrid=False)
    fig.update_yaxes(showgrid=False, tickfont=dict(size=11, color=INK))
    return _finish(fig, height, legend=False, margin=dict(l=4, r=26, t=8, b=2), ygrid=False)


def city_profile_fig(df: pd.DataFrame, tx_scores: pd.DataFrame, height: int = 230, top_n: int = 7) -> go.Figure:
    """Города с наибольшим числом операций; белым — операции высокого риска."""
    d = df[["transaction_id", "city"]].copy()
    score = tx_scores.set_index("transaction_id")["score"]
    d["score"] = d["transaction_id"].map(score).fillna(0).astype(int)
    d["cat"] = np.where(d["score"] >= THRESHOLD_SUSPICIOUS, "high", np.where(d["score"] >= 40, "mid", "low"))
    totals = d["city"].value_counts()
    cities = totals.head(top_n).index.tolist()
    if len(totals) > top_n:
        d["city"] = np.where(d["city"].isin(cities), d["city"], "Другие")
        cities = cities + ["Другие"]
    ct = pd.crosstab(d["city"], d["cat"]).reindex(index=cities, fill_value=0)
    for col in ("low", "mid", "high"):
        if col not in ct.columns:
            ct[col] = 0
    ct = ct.loc[sorted(ct.index, key=lambda c: (ct.loc[c].sum(), c))]

    fig = go.Figure()
    for col, name, color in (("low", "низкий", "#2F2F2F"), ("mid", "средний", "#707070"), ("high", "высокий", "#FFFFFF")):
        fig.add_bar(
            y=ct.index, x=ct[col], orientation="h", name=name,
            marker=dict(color=color, line=dict(color=BG, width=1)),
            hovertemplate="%{y} · " + name + ": %{x} транз.<extra></extra>",
        )
    fig.update_layout(barmode="stack", bargap=0.4)
    fig.update_xaxes(title_text="Транзакций", showgrid=True)
    fig.update_yaxes(showgrid=False, tickfont=dict(size=11, color=INK))
    return _finish(fig, height, xgrid=True, ygrid=False, margin=dict(l=4, r=10, t=8, b=2))


# ===========================================================================
# Вкладка «Граф связей»: эго-сеть в Plotly (клик по узлу и по связи)
# ===========================================================================


def _node_activity(sub: nx.DiGraph) -> dict[str, int]:
    activity: dict[str, int] = {}
    for n in sub.nodes:
        incoming = sum(int(d.get("n_tx", 1)) for _, _, d in sub.in_edges(n, data=True))
        outgoing = sum(int(d.get("n_tx", 1)) for _, _, d in sub.out_edges(n, data=True))
        activity[n] = max(incoming + outgoing, 1)
    return activity


def _circular_at(base: float, k: int, half: float) -> list[float]:
    if k <= 0:
        return []
    if k == 1:
        return [base]
    return [base - half + 2 * half * i / (k - 1) for i in range(k)]


def ego_positions(
    sub: nx.DiGraph,
    center: str,
    chain_accounts: list[str] | None = None,
    scores: dict[str, tuple[int, list[str]]] | None = None,
) -> dict[str, tuple[float, float]]:
    """Детерминированная раскладка подграфа.

    * обычный режим — счёт-центр в середине, входящие контрагенты слева,
      исходящие справа, двусторонние сверху, счета второго шага — по внешнему
      кольцу рядом со своим «родителем»;
    * режим цепочки — счета цепочки выстроены слева направо в порядке движения
      денег, остальные счета — над (получатели) и под (отправители) линией.

    Внутри каждой группы счета сортируются по убыванию риска, поэтому самые
    проблемные контрагенты занимают предсказуемые и заметные позиции.
    """
    nodes = list(sub.nodes)
    if not nodes:
        return {}
    if center not in sub:
        center = sorted(nodes)[0]
    if len(nodes) == 1:
        return {center: (0.0, 0.0)}

    def rank(node: str) -> tuple[int, str]:
        return (-int((scores or {}).get(node, (0, []))[0]), str(node))

    chain = [a for a in (chain_accounts or []) if a in sub]
    if len(chain) >= 2:
        spacing = 1.75
        xs = [(i - (len(chain) - 1) / 2.0) * spacing for i in range(len(chain))]
        pos: dict[str, tuple[float, float]] = {a: (xs[i], 0.0) for i, a in enumerate(chain)}
        chain_index = {a: i for i, a in enumerate(chain)}
        extras = sorted((n for n in nodes if n not in chain_index), key=rank)
        groups: dict[tuple[float, int], list[str]] = defaultdict(list)
        for n in extras:
            succs = [s for s in sub.successors(n) if s in chain_index]
            preds = [p for p in sub.predecessors(n) if p in chain_index]
            anchors = sorted({chain_index[x] for x in succs + preds})
            side = 1.0 if (succs and len(succs) >= len(preds)) else -1.0
            groups[(side, anchors[0] if anchors else 0)].append(n)
        for (side, anchor), group in sorted(groups.items()):
            group.sort(key=rank)
            m = len(group)
            for j, n in enumerate(group):
                offset = (j - (m - 1) / 2.0) * 0.62
                y = side * (1.2 + 0.42 * (j // 4))
                pos[n] = (xs[anchor] + offset, y)
        return pos

    succ_all = set(sub.successors(center))
    pred_all = set(sub.predecessors(center))
    both = sorted(succ_all & pred_all, key=rank)
    succ = sorted(succ_all - pred_all, key=rank)
    pred = sorted(pred_all - succ_all, key=rank)
    first_ring = set(both) | set(succ) | set(pred)
    second_ring = sorted((n for n in nodes if n != center and n not in first_ring), key=rank)

    rx, ry = 2.35, 1.7
    pos = {center: (0.0, 0.0)}
    angle: dict[str, float] = {}

    for n, a in zip(succ, _circular_at(0.0, len(succ), 1.0)):
        angle[n] = a
        pos[n] = (rx * math.cos(a), ry * math.sin(a))
    for n, a in zip(pred, _circular_at(math.pi, len(pred), 1.0)):
        angle[n] = a
        pos[n] = (rx * math.cos(a), ry * math.sin(a))
    for n, a in zip(both, _circular_at(math.pi / 2, len(both), 0.55)):
        angle[n] = a
        pos[n] = (rx * math.cos(a), ry * math.sin(a))

    und = sub.to_undirected()
    dist = nx.single_source_shortest_path_length(und, center)
    groups = defaultdict(list)
    for n in second_ring:
        parents = [p for p in und.neighbors(n) if p in first_ring]
        if parents:
            anchor = sorted(parents)[0]
        else:
            anchor = None
        groups[anchor].append(n)
    for anchor, group in sorted(groups.items(), key=lambda kv: (kv[0] is None, kv[0] or "")):
        group.sort(key=rank)
        m = len(group)
        base = angle.get(anchor, 0.0) if anchor else 0.0
        for j, n in enumerate(group):
            parent = anchor
            if parent is None and first_ring:
                parent = min(first_ring, key=lambda p: (dist.get(p, 0), p))
                base = angle.get(parent, 0.0)
            d = dist.get(n, 2)
            radius = 1.62 + 0.3 * max(d - 2, 0)
            theta = base + (j - (m - 1) / 2.0) * 0.2
            pos[n] = (rx * radius * math.cos(theta), ry * radius * math.sin(theta))
    return pos


def _edge_key_color(suspicious: bool, strong: bool) -> str:
    if suspicious:
        return "#FFFFFF" if strong else "#D0D0D0"
    return "#5A5A5A" if strong else "#3F3F3F"


def graph_figure(
    sub: nx.DiGraph,
    scores: dict[str, tuple[int, list[str]]],
    selected: str,
    *,
    center: str | None = None,
    show_amounts: bool = True,
    chain_accounts: list[str] | None = None,
    selected_edge: tuple[str, str] | None = None,
    view_key: str = "graph",
    height: int = 560,
) -> tuple[go.Figure, dict]:
    """Строит монохромный интерактивный граф и возвращает ``(figure, meta)``.

    ``meta`` содержит номера кривых для узлов/связей и их порядок — по ним
    UI определяет, что именно выбрал аналитик (клик по узлу или по связи).
    ``selected_edge`` подсвечивает выбранную связь белой линией поверх остальных.
    """
    center = center if (center and center in sub) else (selected if selected in sub else None)
    chain = [a for a in (chain_accounts or []) if a in sub]
    pos = ego_positions(
        sub, center or (chain[0] if chain else selected),
        chain_accounts=chain or None, scores=scores,
    )

    node_order = sorted(sub.nodes, key=lambda n: (-int(scores.get(n, (0, []))[0]), str(n)))
    activity = _node_activity(sub)
    max_activity = max(activity.values()) if activity else 1
    n_nodes = len(node_order)

    # --- размеры и цвета узлов ------------------------------------------------
    sizes, fills, borders, border_widths, labels, hovers = [], [], [], [], [], []
    label_candidates = sorted(
        node_order,
        key=lambda n: (
            0 if n == selected else 1,
            1 if int(scores.get(n, (0, []))[0]) >= THRESHOLD_SUSPICIOUS else 0,
            -int(scores.get(n, (0, []))[0]),
            -activity[n],
            str(n),
        ),
    )
    labeled = {selected} | set(chain)
    for n in node_order:
        sc = int(scores.get(n, (0, []))[0])
        if sc >= THRESHOLD_SUSPICIOUS or n in chain:
            labeled.add(n)
    if n_nodes <= 18:
        labeled |= set(node_order)
    else:
        labeled |= {n for n in label_candidates if int(scores.get(n, (0, []))[0]) >= THRESHOLD_SUSPICIOUS}

    for n in node_order:
        sc, reasons = scores.get(n, (0, []))
        sc = int(sc)
        size = 11.0 + 17.0 * math.sqrt(activity[n] / max_activity)
        if n == selected:
            fill, border, bw = ("#FFFFFF", "#FFFFFF", 2.5) if sc >= THRESHOLD_SUSPICIOUS else ("#D9D9D9", "#FFFFFF", 2.5)
            size = max(size, 21.0)
        elif sc >= THRESHOLD_SUSPICIOUS:
            fill, border, bw = "#FFFFFF", "#FFFFFF", 2.5
        elif sc >= 40:
            fill, border, bw = "#8F8F8F", "#F5F5F5", 1.5
        else:
            fill, border, bw = "#2A2A2A", "#6A6A6A", 1.0
        if n in chain and n != selected:
            bw = max(bw, 2.5)

        reasons_clean = []
        for r in reasons[:2]:
            text = str(r)
            if "(+" in text and text.rstrip().endswith(")"):
                text = text.rsplit("(+", 1)[0].strip()
            reasons_clean.append(text)
        hover_lines = [
            f"<b>{_esc(n)}</b>" + ("  ·  выбранный счёт" if n == selected else ""),
            f"Риск: {sc} · {level(sc)}",
            f"Контрагентов: {sub.degree(n)} · переводов: {activity[n]}",
        ]
        if reasons_clean:
            hover_lines.append("Причины: " + "; ".join(_esc(t) for t in reasons_clean))
        if sc >= THRESHOLD_SUSPICIOUS or n in chain:
            hover_lines.append("Нажмите, чтобы открыть связи этого счёта")

        sizes.append(round(size, 1))
        fills.append(fill)
        borders.append(border)
        border_widths.append(bw)
        labels.append(_esc(n) if n in labeled else "")
        hovers.append("<br>".join(hover_lines))

    # --- рёбра ---------------------------------------------------------------
    edges = []
    for u, v, d in sub.edges(data=True):
        if u == v:
            continue
        amount = float(d.get("amount", 0.0))
        edges.append((u, v, amount, int(d.get("n_tx", 1)), int(d.get("max_score", 0) or 0), d.get("last_ts")))
    edges.sort(key=lambda e: (e[0], e[1]))
    edge_pairs = {(u, v) for u, v, *_ in edges}
    max_amount = max((e[2] for e in edges), default=1.0)
    min_amount = min((e[2] for e in edges), default=1.0)
    log_min, log_max = math.log10(min_amount + 1.0), math.log10(max_amount + 1.0)
    log_span = max(log_max - log_min, 1e-9)

    def _width_bucket(amount: float) -> int:
        ratio = (math.log10(amount + 1.0) - log_min) / log_span
        return 0 if ratio < 0.36 else (1 if ratio < 0.72 else 2)

    width_values = (1.3, 2.3, 3.5)

    # Смещение для встречных пар, чтобы стрелки и подписи не совпадали.
    def _offset(u: str, v: str) -> tuple[float, float]:
        if (v, u) not in edge_pairs:
            return 0.0, 0.0
        x1, y1 = pos[u]
        x2, y2 = pos[v]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy) or 1.0
        ox, oy = -dy / length, dx / length
        # Для пары A→B и B→A смещаем в противоположные стороны.
        sign = 1.0 if u < v else -1.0
        return ox * 0.055 * sign, oy * 0.055 * sign

    fig = go.Figure()

    # Сгруппированные линии: 3 толщины × 2 класса риска.
    buckets: dict[tuple[int, bool], list[tuple[str, str]]] = defaultdict(list)
    mid_x, mid_y, edge_hovers, edge_custom = [], [], [], []
    edge_order: list[tuple[str, str]] = []
    for u, v, amount, n_tx, max_score, last_ts in edges:
        suspicious = max_score >= THRESHOLD_SUSPICIOUS
        buckets[(_width_bucket(amount), suspicious)].append((u, v))
        x1, y1 = pos[u]
        x2, y2 = pos[v]
        ox, oy = _offset(u, v)
        mx, my = (x1 + x2) / 2.0 + ox, (y1 + y2) / 2.0 + oy
        mid_x.append(mx)
        mid_y.append(my)
        edge_order.append((u, v))
        hover = (
            f"<b>{_esc(u)} → {_esc(v)}</b><br>"
            f"Переводов: {n_tx} · сумма {_fmt_int(amount)} ₸<br>"
            f"Макс. скор транзакции: {max_score} · {level(max_score)}"
        )
        if last_ts is not None:
            hover += f"<br>Последний перевод: {last_ts:%d.%m.%Y %H:%M}"
        hover += "<br>Нажмите, чтобы открыть связь"
        edge_hovers.append(hover)
        edge_custom.append([u, v])

    for suspicious in (False, True):
        for b in range(3):
            pairs = buckets.get((b, suspicious))
            if not pairs:
                continue
            xs: list[float | None] = []
            ys: list[float | None] = []
            for u, v in pairs:
                x1, y1 = pos[u]
                x2, y2 = pos[v]
                ox, oy = _offset(u, v)
                xs.extend([x1 + ox, x2 + ox, None])
                ys.extend([y1 + oy, y2 + oy, None])
            strong = b == 2
            fig.add_trace(
                go.Scatter(
                    x=xs, y=ys, mode="lines",
                    line=dict(
                        color=_edge_key_color(suspicious, strong),
                        width=width_values[b] + (0.8 if suspicious else 0.0),
                    ),
                    hoverinfo="skip", showlegend=False,
                )
            )

    # Выбранная связь — белая линия поверх остальных.
    if selected_edge and tuple(selected_edge) in edge_pairs:
        su, sv = selected_edge
        x1, y1 = pos[su]
        x2, y2 = pos[sv]
        ox, oy = _offset(su, sv)
        fig.add_trace(
            go.Scatter(
                x=[x1 + ox, x2 + ox], y=[y1 + oy, y2 + oy], mode="lines",
                line=dict(color="#FFFFFF", width=5.5),
                hoverinfo="skip", showlegend=False,
            )
        )

    # Невидимые (почти) маркеры в середине каждого ребра: hover + клик.
    hit_curve = len(fig.data)
    fig.add_trace(
        go.Scatter(
            x=mid_x, y=mid_y, mode="markers",
            marker=dict(
                size=18, color="#FFFFFF", opacity=0.01, line=dict(width=0),
                symbol="circle",
            ),
            selected=dict(marker=dict(opacity=0.01, size=18)),
            unselected=dict(marker=dict(opacity=0.01, size=18)),
            hovertext=edge_hovers, hovertemplate="%{hovertext}<extra></extra>",
            customdata=edge_custom, showlegend=False,
        )
    )
    meta = {
        "edge_curve": hit_curve,
        "edge_order": edge_order,
        "node_order": node_order,
    }

    # --- подсветка выбранного/цепочки ----------------------------------------
    halo_x, halo_y, halo_size, halo_color = [], [], [], []
    size_by_node = dict(zip(node_order, sizes))
    for n in chain:
        halo_x.append(pos[n][0])
        halo_y.append(pos[n][1])
        halo_size.append(round(size_by_node.get(n, 18) + 13, 1))
        halo_color.append("#BDBDBD")
    if selected in pos and selected not in chain:
        halo_x.append(pos[selected][0])
        halo_y.append(pos[selected][1])
        halo_size.append(round(size_by_node.get(selected, 18) + 13, 1))
        halo_color.append("#FFFFFF")
    if halo_x:
        fig.add_trace(
            go.Scatter(
                x=halo_x, y=halo_y, mode="markers",
                marker=dict(
                    size=halo_size, color="rgba(0,0,0,0)", symbol="circle-open",
                    line=dict(color=halo_color, width=1.5),
                ),
                hoverinfo="skip", showlegend=False,
            )
        )

    # --- узлы ----------------------------------------------------------------
    node_curve = len(fig.data)
    meta["node_curve"] = node_curve
    fig.add_trace(
        go.Scatter(
            x=[pos[n][0] for n in node_order],
            y=[pos[n][1] for n in node_order],
            mode="markers+text",
            text=labels,
            textposition="bottom center",
            textfont=dict(family=MONO, size=10.5, color="#F5F5F5"),
            cliponaxis=False,
            marker=dict(
                size=sizes, color=fills, symbol="circle",
                line=dict(color=borders, width=border_widths),
            ),
            hovertext=hovers, hovertemplate="%{hovertext}<extra></extra>",
            customdata=[[n] for n in node_order],
            selected=dict(marker=dict(color=ACCENT, opacity=1.0)),
            unselected=dict(marker=dict(opacity=1.0)),
            showlegend=False,
        )
    )

    # --- стрелки направления и подписи сумм -----------------------------------
    annotations: list[dict] = []
    label_edges = sorted(
        edges,
        key=lambda e: (
            0 if e[4] >= THRESHOLD_SUSPICIOUS else 1,
            -e[2],
            e[0],
            e[1],
        ),
    )
    label_limit = min(len(edges), 7) if len(edges) <= 14 else (9 if len(edges) <= 40 else 7)
    label_set = set((e[0], e[1]) for e in label_edges[:label_limit]) if show_amounts else set()

    for u, v, amount, n_tx, max_score, _ in edges:
        x1, y1 = pos[u]
        x2, y2 = pos[v]
        ox, oy = _offset(u, v)
        suspicious = max_score >= THRESHOLD_SUSPICIOUS
        # Стрелка на 66–80% пути от источника к получателю.
        t_start, t_end = 0.62, 0.80
        ax, ay = x1 + (x2 - x1) * t_start + ox, y1 + (y2 - y1) * t_start + oy
        ex, ey = x1 + (x2 - x1) * t_end + ox, y1 + (y2 - y1) * t_end + oy
        annotations.append(dict(
            x=ex, y=ey, ax=ax, ay=ay, xref="x", yref="y", axref="x", ayref="y",
            text="", showarrow=True, arrowhead=2, arrowsize=0.85,
            arrowwidth=1.5 if suspicious else 1.0,
            arrowcolor="#FFFFFF" if suspicious else "#8F8F8F",
            standoff=0, startstandoff=0,
        ))
        if (u, v) in label_set:
            lx = x1 + (x2 - x1) * 0.40 + ox * 1.6
            ly = y1 + (y2 - y1) * 0.40 + oy * 1.6
            annotations.append(dict(
                x=lx, y=ly, xref="x", yref="y", text=f"{_short(amount)} ₸",
                showarrow=False,
                font=dict(family=MONO, size=9.5, color="#D9D9D9"),
                bgcolor="rgba(10,10,10,0.82)", borderpad=1.5,
            ))

    xs_all = [p[0] for p in pos.values()]
    ys_all = [p[1] for p in pos.values()]
    pad_x = 0.65
    pad_y = 0.55
    x_range = [min(xs_all) - pad_x, max(xs_all) + pad_x]
    y_range = [min(ys_all) - pad_y, max(ys_all) + pad_y]

    fig.update_layout(
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#0D0D0D",
        font=dict(family=MONO, size=11, color=MUTED),
        margin=dict(l=4, r=4, t=4, b=4),
        height=height,
        showlegend=False,
        hovermode="closest",
        hoverdistance=24,
        spikedistance=-1,
        dragmode="pan",
        uirevision=view_key,
        annotations=annotations,
        hoverlabel=dict(
            bgcolor=PANEL, bordercolor=LINE_STRONG,
            font=dict(family=MONO, size=11, color=INK),
            align="left",
        ),
        clickmode="event+select",
    )
    fig.update_xaxes(
        visible=False, range=x_range, fixedrange=False, constrain="domain",
    )
    fig.update_yaxes(
        visible=False, range=y_range, fixedrange=False,
        scaleanchor="x", scaleratio=1,
    )
    return fig, meta


def chain_graph_figure(
    sub: nx.DiGraph,
    scores: dict[str, tuple[int, list[str]]],
    chain_accounts: list[str],
    *,
    show_amounts: bool = True,
    view_key: str = "chain",
    height: int = 440,
) -> tuple[go.Figure, dict]:
    """Граф в режиме цепочки: участники выстроены слева направо."""
    selected = chain_accounts[0] if chain_accounts else ""
    return graph_figure(
        sub, scores, selected, center=selected, show_amounts=show_amounts,
        chain_accounts=chain_accounts, view_key=view_key, height=height,
    )


def extract_graph_selection(
    event, meta: dict, current_center: str | None = None,
) -> tuple[str, str, str, str] | None:
    """Разбирает событие Plotly: ('node', account, '', '') или ('edge', u, v, '').

    Plotly аккумулирует выбранные точки, поэтому приоритет у последнего
    действия аналитика: берём самый свежий узел, отличный от текущего центра
    (повторный клик по центру — не команда «перейти»), иначе — последнюю
    выбранную связь. None — клик мимо узлов и связей или пустой выбор.
    """
    if event is None:
        return None
    selection = getattr(event, "selection", None)
    if selection is None and isinstance(event, dict):
        selection = event.get("selection")
    if not selection:
        return None
    points = selection.get("points") if isinstance(selection, dict) else getattr(selection, "points", None)
    if not points:
        return None

    nodes: list[str] = []
    edges: list[tuple[str, str]] = []
    for point in points:
        if isinstance(point, dict):
            curve = point.get("curve_number")
            idx = point.get("point_index")
        else:
            curve = getattr(point, "curve_number", None)
            idx = getattr(point, "point_index", None)
        if curve is None or idx is None:
            continue
        if int(curve) == int(meta.get("node_curve", -1)):
            order = meta.get("node_order", [])
            if 0 <= int(idx) < len(order):
                nodes.append(str(order[int(idx)]))
        elif int(curve) == int(meta.get("edge_curve", -1)):
            order = meta.get("edge_order", [])
            if 0 <= int(idx) < len(order):
                u, v = order[int(idx)]
                edges.append((str(u), str(v)))

    for acc in reversed(nodes):
        if current_center is None or acc != current_center:
            return ("node", acc, "", "")
    if edges:
        u, v = edges[-1]
        return ("edge", u, v, "")
    if nodes:
        return ("node", nodes[-1], "", "")
    return None
