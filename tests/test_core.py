"""Юнит-тесты детерминированного ядра TRACE Lite (без Streamlit).

Запуск:  .venv/bin/python -m unittest discover -s tests -v
"""

from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import networkx as nx
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.export import results_csv_bytes, results_frame, write_results  # noqa: E402
from core.features import build_features  # noqa: E402
from core.graph import (  # noqa: E402
    build_graph,
    build_period_graph,
    chain_subgraph,
    counterparties_table,
    edge_transactions,
    enrich_chains,
    explain_relations,
    find_communities,
    find_mule_chains,
    make_pyvis_html,
    neighbors_subgraph,
)
from core.loader import load_csv  # noqa: E402
from core.rules import (  # noqa: E402
    RULE_META,
    RULE_NAMES,
    WEIGHT_GEO_JUMP,
    WEIGHT_NEW_ACCOUNT,
    WEIGHT_OUTLIER,
    WEIGHT_ROUND_BELOW,
    WEIGHT_TIME,
    WEIGHT_TRANSIT,
)
from core.scoring import (  # noqa: E402
    THRESHOLD_SUSPICIOUS,
    level,
    score_accounts,
    score_transactions,
)

HEADER = (
    "transaction_id,timestamp,sender_account,receiver_account,amount,"
    "channel,city,sender_account_age_days"
)


def csv_bytes(rows: list[list], header: str = HEADER, sep: str = ",") -> bytes:
    lines = [sep.join(header.split(","))]
    for row in rows:
        lines.append(sep.join(str(x) for x in row))
    return ("\n".join(lines) + "\n").encode("utf-8")


def row(tid, ts, sender, receiver, amount, city="Алматы", age=100, channel="card"):
    return [tid, ts, sender, receiver, amount, channel, city, age]


class RuleTestCase(unittest.TestCase):
    """Каждое правило проверяется изолированно на минимальном наборе строк."""

    def score(self, rows, header=HEADER):
        df, report = load_csv(io.BytesIO(csv_bytes(rows, header=header)))
        scores = score_transactions(df)
        return df, scores, report

    def rules_of(self, scores, tid):
        return scores.set_index("transaction_id").loc[tid, "rules"]

    def score_of(self, scores, tid):
        return int(scores.set_index("transaction_id").loc[tid, "score"])

    def reasons_of(self, scores, tid):
        return list(scores.set_index("transaction_id").loc[tid, "reasons"])


class TestRule1Outlier(RuleTestCase):
    def test_amount_at_least_5x_median_triggers(self):
        df, sc, _ = self.score([
            row("T1", "2026-01-10 10:00:00", "A", "B", 1000),
            row("T2", "2026-01-10 11:00:00", "A", "C", 1000),
            row("T3", "2026-01-10 12:00:00", "A", "D", 6000),
        ])
        self.assertEqual(self.rules_of(sc, "T3"), ["outlier"])
        self.assertEqual(self.score_of(sc, "T3"), WEIGHT_OUTLIER)
        self.assertIn("раза выше обычной", self.reasons_of(sc, "T3")[0])
        self.assertEqual(self.score_of(sc, "T1"), 0)

    def test_below_5x_does_not_trigger(self):
        _, sc, _ = self.score([
            row("T1", "2026-01-10 10:00:00", "A", "B", 1000),
            row("T2", "2026-01-10 11:00:00", "A", "C", 1000),
            row("T3", "2026-01-10 12:00:00", "A", "D", 4999),
        ])
        self.assertNotIn("outlier", self.rules_of(sc, "T3"))

    def test_requires_three_outgoing_for_median(self):
        _, sc, _ = self.score([
            row("T1", "2026-01-10 10:00:00", "A", "B", 100),
            row("T2", "2026-01-10 12:00:00", "A", "C", 100000),
        ])
        self.assertEqual(self.score_of(sc, "T2"), 0)


class TestRule2Time(RuleTestCase):
    def test_night_activity(self):
        _, sc, _ = self.score([row("T1", "2026-01-10 02:15:00", "A", "B", 1234)])
        self.assertEqual(self.rules_of(sc, "T1"), ["time"])
        self.assertEqual(self.score_of(sc, "T1"), WEIGHT_TIME)
        self.assertIn("ночи", self.reasons_of(sc, "T1")[0])

    def test_daytime_does_not_trigger(self):
        _, sc, _ = self.score([row("T1", "2026-01-10 12:15:00", "A", "B", 1234)])
        self.assertEqual(self.score_of(sc, "T1"), 0)

    def test_four_transfers_within_10_minutes(self):
        _, sc, _ = self.score([
            row("T1", "2026-01-10 12:00:00", "A", "B", 1234),
            row("T2", "2026-01-10 12:02:00", "A", "C", 1234),
            row("T3", "2026-01-10 12:05:00", "A", "D", 1234),
            row("T4", "2026-01-10 12:08:00", "A", "E", 1234),
        ])
        self.assertEqual(self.rules_of(sc, "T4"), ["time"])
        self.assertIn("4 переводов за 10 минут", self.reasons_of(sc, "T4")[0])
        self.assertEqual(self.score_of(sc, "T4"), WEIGHT_TIME)

    def test_three_transfers_or_spread_out_do_not_trigger(self):
        _, sc, _ = self.score([
            row("T1", "2026-01-10 12:00:00", "A", "B", 1234),
            row("T2", "2026-01-10 12:02:00", "A", "C", 1234),
            row("T3", "2026-01-10 12:05:00", "A", "D", 1234),
        ])
        self.assertTrue(all(s == 0 for s in sc["score"]))

        _, sc2, _ = self.score([
            row("T1", "2026-01-10 12:00:00", "A", "B", 1234),
            row("T2", "2026-01-10 12:04:00", "A", "C", 1234),
            row("T3", "2026-01-10 12:08:00", "A", "D", 1234),
            row("T4", "2026-01-10 12:12:00", "A", "E", 1234),
        ])
        self.assertTrue(all("time" not in r for r in sc2["rules"]))

    def test_simultaneous_transfers_are_order_independent(self):
        rows = [
            row("T1", "2026-01-10 12:00:00", "A", "B", 1234),
            row("T2", "2026-01-10 12:00:00", "A", "C", 1234),
            row("T3", "2026-01-10 12:00:00", "A", "D", 1234),
            row("T4", "2026-01-10 12:00:00", "A", "E", 1234),
        ]
        _, sc, _ = self.score(rows)
        self.assertEqual(set(sc["score"]), {WEIGHT_TIME})
        _, sc_rev, _ = self.score(list(reversed(rows)))
        self.assertEqual(set(sc_rev["score"]), {WEIGHT_TIME})


class TestRule3Transit(RuleTestCase):
    def test_transit_90_percent_within_60_minutes(self):
        _, sc, _ = self.score([
            row("T1", "2026-01-10 10:00:00", "S", "R", 100000),
            row("T2", "2026-01-10 10:20:00", "R", "D", 95000),
        ])
        self.assertEqual(self.rules_of(sc, "T1"), ["transit"])
        self.assertEqual(self.score_of(sc, "T1"), WEIGHT_TRANSIT)
        self.assertIn("насквозь", self.reasons_of(sc, "T1")[0])
        self.assertNotIn("transit", self.rules_of(sc, "T2"))

    def test_below_90_percent_does_not_trigger(self):
        _, sc, _ = self.score([
            row("T1", "2026-01-10 10:00:00", "S", "R", 100000),
            row("T2", "2026-01-10 10:20:00", "R", "D", 80000),
        ])
        self.assertNotIn("transit", self.rules_of(sc, "T1"))

    def test_outside_60_minutes_does_not_trigger(self):
        _, sc, _ = self.score([
            row("T1", "2026-01-10 10:00:00", "S", "R", 100000),
            row("T2", "2026-01-10 11:01:00", "R", "D", 95000),
        ])
        self.assertNotIn("transit", self.rules_of(sc, "T1"))

    def test_small_received_amount_also_triggers(self):
        # В условии кейса для правила транзита нет минимального порога суммы.
        _, sc, _ = self.score([
            row("T1", "2026-01-10 10:00:00", "S", "R", 9000),
            row("T2", "2026-01-10 10:10:00", "R", "D", 8100),
        ])
        self.assertIn("transit", self.rules_of(sc, "T1"))
        self.assertEqual(self.score_of(sc, "T1"), WEIGHT_TRANSIT)

    def test_transit_at_exactly_60_minutes_triggers(self):
        _, sc, _ = self.score([
            row("T1", "2026-01-10 10:00:00", "S", "R", 100000),
            row("T2", "2026-01-10 11:00:00", "R", "D", 95000),
        ])
        self.assertIn("transit", self.rules_of(sc, "T1"))

    def test_transit_same_timestamp_outgoing_does_not_count_as_forward(self):
        _, sc, _ = self.score([
            row("T1", "2026-01-10 10:00:00", "S", "R", 100000),
            row("T2", "2026-01-10 10:00:00", "R", "D", 95000),
        ])
        self.assertNotIn("transit", self.rules_of(sc, "T1"))


class TestRule4NewAccount(RuleTestCase):
    def test_new_account_immediate_large_transfer(self):
        _, sc, _ = self.score([row("T1", "2026-01-10 12:00:00", "A", "B", 110000, age=10)])
        self.assertEqual(self.rules_of(sc, "T1"), ["new_account"])
        self.assertEqual(self.score_of(sc, "T1"), WEIGHT_NEW_ACCOUNT)
        self.assertIn("счёту 10 дн.", self.reasons_of(sc, "T1")[0])

    def test_old_account_does_not_trigger(self):
        _, sc, _ = self.score([row("T1", "2026-01-10 12:00:00", "A", "B", 110000, age=40)])
        self.assertEqual(self.score_of(sc, "T1"), 0)

    def test_first_day_sum_below_threshold_does_not_trigger(self):
        _, sc, _ = self.score([row("T1", "2026-01-10 12:00:00", "A", "B", 60000, age=5)])
        self.assertEqual(self.score_of(sc, "T1"), 0)

    def test_missing_age_skips_rule(self):
        _, sc, _ = self.score([row("T1", "2026-01-10 12:00:00", "A", "B", 110000, age="")])
        self.assertNotIn("new_account", self.rules_of(sc, "T1"))

    def test_age_boundary_is_strictly_less_than_30_days(self):
        _, sc, _ = self.score([row("T1", "2026-01-10 12:00:00", "A", "B", 110000, age=29)])
        self.assertIn("new_account", self.rules_of(sc, "T1"))
        _, sc2, _ = self.score([row("T1", "2026-01-10 12:00:00", "A", "B", 110000, age=30)])
        self.assertNotIn("new_account", self.rules_of(sc2, "T1"))


class TestRule5GeoJump(RuleTestCase):
    def test_different_cities_within_3_hours(self):
        _, sc, _ = self.score([
            row("T1", "2026-01-10 12:00:00", "A", "B", 1234, city="Алматы"),
            row("T2", "2026-01-10 14:00:00", "A", "C", 2345, city="Астана"),
        ])
        self.assertEqual(self.rules_of(sc, "T2"), ["geo_jump"])
        self.assertEqual(self.score_of(sc, "T2"), WEIGHT_GEO_JUMP)
        self.assertIn("Алматы и Астана", self.reasons_of(sc, "T2")[0])

    def test_three_hours_exactly_does_not_trigger(self):
        _, sc, _ = self.score([
            row("T1", "2026-01-10 12:00:00", "A", "B", 1234, city="Алматы"),
            row("T2", "2026-01-10 15:00:00", "A", "C", 2345, city="Астана"),
        ])
        self.assertNotIn("geo_jump", self.rules_of(sc, "T2"))

    def test_unknown_city_does_not_break_detection(self):
        _, sc, _ = self.score([
            row("T1", "2026-01-10 12:00:00", "A", "B", 1234, city="Алматы"),
            row("T2", "2026-01-10 12:30:00", "A", "B", 1234, city="unknown"),
            row("T3", "2026-01-10 13:00:00", "A", "C", 2345, city="Астана"),
        ])
        self.assertIn("geo_jump", self.rules_of(sc, "T3"))
        self.assertNotIn("geo_jump", self.rules_of(sc, "T2"))

    def test_unknown_city_alone_never_triggers(self):
        _, sc, _ = self.score([
            row("T1", "2026-01-10 12:00:00", "A", "B", 1234, city="unknown"),
            row("T2", "2026-01-10 13:00:00", "A", "C", 2345, city="Астана"),
        ])
        self.assertNotIn("geo_jump", self.rules_of(sc, "T2"))


class TestAmplifierAndScoring(RuleTestCase):
    def test_round_below_amplifier(self):
        for amount, expected in [(49000, WEIGHT_ROUND_BELOW), (50000, 0), (48000, 0),
                                 (99000, WEIGHT_ROUND_BELOW), (198000, WEIGHT_ROUND_BELOW)]:
            _, sc, _ = self.score([row("T1", "2026-01-10 12:00:00", "A", "B", amount)])
            self.assertEqual(self.score_of(sc, "T1"), expected, msg=f"amount={amount}")
        _, sc, _ = self.score([row("T1", "2026-01-10 12:00:00", "A", "B", 49000)])
        self.assertEqual(self.rules_of(sc, "T1"), ["round_below"])
        self.assertIn("круглого порога", self.reasons_of(sc, "T1")[0])

    def test_required_rule_weights_match_case_spec(self):
        self.assertEqual(WEIGHT_OUTLIER, 30)
        self.assertEqual(WEIGHT_TIME, 20)
        self.assertEqual(WEIGHT_TRANSIT, 45)
        self.assertEqual(WEIGHT_NEW_ACCOUNT, 25)
        self.assertEqual(WEIGHT_GEO_JUMP, 25)
        self.assertEqual(WEIGHT_ROUND_BELOW, 10)

    def test_score_is_sum_capped_at_100(self):
        # Ночь + выброс + усилитель одновременно: 20 + 30 + 10 = 60.
        _, sc, _ = self.score([
            row("T1", "2026-01-10 11:00:00", "A", "B", 1000),
            row("T2", "2026-01-10 12:00:00", "A", "B", 1000),
            row("T3", "2026-01-10 02:00:00", "A", "C", 49000),
        ])
        self.assertEqual(self.score_of(sc, "T3"), 60)
        self.assertEqual(set(self.rules_of(sc, "T3")), {"outlier", "time", "round_below"})
        self.assertEqual(sc["score"].max(), 60)
        self.assertTrue((sc["score"] <= 100).all())

    def test_score_never_exceeds_100_with_many_rules(self):
        _, sc, _ = self.score([
            row("T0", "2026-01-10 09:00:00", "A", "Z", 100000, age=10),
            row("T1", "2026-01-10 10:00:00", "A", "B", 1000, age=10),
            row("T2", "2026-01-10 10:02:00", "A", "C", 1000, age=10),
            row("T3", "2026-01-10 10:04:00", "A", "D", 1000, age=10),
            row("T4", "2026-01-10 10:05:00", "A", "R", 49000, age=10, city="Алматы"),
            row("T5", "2026-01-10 10:20:00", "R", "E", 48000, age=10, city="Астана"),
        ])
        self.assertTrue((sc["score"] >= 0).all())
        self.assertTrue((sc["score"] <= 100).all())
        # У T4 срабатывают 5 правил (30+20+30+25+10=115), итог ограничен 100.
        self.assertEqual(set(self.rules_of(sc, "T4")),
                         {"outlier", "time", "transit", "new_account", "round_below"})
        self.assertEqual(self.score_of(sc, "T4"), 100)

    def test_level_boundaries(self):
        self.assertEqual(level(0), "низкий")
        self.assertEqual(level(39), "низкий")
        self.assertEqual(level(40), "средний")
        self.assertEqual(level(69), "средний")
        self.assertEqual(level(70), "высокий")
        self.assertEqual(level(100), "высокий")
        self.assertEqual(THRESHOLD_SUSPICIOUS, 70)

    def test_every_triggered_rule_has_human_reason(self):
        df, _ = load_csv(ROOT / "data" / "transactions.csv")
        sc = score_transactions(df)
        for row_ in sc.itertuples(index=False):
            self.assertEqual(len(row_.rules), len(row_.reasons))
            for rule_key, reason in zip(row_.rules, row_.reasons):
                self.assertIn(rule_key, RULE_NAMES)
                self.assertTrue(reason.strip())
        high = sc[sc["score"] >= THRESHOLD_SUSPICIOUS]
        self.assertGreater(len(high), 0)
        self.assertTrue(all(len(r) > 0 for r in high["reasons"]))

    def test_rule_meta_matches_constants(self):
        self.assertEqual(RULE_META["outlier"]["weight"], WEIGHT_OUTLIER)
        self.assertEqual(RULE_META["time"]["weight"], WEIGHT_TIME)
        self.assertEqual(RULE_META["transit"]["weight"], WEIGHT_TRANSIT)
        self.assertEqual(RULE_META["new_account"]["weight"], WEIGHT_NEW_ACCOUNT)
        self.assertEqual(RULE_META["geo_jump"]["weight"], WEIGHT_GEO_JUMP)
        self.assertEqual(RULE_META["round_below"]["weight"], WEIGHT_ROUND_BELOW)
        self.assertEqual(len(RULE_META), 6)

    def test_deterministic_under_row_shuffle(self):
        df, _ = load_csv(ROOT / "data" / "transactions.csv")
        base = score_transactions(df).set_index("transaction_id").sort_index()
        shuffled = df.sample(frac=1.0, random_state=7).reset_index(drop=True)
        other = score_transactions(shuffled).set_index("transaction_id").sort_index()
        self.assertTrue(base["score"].equals(other["score"]))
        self.assertEqual(list(base["reasons"]), list(other["reasons"]))
        self.assertEqual(list(base["rules"]), list(other["rules"]))


class TestAccountScoring(unittest.TestCase):
    def test_formula_incoming_high_and_burst(self):
        df = pd.DataFrame({
            "transaction_id": ["T1", "T2", "T3"],
            "timestamp": pd.to_datetime([
                "2026-01-10 10:00", "2026-01-10 11:00", "2026-01-10 12:00",
            ]),
            "sender_account": ["S1", "S2", "R"],
            "receiver_account": ["R", "R", "D"],
            "amount": [100.0, 100.0, 50.0],
        })
        tx_scores = pd.DataFrame({
            "transaction_id": ["T1", "T2", "T3"],
            "score": [80, 80, 0],
            "level": ["высокий", "высокий", "низкий"],
            "reasons": [["x"], ["y"], []],
        })
        acc = score_accounts(df, tx_scores).set_index("account_id")
        # R: база 0, два высокорисковых входящих от разных счетов → +10.
        self.assertEqual(int(acc.loc["R", "score"]), 10)
        self.assertEqual(acc.loc["R", "level"], "низкий")
        self.assertTrue(any("высоким скором" in r for r in acc.loc["R", "reasons"]))
        # S1/S2: база 80 → высокий.
        self.assertEqual(int(acc.loc["S1", "score"]), 80)
        self.assertEqual(acc.loc["S1", "level"], "высокий")

    def test_burst_bonus_five_senders_24h(self):
        df = pd.DataFrame({
            "transaction_id": [f"T{i}" for i in range(1, 6)],
            "timestamp": pd.to_datetime([f"2026-01-10 1{i}:00" for i in range(5)]),
            "sender_account": [f"S{i}" for i in range(5)],
            "receiver_account": ["R"] * 5,
            "amount": [100.0] * 5,
        })
        tx_scores = pd.DataFrame({
            "transaction_id": df["transaction_id"],
            "score": [0] * 5,
            "level": ["низкий"] * 5,
            "reasons": [[] for _ in range(5)],
        })
        acc = score_accounts(df, tx_scores).set_index("account_id")
        self.assertEqual(int(acc.loc["R", "score"]), 20)
        self.assertTrue(any("разных отправителей за 24 ч" in r for r in acc.loc["R", "reasons"]))

    def test_empty_inputs(self):
        empty = pd.DataFrame(columns=["transaction_id", "score", "level", "reasons"])
        self.assertTrue(score_accounts(pd.DataFrame(columns=["sender_account", "receiver_account",
                                                            "transaction_id"]), empty).empty)

    def test_demo_accounts_are_bounded(self):
        df, _ = load_csv(ROOT / "data" / "transactions.csv")
        sc = score_transactions(df)
        acc = score_accounts(df, sc)
        self.assertTrue(((acc["score"] >= 0) & (acc["score"] <= 100)).all())
        self.assertTrue(acc["account_id"].is_unique)
        self.assertTrue(set(acc["account_id"]) == set(df["sender_account"]) | set(df["receiver_account"]))


class TestMalformedRawInput(unittest.TestCase):
    """Ядро не падает даже на «сыром» DataFrame в обход loader."""

    def raw_frame(self):
        import numpy as np
        return pd.DataFrame({
            "transaction_id": ["T1", "T2", "T3", "T4", "T5", "T6"],
            "timestamp": ["2026-01-10 10:00", "bad-date", None, "2026-01-10 02:00",
                          "2026-01-10 10:05", "bad"],
            "sender_account": ["A", "A", "A", None, "A", "Z"],
            "receiver_account": ["B", "B", "B", "B", None, "Y"],
            "amount": [1000, "oops", np.nan, 49000, 2000, 100],
        })

    def test_score_transactions_survives_malformed_values(self):
        raw = self.raw_frame()
        sc = score_transactions(raw)
        self.assertEqual(len(sc), len(raw))
        self.assertTrue(sc["score"].between(0, 100).all())
        self.assertTrue(all(len(r) == len(x) for r, x in zip(sc["reasons"], sc["rules"])))
        self.assertEqual(list(sc.loc[sc["transaction_id"] == "T4", "rules"])[0],
                         ["time", "round_below"])
        self.assertTrue(sc["score"].map(lambda v: isinstance(int(v), int)).all())

    def test_score_accounts_survives_malformed_values(self):
        raw = self.raw_frame()
        sc = score_transactions(raw)
        acc = score_accounts(raw, sc)
        self.assertTrue(((acc["score"] >= 0) & (acc["score"] <= 100)).all())
        self.assertTrue(acc["account_id"].is_unique)
        self.assertTrue({"A", "B", "Y", "Z"} <= set(acc["account_id"]))

    def test_missing_required_columns_raise_clear_error(self):
        with self.assertRaises(ValueError) as ctx:
            score_transactions(pd.DataFrame({"transaction_id": ["T1"], "amount": [10]}))
        self.assertIn("обязательных колонок", str(ctx.exception))

    def test_empty_dataframe_scores_empty(self):
        empty = pd.DataFrame(columns=["transaction_id", "timestamp", "sender_account",
                                      "receiver_account", "amount"])
        sc = score_transactions(empty)
        self.assertTrue(sc.empty)
        self.assertEqual(list(sc.columns),
                         ["transaction_id", "score", "level", "reasons", "rules", "risk_score"])
        self.assertTrue(score_accounts(empty, sc).empty)


class TestLoaderValidation(unittest.TestCase):
    def test_missing_column(self):
        data = b"transaction_id,timestamp,sender_account,amount\nT1,2026-01-10 10:00,A,100\n"
        with self.assertRaises(ValueError) as ctx:
            load_csv(io.BytesIO(data))
        self.assertIn("Отсутствуют обязательные колонки", str(ctx.exception))
        self.assertIn("receiver_account", str(ctx.exception))

    def test_empty_file_and_header_only(self):
        for data in (b"", b"   \n\n", HEADER.encode() + b"\n"):
            with self.assertRaises(ValueError):
                load_csv(io.BytesIO(data))

    def test_invalid_encoding_and_binary(self):
        bad = "transaction_id,timestamp,sender_account,receiver_account,amount\nT1,2026-01-10 10:00,Счёт,Б,100\n".encode("cp1251")
        with self.assertRaises(ValueError) as ctx:
            load_csv(io.BytesIO(bad))
        self.assertIn("UTF-8", str(ctx.exception))
        with self.assertRaises(ValueError):
            load_csv(io.BytesIO(b"\x00\x01\x02binary"))

    def test_utf16_and_semicolon_and_currency_amounts(self):
        text = HEADER.replace(",", ";") + "\nT1;01.11.2026 03:12:45;A;B;49 900 ₸;card;Алматы;12\n"
        df, rep = load_csv(io.BytesIO(text.encode("utf-16")))
        self.assertEqual(len(df), 1)
        self.assertEqual(df["amount"].iloc[0], 49900)
        self.assertEqual(df["timestamp"].iloc[0], pd.Timestamp("2026-11-01 03:12:45"))
        self.assertEqual(rep["valid"], 1)

    def test_bad_rows_dropped_with_report(self):
        data = csv_bytes([
            row("T1", "2026-01-10 10:00:00", "A", "B", 100),
            row("T2", "not-a-date", "A", "B", 100),
            row("T3", "2026-01-10 10:01:00", "A", "B", "abc"),
            row("T4", "2026-01-10 10:02:00", "A", "B", -5),
            row("T5", "2026-01-10 10:03:00", "", "B", 100),
            row("T6", "2026-01-10 10:04:00", "A", "A", 100),
            row("T1", "2026-01-10 10:05:00", "C", "D", 200),
        ])
        df, rep = load_csv(io.BytesIO(data))
        self.assertEqual(list(df["transaction_id"]), ["T1"])
        self.assertEqual(df["amount"].iloc[0], 100)
        codes = {i["code"]: i["rows"] for i in rep["issues"]}
        self.assertEqual(codes["invalid_timestamp"], 1)
        self.assertEqual(codes["invalid_amount"], 2)
        self.assertEqual(codes["invalid_account"], 1)
        self.assertEqual(codes["self_transfer"], 1)
        self.assertEqual(codes["duplicate_transaction_id"], 1)
        self.assertEqual(rep["total_rows"], 7)
        self.assertEqual(rep["valid"], 1)

    def test_all_rows_invalid_raises(self):
        data = csv_bytes([row("T1", "bad", "A", "B", 100)])
        with self.assertRaises(ValueError) as ctx:
            load_csv(io.BytesIO(data))
        self.assertIn("Ни одной корректной строки".lower(), str(ctx.exception).lower())

    def test_missing_optional_columns_are_filled(self):
        header = "transaction_id,timestamp,sender_account,receiver_account,amount"
        data = (header + "\nT1,2026-01-10 10:00:00,A,B,100\n").encode("utf-8")
        df, rep = load_csv(io.BytesIO(data))
        self.assertEqual(list(df.columns), ["transaction_id", "timestamp", "sender_account",
                                            "receiver_account", "amount", "channel", "city",
                                            "sender_account_age_days"])
        self.assertEqual(df["channel"].iloc[0], "unknown")
        self.assertEqual(df["city"].iloc[0], "unknown")
        self.assertTrue(pd.isna(df["sender_account_age_days"].iloc[0]))
        self.assertIn("channel", rep["optional_missing"])

    def test_invalid_age_is_reported_not_dropped(self):
        data = csv_bytes([row("T1", "2026-01-10 10:00:00", "A", "B", 100, age="abc")])
        df, rep = load_csv(io.BytesIO(data))
        self.assertEqual(len(df), 1)
        self.assertTrue(pd.isna(df["sender_account_age_days"].iloc[0]))
        self.assertIn("invalid_age", {i["code"] for i in rep["issues"]})

    def test_sorted_by_timestamp_then_id(self):
        data = csv_bytes([
            row("T2", "2026-01-10 10:00:00", "A", "B", 100),
            row("T1", "2026-01-10 10:00:00", "A", "B", 100),
            row("T0", "2026-01-09 10:00:00", "A", "B", 100),
        ])
        df, _ = load_csv(io.BytesIO(data))
        self.assertEqual(list(df["transaction_id"]), ["T0", "T1", "T2"])

    def test_missing_path_raises_value_error(self):
        with self.assertRaises(ValueError):
            load_csv("/tmp/definitely-missing-trace-file.csv")


class TestGraphAndChains(unittest.TestCase):
    def synthetic_chain_df(self):
        data = csv_bytes([
            row("T1", "2026-01-10 10:00:00", "A", "B", 100000),
            row("T2", "2026-01-10 10:20:00", "B", "C", 98000),
            row("T3", "2026-01-10 10:40:00", "C", "D", 96000),
        ])
        df, _ = load_csv(io.BytesIO(data))
        return df

    def test_build_graph_aggregates_edges(self):
        df = self.synthetic_chain_df()
        g = build_graph(df)
        self.assertEqual(set(g.nodes), {"A", "B", "C", "D"})
        self.assertTrue(g.has_edge("A", "B"))
        self.assertEqual(g["A"]["B"]["amount"], 100000.0)
        self.assertEqual(g["A"]["B"]["n_tx"], 1)
        self.assertFalse(g.has_edge("B", "A"))

    def test_find_mule_chains(self):
        df = self.synthetic_chain_df()
        chains = find_mule_chains(df)
        self.assertEqual(len(chains), 1)
        c = chains[0]
        self.assertEqual(c["chain_id"], "CHAIN-01")
        self.assertEqual(c["accounts"], ["A", "B", "C", "D"])
        self.assertEqual(c["transaction_ids"], ["T1", "T2", "T3"])
        self.assertEqual(c["intermediaries"], 2)
        self.assertEqual(c["amount"], 100000.0)
        self.assertEqual(c["total_transferred"], 294000.0)
        self.assertAlmostEqual(c["hours"], 0.67, places=2)
        self.assertAlmostEqual(c["leakage_pct"], 96.0, places=1)

    def test_chain_rejects_slow_or_shrinking_transfer(self):
        df, _ = load_csv(io.BytesIO(csv_bytes([
            row("T1", "2026-01-10 10:00:00", "A", "B", 100000),
            row("T2", "2026-01-10 12:00:00", "B", "C", 98000),
            row("T3", "2026-01-10 10:40:00", "C", "D", 50000),
        ])))
        self.assertEqual(find_mule_chains(df), [])

    def test_demo_chains_are_valid(self):
        df, _ = load_csv(ROOT / "data" / "transactions.csv")
        chains = find_mule_chains(df)
        self.assertGreaterEqual(len(chains), 1)
        tx = score_transactions(df)
        acc = score_accounts(df, tx)
        score_map = {r.account_id: (int(r.score), list(r.reasons)) for r in acc.itertuples()}
        enriched = enrich_chains(df, chains, tx, score_map)
        self.assertEqual(len(enriched), len(chains))
        for c in enriched:
            self.assertGreaterEqual(len(c["transaction_ids"]), 3)
            self.assertEqual(len(c["steps"]), len(c["transaction_ids"]))
            self.assertEqual(len(c["accounts"]), len(c["steps"]) + 1)
            self.assertTrue(c["why"])
            self.assertGreaterEqual(c["max_score"], 0)
            for s in c["steps"]:
                self.assertIn("timestamp", s)
                self.assertIn("amount", s)
                self.assertIn("receiver", s)

    def test_neighbors_subgraph_depth_filter_and_truncation(self):
        df, _ = load_csv(ROOT / "data" / "transactions.csv")
        tx = score_transactions(df)
        acc = score_accounts(df, tx)
        score_map = {r.account_id: (int(r.score), list(r.reasons)) for r in acc.itertuples()}
        g = build_graph(df, tx)
        center = "ACC0001"
        sub1 = neighbors_subgraph(g, center, depth=1, score_map=score_map)
        self.assertIn(center, sub1.nodes)
        direct = set(g.predecessors(center)) | set(g.successors(center))
        self.assertTrue(set(sub1.nodes) <= direct | {center})
        sub_min = neighbors_subgraph(g, center, depth=1, min_amount=10**12, score_map=score_map)
        self.assertEqual(set(sub_min.nodes), {center})
        sub_high = neighbors_subgraph(g, center, depth=1, risk_filter=["высокий"], score_map=score_map)
        for n in sub_high.nodes:
            if n != center:
                self.assertEqual(level(score_map.get(n, (0, []))[0]), "высокий")
        sub_small = neighbors_subgraph(g, center, depth=2, score_map=score_map, max_nodes=6)
        self.assertLessEqual(sub_small.number_of_nodes(), 6)
        self.assertIn("truncated", sub_small.graph)
        empty = neighbors_subgraph(g, "NOPE", score_map=score_map)
        self.assertEqual(empty.number_of_nodes(), 0)

    def test_period_graph_filters_by_date_and_amount(self):
        df, _ = load_csv(ROOT / "data" / "transactions.csv")
        tx = score_transactions(df)
        acc = score_accounts(df, tx)
        score_map = {r.account_id: (int(r.score), list(r.reasons)) for r in acc.itertuples()}
        dmin = df["timestamp"].min().date()
        dmax = df["timestamp"].max().date()
        full_g, full_part = build_period_graph(df, tx, score_map)
        self.assertEqual(len(full_part), len(df))
        self.assertEqual(full_g.number_of_edges(), build_graph(df).number_of_edges())

        one_day_g, one_day = build_period_graph(
            df, tx, score_map, start=dmin, end=dmin)
        self.assertEqual(len(one_day), int((df["timestamp"].dt.date == dmin).sum()))
        self.assertTrue(set(one_day_g.nodes) <= set(one_day["sender_account"]) | set(one_day["receiver_account"]))
        self.assertEqual(one_day_g.number_of_edges(),
                         len(one_day[["sender_account", "receiver_account"]].drop_duplicates()))

        high_g, high_part = build_period_graph(
            df, tx, score_map, start=dmin, end=dmax, min_amount=500_000)
        self.assertTrue((high_part["amount"] >= 500_000).all())
        self.assertTrue(all(d["amount"] >= 500_000 for _, _, d in high_g.edges(data=True)))
        for n in one_day_g.nodes:
            self.assertIn("score", one_day_g.nodes[n])

    def test_chain_subgraph_keeps_participants(self):
        df, _ = load_csv(ROOT / "data" / "transactions.csv")
        tx = score_transactions(df)
        acc = score_accounts(df, tx)
        score_map = {r.account_id: (int(r.score), list(r.reasons)) for r in acc.itertuples()}
        g = build_graph(df, tx)
        chain = find_mule_chains(df)[0]
        sub = chain_subgraph(g, chain["accounts"], max_nodes=24)
        self.assertTrue(set(chain["accounts"]) <= set(sub.nodes))

    def test_edge_and_counterparty_helpers(self):
        df = self.synthetic_chain_df()
        tx = score_transactions(df)
        part = edge_transactions(df, tx, "A", "B")
        self.assertEqual(list(part["transaction_id"]), ["T1"])
        self.assertEqual(len(edge_transactions(df, tx, "B", "A")), 0)
        table = counterparties_table(df, "B", tx)
        self.assertEqual(set(table["account"]), {"A", "C"})
        self.assertEqual(int(table.loc[table["account"] == "A", "n_tx"].iloc[0]), 1)
        lines = explain_relations(df, "B", tx, build_graph(df, tx))
        self.assertTrue(lines)
        self.assertTrue(all(isinstance(x, str) and x for x in lines))

    def test_find_communities_deterministic(self):
        g = nx.DiGraph()
        for n in ("A", "B", "C", "D", "E"):
            g.add_node(n, score=80 if n in ("A", "B") else 0)
        for u, v in (("A", "B"), ("B", "C"), ("C", "A"), ("C", "D"), ("D", "E"), ("E", "C")):
            g.add_edge(u, v, amount=1000.0)
        first = find_communities(g)
        second = find_communities(g)
        self.assertEqual(first, second)

    def test_pyvis_html_monochrome(self):
        df = self.synthetic_chain_df()
        tx = score_transactions(df)
        g = build_graph(df, tx)
        scores = {"A": (80, ["r"]), "B": (45, ["r"]), "C": (10, []), "D": (0, [])}
        html = make_pyvis_html(g, scores, selected="A", height=300)
        self.assertIn("<html", html.lower())
        self.assertIn("#0A0A0A", html)
        self.assertNotIn("pyvis", html.lower()[:100])


class TestExportAndCli(unittest.TestCase):
    def test_results_frame_contract(self):
        df, _ = load_csv(ROOT / "data" / "transactions.csv")
        tx = score_transactions(df)
        frame = results_frame(df, tx)
        self.assertEqual(list(frame.columns), ["transaction_id", "risk_score"])
        self.assertEqual(len(frame), 1000)
        self.assertTrue(frame["transaction_id"].is_monotonic_increasing)
        self.assertTrue(frame["transaction_id"].is_unique)
        self.assertTrue(frame["risk_score"].between(0, 100).all())
        self.assertTrue(pd.api.types.is_integer_dtype(frame["risk_score"]))
        self.assertFalse(frame.isna().any().any())

    def test_write_results_and_bytes_identical(self):
        df, _ = load_csv(ROOT / "data" / "transactions.csv")
        tx = score_transactions(df)
        with tempfile.TemporaryDirectory() as tmp:
            p1 = write_results(df, tx, Path(tmp) / "r1.csv")
            p2 = write_results(df, tx, Path(tmp) / "r2.csv")
            self.assertEqual(p1.read_bytes(), p2.read_bytes())
            self.assertEqual(p1.read_bytes(), results_csv_bytes(df, tx))
            first_line = p1.read_text(encoding="utf-8").splitlines()[0]
            self.assertEqual(first_line, "transaction_id,risk_score")

    def test_repo_results_csv_matches_scoring(self):
        df, _ = load_csv(ROOT / "data" / "transactions.csv")
        tx = score_transactions(df)
        on_disk = pd.read_csv(ROOT / "results.csv")
        expected = results_frame(df, tx)
        pd.testing.assert_frame_equal(on_disk, expected)

    def test_cli_runs_and_is_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = ROOT / "results.csv"
            before = target.read_bytes()
            for _ in range(2):
                proc = subprocess.run(
                    [sys.executable, str(ROOT / "generate_results.py"),
                     str(ROOT / "data" / "transactions.csv")],
                    cwd=str(ROOT), capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertIn("results.csv: 1000 строк", proc.stdout)
            after = target.read_bytes()
            self.assertEqual(before, after)
            lines = after.decode("utf-8").strip().splitlines()
            self.assertEqual(len(lines), 1001)
            self.assertEqual(lines[0], "transaction_id,risk_score")

    def test_cli_bad_csv_returns_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.csv"
            bad.write_bytes(b"foo,bar\n1,2\n")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "generate_results.py"), str(bad)],
                cwd=str(ROOT), capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("ОШИБКА", proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)


if __name__ == "__main__":
    unittest.main()
