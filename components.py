"""Переиспользуемые UI-примитивы TRACE Lite (только отображение).

Здесь нет логики скоринга: все стили инжектятся из ``assets/style.css``
(единственное место стилей), данные приходят из ``core`` и ``charts``.
"""

from __future__ import annotations

import html
import json
import math
import textwrap
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from core.rules import RULE_META
from core.scoring import THRESHOLD_SUSPICIOUS

ROOT = Path(__file__).resolve().parent
CSS_PATH = ROOT / "assets" / "style.css"
WINTER_CSS_PATH = ROOT / "assets" / "winter.css"

VERSION = "2.4"
THRESHOLD = THRESHOLD_SUSPICIOUS

LEVEL_EN = {"высокий": "HIGH", "средний": "MED", "низкий": "LOW"}

#: Порядок вкладок — используется клиентским переключателем goto_tab().
TAB_LABELS = ("Данные", "Анализ", "Граф связей", "Цепочки")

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


def inject_css(seasonal: bool = True) -> None:
    """Inject the central stylesheet and, when enabled, the subtle winter layer."""
    css = CSS_PATH.read_text(encoding="utf-8")
    if seasonal and WINTER_CSS_PATH.is_file():
        css += "\n" + WINTER_CSS_PATH.read_text(encoding="utf-8")
    st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)


def html_out(markup: str) -> None:
    """Выводит HTML-блок без ложных отступов и пустых строк (иначе markdown
    превращает разметку в код-блок)."""
    st.markdown(textwrap.dedent(markup).strip(), unsafe_allow_html=True)


def logo_svg(height: int = 22, with_wordmark: bool = True) -> str:
    """Знак «восходящий след»: ступенчатая траектория перевода, переходящая
    в стрелку направления. Читается одновременно как график, путь денег и след.

    Композиция: приглушённый квадрат-источник → три ступени → белая стрелка.
    Всё в монохроме, без градиентов и скруглений.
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


def snowflake_svg(size: int = 14, variant: int = 0) -> str:
    """Minimal snowflake used by the background snowfall.

    ``variant`` selects one of three quiet shapes so the falling layer does not
    look like repeated identical glyphs.
    """
    s = int(size)
    v = int(variant) % 3
    if v == 0:
        shape = (
            '<g stroke="currentColor" stroke-width="1.2" stroke-linecap="round" fill="none">'
            '<path d="M12 2v20M3.3 7l17.4 10M20.7 7L3.3 17"/>'
            '<path d="M9.4 4.4L12 7l2.6-2.6M9.4 19.6L12 17l2.6 2.6"/>'
            "</g>"
        )
    elif v == 1:
        shape = (
            '<g stroke="currentColor" stroke-width="1.35" stroke-linecap="round" fill="none">'
            '<path d="M12 3v18M5 7.5l14 9M19 7.5l-14 9"/>'
            '<circle cx="12" cy="12" r="1.6" fill="currentColor" stroke="none"/>'
            "</g>"
        )
    else:
        shape = (
            '<g stroke="currentColor" stroke-width="1.15" stroke-linecap="round" fill="none">'
            '<path d="M12 4v16M6 8l12 8M18 8L6 16"/>'
            '<path d="M12 4l-1.8 1.8M12 4l1.8 1.8M12 20l-1.8-1.8M12 20l1.8-1.8"/>'
            "</g>"
        )
    return (
        f'<svg class="ny-flake-svg" width="{s}" height="{s}" viewBox="0 0 24 24" '
        'fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true" focusable="false">'
        f"{shape}</svg>"
    )


def _snow_flakes_markup(count: int, *, front: bool) -> str:
    sizes_back = (8, 10, 12, 15, 18)
    sizes_front = (6, 8, 9, 11)
    durations_back = (46, 40, 34, 29, 24)
    durations_front = (42, 36, 32, 28)
    spans: list[str] = []
    for i in range(count):
        if front:
            depth = i % 4
            x = (i * 47 + 17) % 100
            size = sizes_front[depth]
            opacity = round(0.13 + depth * 0.035 + (i % 2) * 0.015, 3)
            duration = durations_front[depth] + (i % 3) * 2
            delay = -round(((i * 11) % 29) * 1.15, 1)
            drift = ((i % 5) - 2) * 20 + (8 if i % 2 else -8)
            sway = 10 + (i % 3) * 6
            rotation = 60 + (i % 4) * 40
        else:
            depth = i % 5
            x = (i * 29 + 7) % 100
            size = sizes_back[depth] + ((i * 3) % 3) - 1
            opacity = round(0.24 + depth * 0.07 + (i % 3) * 0.015, 3)
            duration = durations_back[depth] + (i % 4) * 2
            delay = -round(((i * 7) % 41) * 1.25, 1)
            drift = ((i % 7) - 3) * 24 + (12 if i % 2 else -12)
            sway = 14 + (i % 4) * 8
            rotation = 90 + (i % 5) * 45
        spans.append(
            f'<span style="--x:{x}%;--delay:{delay}s;--dur:{duration}s;'
            f'--size:{size}px;--op:{opacity};--drift:{drift}px;'
            f'--sway:{sway}px;--rot:{rotation}deg">'
            f"{snowflake_svg(size, variant=(i + (1 if front else 0)) % 3)}</span>"
        )
    return "".join(spans)


def snow_overlay_html() -> str:
    """Two-layer background snowfall made of CSS-animated SVG flakes.

    Inspired by hcodes/snowflakes and Claude's winter atmosphere: SVG flakes
    filled with currentColor, varied shapes/sizes/fall speeds/opacities/drift
    and a gentle horizontal sway. The main layer sits behind content; a sparse
    foreground layer of small low-opacity flakes adds depth without intercepting
    input (``pointer-events: none``). Pure CSS transforms, no JS timers and no
    layout work during animation; hidden for reduced motion.
    """
    back = _snow_flakes_markup(64, front=False)
    front = _snow_flakes_markup(16, front=True)
    return (
        f'<div class="ny-snow ny-snow-back" aria-hidden="true">{back}</div>'
        f'<div class="ny-snow ny-snow-front" aria-hidden="true">{front}</div>'
    )


def sidebar_brand(seasonal: bool = True) -> str:
    """TRACE wordmark plus a compact, optional seasonal signature."""
    mark = ""
    if seasonal:
        mark = (
            '<div class="winter-mark">'
            f'<span class="winter-mark-flake">{snowflake_svg(12, variant=0)}</span>'
            "<span>Merry Christmas · 2026</span>"
            "</div>"
        )
    return f'<div class="side-brand">{logo_svg(height=24)}</div>{mark}'


def goto_tab(index: int) -> None:
    """Переключает активную вкладку st.tabs клиентским кликом (без перезагрузки).

    Нужен для действий «Открыть в графе» / «Профиль счёта»: состояние
    (центр графа, фильтры) уже записано в session_state, остаётся показать вкладку.
    Если браузер запретил доступ к родительскому документу, просто ничего не делает.
    """
    labels = json.dumps(list(TAB_LABELS), ensure_ascii=False)
    idx = int(index)
    components.html(
        "<script>(function(){try{"
        "var d=window.parent.document;"
        "var tabs=d.querySelectorAll('[data-testid=\"stTabs\"] [role=\"tab\"]');"
        f"var labels={labels};"
        "for(var i=0;i<tabs.length;i++){"
        "var txt=(tabs[i].innerText||'').replace(/\\s+/g,' ').trim();"
        f"if(txt===labels[{idx}]){{tabs[i].click();return;}}"
        "}"
        f"if(tabs&&tabs[{idx}]){{tabs[{idx}].click();}}"
        "}catch(e){}})();</script>",
        height=0,
    )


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
# Дисклеймер, уведомления, заголовки
# ---------------------------------------------------------------------------


def disclaimer(text: str | None = None) -> None:
    st.markdown(
        f'<div class="disclaimer"><span class="d-mark">ДЛЯ АНАЛИТИКА</span>'
        f"<span>{esc(text or _DISCLAIMER)}</span></div>",
        unsafe_allow_html=True,
    )


_NOTICE_MARKS = {"ok": "OK", "warn": "!", "error": "ERR", "info": "i"}


def notice(kind: str, title: str, text: str = "") -> None:
    """Монохромное уведомление: смысл несут метка и граница, а не цвет."""
    mark = _NOTICE_MARKS.get(kind, "i")
    text_html = f'<span class="n-text">{esc(text)}</span>' if text else ""
    st.markdown(
        f'<div class="notice notice-{esc(kind)}"><span class="n-mark">{esc(mark)}</span>'
        f'<div class="n-body"><span class="n-title">{esc(title)}</span>{text_html}</div></div>',
        unsafe_allow_html=True,
    )


def page_head(eyebrow: str, title: str, description: str, meta: str = "") -> None:
    """Шапка вкладки: что это за экран, зачем он и что важно на нём."""
    meta_html = f'<div class="page-meta">{esc(meta)}</div>' if meta else ""
    st.markdown(
        f'<div class="page-head"><div class="page-head-main">'
        f'<div class="eyebrow">{esc(eyebrow)}</div>'
        f'<h2 class="t-title">{esc(title)}</h2>'
        f'<p class="t-lede">{esc(description)}</p></div>{meta_html}</div>',
        unsafe_allow_html=True,
    )


def section_head(index: str, title: str, description: str = "", right: str = "") -> None:
    """Section heading. ``index`` is accepted for compatibility and not printed:
    hierarchy comes from spacing and type, not decorative numbering."""
    _ = index
    desc_html = f'<p class="section-desc">{esc(description)}</p>' if description else ""
    right_html = f'<div class="section-right">{esc(right)}</div>' if right else ""
    st.markdown(
        f'<div class="section-head"><div class="section-title-wrap">'
        f'<div><h3 class="section-title">{esc(title)}</h3>{desc_html}</div></div>'
        f"{right_html}</div>",
        unsafe_allow_html=True,
    )


def chart_head(title: str, hint: str = "") -> None:
    hint_html = f'<div class="chart-hint">{esc(hint)}</div>' if hint else ""
    st.markdown(
        f'<div class="chart-head"><div class="chart-title">{esc(title)}</div>{hint_html}</div>',
        unsafe_allow_html=True,
    )


def graph_legend() -> str:
    """Легенда графа: форма и плотность вместо цвета."""
    return (
        '<div class="graph-legend">'
        '<span><i class="lg-dot lg-high"></i>высокий риск · ≥ 70</span>'
        '<span><i class="lg-dot lg-mid"></i>средний · 40–69</span>'
        '<span><i class="lg-dot lg-low"></i>низкий · 0–39</span>'
        '<span><i class="lg-line lg-line-hot"></i>связь с высоким риском</span>'
        '<span><i class="lg-line"></i>обычная связь</span>'
        '<span><i class="lg-arrow">→</i>направление перевода</span>'
        '<span class="lg-note">размер узла — число переводов · толщина линии — объём · '
        "клик по узлу открывает его связи, клик по линии — переводы пары</span>"
        "</div>"
    )


def empty_state(title: str, text: str, mark: str = "—") -> None:
    st.markdown(
        f'<div class="empty-state"><div class="empty-mark" aria-hidden="true">{esc(mark)}</div>'
        f'<div><div class="empty-title">{esc(title)}</div>'
        f'<div class="empty-text">{esc(text)}</div></div></div>',
        unsafe_allow_html=True,
    )


def kv_rows(rows: list[tuple[str, str]], raw: bool = False) -> str:
    """Список «ключ — значение» с моноширинными значениями."""
    body = "".join(
        f'<div class="row"><span class="k">{esc(k)}</span>'
        f'<span class="v">{v if raw else esc(v)}</span></div>'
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
# Герой и импорт (вкладка «Данные»)
# ---------------------------------------------------------------------------


def _hero_left_html() -> str:
    return (
        '<div class="hero-copy">'
        f'<div class="wordmark">{logo_svg(height=28)}</div>'
        '<div class="hero-eyebrow">QUATATHON 2026 · AML INVESTIGATION WORKSPACE</div>'
        '<h1 class="t-hero">Follow the money.<br>Reveal the network.<br>Protect the people.</h1>'
        '<p class="lede">TRACE Lite — детерминированный AML-анализ для банковского аналитика. '
        "Каждая транзакция получает объяснимый риск-скор 0–100 по пяти прозрачным правилам: "
        "видно, почему операция попала в приоритет, как связаны счета и куда ушли деньги. "
        "Без чёрных ящиков и автоматических обвинений.</p>"
        '<div class="hero-meta"><span>5 правил</span><span>0–100 баллов</span>'
        "<span>порог внимания 70</span><span>без LLM в скоринге</span></div>"
        "</div>"
    )


def _rule_ledger_html() -> str:
    order = sorted(RULE_META.items(), key=lambda kv: (-int(kv[1]["weight"]), kv[0]))
    rows = "".join(
        f'<div class="ledger-row">'
        f'<span class="ledger-w">+{int(meta["weight"])}</span>'
        f'<span class="ledger-name">{esc(meta["label"])}</span></div>'
        for _, meta in order
    )
    return (
        '<div class="ledger">'
        '<div class="ledger-head"><span class="k-label">Как считается балл</span>'
        '<span class="ledger-total">0–100</span></div>'
        f"{rows}"
        '<div class="ledger-foot">Баллы сработавших правил складываются, но не выше 100. '
        f"Порог внимания аналитика — {THRESHOLD}: транзакции от него попадают в очередь проверки.</div>"
        "</div>"
    )


def hero_upload_panel():
    """Hero-блок вкладки «Данные» с загрузчиком CSV. Возвращает UploadedFile | None."""
    with st.container(border=True, key="hero"):
        left, right = st.columns([1.62, 1], gap="large", vertical_alignment="top")
        with left:
            st.markdown(_hero_left_html(), unsafe_allow_html=True)
        with right:
            st.markdown(_rule_ledger_html(), unsafe_allow_html=True)
        st.markdown(
            '<div class="hero-upload-rule"><span class="k-label">Импорт данных</span>'
            '<span class="hero-upload-hint">CSV · UTF-8 · до 200 МБ · демо-датасет уже загружен</span></div>',
            unsafe_allow_html=True,
        )
        uploaded = st.file_uploader(
            "Загрузить CSV с транзакциями",
            type=["csv"],
            key="uploader",
            label_visibility="collapsed",
            help=(
                "Обязательные колонки: transaction_id, timestamp, sender_account, "
                "receiver_account, amount. Опционально: channel, city, sender_account_age_days."
            ),
        )
        st.markdown(
            '<div class="upload-foot">Свой файл заменит демо-датасет в текущей сессии. '
            "Строки с ошибками не ломают анализ: они исключаются, а отчёт о проверке "
            "показывает, сколько строк и почему.</div>",
            unsafe_allow_html=True,
        )
    return uploaded


SCHEMA_HINT = (
    "Обязательные колонки: **transaction_id, timestamp, sender_account, "
    "receiver_account, amount**. Опционально: channel, city, "
    "sender_account_age_days. Кодировка UTF-8, разделитель — запятая."
)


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
                key: str | None = None, width: str = "content", primary: bool = False) -> None:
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
        type="primary" if (primary and not marked) else "secondary",
        width=width,
        help="Отметка — личный список аналитика для последующей проверки. Она не блокирует счёт.",
    )


# ---------------------------------------------------------------------------
# Цепочки: HTML-диаграмма пути и таймлайн
# ---------------------------------------------------------------------------


def chain_flow_html(
    accounts: list[str],
    score_map: dict[str, tuple[int, list[str]]],
    steps: list[dict] | None = None,
) -> str:
    """Горизонтальная схема «источник → посредники → получатель» (HTML/CSS).

    На стрелках — сумма и задержка соответствующего перевода, если передан
    ``steps`` из enrich_chains.
    """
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
            "</div>"
        )
        if i < last:
            amount_html = ""
            gap_html = ""
            if steps and i < len(steps):
                step = steps[i]
                amount_html = f'<span class="flow-amt">{fmt_short(step["amount"])} ₸</span>'
                if step.get("gap_min") is not None:
                    gap_html = f'<span class="flow-gap">через {int(step["gap_min"])} мин</span>'
            parts.append(
                '<div class="flow-arrow" aria-hidden="true">'
                f"{amount_html}"
                '<span class="flow-arrow-row"><span class="flow-arrow-line"></span>'
                '<span class="flow-arrow-head"></span></span>'
                f"{gap_html}</div>"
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
        why = reason_summary(step.get("reasons", []), 1) if score > 0 else "правила не сработали"
        steps.append(
            '<div class="tstep">'
            f'<div class="t-num">{int(step["index"]):02d}</div>'
            '<div class="t-main">'
            f'<div class="t-route">{esc(step["sender"])}<span class="arrow">→</span>{esc(step["receiver"])}</div>'
            f'<div class="t-meta">ID {esc(step["transaction_id"])} · {step["timestamp"]:%d.%m.%Y %H:%M}'
            f' · {esc(step["city"])} · канал {esc(step["channel"])}</div>'
            f'<div class="t-why">{esc(why)}</div>'
            f'<div class="t-chips">{meta_extra}</div>'
            "</div>"
            '<div class="t-right">'
            f'<div class="t-amt">{fmt_amount(step["amount"])} ₸</div>'
            f"{badge_compact(lvl, score)}"
            "</div>"
            "</div>"
        )
    last = chain["accounts"][-1]
    steps.append(
        '<div class="tstep tstep-final">'
        '<div class="t-num">FIN</div>'
        '<div class="t-main">'
        f'<div class="t-route">{esc(last)}</div>'
        '<div class="t-meta">конечный получатель · дальнейшая судьба средств '
        'в датасете не прослеживается</div>'
        "</div>"
        '<div class="t-right"><div class="t-amt t-amt-muted">—</div></div>'
        "</div>"
    )
    return f'<div class="timeline">{"".join(steps)}</div>'
