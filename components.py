"""Переиспользуемые UI-примитивы TRACE Lite (только отображение).

Здесь нет логики скоринга: все стили инжектятся из ``assets/style.css``
(единственное место стилей), данные приходят из ``core`` и ``charts``.
"""

from __future__ import annotations

import html
import math
import textwrap
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from core.rules import RULE_META

ROOT = Path(__file__).resolve().parent
CSS_PATH = ROOT / "assets" / "style.css"

VERSION = "2.0"
THRESHOLD = 70

LEVELS_RU = ("низкий", "средний", "высокий")
LEVEL_EN = {"высокий": "HIGH", "средний": "MED", "низкий": "LOW"}

_DISCLAIMER = (
    "Риск-скор — механизм приоритизации, а не доказательство. Обнаруженные "
    "паттерны — аналитический сигнал. Окончательное решение принимает аналитик: "
    "приложение не блокирует счета и не выносит обвинений."
)


def esc(value) -> str:
    """HTML-экранирование любых данных, попавших в разметку (ID, города, имена файлов)."""
    return html.escape(str(value), quote=True)


# ---------------------------------------------------------------------------
# Инъекция стилей и бренд
# ---------------------------------------------------------------------------


def inject_css() -> None:
    st.markdown(f"<style>{CSS_PATH.read_text(encoding='utf-8')}</style>", unsafe_allow_html=True)


def html_out(markup: str) -> None:
    """Выводит HTML-блок без ложных отступов и пустых строк (иначе markdown
    превращает разметку в код-блок)."""
    st.markdown(textwrap.dedent(markup).strip(), unsafe_allow_html=True)


def logo_svg(height: int = 22, with_wordmark: bool = True) -> str:
    """Знак «восходящий след»: ступенчатая траектория перевода, переходящая
    в стрелку роста. Читается одновременно как график, направление и путь денег.

    Композиция: приглушённый квадрат-источник → три ступени вверх → белая
    стрелка. Всё в монохроме, без градиентов и скруглений.
    """
    width = round(height * 36 / 32)
    glyph = (
        f'<svg width="{width}" height="{height}" viewBox="0 0 36 32" '
        'xmlns="http://www.w3.org/2000/svg" aria-hidden="true" focusable="false">'
        '<rect x="0" y="25" width="4" height="4" fill="#8F8F8F"/>'
        '<path d="M2 27 H10 V19 H18 V11 H25" fill="none" stroke="#F5F5F5" '
        'stroke-width="2.6" stroke-linejoin="miter" stroke-linecap="butt"/>'
        '<path d="M23.5 4.5 L34 11 L23.5 17.5 Z" fill="#FFFFFF"/>'
        "</svg>"
    )
    if not with_wordmark:
        return glyph
    return (
        f'<span class="logo-row">{glyph}'
        '<span class="logo-word">TRACE</span>'
        '<span class="logo-lite">lite</span></span>'
    )


def goto_tab(index: int) -> None:
    """Переключает активную вкладку st.tabs клиентским кликом (без перезагрузки).

    Нужен для действий «Показать на графе» из таблицы и цепочек: состояние
    (центр графа, фильтры) уже записано в session_state, остаётся показать вкладку.
    Если браузер запретил доступ к родительскому документу, просто ничего не делает —
    пользователь переходит вручную.
    """
    components.html(
        "<script>(function(){try{"
        "var d=window.parent.document;"
        "var tabs=d.querySelectorAll('section[data-testid=\"stTabs\"] button[data-baseweb=\"tab\"]');"
        f"if(tabs&&tabs[{int(index)}]){{tabs[{int(index)}].click();}}"
        "}catch(e){}})();</script>",
        height=0,
    )


def brand_mark(height: int = 22) -> str:
    return logo_svg(height=height, with_wordmark=True)


# ---------------------------------------------------------------------------
# Мелкие форматтеры
# ---------------------------------------------------------------------------


def fmt_amount(value: float) -> str:
    """Сумма с неразрывными пробелами-разделителями тысяч: 1 234 567."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(number):
        return "—"
    text = f"{number:,.0f}".replace(",", "\u202F")
    return text.replace("-", "−")


def fmt_short(value: float) -> str:
    """Короткая запись крупных сумм: 763 тыс., 1,2 млн."""
    number = float(value)
    if abs(number) >= 1_000_000:
        return f"{number / 1_000_000:.1f}".replace(".", ",").replace(",0", "") + " млн"
    if abs(number) >= 10_000:
        return f"{number / 1000:.0f} тыс."
    if abs(number) >= 1000:
        return f"{number / 1000:.1f}".replace(".", ",").replace(",0", "") + " тыс."
    return f"{number:.0f}"


def fmt_pct(part: float, whole: float, digits: int = 1) -> str:
    if not whole:
        return "0%"
    value = part / whole * 100.0
    text = f"{value:.{digits}f}".rstrip("0").rstrip(".")
    return text.replace(".", ",") + "%"


def plural(n: int, one: str, few: str, many: str) -> str:
    """Русская форма числительного: 1 перевод, 2 перевода, 5 переводов."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def badge(level_name: str, score: int) -> str:
    """Бейдж уровня — кодируется формой и плотностью, не цветом."""
    cls = {"высокий": "badge-high", "средний": "badge-mid", "низкий": "badge-low"}.get(
        level_name, "badge-low"
    )
    short = LEVEL_EN.get(level_name, "LOW")
    return f'<span class="badge {cls}">{int(score)} · {short}</span>'


def badge_compact(level_name: str, score: int) -> str:
    short = LEVEL_EN.get(level_name, "LOW")
    cls = {"высокий": "badge-high", "средний": "badge-mid", "низкий": "badge-low"}.get(
        level_name, "badge-low"
    )
    return f'<span class="badge badge-sm {cls}">{int(score)} {short}</span>'


# ---------------------------------------------------------------------------
# Дисклеймер и заголовки
# ---------------------------------------------------------------------------


def disclaimer(text: str | None = None) -> None:
    st.markdown(
        f'<div class="disclaimer"><span class="d-mark">ДЛЯ АНАЛИТИКА</span>'
        f"<span>{esc(text or _DISCLAIMER)}</span></div>",
        unsafe_allow_html=True,
    )


def tab_header(eyebrow: str, title: str, description: str, meta: str = "") -> None:
    meta_html = f'<div class="tab-meta">{meta}</div>' if meta else ""
    st.markdown(
        f"""
        <div class="tab-head">
          <div class="tab-head-main">
            <div class="eyebrow">{esc(eyebrow)}</div>
            <h2 class="t-title">{esc(title)}</h2>
            <p class="t-lede">{esc(description)}</p>
          </div>
          {meta_html}
        </div>
        """,
        unsafe_allow_html=True,
    )


def section_head(index: str, title: str, description: str = "", right: str = "") -> None:
    desc_html = f'<p class="section-desc">{esc(description)}</p>' if description else ""
    right_html = f'<div class="section-right">{right}</div>' if right else ""
    st.markdown(
        f"""
        <div class="section-head">
          <div class="section-title-wrap">
            <span class="section-index">{esc(index)}</span>
            <div><h3 class="section-title">{esc(title)}</h3>{desc_html}</div>
          </div>
          {right_html}
        </div>
        """,
        unsafe_allow_html=True,
    )


def graph_legend() -> str:
    """Легенда графа: форма и плотность вместо цвета."""
    return (
        '<div class="graph-legend">'
        '<span><span class="lg-dot lg-high"></span>высокий риск · ≥ 70</span>'
        '<span><span class="lg-dot lg-mid"></span>средний · 40–69</span>'
        '<span><span class="lg-dot lg-low"></span>низкий · 0–39</span>'
        '<span><span class="lg-line lg-line-hot"></span>связь с высоким риском</span>'
        '<span><span class="lg-line"></span>обычная связь</span>'
        '<span><span class="lg-arrow">→</span>направление перевода</span>'
        '<span class="lg-note">размер узла — число переводов · толщина линии — объём · '
        "клик по узлу делает его центром, клик по связи открывает переводы</span>"
        "</div>"
    )


def empty_state(title: str, text: str, mark: str = "—") -> None:
    st.markdown(
        f'<div class="empty-state"><div class="empty-mark" aria-hidden="true">{esc(mark)}</div>'
        f'<div><div class="empty-title">{esc(title)}</div>'
        f'<div class="empty-text">{esc(text)}</div></div></div>',
        unsafe_allow_html=True,
    )


def kv_rows(rows: list[tuple[str, str]]) -> str:
    """Список «ключ — значение» с моноширинными значениями."""
    body = "".join(
        f'<div class="row"><span class="k">{esc(k)}</span><span class="v">{esc(v)}</span></div>'
        for k, v in rows
    )
    return f'<div class="detail-rows">{body}</div>'


def composition_html(items: list[dict]) -> str:
    """Компактные горизонтальные полосы состава (каналы, города, правила)."""
    rows = []
    for item in items:
        share = max(0.0, min(1.0, float(item.get("share", 0.0)))) * 100.0
        note = f'<span class="comp-note">{esc(item["note"])}</span>' if item.get("note") else ""
        rows.append(
            f'<div class="comp-row"><div class="comp-head">'
            f'<span class="comp-label">{esc(item.get("label", ""))}</span>{note}'
            f'<span class="comp-count">{esc(item.get("value", ""))}</span></div>'
            f'<div class="comp-bar"><span style="width:{share:.1f}%"></span></div></div>'
        )
    return f'<div class="composition">{"".join(rows)}</div>'


def chart_head(title: str, hint: str = "") -> None:
    hint_html = f'<span class="chart-hint">{esc(hint)}</span>' if hint else ""
    st.markdown(
        f'<div class="chart-head"><span class="chart-title">{esc(title)}</span>{hint_html}</div>',
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# Метрики
# ---------------------------------------------------------------------------


def _metric_cell(item: dict) -> str:
    value = esc(item.get("value", "—"))
    label = esc(item.get("label", ""))
    note = item.get("note")
    density = item.get("density")
    badge_html = item.get("badge", "")
    extra = ""
    if note:
        extra += f'<div class="stat-note">{esc(note)}</div>'
    if density is not None:
        width = max(0.0, min(1.0, float(density))) * 100.0
        extra += f'<div class="stat-density"><span style="width:{width:.1f}%"></span></div>'
    return (
        f'<div class="stat-cell{" stat-cell-wide" if item.get("wide") else ""}">'
        f'<div class="stat-label">{label}{badge_html}</div>'
        f'<div class="stat-value">{value}</div>{extra}</div>'
    )


def stat_band(items: list[dict], variant: str = "band") -> None:
    """Горизонтальная лента показателей с тонкими разделителями."""
    cells = "".join(_metric_cell(item) for item in items)
    st.markdown(f'<div class="stat-band {esc(variant)}">{cells}</div>', unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Причины риска
# ---------------------------------------------------------------------------


def _split_weight(text: str) -> tuple[str, int | None]:
    """Отделяет «(+55)» от текста причины."""
    if "(+" in text and text.rstrip().endswith(")"):
        body, weight = text.rsplit("(+", 1)
        try:
            return body.strip(), int(weight.rstrip(")").strip())
        except ValueError:
            pass
    return text.strip(), None


def rule_reason_list(rules: list[str], reasons: list[str]) -> str:
    """Список сработавших правил: название, объяснение, вклад в баллы."""
    items: list[str] = []
    for i, raw in enumerate(reasons):
        text, weight = _split_weight(str(raw))
        key = rules[i] if i < len(rules) else None
        meta = RULE_META.get(key or "", {})
        label = meta.get("label", "Правило риска")
        if weight is None:
            weight = meta.get("weight")
        weight_html = f'<span class="r-weight">+{int(weight)}</span>' if weight is not None else ""
        items.append(
            f'<li><span class="r-main"><span class="r-label">{esc(label)}</span>'
            f'<span class="r-text">{esc(text)}</span></span>{weight_html}</li>'
        )
    if not items:
        return ""
    return f'<ul class="reason-list">{"".join(items)}</ul>'


def plain_reason_list(reasons: list[str]) -> str:
    """Причины уровня счёта — без весов, с маркером."""
    items = "".join(
        f'<li><span class="r-dot" aria-hidden="true"></span><span class="r-text">{esc(str(r))}</span></li>'
        for r in reasons
    )
    return f'<ul class="reason-list reason-list-plain">{items}</ul>' if items else ""


def reason_summary(reasons: list[str], limit: int = 2) -> str:
    """Короткая строка «почему» для таблиц и списков."""
    if not reasons:
        return "Правила не сработали"
    shown = []
    for raw in reasons[:limit]:
        text, _ = _split_weight(str(raw))
        shown.append(text)
    tail = f" + ещё {len(reasons) - limit}" if len(reasons) > limit else ""
    return "; ".join(shown) + tail


# ---------------------------------------------------------------------------
# Отметка для проверки
# ---------------------------------------------------------------------------


def toggle_mark(kind: str, ident: str) -> None:
    """Callback: добавить/снять отметку «для проверки» (не блокировка)."""
    marked = st.session_state.setdefault("marked", {})
    key = (kind, ident)
    if key in marked:
        marked.pop(key, None)
    else:
        marked[key] = True


def is_marked(kind: str, ident: str) -> bool:
    return (kind, ident) in st.session_state.get("marked", {})


_mark_seq = 0


def mark_button(kind: str, ident: str, marked: bool, label: str | None = None,
                key: str | None = None, width: str = "content") -> None:
    """Кнопка «Отметить для проверки» / «Снять отметку». Никаких блокировок.

    Один и тот же счёт может отображаться на нескольких панелях одновременно,
    поэтому ключ кнопки обязан быть уникальным в рамках запуска — счётчик
    гарантирует уникальность при одинаковой логике отметок.
    """
    global _mark_seq
    _mark_seq += 1
    text = label or ("Снять отметку" if marked else "Отметить для проверки")
    st.button(
        text,
        key=key or f"mark-{kind}-{ident}-{_mark_seq}",
        on_click=toggle_mark,
        args=(kind, ident),
        type="secondary" if marked else "primary",
        width=width,
        help="Отметка — личный список аналитика для последующей проверки. Она не блокирует счёт.",
    )


# ---------------------------------------------------------------------------
# Цепочки: HTML-диаграмма пути и таймлайн
# ---------------------------------------------------------------------------


def chain_flow_html(accounts: list[str], score_map: dict[str, tuple[int, list[str]]]) -> str:
    """Горизонтальная схема «источник → посредники → получатель» (чистый HTML/CSS)."""
    parts: list[str] = []
    last = len(accounts) - 1
    for i, acc in enumerate(accounts):
        score, _ = score_map.get(acc, (0, []))
        lvl = "высокий" if score >= 70 else ("средний" if score >= 40 else "низкий")
        role = "Источник" if i == 0 else ("Получатель" if i == last else f"Посредник {i}")
        role_cls = "flow-role-source" if i == 0 else ("flow-role-dest" if i == last else "")
        node_cls = {"высокий": "flow-high", "средний": "flow-mid", "низкий": "flow-low"}[lvl]
        parts.append(
            f'<div class="flow-node {node_cls}">'
            f'<div class="flow-role {role_cls}">{esc(role)}</div>'
            f'<div class="flow-acc">{esc(acc)}</div>'
            f'<div class="flow-score">{int(score)} · {LEVEL_EN[lvl]}</div>'
            f"</div>"
        )
        if i < last:
            parts.append(
                '<div class="flow-arrow" aria-hidden="true">'
                '<span class="flow-arrow-line"></span><span class="flow-arrow-head"></span></div>'
            )
    return f'<div class="flow-wrap"><div class="flow">{"".join(parts)}</div></div>'


def chain_timeline_html(chain: dict) -> str:
    """Пошаговая лента переводов цепочки: маршрут, время, сумма, скор, задержка."""
    steps: list[str] = []
    for step in chain.get("steps", []):
        gap = step.get("gap_min")
        pct = step.get("pct_prev")
        if gap is not None:
            meta_extra = (
                f'<span class="t-chip">через {int(gap)} мин</span>'
                + (f'<span class="t-chip">{int(pct)}% предыдущей суммы</span>' if pct is not None else "")
            )
        else:
            meta_extra = '<span class="t-chip t-chip-start">старт цепочки</span>'
        lvl = step.get("level", "низкий")
        score = int(step.get("score", 0))
        steps.append(
            f"""
            <div class="tstep">
              <div class="t-num">{int(step['index']):02d}</div>
              <div class="t-main">
                <div class="t-route">{esc(step['sender'])}<span class="arrow">→</span>{esc(step['receiver'])}</div>
                <div class="t-meta">ID {esc(step['transaction_id'])} · {step['timestamp']:%d.%m.%Y %H:%M}
                  · {esc(step['city'])} · канал {esc(step['channel'])}</div>
                <div class="t-chips">{meta_extra}</div>
              </div>
              <div class="t-right">
                <div class="t-amt">{fmt_amount(step['amount'])} ₸</div>
                {badge_compact(lvl, score)}
              </div>
            </div>
            """
        )
    last = chain["accounts"][-1]
    steps.append(
        f"""
        <div class="tstep tstep-final">
          <div class="t-num">FIN</div>
          <div class="t-main">
            <div class="t-route">{esc(last)}</div>
            <div class="t-meta">конечный получатель · дальнейшая судьба средств в датасете не прослеживается</div>
          </div>
          <div class="t-right"><div class="t-amt t-amt-muted">—</div></div>
        </div>
        """
    )
    return f'<div class="timeline">{"".join(steps)}</div>'
