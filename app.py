"""TRACE Lite — Streamlit UI (только отображение; вся логика в core/).

4 вкладки: Данные / Анализ / Граф связей / Цепочки. Загрузка и скоринг
кэшируются @st.cache_data по байтам файла; отмеченное для проверки живёт в
session_state. Скор считается тем же кодом, что и results.csv (core.scoring):
интерфейс и файл физически не могут разойтись.

Граф — Plotly (узлы-клик расширяют сеть, клик по связи открывает переводы),
плюс mypyvis-рендер как компактный обзор. Никакой логики скоринга здесь нет.
"""

from __future__ import annotations

import hashlib
import importlib
import io
from pathlib import Path

import pandas as pd
import streamlit as st

import charts as ch
import components as ui
from core import assistant
from core.export import account_report_csv, results_csv_bytes
from core.graph import (
    build_graph,
    build_period_graph,
    chain_subgraph,
    counterparties_table,
    edge_transactions,
    explain_relations,
    find_mule_chains,
    make_pyvis_html,
    neighbors_subgraph,
)
from core.loader import load_csv
from core.scoring import THRESHOLD_SUSPICIOUS, level, score_accounts, score_transactions

ROOT = Path(__file__).resolve().parent
DEMO_PATH = ROOT / "data" / "transactions.csv"
VERSION = "1.0.1"

# Streamlit Cloud can re-run a newly deployed app.py inside an existing Python
# process, while a previously imported local helper module remains cached in
# sys.modules. If the cached `components` module predates current UI primitives,
# reload it from the deployed file so calls such as ui.sidebar_brand exist.
_REQUIRED_UI_API = (
    "inject_css",
    "sidebar_brand",
    "snow_overlay_html",
)
if any(not hasattr(ui, name) for name in _REQUIRED_UI_API):
    ui = importlib.reload(ui)

SCHEMA_HINT = (
    "Обязательные колонки: **transaction_id, timestamp, sender_account, "
    "receiver_account, amount**. Опционально: channel, city, "
    "sender_account_age_days. Кодировка UTF-8, разделитель — запятая."
)

GRAPH_DEFAULTS = {
    "graph_depth": 1,
    "graph_min_amt": 0,
    "graph_risk": ["высокий", "средний", "низкий"],
    "graph_show_amt": True,
    "graph_date": None,
    "graph_edge": None,
    "graph_focus": None,
    "graph_chain": None,
}

CHAIN_GRAPH_VIEW = "chain_view_id"


# ============================ Конвейер (кэш по байтам) ========================


@st.cache_data(show_spinner="Загрузка данных: валидация → скоринг → граф → цепочки…")
def run_pipeline(file_bytes: bytes) -> dict:
    """Единый конвейер: тот же scoring, что и в generate_results.py."""
    df, report = load_csv(io.BytesIO(file_bytes))
    tx_scores = score_transactions(df)
    acc_scores = score_accounts(df, tx_scores)
    score_map = {r.account_id: (int(r.score), list(r.reasons)) for r in acc_scores.itertuples()}
    graph = build_graph(df)
    for node in graph.nodes:
        graph.nodes[node]["score"] = score_map.get(node, (0, []))[0]
    return {
        "df": df,
        "report": report,
        "tx_scores": tx_scores,
        "acc_scores": acc_scores,
        "score_map": score_map,
        "chains": find_mule_chains(df),
        "graph": graph,
    }


@st.cache_data(show_spinner=False)
def cached_graph_html(file_bytes: bytes, account: str, depth: int, min_amount: float,
                      risk_filter: tuple[str, ...] | None, show_amounts: bool,
                      render_version: int = 3) -> str:
    """pyvis-HTML подграфа (кэш: повторные открытия вкладки — мгновенно)."""
    data = run_pipeline(file_bytes)
    sub = neighbors_subgraph(data["graph"], account, depth=depth, min_amount=min_amount,
                             risk_filter=risk_filter, score_map=data["score_map"])
    return make_pyvis_html(sub, data["score_map"], selected=account,
                           show_amount_labels=show_amounts, height=460)


# ============================ Сайдбар =========================================


def sidebar(data: dict | None, source_name: str, upload_error: str | None) -> str:
    """Статус, поиск, действия, отметки (логотип и загрузчик уже отрисованы в main)."""
    with st.sidebar:
        st.markdown('<div class="side-section"><div class="k-label">Датасет</div></div>',
                    unsafe_allow_html=True)
        if data is not None:
            df, report = data["df"], data["report"]
            tx_scores = data["tx_scores"]
            n_high = int((tx_scores["score"] >= THRESHOLD_SUSPICIOUS).sum())
            dropped = report["invalid_dropped"] + report["duplicates_dropped"]
            st.markdown(
                f'<div class="side-dataset">{ui.esc(source_name)}</div>'
                f'<div class="side-status"><span class="side-dot"></span>проверен · '
                + (f"строк исключено: {dropped}" if dropped else "ошибок нет")
                + "</div>",
                unsafe_allow_html=True,
            )
            rows = [
                ("Транзакций", f"{report['valid']:,}".replace(",", " ")),
                ("Счетов", str(len(data["acc_scores"]))),
                ("Период", f"{df['timestamp'].min():%d.%m.%y} — {df['timestamp'].max():%d.%m.%y}"),
                ("Объём, ₸", ui.fmt_amount(df["amount"].sum())),
                ("Высокий риск", f"{n_high} транз."),
            ]
            for k, v in rows:
                st.markdown(f'<div class="side-metric"><span class="k">{k}</span>'
                            f'<span class="v">{v}</span></div>', unsafe_allow_html=True)
        else:
            st.markdown(
                f'<div class="side-dataset">{ui.esc(source_name)}</div>'
                '<div class="side-status side-status-error"><span class="side-dot"></span>'
                'ошибка проверки</div>',
                unsafe_allow_html=True,
            )

        st.markdown('<div class="side-section"><div class="k-label">Поиск счёта</div></div>',
                    unsafe_allow_html=True)
        query = st.text_input("ID счёта, например ACC0042", key="global_search",
                              placeholder="ACC0042", label_visibility="collapsed")
        if data is not None and (query or "").strip():
            accounts_all = data["acc_scores"]["account_id"].tolist()
            found = _pick_account_from_query(accounts_all, query)
            st.caption(f"Найден: {found}" if found else "Счёт с таким ID не найден")

        st.markdown('<div class="side-section"><div class="k-label">Действия</div></div>',
                    unsafe_allow_html=True)
        c1, c2 = st.columns(2)
        if c1.button("Перечитать", width="stretch",
                     help="Сбросить кэш и пересчитать всё по текущему файлу"):
            st.cache_data.clear()
            st.rerun()
        if data is not None:
            c2.download_button("results.csv", data=results_csv_bytes(data["df"], data["tx_scores"]),
                               file_name="results.csv", mime="text/csv", width="stretch",
                               help="Тот же скор, что виден в интерфейсе: 2 колонки, без индекса.")

        st.markdown('<div class="side-section"><div class="k-label">Отметка для проверки</div></div>',
                    unsafe_allow_html=True)
        marked = st.session_state["marked"]
        if marked:
            accs = sorted(i for (k, i) in marked if k == "acc")
            txs = sorted(i for (k, i) in marked if k == "tx")
            for a in accs:
                st.markdown(f'<div class="side-metric"><span class="k">счёт</span>'
                            f'<span class="v">{ui.esc(a)}</span></div>', unsafe_allow_html=True)
            for t in txs:
                st.markdown(f'<div class="side-metric"><span class="k">транз.</span>'
                            f'<span class="v">{ui.esc(t)}</span></div>', unsafe_allow_html=True)
            if st.button("Снять все отметки"):
                marked.clear()
                st.rerun()
        else:
            st.caption("Ничего не отмечено. Кнопки «Отметить для проверки» есть в деталях "
                       "транзакций и профиле счёта.")

        st.markdown(
            f'<div class="side-note" style="margin-top:24px">TRACE lite v{VERSION} · порог '
            f'{THRESHOLD_SUSPICIOUS}<br>уровни: 0–39 низкий · 40–69 средний · 70–100 высокий</div>',
            unsafe_allow_html=True,
        )

        st.markdown('<div class="side-section"><div class="k-label">Оформление</div></div>',
                    unsafe_allow_html=True)
        st.toggle(
            "Зимний режим",
            key="winter_theme",
            help="Холодная палитра и деликатный снегопад на фоне. Не влияет на данные "
                 "и анализ; при системном «уменьшении движения» анимация отключается.",
        )
        return query


def _pick_account_from_query(accounts_all: list[str], query: str) -> str | None:
    q = (query or "").strip().upper()
    if not q:
        return None
    exact = [a for a in accounts_all if a == q]
    if exact:
        return exact[0]
    partial = [a for a in accounts_all if q in a]
    return partial[0] if partial else None


# ============================ Вкладка «Данные» ===============================


def tab_data(data: dict) -> None:
    df, report = data["df"], data["report"]

    dropped, dups = report["invalid_dropped"], report["duplicates_dropped"]
    if dropped or dups:
        st.warning(f"Загружено {report['valid']} из {report['total_rows']} строк. "
                   f"Отброшены: испорченных — {dropped}, дубликатов ID — {dups}. "
                   "Битые строки исключены, остальное проанализировано как есть. "
                   "Детали — в блоке проверки ниже.")
    else:
        st.success(f"Датасет валиден: {report['valid']:,} транзакций, отброшенных строк нет. "
                   .replace(",", " ")
                   + "Все обязательные колонки распознаны, суммы и даты корректны.")

    st.markdown("**Обзор датасета**")
    accounts = data["acc_scores"]
    n_high_acc = int((accounts["score"] >= THRESHOLD_SUSPICIOUS).sum())
    n_high_tx = int((data["tx_scores"]["score"] >= THRESHOLD_SUSPICIOUS).sum())
    ui.stat_band([
        {"value": f"{report['valid']:,}".replace(",", " "), "label": "Транзакций"},
        {"value": str(len(accounts)), "label": "Уникальных счетов"},
        {"value": f"{df['timestamp'].min():%d.%m.%Y}", "label": "Начало периода"},
        {"value": f"{df['timestamp'].max():%d.%m.%Y}", "label": "Конец периода"},
        {"value": ui.fmt_amount(df["amount"].sum()), "label": "Объём, ₸",
         "note": f"медиана перевода {ui.fmt_amount(df['amount'].median())} ₸ · "
                 f"высокий риск: {n_high_tx} транз. / {n_high_acc} счетов"},
    ])

    left, right = st.columns([1.35, 1])
    with left:
        ui.chart_head("Распределение сумм переводов",
                      "лог-шкала · белым — суммы от 100 тыс. ₸ (зона повышенного внимания)")
        st.plotly_chart(ch.amount_profile_fig(df), width="stretch", config=ch.STATS_CONFIG)
    with right:
        ui.chart_head("Активность по часам суток",
                      "белым — ночное окно 00:00–05:00 (правило «Ночь или серия»)")
        st.plotly_chart(ch.hour_activity_fig(df, data["tx_scores"]), width="stretch",
                        config=ch.STATS_CONFIG)

    with st.expander("Поддерживаемый формат CSV", expanded=False):
        st.markdown(SCHEMA_HINT)
        st.caption("Первая строка файла — заголовок колонок. Суммы: число > 0; допускаются "
                   "пробелы и запятые как разделители тысяч. Даты: любой разумный формат, "
                   "включая ISO и ДД.ММ.ГГГГ.")
    if report["issues"]:
        with st.expander(f"Проверка данных: {len(report['issues'])} замечание"
                         f"{'й' if len(report['issues']) != 1 else ''}", expanded=False):
            for issue in report["issues"]:
                examples = ""
                if issue.get("examples"):
                    examples = " Примеры: " + ", ".join(ui.esc(e) for e in issue["examples"][:3]) + "."
                st.markdown(f"- **{ui.esc(issue['title'])}** ({issue['rows']} шт.) — "
                            f"{ui.esc(issue['detail'])}{examples}")

    ui.section_head("04", "Предпросмотр транзакций",
                    "Фильтры помогают быстро сориентироваться в данных до анализа риска.")
    f1, f2, f3 = st.columns([1.2, 1, 1])
    all_accounts = sorted(set(df["sender_account"]) | set(df["receiver_account"]))
    acc_f = f1.selectbox("Счёт", ["(все)"] + all_accounts, key="data_acc")
    ch_f = f2.selectbox("Канал", ["(все)"] + sorted(df["channel"].unique().tolist()), key="data_ch")
    city_f = f3.selectbox("Город", ["(все)"] + sorted(df["city"].unique().tolist()), key="data_city")

    view = df
    if acc_f != "(все)":
        view = view[(view["sender_account"] == acc_f) | (view["receiver_account"] == acc_f)]
    if ch_f != "(все)":
        view = view[view["channel"] == ch_f]
    if city_f != "(все)":
        view = view[view["city"] == city_f]

    table = view[["transaction_id", "timestamp", "sender_account", "receiver_account",
                  "amount", "channel", "city"]].rename(columns={
        "transaction_id": "ID", "timestamp": "Время", "sender_account": "Отправитель",
        "receiver_account": "Получатель", "amount": "Сумма, ₸", "channel": "Канал",
        "city": "Город"})
    st.caption(f"Показано строк: {len(table):,} из {len(df):,}".replace(",", " "))
    st.dataframe(
        table,
        column_config={
            "ID": st.column_config.TextColumn("ID", width="small"),
            "Отправитель": st.column_config.TextColumn("Отправитель", width="small"),
            "Получатель": st.column_config.TextColumn("Получатель", width="small"),
            "Время": st.column_config.DatetimeColumn("Время", format="DD.MM.YYYY HH:mm"),
            "Сумма, ₸": st.column_config.NumberColumn("Сумма, ₸", format="localized"),
        },
        width="stretch", height=360, hide_index=True,
    )
    ui.disclaimer()


# ============================ Вкладка «Анализ» ===============================


def tab_analysis(data: dict) -> None:
    df = data["df"]
    tx_scores, acc_scores, score_map = data["tx_scores"], data["acc_scores"], data["score_map"]
    n_total = len(tx_scores)
    n_high = int((tx_scores["score"] >= THRESHOLD_SUSPICIOUS).sum())
    n_mid = int(((tx_scores["score"] >= 40) & (tx_scores["score"] < THRESHOLD_SUSPICIOUS)).sum())
    n_low = int((tx_scores["score"] < 40).sum())
    n_acc_high = int((acc_scores["score"] >= THRESHOLD_SUSPICIOUS).sum())

    ui.section_head("01", "Сводка риска",
                    "Транзакции — баллы правил; счета — их собственные операции плюс входящие "
                    "подозрительные переводы.")
    ui.stat_band([
        {"value": f"{n_total:,}".replace(",", " "), "label": "Транзакций"},
        {"value": str(n_high), "label": "Высокий риск", "density": n_high / max(n_total, 1),
         "badge": ui.badge("высокий", THRESHOLD_SUSPICIOUS)},
        {"value": str(n_mid), "label": "Средний", "density": n_mid / max(n_total, 1)},
        {"value": str(n_low), "label": "Низкий", "density": n_low / max(n_total, 1)},
        {"value": str(n_acc_high), "label": "Счетов с высоким риском",
         "note": f"из {len(acc_scores)} счетов датасета"},
    ])

    c1, c2 = st.columns([1, 1.4])
    with c1:
        ui.chart_head("Распределение риск-скоров", "пунктир — порог 70")
        st.plotly_chart(ch.risk_distribution_fig(tx_scores), width="stretch", config=ch.STATS_CONFIG)
    with c2:
        ui.chart_head("Объём переводов по дням", "белым — высокий риск")
        st.plotly_chart(ch.daily_volume_fig(df, tx_scores), width="stretch", config=ch.STATS_CONFIG)

    c3, c4 = st.columns(2)
    with c3:
        ui.chart_head("Какие правила срабатывают", "белым — вклад в скор ≥ 70")
        st.plotly_chart(ch.rule_breakdown_fig(tx_scores), width="stretch", config=ch.STATS_CONFIG)
    with c4:
        ui.chart_head("Счета с максимальным риском", "топ-10 по скору")
        st.plotly_chart(ch.top_accounts_fig(acc_scores), width="stretch", config=ch.STATS_CONFIG)

    c5, c6 = st.columns(2)
    with c5:
        ui.chart_head("Риск по каналам", "доля уровней риска внутри каждого канала")
        st.plotly_chart(ch.channel_profile_fig(df, tx_scores), width="stretch", config=ch.STATS_CONFIG)
    with c6:
        ui.chart_head("Риск по городам", "топ городов по числу операций")
        st.plotly_chart(ch.city_profile_fig(df, tx_scores), width="stretch", config=ch.STATS_CONFIG)

    with st.expander("Пять правил риска — что и почему считается", expanded=False):
        from core.rules import RULE_META
        for key, meta in RULE_META.items():
            st.markdown(f"- **{meta['label']}** — {meta['description']}")
        st.caption("Вес правила — его вклад в баллы; итоговый скор = сумма сработавших "
                   f"весов (не более 100). Порог подозрительности — {THRESHOLD_SUSPICIOUS}.")

    # ---- Таблица транзакций ----
    ui.section_head("02", "Транзакции",
                    "Найдите подозрительные операции: фильтры, поиск, сортировка по скору. "
                    "Выберите строку — ниже откроются детали и причины.")
    f1, f2, f3 = st.columns([2, 1, 1])
    search = f1.text_input("Поиск: ID, счёт, город", key="tx_search")
    risk_f = f2.selectbox("Уровень риска", ["(все)", "высокий", "средний", "низкий"], key="tx_risk")
    min_amt = f3.number_input("Мин. сумма, ₸", min_value=0, value=0, step=10_000, key="tx_min")

    table = pd.concat([
        df[["transaction_id", "timestamp", "sender_account", "receiver_account",
            "amount", "channel", "city"]],
        tx_scores[["score", "level", "reasons"]],
    ], axis=1)
    if search:
        q = search.strip().lower()
        mask = (
            table["transaction_id"].str.lower().str.contains(q, na=False)
            | table["sender_account"].str.lower().str.contains(q, na=False)
            | table["receiver_account"].str.lower().str.contains(q, na=False)
            | table["city"].str.lower().str.contains(q, na=False)
        )
        table = table[mask]
    if risk_f != "(все)":
        table = table[table["level"] == risk_f]
    if min_amt:
        table = table[table["amount"] >= min_amt]
    table = table.sort_values(["score", "transaction_id"], ascending=[False, True],
                              kind="stable").reset_index(drop=True)

    shape = {"высокий": "■ HIGH", "средний": "□ MED", "низкий": "· LOW"}
    table["Метка"] = table["level"].map(shape)

    if table.empty:
        ui.empty_state("Ничего не найдено",
                        "Под фильтры не попало ни одной транзакции. Ослабьте условия поиска "
                        "или снизьте минимальную сумму.")
        pick = None
    else:
        disp = table.rename(columns={
            "transaction_id": "ID", "timestamp": "Время", "sender_account": "Отправитель",
            "receiver_account": "Получатель", "amount": "Сумма, ₸", "channel": "Канал",
            "city": "Город", "score": "Скор", "reasons": "Причины"})
        disp["Причины"] = disp["Причины"].apply(
            lambda rs: ui.reason_summary(rs, 1) if isinstance(rs, list) and rs else "—")
        disp = disp[["ID", "Время", "Отправитель", "Получатель", "Сумма, ₸", "Метка",
                     "Скор", "Причины"]]
        event = st.dataframe(
            disp,
            column_config={
                "ID": st.column_config.TextColumn("ID", width=88),
                "Отправитель": st.column_config.TextColumn(width=92),
                "Получатель": st.column_config.TextColumn(width=92),
                "Время": st.column_config.DatetimeColumn("Время", format="DD.MM.YYYY HH:mm", width=132),
                "Сумма, ₸": st.column_config.NumberColumn("Сумма, ₸", format="localized", width=96),
                "Скор": st.column_config.NumberColumn("Скор", format="%d", width=60),
                "Метка": st.column_config.TextColumn("Уровень", width=76),
                "Причины": st.column_config.TextColumn("Почему сработало", width="large"),
            },
            width="stretch", height=380, hide_index=True,
            on_select="rerun", selection_mode="single-row", key="tx_table",
        )
        sel_rows = event.selection.rows if event and event.selection else []
        sel_idx = sel_rows[0] if sel_rows and sel_rows[0] < len(table) else 0
        pick = str(table.iloc[sel_idx]["transaction_id"])
        st.caption(f"Строк: {len(table):,}".replace(",", " ")
                   + " · выберите строку флажком слева, чтобы раскрыть детали. "
                   f"Показана: {pick}.")

    if pick:
        st.session_state["selected_tx"] = pick
        ui.section_head("03", "Детали транзакции", "Почему сработали правила и что с этим делать.")
        render_tx_detail(pick, data)

    ui.section_head("05", "Профиль счёта",
                    "Скор счёта, его операции и связи. Выберите счёт — данные обновятся ниже.")
    accounts_all = acc_scores["account_id"].tolist()
    lookup = st.text_input("Найти счёт по ID", key="acc_lookup",
                           placeholder="например, ACC0042")
    if lookup.strip():
        match = _pick_account_from_query(accounts_all, lookup)
        if match and st.session_state.get("acc_pick") != match:
            st.session_state["acc_pick"] = match
        elif not match:
            st.caption("Счёт с таким ID не найден — показан предыдущий выбор.")
    acc_sel = st.selectbox(
        "Выберите счёт", ["(нет)"] + accounts_all, key="acc_pick",
        format_func=lambda a: f"{a} — скор {score_map[a][0]}" if a in score_map else a,
        help="Список отсортирован по риску. Можно печатать ID, чтобы найти счёт.")
    if acc_sel != "(нет)":
        render_account_profile(acc_sel, data)

    ui.disclaimer()


def render_tx_detail(tid: str, data: dict) -> None:
    df, tx_scores = data["df"], data["tx_scores"]
    row = df.set_index("transaction_id").loc[tid]
    sc = tx_scores.set_index("transaction_id").loc[tid]
    score, lvl, reasons = int(sc["score"]), sc["level"], list(sc["reasons"])
    rules = list(sc["rules"]) if "rules" in sc.index else []
    marked = ("tx", tid) in st.session_state["marked"]

    c1, c2 = st.columns([2.4, 1])
    with c1:
        age_val = row.get("sender_account_age_days")
        st.markdown(
            f"""
            <div class="detail-rows">
              <div class="row"><span class="k">Транзакция</span><span class="v">{ui.esc(tid)}</span></div>
              <div class="row"><span class="k">Отправитель</span><span class="v">{ui.esc(row['sender_account'])}</span></div>
              <div class="row"><span class="k">Получатель</span><span class="v">{ui.esc(row['receiver_account'])}</span></div>
              <div class="row"><span class="k">Сумма</span><span class="v">{ui.fmt_amount(row['amount'])} ₸</span></div>
              <div class="row"><span class="k">Время</span><span class="v">{row['timestamp']:%d.%m.%Y %H:%M:%S}</span></div>
              <div class="row"><span class="k">Город · канал</span><span class="v">{ui.esc(row['city'])} · {ui.esc(row['channel'])}</span></div>
              <div class="row"><span class="k">Возраст счёта</span><span class="v">{
                  int(age_val) if pd.notna(age_val) else '—'} дн.</span></div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        st.markdown("**Почему сработали правила**")
        rule_html = ui.rule_reason_list(rules, reasons)
        if rule_html:
            st.markdown(rule_html, unsafe_allow_html=True)
        else:
            st.caption("Причин нет: транзакция не нарушает ни одного правила — скор 0.")
    with c2:
        st.markdown(ui.badge(lvl, score), unsafe_allow_html=True)
        st.write("")
        ui.mark_button("tx", tid, marked)
        pair_n = len(df[(df["sender_account"] == row["sender_account"])
                        & (df["receiver_account"] == row["receiver_account"])])
        st.caption(f"Переводов по маршруту {row['sender_account']} → {row['receiver_account']}: {pair_n}")

    # Связанные транзакции
    s = tx_scores.set_index("transaction_id")
    related = df[(df["transaction_id"] != tid)
                 & ((df["sender_account"].isin([row["sender_account"], row["receiver_account"]]))
                    | (df["receiver_account"].isin([row["sender_account"], row["receiver_account"]])))].copy()
    related["score"] = related["transaction_id"].map(s["score"]).fillna(0).astype(int)
    related = related.sort_values(["score", "timestamp"], ascending=[False, False], kind="stable").head(8)
    with st.expander(f"Связанные транзакции (затрагивают те же счета): {len(related)}", expanded=False):
        if related.empty:
            st.caption("Других операций с участием этих счетов нет.")
        else:
            st.dataframe(
                related[["transaction_id", "timestamp", "sender_account", "receiver_account",
                         "amount", "score"]].rename(columns={
                    "transaction_id": "ID", "timestamp": "Время", "sender_account": "Отправитель",
                    "receiver_account": "Получатель", "amount": "Сумма, ₸", "score": "Скор"}),
                column_config={
                    "Время": st.column_config.DatetimeColumn(format="DD.MM.YYYY HH:mm"),
                    "Сумма, ₸": st.column_config.NumberColumn(format="localized"),
                    "Скор": st.column_config.NumberColumn(format="%d"),
                },
                width="stretch", height=min(35 * len(related) + 38, 300), hide_index=True,
            )


def render_account_profile(acc: str, data: dict) -> None:
    df, tx_scores, acc_scores = data["df"], data["tx_scores"], data["acc_scores"]
    score, reasons = data["score_map"][acc]
    lvl = level(score)
    marked = ("acc", acc) in st.session_state["marked"]
    in_tx = df[df["receiver_account"] == acc]
    out_tx = df[df["sender_account"] == acc]
    in_chains = [c for c in data["chains"] if acc in c["accounts"]]

    c1, c2 = st.columns([2.4, 1])
    with c1:
        st.markdown(
            f"""
            <div class="detail-rows">
              <div class="row"><span class="k">Счёт</span><span class="v">{ui.esc(acc)}</span></div>
              <div class="row"><span class="k">Входящие</span><span class="v">{len(in_tx)} {ui.plural(len(in_tx), 'перевод', 'перевода', 'переводов')} · {ui.fmt_amount(in_tx['amount'].sum())} ₸</span></div>
              <div class="row"><span class="k">Исходящие</span><span class="v">{len(out_tx)} {ui.plural(len(out_tx), 'перевод', 'перевода', 'переводов')} · {ui.fmt_amount(out_tx['amount'].sum())} ₸</span></div>
              <div class="row"><span class="k">Контрагенты</span><span class="v">{in_tx['sender_account'].nunique()} {ui.plural(in_tx['sender_account'].nunique(), 'отправитель', 'отправителя', 'отправителей')} · {out_tx['receiver_account'].nunique()} {ui.plural(out_tx['receiver_account'].nunique(), 'получатель', 'получателя', 'получателей')}</span></div>
              <div class="row"><span class="k">Цепочек с участием</span><span class="v">{len(in_chains)}</span></div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        st.markdown("**Почему этот скор**")
        if reasons:
            st.markdown(ui.plain_reason_list(reasons), unsafe_allow_html=True)
        else:
            st.caption("Правила не сработали: поведение счёта близко к обычному.")
    with c2:
        st.markdown(ui.badge(lvl, score), unsafe_allow_html=True)
        st.write("")
        ui.mark_button("acc", acc, marked)
        st.download_button(
            "Отчёт по счёту (CSV)",
            data=account_report_csv(df, tx_scores, acc_scores, data["chains"], acc),
            file_name=f"report_{acc}.csv", mime="text/csv", width="stretch",
            help="Скор и причины, все операции счёта, участие в цепочках.")

    if not in_tx.empty or not out_tx.empty:
        ui.chart_head("Движение денег по счёту по дням",
                      "вверх — поступления, вниз — исходящие (белым — высокий риск)")
        st.plotly_chart(ch.account_flow_fig(df, tx_scores, acc), width="stretch",
                        config=ch.STATS_CONFIG)

    st.markdown("**Что говорят связи**")
    for line in explain_relations(df, acc, tx_scores, data["graph"],
                                  marked_accounts={i for (k, i) in st.session_state["marked"] if k == "acc"}):
        st.markdown(f"- {line}")

    acc_tx = df[(df["sender_account"] == acc) | (df["receiver_account"] == acc)]
    tx_view = acc_tx[["transaction_id", "timestamp", "sender_account", "receiver_account",
                      "amount", "city"]].merge(
        tx_scores[["transaction_id", "score", "level"]], on="transaction_id", how="left")
    tx_view = tx_view.sort_values(["score", "transaction_id"], ascending=[False, True],
                                  kind="stable").rename(columns={
        "transaction_id": "ID", "timestamp": "Время", "sender_account": "Отправитель",
        "receiver_account": "Получатель", "amount": "Сумма, ₸", "city": "Город",
        "score": "Скор", "level": "Уровень"})
    st.dataframe(
        tx_view,
        column_config={
            "ID": st.column_config.TextColumn("ID", width="small"),
            "Время": st.column_config.DatetimeColumn("Время", format="DD.MM.YYYY HH:mm"),
            "Сумма, ₸": st.column_config.NumberColumn("Сумма, ₸", format="localized"),
            "Скор": st.column_config.NumberColumn("Скор", format="%d"),
        },
        width="stretch", height=min(35 * len(tx_view) + 38, 320), hide_index=True,
    )


# ============================ Вкладка «Граф связей» ==========================


def _apply_graph_center(acc: str | None) -> None:
    """Клик по узлу — сделать счёт центром исследования (сброс связи и селекта)."""
    if acc:
        st.session_state["graph_focus"] = acc
        st.session_state["graph_edge"] = None
        st.session_state["graph_chain"] = None
        st.session_state["graph_nonce"] = st.session_state.get("graph_nonce", 0) + 1


def _reset_graph() -> None:
    st.session_state["global_search"] = ""
    st.session_state["graph_nonce"] = st.session_state.get("graph_nonce", 0) + 1
    st.session_state["graph_edge"] = None
    st.session_state["graph_focus"] = None
    st.session_state.pop(CHAIN_GRAPH_VIEW, None)
    for k, v in GRAPH_DEFAULTS.items():
        st.session_state[k] = list(v) if isinstance(v, list) else v


def _filter_df_for_graph(df: pd.DataFrame, date_range, min_amount: float) -> pd.DataFrame:
    part = df
    if date_range and len(date_range) == 2 and date_range[0] is not None:
        end = pd.Timestamp(date_range[1]) + pd.Timedelta(days=1)
        part = part[(part["timestamp"] >= pd.Timestamp(date_range[0])) & (part["timestamp"] < end)]
    if min_amount and float(min_amount) > 0:
        part = part[part["amount"] >= float(min_amount)]
    return part


def tab_graph(data: dict, file_bytes: bytes, query: str) -> None:
    df = data["df"]
    score_map = data["score_map"]
    acc_scores = data["acc_scores"]
    accounts_all = acc_scores["account_id"].tolist()

    for k, v in GRAPH_DEFAULTS.items():
        if k not in st.session_state:
            st.session_state[k] = list(v) if isinstance(v, list) else v

    ui.section_head("01", "Граф связей",
                    "Сеть счетов вокруг выбранного центра. Клик по узлу — исследовать его "
                    "связи; клик по линии — открыть переводы между парой счетов.")

    # Центр: глобальный поиск (только в момент изменения запроса) > сохранённый
    # центр > счёт с максимальным риском.
    q_now = (query or "").strip()
    cand = None
    if q_now and q_now != st.session_state.get("_graph_query_applied"):
        cand = _pick_account_from_query(accounts_all, query)
        st.session_state["_graph_query_applied"] = q_now
        if cand:
            st.session_state["graph_focus"] = cand
            st.session_state["graph_edge"] = None
            st.session_state["graph_chain"] = None
            st.session_state["graph_nonce"] = st.session_state.get("graph_nonce", 0) + 1
    elif not q_now:
        st.session_state["_graph_query_applied"] = ""
    acc_sel = st.session_state.get("graph_focus") or accounts_all[0]
    if acc_sel not in score_map:
        acc_sel = accounts_all[0]
    if cand:
        st.caption(f"Найдено по запросу «{query}»: {cand}. Кликните по узлу или выберите "
                   "другой счёт в списке, чтобы продолжить исследование.")
    elif q_now and st.session_state.get("_graph_query_applied") == q_now and cand is None:
        pass

    f1, f2, f3 = st.columns([2.4, 1.2, 1.0])
    with f1:
        st.selectbox("Счёт-центр", options=accounts_all,
                     index=accounts_all.index(acc_sel),
                     format_func=lambda a: f"{a} — скор {score_map.get(a, (0, []))[0]}",
                     key=f"graph_acc_{st.session_state.get('graph_nonce', 0)}",
                     on_change=lambda: st.session_state.update(
                         graph_focus=st.session_state[f"graph_acc_{st.session_state.get('graph_nonce', 0)}"],
                         graph_edge=None, graph_chain=None),
                     help="Центр исследования: показываются его контрагенты и их связи.")
    with f2:
        st.radio("Шаги", [1, 2], horizontal=True, format_func=lambda d: f"{d} шаг",
                 key="graph_depth",
                 help="1 — прямые соседи счёта, 2 — соседи соседей (граф будет плотнее).")
    with f3:
        st.write("")
        st.button("Сбросить граф", width="stretch", on_click=_reset_graph,
                  help="Вернуть стартовый вид: центр — счёт с максимальным риском, "
                       "фильтры по умолчанию.")

    dmin = df["timestamp"].min().date()
    dmax = df["timestamp"].max().date()
    if st.session_state.get("graph_date") is None:
        st.session_state["graph_date"] = (dmin, dmax)
    f4, f5, f6, f7 = st.columns([1.35, 1.35, 1.7, 0.9])
    with f4:
        st.date_input("Период", min_value=dmin, max_value=dmax,
                      key="graph_date", format="DD.MM.YYYY",
                      help="В граф и таблицы связей попадают только переводы за выбранный период.")
    with f5:
        st.slider("Мин. сумма перевода, ₸", 0, 500_000, step=10_000, key="graph_min_amt",
                  help="Скрыть мелкие переводы, чтобы граф не засорялся.")
    with f6:
        st.multiselect("Уровни риска соседей", ["высокий", "средний", "низкий"],
                       key="graph_risk",
                       help="Показывать соседей только выбранных уровней; центр остаётся всегда.")
    with f7:
        st.write("")
        st.toggle("Суммы на связях", key="graph_show_amt")

    risk_tuple = tuple(st.session_state["graph_risk"]) or None
    depth = int(st.session_state["graph_depth"])
    min_amt = float(st.session_state["graph_min_amt"])
    date_range = st.session_state["graph_date"]
    if isinstance(date_range, pd.Timestamp):
        date_range = (date_range.date(), date_range.date())
    if not date_range or len(date_range) != 2 or date_range[0] is None or date_range[1] is None:
        date_range = (dmin, dmax)

    period_graph, part = build_period_graph(
        df, data["tx_scores"], score_map,
        start=date_range[0], end=date_range[1], min_amount=min_amt,
    )
    if part.empty:
        ui.empty_state("За выбранный период и фильтры переводов нет",
                       "Ослабьте условия: расширьте период или снизьте минимальную сумму.")
        ui.disclaimer()
        return
    if acc_sel not in set(part["sender_account"]) | set(part["receiver_account"]):
        st.info(f"Счёт {acc_sel} не участвует в переводах за выбранный период. "
                "Выберите другой счёт-центр или расширьте период.")

    chain_view = st.session_state.get("graph_chain")
    if chain_view:
        chain_view = [a for a in chain_view if a in period_graph]
    if chain_view and len(chain_view) >= 2:
        sub = chain_subgraph(period_graph, chain_view, max_nodes=24)
        st.markdown(
            '<div class="note-box">Режим цепочки: показаны участники выбранной цепочки и '
            'их ближайшие связи. Чтобы выйти из режима, выберите другой счёт-центр, '
            'нажмите на узел или «Сбросить граф».</div>',
            unsafe_allow_html=True,
        )
    else:
        chain_view = None
        sub = neighbors_subgraph(period_graph, acc_sel, depth=depth,
                                 risk_filter=risk_tuple, score_map=score_map)

    graph_col, panel_col = st.columns([1.5, 1])
    with graph_col:
        show_amounts = bool(st.session_state["graph_show_amt"])
        graph_height = 340 if sub.number_of_nodes() <= 6 else 520
        fig, meta = ch.graph_figure(
            sub, score_map, acc_sel,
            chain_accounts=chain_view,
            show_amounts=show_amounts,
            selected_edge=st.session_state.get("graph_edge"),
            view_key=f"graph-{st.session_state.get('graph_nonce', 0)}-{len(sub)}-{bool(chain_view)}",
            height=graph_height,
        )
        event = st.plotly_chart(fig, width="stretch", config=ch.GRAPH_CONFIG,
                                on_select="rerun", key="graph_plotly")
        clicked = ch.extract_graph_selection(event, meta, current_center=acc_sel)
        if clicked and clicked[0] == "node":
            _apply_graph_center(clicked[1])
            st.rerun()
        elif clicked and clicked[0] == "edge":
            st.session_state["graph_edge"] = (clicked[1], clicked[2])
            st.rerun()

        st.markdown(ui.graph_legend(), unsafe_allow_html=True)
        note = (f"Узлов: {sub.number_of_nodes()} · связей: {sub.number_of_edges()}")
        if sub.graph.get("truncated"):
            note += f" · показаны самые значимые (полный размер: {sub.graph.get('total_nodes')})"
        st.caption(note + " · наведите курсор на узел или связь для подробностей; "
                          "колесо — масштаб, перетаскивание — сдвиг, двойной клик — сброс вида.")

    with panel_col:
        render_graph_panel(acc_sel, data, sub)

    # Панель выбранной связи
    sel_edge = st.session_state.get("graph_edge")
    if sel_edge:
        render_edge_panel(sel_edge[0], sel_edge[1], data, part)

    # Альтернатива плотному графу — таблица контрагентов
    dense = sub.number_of_edges() > 24
    ui.section_head("02", "Связи счёта" + (" (таблица вместо плотного графа)" if dense else ""),
                    "Все контрагенты счёта, отсортированные по объёму: суммы, направления, "
                    "максимальный скор операции.")
    st.caption(f"Период: {date_range[0]:%d.%m.%Y} — {date_range[1]:%d.%m.%Y} · "
               f"мин. сумма: {ui.fmt_amount(min_amt)} ₸")
    st.dataframe(
        counterparties_table(part, acc_sel, data["tx_scores"]),
        column_config={
            "account": st.column_config.TextColumn("Счёт", width="small"),
            "direction": st.column_config.TextColumn("Направление", width="small"),
            "n_tx": st.column_config.NumberColumn("Переводов", format="%d", width="small"),
            "total": st.column_config.NumberColumn("Сумма, ₸", format="localized"),
            "last_ts": st.column_config.TextColumn("Последняя операция"),
            "max_score": st.column_config.NumberColumn("Макс. скор", format="%d", width="small"),
        },
        width="stretch", height=280, hide_index=True,
    )
    ui.disclaimer()


def render_graph_panel(acc: str, data: dict, sub) -> None:
    df, tx_scores, score_map = data["df"], data["tx_scores"], data["score_map"]
    score, reasons = score_map[acc]
    marked = ("acc", acc) in st.session_state["marked"]
    in_tx = df[df["receiver_account"] == acc]
    out_tx = df[df["sender_account"] == acc]

    st.markdown(f"**Обзор счёта** &nbsp; {ui.badge(level(score), score)}", unsafe_allow_html=True)
    ui.stat_band([
        {"value": str(len(in_tx)), "label": "Входящих"},
        {"value": str(len(out_tx)), "label": "Исходящих"},
        {"value": ui.fmt_amount(in_tx["amount"].sum()), "label": "Получено, ₸"},
        {"value": ui.fmt_amount(out_tx["amount"].sum()), "label": "Отправлено, ₸"},
    ], variant="compact")
    st.markdown("**Что означают связи**")
    for line in explain_relations(df, acc, tx_scores, data["graph"],
                                  marked_accounts={i for (k, i) in st.session_state["marked"] if k == "acc"}):
        st.markdown(f"- {line}")
    cp = counterparties_table(df, acc, tx_scores).head(3)
    if not cp.empty:
        st.markdown("**Основные контрагенты**")
        for r in cp.itertuples():
            st.markdown(
                f'<div class="side-metric"><span class="k"><code>{ui.esc(r.account)}</code> · {ui.esc(r.direction)}</span>'
                f'<span class="v">{ui.fmt_amount(r.total)} ₸</span></div>',
                unsafe_allow_html=True,
            )
    if reasons:
        with st.expander("Правила, сработавшие по счёту"):
            st.markdown(ui.plain_reason_list(reasons), unsafe_allow_html=True)
    ui.mark_button("acc", acc, marked)
    n_sus = sum(1 for n in sub.nodes if score_map.get(n, (0, []))[0] >= THRESHOLD_SUSPICIOUS)
    st.caption(f"В этом фрагменте сети: {n_sus} "
               f"{ui.plural(n_sus, 'счёт', 'счёта', 'счетов')} с высоким риском.")


def render_edge_panel(u: str, v: str, data: dict, part: pd.DataFrame) -> None:
    txs = edge_transactions(part, data["tx_scores"], u, v)
    if txs.empty:
        return
    total = float(txs["amount"].sum())
    max_score = int(txs["score"].max())
    st.markdown(
        f"""
        <div class="edge-panel">
          <div class="edge-head">
            <span class="edge-title">{ui.esc(u)} → {ui.esc(v)}</span>
            {ui.badge(level(max_score), max_score)}
          </div>
          <div class="side-metric"><span class="k">Переводов между счетами</span>
            <span class="v">{len(txs)}</span></div>
          <div class="side-metric"><span class="k">Суммарно</span>
            <span class="v">{ui.fmt_amount(total)} ₸</span></div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    disp = txs[["transaction_id", "timestamp", "amount", "channel", "city",
                "score", "level", "reasons"]].copy()
    disp["reasons"] = disp["reasons"].apply(ui.reason_summary)
    st.dataframe(
        disp.rename(columns={
            "transaction_id": "ID", "timestamp": "Время", "amount": "Сумма, ₸",
            "channel": "Канал", "city": "Город", "score": "Скор", "level": "Уровень",
            "reasons": "Почему сработало"}),
        column_config={
            "Время": st.column_config.DatetimeColumn("Время", format="DD.MM.YYYY HH:mm"),
            "Сумма, ₸": st.column_config.NumberColumn("Сумма, ₸", format="localized"),
            "Скор": st.column_config.NumberColumn("Скор", format="%d"),
            "Почему сработало": st.column_config.TextColumn(width="large"),
        },
        width="stretch", height=min(35 * len(txs) + 38, 260), hide_index=True,
    )
    st.caption("Переводы между выбранной парой счетов, свежие сверху. "
               "Выберите строку в таблице «Транзакции» на вкладке «Анализ», "
               "чтобы увидеть причины каждой операции.")


# ============================ Вкладка «Цепочки» ==============================


def tab_chains(data: dict) -> None:
    chains = data["chains"]
    score_map = data["score_map"]

    ui.section_head("01", "Возможные цепочки перевода денег через посредников",
                    "Серии переводов, где каждый следующий отправлен в течение 60 минут "
                    "после предыдущего, а сумма сохраняется примерно на 70–105%. Такая "
                    "схема характерна для транзита средств через счета-посредники (дропов).",
                    right=f"найдено: {len(chains)}")

    st.markdown('<div class="note-box">Цепочка — <strong>аналитический сигнал для проверки</strong>, '
                'а не доказательство нарушения: у серии быстрых переводов всегда могут быть '
                'легальные причины. Решение принимает аналитик.</div>', unsafe_allow_html=True)

    if not chains:
        ui.empty_state("Цепочек не найдено",
                        "В этом датасете нет характерных серий «получил → сразу отправил дальше» "
                        "с сохранением суммы. Загрузите другой файл или ослабьте ожидания.")
        ui.disclaimer()
        return

    for n, chain in enumerate(chains, start=1):
        inter = chain["accounts"][1:-1]
        max_score = max((score_map.get(a, (0, []))[0] for a in chain["accounts"]), default=0)
        n_sus = sum(1 for a in chain["accounts"]
                    if score_map.get(a, (0, []))[0] >= THRESHOLD_SUSPICIOUS)
        header = (f"{chain['chain_id']} · посредников {len(inter)} · "
                  f"вход {ui.fmt_amount(chain['amount'])} ₸ · "
                  f"всего {ui.fmt_amount(chain['total_transferred'])} ₸ · "
                  f"{len(chain['transaction_ids'])} "
                  f"{ui.plural(len(chain['transaction_ids']), 'перевод', 'перевода', 'переводов')} · "
                  f"{chain['hours']} ч · макс. скор {max_score}")
        with st.expander(header):
            st.markdown(
                f"""
                <div class="metric-grid" style="margin-bottom:16px">
                  <div class="cell"><div class="v">{len(inter)}</div><div class="k">Посредников</div></div>
                  <div class="cell"><div class="v">{ui.fmt_amount(chain['amount'])}</div><div class="k">Сумма входа, ₸</div></div>
                  <div class="cell"><div class="v">{ui.fmt_amount(chain['total_transferred'])}</div><div class="k">Всего по цепочке, ₸</div></div>
                  <div class="cell"><div class="v">{chain['hours']}</div><div class="k">Длительность, ч</div></div>
                  <div class="cell"><div class="v">{chain['leakage_pct']}%</div><div class="k">Доходит до конца</div></div>
                  <div class="cell"><div class="v">{max_score}</div><div class="k">Макс. скор в цепочке</div></div>
                </div>
                """,
                unsafe_allow_html=True,
            )
            st.markdown(ui.chain_flow_html(chain["accounts"], score_map), unsafe_allow_html=True)
            st.write("")

            enriched = data.get("chain_details", {}).get(chain["chain_id"])
            why = [
                f"Каждый следующий перевод отправлен в течение 60 минут после получения "
                f"предыдущего: {len(chain['accounts'])} "
                f"{ui.plural(len(chain['accounts']), 'счёт', 'счёта', 'счетов')} передают деньги "
                f"по цепочке за {chain['hours']:g} ч.",
                f"Сумма каждого следующего перевода — 70–105% предыдущей; до конечного "
                f"получателя доходит {chain['leakage_pct']}% стартовой суммы.",
                f"Высокий риск (скор ≥ {THRESHOLD_SUSPICIOUS}): {n_sus} из {len(chain['accounts'])} "
                f"{ui.plural(n_sus, 'счёт-участник', 'счёта-участника', 'счетов-участников')}; "
                f"максимальный скор транзакции в цепочке — {max_score}.",
            ]
            st.markdown("**Почему цепочка найдена**")
            st.markdown(ui.plain_reason_list(why), unsafe_allow_html=True)

            if enriched:
                st.markdown("**Пошаговая лента переводов**")
                st.markdown(ui.chain_timeline_html(enriched), unsafe_allow_html=True)
                gaps = [s["gap_min"] for s in enriched["steps"] if s.get("gap_min") is not None]
                if gaps:
                    st.caption(f"Интервалы между переводами: от {min(gaps)} до {max(gaps)} мин. "
                               "Деньги почти не задерживаются на промежуточных счетах.")

            sub = chain_subgraph(data["graph"], chain["accounts"], max_nodes=24)
            for node in sub.nodes:
                sub.nodes[node]["score"] = score_map.get(node, (0, []))[0]
            col_g, col_btn = st.columns([4, 1])
            with col_g:
                fig, _ = ch.chain_graph_figure(
                    sub, score_map, chain["accounts"], height=340,
                    view_key=f"chain-{chain['chain_id']}",
                )
                st.plotly_chart(fig, width="stretch", config=ch.GRAPH_CONFIG)
            with col_btn:
                st.write("")
                def _open_chain_in_graph(accounts=chain["accounts"]):
                    st.session_state.update(
                        global_search="", graph_focus=accounts[0], graph_edge=None,
                        graph_depth=1, graph_chain=list(accounts),
                        graph_nonce=st.session_state.get("graph_nonce", 0) + 1,
                    )
                    st.session_state["_graph_query_applied"] = ""

                if st.button(
                    "Открыть в графе",
                    key=f"chain_to_graph_{chain['chain_id']}",
                    on_click=_open_chain_in_graph,
                    help=f"Сделать {chain['accounts'][0]} центром сети на вкладке «Граф связей».",
                    width="stretch",
                ):
                    ui.goto_tab(2)
                st.button(
                    "Обсудить с ИИ",
                    key=f"chain_ai_{chain['chain_id']}",
                    on_click=lambda cid=chain["chain_id"]: st.session_state.update(
                        selected_chain=cid
                    ),
                    help="Подставить эту цепочку в контекст ИИ-ассистента (черновик для аналитика).",
                    width="stretch",
                )
                for a in chain["accounts"]:
                    if score_map.get(a, (0, []))[0] >= THRESHOLD_SUSPICIOUS:
                        ui.mark_button("acc", a, ("acc", a) in st.session_state["marked"],
                                       label=f"Проверить {a}", width="stretch")
            st.caption("Счета с усиленной обводкой — участники цепочки; белые узлы — высокий риск. "
                       "Проверьте, не используются ли счета для транзита, и только затем "
                       "принимайте решение.")
    ui.disclaimer()


# ============================ ИИ-ассистент ====================================


def _clear_ai_chat() -> None:
    st.session_state["ai_messages"] = []


def render_assistant(data: dict, file_bytes: bytes) -> None:
    """Optional, privacy-safe analyst assistant panel (below the main tabs)."""
    cfg = assistant.public_config()
    status = f"настроен · {cfg['model']}" if cfg["configured"] else "не настроен"
    with st.expander(f"ИИ-ассистент · Черновик для аналитика · {status}", expanded=False):
        st.caption(
            "Опциональный слой объяснений поверх детерминированного анализа. "
            "ИИ не меняет риск-скоры, правила, транзакции и результаты экспорта "
            "и не принимает решений за аналитика."
        )

        if not cfg["configured"]:
            st.info(assistant.MISSING_CONFIG_MESSAGE)
            st.markdown(
                "**Streamlit Secrets** (пример без реальных значений):\n"
                "```toml\n"
                "TRACE_LLM_API_KEY = \"your-api-key\"\n"
                "TRACE_LLM_BASE_URL = \"https://provider.example/v1\"\n"
                "TRACE_LLM_MODEL = \"your-model-name\"\n"
                "TRACE_LLM_TIMEOUT = 30\n"
                "```\n"
                "Локально задайте их в `.streamlit/secrets.toml`, в Streamlit Cloud — "
                "в **App settings → Secrets**. Поддерживается также секция `[llm]`. "
                "Детерминированный AML-анализ, граф, цепочки и экспорт продолжают "
                "работать без ИИ."
            )
            return

        st.caption(
            f"Провайдер: OpenAI-совместимый API · модель `{cfg['model']}` · "
            f"таймаут {cfg['timeout']:g} с. В запрос передаются только обезличенные "
            "агрегаты: псевдонимы вместо ID, баллы, классы правил, приблизительные "
            "суммы и счётчики. Города, каналы, точные даты и исходный CSV не передаются."
        )

        # Reset conversation when a different dataset is loaded.
        sig = hashlib.sha256(file_bytes).hexdigest()[:16]
        prev_sig = st.session_state.get("_ai_dataset_sig")
        if prev_sig is None:
            st.session_state["_ai_dataset_sig"] = sig
        elif prev_sig != sig:
            st.session_state["_ai_dataset_sig"] = sig
            st.session_state["ai_messages"] = []
            for key in ("ai_tx_sel", "ai_acc_sel", "ai_chain_sel", "ai_input",
                        "_ai_auto_tx", "_ai_auto_acc", "_ai_auto_chain"):
                st.session_state.pop(key, None)

        df = data["df"]
        tx_scores = data["tx_scores"]
        acc_scores = data["acc_scores"]
        score_map = data["score_map"]
        chains = data["chains"]
        tx_score_by_id = dict(zip(tx_scores["transaction_id"].astype(str), tx_scores["score"]))

        tx_order = tx_scores.assign(_tid=tx_scores["transaction_id"].astype(str)).sort_values(
            ["score", "_tid"], ascending=[False, True], kind="stable"
        )["_tid"].tolist()
        tx_options = ["—"] + tx_order
        acc_options = ["—"] + acc_scores["account_id"].astype(str).tolist()
        chain_options = ["—"] + [c["chain_id"] for c in chains]

        # Prefill from the currently selected investigation (or dataset overview).
        preferred_tx = st.session_state.get("selected_tx")
        if preferred_tx not in tx_options or preferred_tx == "—":
            preferred_tx = "—"
        preferred_acc = st.session_state.get("acc_pick")
        if preferred_acc not in acc_options or preferred_acc == "—":
            preferred_acc = st.session_state.get("graph_focus")
        if preferred_acc not in acc_options or preferred_acc == "—":
            preferred_acc = "—"
        preferred_chain = st.session_state.get("selected_chain")
        if preferred_chain not in chain_options or preferred_chain == "—":
            preferred_chain = "—"

        for key, options, auto_key, auto_val in (
            ("ai_tx_sel", tx_options, "_ai_auto_tx", preferred_tx),
            ("ai_acc_sel", acc_options, "_ai_auto_acc", preferred_acc),
            ("ai_chain_sel", chain_options, "_ai_auto_chain", preferred_chain),
        ):
            last_auto = st.session_state.get(auto_key)
            current = st.session_state.get(key)
            if current not in options:
                st.session_state[key] = auto_val
            elif last_auto is not None and current == last_auto and auto_val != last_auto:
                st.session_state[key] = auto_val
            st.session_state[auto_key] = auto_val

        c1, c2, c3 = st.columns(3)
        with c1:
            tx_choice = st.selectbox(
                "Транзакция в контексте", tx_options, key="ai_tx_sel",
                format_func=lambda t: "— (обзор датасета)" if t == "—"
                else f"{t} · скор {int(tx_score_by_id.get(t, 0))}",
            )
        with c2:
            acc_choice = st.selectbox(
                "Счёт в контексте", acc_options, key="ai_acc_sel",
                format_func=lambda a: "— (не выбран)" if a == "—"
                else f"{a} · скор {score_map.get(a, (0, []))[0]}",
            )
        with c3:
            chain_choice = st.selectbox(
                "Цепочка в контексте", chain_options, key="ai_chain_sel",
                format_func=lambda cid: "— (не выбрана)" if cid == "—" else cid,
            )

        tx_id = None if tx_choice == "—" else tx_choice
        account_id = None if acc_choice == "—" else acc_choice
        chain_id = None if chain_choice == "—" else chain_choice
        ctx_parts = []
        if tx_id:
            ctx_parts.append(f"транзакция {tx_id}")
        if account_id:
            ctx_parts.append(f"счёт {account_id}")
        if chain_id:
            ctx_parts.append(f"цепочка {chain_id}")
        ctx_label = ", ".join(ctx_parts) or "обзор датасета"
        st.markdown(
            f'<div class="ai-context-meta">Контекст запроса: {ui.esc(ctx_label)}'
            " · локально подставляются выбранные объекты; в ИИ уходят только псевдонимы</div>",
            unsafe_allow_html=True,
        )

        st.markdown('<div class="k-label ai-suggest-label">Подсказки вопросов</div>',
                    unsafe_allow_html=True)
        sugg_cols = st.columns(2)
        for i, question in enumerate(assistant.SUGGESTED_QUESTIONS):
            with sugg_cols[i % 2]:
                if st.button(question, key=f"ai_suggest_{i}", width="stretch"):
                    st.session_state["ai_input"] = question
                    st.rerun()

        messages = st.session_state.setdefault("ai_messages", [])
        hist_col, clear_col = st.columns([4, 1])
        with hist_col:
            st.markdown('<div class="k-label" style="margin-top:8px">Диалог</div>',
                        unsafe_allow_html=True)
        with clear_col:
            st.button("Очистить диалог", key="ai_clear", on_click=_clear_ai_chat,
                      disabled=not messages, width="stretch")
        if messages:
            for msg in messages:
                role = "user" if msg.get("role") == "user" else "assistant"
                with st.chat_message(role):
                    meta = ("Аналитик · " if role == "user" else "")
                    if msg.get("context"):
                        meta += f"Контекст: {msg['context']}"
                    if meta:
                        st.caption(meta)
                    st.markdown(msg.get("content", ""))
        else:
            st.caption("История диалога пуста. Выберите контекст, задайте вопрос "
                       "или нажмите на подсказку выше.")

        error_text = None
        with st.form("ai_chat_form", clear_on_submit=True):
            question = st.text_area(
                "Вопрос к ассистенту", key="ai_input", height=86,
                placeholder="Например: Почему эта транзакция получила высокий риск-скор?",
                label_visibility="collapsed",
            )
            submit_col, hint_col = st.columns([1, 4])
            submitted = submit_col.form_submit_button("Отправить", type="primary",
                                                      width="stretch")
            hint_col.caption("Ответ ИИ — черновик для аналитика и требует проверки.")

        if submitted:
            q = (question or "").strip()
            if not q:
                error_text = "Введите вопрос для ИИ-ассистента."
            else:
                context, redactions = assistant.prepare_context_bundle(
                    df, tx_scores, acc_scores, chains,
                    tx_id=tx_id, account_id=account_id, chain_id=chain_id,
                    chain_details=data.get("chain_details"),
                )
                history = [
                    {"role": m.get("role", "user"), "content": m.get("raw", m.get("content", ""))}
                    for m in messages
                ]
                with st.spinner("ИИ готовит черновик ответа…"):
                    result = assistant.ask(q, context, history=history, redactions=redactions)
                if result.ok:
                    messages.append({
                        "role": "user", "content": q, "context": ctx_label,
                        "raw": q,
                    })
                    messages.append({
                        "role": "assistant", "content": result.text,
                        "context": ctx_label, "raw": result.raw or result.text,
                    })
                    st.rerun()
                else:
                    error_text = result.error
        if error_text:
            st.error(error_text)


# ============================ Точка входа =====================================


def main() -> None:
    st.set_page_config(page_title="TRACE Lite", page_icon=str(ROOT / "assets" / "favicon.svg"),
                       layout="wide")
    st.session_state.setdefault("marked", {})
    st.session_state.setdefault("llm_draft", {})
    st.session_state.setdefault("ai_messages", [])
    st.session_state.setdefault("winter_theme", True)
    st.session_state.setdefault("selected_tx", None)
    st.session_state.setdefault("selected_chain", None)

    seasonal = bool(st.session_state.get("winter_theme", True))
    ui.inject_css(seasonal=seasonal)
    with st.sidebar:
        st.markdown(ui.sidebar_brand(seasonal=seasonal), unsafe_allow_html=True)
        st.caption("Детерминированный AML-анализ для банковского аналитика.")

    # Загрузчик живёт на вкладке «Данные» (ключ uploader); его значение
    # сохраняется в session_state, поэтому доступно до отрисовки вкладок.
    hero_file = st.session_state.get("uploader")
    if hero_file is not None and hasattr(hero_file, "getvalue"):
        file_bytes, source_name = hero_file.getvalue(), hero_file.name
    else:
        file_bytes, source_name = DEMO_PATH.read_bytes(), f"{DEMO_PATH.name} (демо)"

    data, load_error = None, None
    try:
        data = run_pipeline(file_bytes)
    except ValueError as exc:
        load_error = str(exc)
    except Exception as exc:  # непредвиденный формат не роняет приложение
        load_error = f"Не удалось обработать файл ({type(exc).__name__}: {exc})."

    query = sidebar(data, source_name, load_error)

    if seasonal:
        st.markdown(ui.snow_overlay_html(), unsafe_allow_html=True)

    tabs = st.tabs(["Данные", "Анализ", "Граф связей", "Цепочки"])
    with tabs[0]:
        ui.hero_upload_panel()
        if data is None:
            st.error(f"**Не удалось загрузить файл.** {load_error}")
            st.info(SCHEMA_HINT)
            with st.expander("Как исправить файл", expanded=True):
                st.markdown(
                    "- Сохраните таблицу как **CSV в кодировке UTF-8** (запятая — разделитель).\n"
                    "- Проверьте заголовок: обязательные колонки — transaction_id, timestamp, "
                    "sender_account, receiver_account, amount.\n"
                    "- Суммы — числа больше нуля; даты — распознаваемый формат.\n"
                    "- Строки с битыми значениями не ломают анализ: они исключаются, "
                    "а отчёт покажет, сколько и почему.")
            ui.disclaimer()
        else:
            tab_data(data)

    if data is None:
        for tab in tabs[1:]:
            with tab:
                ui.empty_state("Данные не загружены",
                               "Загрузите корректный CSV на вкладке «Данные» — после этого "
                               "здесь появятся анализ, граф связей и цепочки.")
                ui.disclaimer()
        return

    # Детали цепочек считаются один раз и складываются в кэш конвейера.
    if "chain_details" not in data:
        from core.graph import enrich_chains
        data["chain_details"] = {
            c["chain_id"]: c for c in enrich_chains(data["df"], data["chains"],
                                                    data["tx_scores"], data["score_map"])
        }

    with tabs[1]:
        tab_analysis(data)
    with tabs[2]:
        tab_graph(data, file_bytes, query)
    with tabs[3]:
        tab_chains(data)

    # Опциональный ИИ-ассистент (вне скоринга; не меняет данные и результаты)
    render_assistant(data, file_bytes)


if __name__ == "__main__":
    main()
