#!/usr/bin/env python3
"""CLI-скоринг: python generate_results.py [path]

Читает CSV, считает скоры тем же кодом, что и UI (core.scoring), пишет
results.csv в корень репозитория и печатает summary. Детерминирован:
одни и те же данные → один и тот же results.csv.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.export import write_results  # noqa: E402
from core.loader import load_csv  # noqa: E402
from core.scoring import THRESHOLD_SUSPICIOUS, score_transactions  # noqa: E402


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else ROOT / "data" / "transactions.csv"
    try:
        df, report = load_csv(path)
    except ValueError as exc:
        print(f"ОШИБКА: {exc}", file=sys.stderr)
        return 1

    scores = score_transactions(df)
    out_path = write_results(df, scores, ROOT / "results.csv")

    n = len(scores)
    high = int((scores["score"] >= THRESHOLD_SUSPICIOUS).sum())
    low = int((scores["level"] == "низкий").sum())
    mid = int((scores["level"] == "средний").sum())

    print(f"Загружено {report['valid']} из {report['total_rows']} строк "
          f"(испорченных: {report['invalid_dropped']}, дубликатов: {report['duplicates_dropped']})")
    print(f"results.csv: {n} строк → {out_path}")
    print(f"Подозрительных (скор ≥ {THRESHOLD_SUSPICIOUS}): {high} ({high / n:.1%})")
    print(f"Уровни: низкий={low}, средний={mid}, высокий={high}")
    print("Гистограмма скоров (по 10 баллов):")
    bins = (scores["score"] // 10).clip(upper=9).value_counts().reindex(range(10), fill_value=0)
    longest = max(int(bins.max()), 1)
    for b, count in bins.items():
        bar = "█" * max(1, round(int(count) / longest * 40)) if count else ""
        print(f"  {int(b) * 10:>3}–{int(b) * 10 + 9:<3} {int(count):>4} {bar}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
