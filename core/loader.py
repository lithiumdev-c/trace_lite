"""Загрузка и валидация CSV транзакций.

Контракт: ``load_csv(src) -> (DataFrame, report)`` и бросает ТОЛЬКО ``ValueError``
с понятным сообщением на русском языке.

Принципы:
* битые строки не роняют приложение — они исключаются и попадают в ``report``
  с указанием причины, числа строк и примеров;
* ничего не додумываем: отсутствие обязательных колонок, пустой файл и
  нечитаемая кодировка — это ошибка загрузки, а не «пустые значения»;
* результат детерминирован: сортировка по ``(timestamp, transaction_id)``.
"""

from __future__ import annotations

import io
import math
import re
from pathlib import Path

import pandas as pd

REQUIRED_COLUMNS = (
    "transaction_id",
    "timestamp",
    "sender_account",
    "receiver_account",
    "amount",
)
OPTIONAL_COLUMNS = ("channel", "city", "sender_account_age_days")
FINAL_COLUMNS = REQUIRED_COLUMNS + ("channel", "city", "sender_account_age_days")

_NBRSP = "\u00A0\u202F\u2009"
_CURRENCY_RE = re.compile(r"(₸|тг\.?|kzt|tenge|\$|€|£)", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Чтение сырого текста
# ---------------------------------------------------------------------------


def _read_bytes(src) -> bytes:
    """Достаёт байты из пути, bytes или файлоподобного объекта."""
    if isinstance(src, (str, Path)):
        try:
            return Path(src).read_bytes()
        except OSError as exc:
            raise ValueError(f"Не удалось открыть файл «{src}»: {exc.strerror or exc}.") from exc
    if isinstance(src, (bytes, bytearray, memoryview)):
        return bytes(src)
    if hasattr(src, "read"):
        data = src.read()
        return data.encode("utf-8") if isinstance(data, str) else bytes(data)
    raise ValueError("Не удалось прочитать файл: неподдерживаемый источник данных.")


def _decode(raw: bytes) -> str:
    """Декодирует CSV. Поддерживает UTF-8 (с BOM и без) и UTF-16 с BOM."""
    if not raw or not raw.strip():
        raise ValueError("Файл пуст: не найдено ни одной строки с данными.")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise ValueError("Не удалось прочитать файл в кодировке UTF-16.") from exc
    if b"\x00" in raw[:4096]:
        raise ValueError(
            "Файл не похож на текстовый CSV: обнаружены двоичные данные. "
            "Сохраните таблицу как CSV в кодировке UTF-8."
        )
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(
            "Файл не в кодировке UTF-8. Пересохраните его как «CSV (UTF-8)» "
            "и загрузите снова — данные не были изменены."
        ) from exc


def _detect_separator(text: str) -> str:
    """Определяет разделитель по первой непустой строке (заголовку)."""
    header = ""
    for line in text.splitlines():
        if line.strip():
            header = line
            break
    if not header:
        return ","
    counts = {sep: header.count(sep) for sep in (",", ";", "\t", "|")}
    best = max(counts, key=lambda s: (counts[s], s == ","))
    return best if counts[best] > 0 else ","


def _read_raw(text: str) -> tuple[pd.DataFrame, int, int]:
    """Читает CSV в строковые колонки.

    Возвращает ``(raw, blank_rows, broken_rows)``. Повреждённые строки
    пропускаются только как крайняя мера, с фиксацией в отчёте.
    """
    sep = _detect_separator(text)
    buffer = io.StringIO(text)
    broken = 0
    try:
        raw = pd.read_csv(buffer, dtype=str, sep=sep, skip_blank_lines=True)
    except pd.errors.EmptyDataError as exc:
        raise ValueError("Файл пуст: не найдено ни одной строки с данными.") from exc
    except pd.errors.ParserError:
        buffer = io.StringIO(text)
        total_lines = sum(1 for line in text.splitlines() if line.strip())
        raw = pd.read_csv(
            buffer,
            dtype=str,
            sep=sep,
            skip_blank_lines=True,
            engine="python",
            on_bad_lines="skip",
        )
        broken = max(total_lines - len(raw) - 1, 0)
    except Exception as exc:  # csv-парсер падает по-разному
        raise ValueError(
            f"Не удалось прочитать CSV: файл повреждён или это не таблица ({type(exc).__name__})."
        ) from exc

    raw.columns = [str(c).replace("\ufeff", "").strip().lower() for c in raw.columns]
    # Дубликаты колонок после нормализации имён оставляем первыми.
    raw = raw.loc[:, ~raw.columns.duplicated()].copy()
    blank = int(raw.isna().all(axis=1).sum())
    if blank:
        raw = raw.dropna(how="all")
    return raw.reset_index(drop=True), blank, broken


# ---------------------------------------------------------------------------
# Парсеры значений
# ---------------------------------------------------------------------------


def _parse_amount(raw) -> float:
    """Терпит «49 900», «49900.0», «49,900», «1 234,50», «49 900 ₸»."""
    if raw is None or (isinstance(raw, float) and math.isnan(raw)):
        return float("nan")
    s = str(raw).strip()
    if not s:
        return float("nan")
    for ch in _NBRSP:
        s = s.replace(ch, "")
    s = s.replace(" ", "").replace("\u200b", "")
    s = _CURRENCY_RE.sub("", s).strip()
    # Разделители разрядов: апостроф / подчёркивание.
    s = s.replace("'", "").replace("_", "")
    if s.startswith("(") and s.endswith(")"):  # бухгалтерские отрицательные
        s = "-" + s[1:-1]
    if "," in s and "." in s:
        # «49,900.50» → 49900.50; «49.900,50» → 49900.50
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        if re.fullmatch(r"-?\d{1,3}(,\d{3})+", s):
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    try:
        value = float(s)
    except ValueError:
        return float("nan")
    return value if math.isfinite(value) else float("nan")


def _parse_timestamps(series: pd.Series) -> pd.Series:
    """Парсит даты в naive datetime; всё непонятное → NaT (не бросает).

    Сначала пробуем строгий ISO-формат (YYYY-MM-DD…): для него ``dayfirst``
    не должен применяться, иначе «2026-11-01» превращается в 11 января.
    Оставшиеся значения разбираем как «день-первым» (01.11.2026 → 1 ноября).
    """
    text = series.astype("string").str.strip()
    iso = pd.to_datetime(text, format="ISO8601", errors="coerce", utc=True).dt.tz_localize(None)
    remaining = iso.isna() & text.notna() & text.ne("")
    if remaining.any():
        other = pd.to_datetime(
            text.where(remaining),
            format="mixed",
            dayfirst=True,
            errors="coerce",
            utc=True,
        ).dt.tz_localize(None)
        iso = iso.where(~remaining, other)
    return iso


def _examples(values, limit: int = 5) -> list[str]:
    seen: list[str] = []
    for value in values:
        text = str(value).strip()
        if text and text not in seen:
            seen.append(text[:48])
        if len(seen) >= limit:
            break
    return seen


def _issue(code: str, severity: str, title: str, detail: str, rows: int, examples=None) -> dict:
    return {
        "code": code,
        "severity": severity,
        "title": title,
        "detail": detail,
        "rows": int(rows),
        "examples": list(examples or []),
    }


# ---------------------------------------------------------------------------
# Публичный API
# ---------------------------------------------------------------------------


def load_csv(path_or_bytes) -> tuple[pd.DataFrame, dict]:
    """Читает CSV транзакций, валидирует и чистит.

    Возвращает ``(df, report)``:
      * ``df`` — очищенный DataFrame, отсортированный по ``(timestamp, transaction_id)``;
      * ``report`` — количественные итоги и список ``issues`` для UI.

    Бросает ``ValueError`` (текст на русском), если файл нечитаем, пуст,
    не содержит обязательных колонок или не осталось ни одной корректной строки.
    """
    text = _decode(_read_bytes(path_or_bytes))
    raw, blank_rows, broken_rows = _read_raw(text)

    if raw.empty:
        raise ValueError(
            "В файле нет строк с данными: найден только заголовок или пустые строки."
        )
    if len(raw.columns) == 1:
        raise ValueError(
            "Не удалось определить колонки CSV: найден только один столбец. "
            "Проверьте разделитель (ожидается запятая) и строку заголовка."
        )

    missing = [c for c in REQUIRED_COLUMNS if c not in raw.columns]
    if missing:
        raise ValueError(
            "Отсутствуют обязательные колонки: "
            + ", ".join(missing)
            + ". Найдены колонки: "
            + (", ".join(raw.columns) if len(raw.columns) else "—")
            + ". Ожидаемая схема: transaction_id, timestamp, sender_account, "
            "receiver_account, amount (опционально: channel, city, sender_account_age_days)."
        )

    total_rows = len(raw)
    df = raw.copy()
    source_rows = pd.Series(df.index + 2, index=df.index)  # +1 заголовок, +1 с единицы

    # --- значения ---------------------------------------------------------
    df["amount"] = df["amount"].map(_parse_amount)
    df["timestamp"] = _parse_timestamps(df["timestamp"])

    age_present = "sender_account_age_days" in df.columns
    if age_present:
        age_raw = df["sender_account_age_days"]
        age = pd.to_numeric(age_raw.astype("string").str.replace(",", ".", regex=False), errors="coerce")
        age_invalid = age_raw.notna() & age_raw.astype("string").str.strip().ne("") & (age.isna() | (age < 0))
        age = age.where(~age_invalid)
        df["sender_account_age_days"] = age
    else:
        age_invalid = pd.Series(False, index=df.index)
        df["sender_account_age_days"] = float("nan")

    for col in ("transaction_id", "sender_account", "receiver_account"):
        df[col] = df[col].astype("string").str.strip()

    # --- построчные проверки ---------------------------------------------
    bad_amount = df["amount"].isna() | (df["amount"] <= 0)
    bad_ts = df["timestamp"].isna()
    bad_id = df["transaction_id"].isna() | (df["transaction_id"] == "")
    bad_sender = df["sender_account"].isna() | (df["sender_account"] == "")
    bad_receiver = df["receiver_account"].isna() | (df["receiver_account"] == "")
    bad_accounts = bad_sender | bad_receiver
    same_account = ~bad_accounts & ~bad_id & (df["sender_account"] == df["receiver_account"])

    invalid_mask = bad_amount | bad_ts | bad_id | bad_accounts | same_account
    invalid_dropped = int(invalid_mask.sum())

    issues: list[dict] = []
    dropped_breakdown: dict[str, int] = {}

    def add_dropped(code: str, title: str, detail: str, mask: pd.Series, examples) -> None:
        n = int(mask.sum())
        if n:
            dropped_breakdown[code] = n
            issues.append(_issue(code, "warning", title, detail, n, examples))

    add_dropped(
        "invalid_timestamp",
        "Неверная дата или время",
        "Строки с нераспознаваемым timestamp исключены из расчёта.",
        bad_ts,
        _examples(raw.loc[bad_ts.to_numpy(), "timestamp"]),
    )
    add_dropped(
        "invalid_amount",
        "Некорректная сумма",
        "Сумма должна быть числом больше нуля. Такие строки исключены.",
        bad_amount,
        _examples(raw.loc[bad_amount.to_numpy(), "amount"]),
    )
    add_dropped(
        "invalid_transaction_id",
        "Пустой ID транзакции",
        "Строки без transaction_id исключены.",
        bad_id,
        [f"строка {int(i)}" for i in source_rows[bad_id.to_numpy()]],
    )
    add_dropped(
        "invalid_account",
        "Пустой счёт отправителя или получателя",
        "Строки без одного из счетов исключены: перевод должен связывать два счёта.",
        bad_accounts,
        [f"строка {int(i)}" for i in source_rows[bad_accounts.to_numpy()]],
    )
    add_dropped(
        "self_transfer",
        "Перевод счёта самому себе",
        "Отправитель и получатель совпадают — такая операция не является переводом между счетами.",
        same_account,
        _examples(df.loc[same_account.to_numpy(), "sender_account"]),
    )

    df = df.loc[~invalid_mask].copy()
    valid_after_rows = int(len(df))

    # --- дубликаты ID -----------------------------------------------------
    dup_mask = df.duplicated(subset=["transaction_id"], keep="first")
    duplicates_dropped = int(dup_mask.sum())
    if duplicates_dropped:
        dup_ids = df.loc[dup_mask, "transaction_id"]
        issues.append(
            _issue(
                "duplicate_transaction_id",
                "warning",
                "Дублирующиеся ID транзакций",
                "Оставлена только первая строка с каждым ID; повторы исключены, "
                "чтобы одна операция не учитывалась дважды.",
                duplicates_dropped,
                _examples(dup_ids),
            )
        )
        dropped_breakdown["duplicate_transaction_id"] = duplicates_dropped
        df = df.loc[~dup_mask].copy()

    # --- необязательные поля ---------------------------------------------
    if int(age_invalid.sum()):
        kept_invalid_age = age_invalid.loc[df.index]
        if int(kept_invalid_age.sum()):
            issues.append(
                _issue(
                    "invalid_age",
                    "warning",
                    "Некорректный возраст счёта",
                    "sender_account_age_days должен быть неотрицательным числом. "
                    "Для таких строк возраст считается неизвестным — правило нового счёта не применяется.",
                    int(kept_invalid_age.sum()),
                    [f"строка {int(source_rows.loc[i])}" for i in list(kept_invalid_age[kept_invalid_age].index[:5])],
                )
            )
    if broken_rows:
        issues.append(
            _issue(
                "broken_rows",
                "warning",
                "Повреждённые строки CSV",
                "Часть строк не соответствует числу колонок и была пропущена при чтении.",
                broken_rows,
            )
        )

    if df.empty:
        parts = "; ".join(f"{i['title'].lower()} — {i['rows']}" for i in issues if i["code"] in dropped_breakdown)
        raise ValueError(
            f"Не найдено ни одной корректной строки: проверено {total_rows}, "
            f"исключены все. Причины: {parts or 'неизвестный формат'}. "
            "Проверьте формат дат, сумм и заполненность счетов."
        )

    # --- финальная схема --------------------------------------------------
    for col in OPTIONAL_COLUMNS:
        if col not in df.columns:
            df[col] = "unknown" if col in ("channel", "city") else float("nan")
    for col, default in (("channel", "unknown"), ("city", "unknown")):
        df[col] = df[col].astype("string").fillna(default).str.strip()
        df.loc[df[col] == "", col] = default

    df = df[list(FINAL_COLUMNS)].sort_values(
        ["timestamp", "transaction_id"], kind="stable"
    ).reset_index(drop=True)

    optional_missing = [c for c in OPTIONAL_COLUMNS if c not in raw.columns]
    if optional_missing:
        issues.append(
            _issue(
                "optional_missing",
                "info",
                "Необязательные колонки отсутствуют",
                "Использованы безопасные значения по умолчанию: "
                + ", ".join(optional_missing)
                + ". Анализ всё равно работает.",
                0,
            )
        )

    report = {
        "total_rows": total_rows,
        "valid": int(len(df)),
        "invalid_dropped": invalid_dropped,
        "duplicates_dropped": duplicates_dropped,
        "blank_rows": blank_rows,
        "dropped_breakdown": dropped_breakdown,
        "issues": issues,
        "optional_missing": optional_missing,
        "rows_after_row_checks": valid_after_rows,
        "date_min": df["timestamp"].min(),
        "date_max": df["timestamp"].max(),
    }
    return df, report
