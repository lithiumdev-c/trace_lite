"""Опциональный ИИ-ассистент «Объясни счёт» (бонус).

ГРАНИЦА: модуль НЕ участвует в скоринге и НЕ влияет на results.csv. Он читает
только уже посчитанные обезличенные агрегаты и причины. Включается лишь при
наличии ключа (переменная окружения TRACE_LLM_API_KEY или файл .env, который
игнорируется git). Без ключа функция в UI скрыта. Любая ошибка сети/API
возвращает текст-пояснение, а не исключение — приложение не ломается.
Зависимостей не требует: только стандартная библиотека.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib import error, request

ROOT = Path(__file__).resolve().parent.parent

DRAFT_MARK = "Черновик для аналитика — не заключение"
ENV_KEY = "TRACE_LLM_API_KEY"
ENV_BASE_URL = "TRACE_LLM_BASE_URL"
ENV_MODEL = "TRACE_LLM_MODEL"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
TIMEOUT_S = 20

_SYSTEM_PROMPT = (
    "Ты помощник AML-аналитика банка. Тебе переданы обезличенные агрегаты по счёту "
    "и причины риска, уже посчитанные детерминированными правилами. Не выноси "
    "вердикт о виновности и не предлагай блокировки. Объясни по-русски, 3–5 "
    "предложениями, что именно настораживает в поведении счёта и что стоит "
    "проверить аналитику в первую очередь."
)


def _load_dotenv() -> None:
    """Минимальный парсер .env (KEY=VALUE) без сторонних зависимостей."""
    path = ROOT / ".env"
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return  # битый .env не должен ломать запуск приложения
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def is_enabled() -> bool:
    """Ассистент доступен только при заданном ключе."""
    _load_dotenv()
    return bool(os.environ.get(ENV_KEY))


def _round_thousands(value: float) -> int:
    """В промпт уходят только порядки величин — суммы округляются до тысяч."""
    return int(round(float(value) / 1000.0)) * 1000


def make_aggregates(account_id: str, score: int, level_name: str,
                    reasons: list[str], profile: dict, n_chains: int) -> dict:
    """Собирает обезличенный словарь признаков счёта из уже посчитанных данных."""
    out_count = int(profile.get("out_count", 0))
    return {
        "account_id": account_id,
        "score": int(score),
        "level": level_name,
        "rule_reasons": list(reasons),
        "out_count": out_count,
        "in_count": int(profile.get("in_count", 0)),
        "unique_senders": int(profile.get("unique_senders", 0)),
        "unique_receivers": int(profile.get("unique_receivers", 0)),
        "night_share": round(int(profile.get("night_out_count", 0)) / out_count, 2) if out_count else 0.0,
        "age_days": profile.get("age_days"),
        "active_days": 1 + int((profile["last_ts"] - profile["first_ts"]).days)
        if profile.get("first_ts") is not None and profile.get("last_ts") is not None else None,
        "out_sum_approx_kzt": _round_thousands(profile.get("out_sum", 0.0)),
        "in_sum_approx_kzt": _round_thousands(profile.get("in_sum", 0.0)),
        "mule_chains_joined": int(n_chains),
    }


def explain_account(aggregates: dict) -> str:
    """Возвращает черновик объяснения. Любая ошибка LLM → текст, не исключение.

    Функция вызывается только из UI-слоя и не участвует в скоринге: даже если
    провайдер недоступен или вернул мусор, приложение продолжает работать.
    """
    api_key = ""
    try:
        _load_dotenv()
        api_key = (os.environ.get(ENV_KEY) or "").strip()
    except Exception:  # noqa: BLE001 — защитная граница вокруг необязательного бонуса
        api_key = ""
    if not api_key:
        return f"{DRAFT_MARK}. Ключ LLM не задан."

    base_url = os.environ.get(ENV_BASE_URL, DEFAULT_BASE_URL).rstrip("/")
    model = os.environ.get(ENV_MODEL, DEFAULT_MODEL)
    payload = json.dumps({
        "model": model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(aggregates, ensure_ascii=False, sort_keys=True)},
        ],
    }).encode("utf-8")
    try:
        req = request.Request(
            f"{base_url}/chat/completions",
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        )
        with request.urlopen(req, timeout=TIMEOUT_S) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        text = str(body["choices"][0]["message"]["content"]).strip()
    except error.HTTPError as exc:
        return f"{DRAFT_MARK}. LLM вернул ошибку HTTP {exc.code}."
    except error.URLError as exc:
        return f"{DRAFT_MARK}. LLM недоступен: {exc.reason}."
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        return f"{DRAFT_MARK}. Не удалось разобрать ответ LLM ({type(exc).__name__})."
    except Exception as exc:  # noqa: BLE001 — таймаут/сеть/кодировка не должны ронять UI
        return f"{DRAFT_MARK}. LLM недоступен ({type(exc).__name__})."
    if not text:
        return f"{DRAFT_MARK}. LLM вернул пустой ответ."
    return f"{DRAFT_MARK}.\n\n{text}"
