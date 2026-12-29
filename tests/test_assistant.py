"""Tests for the optional AI Analyst Assistant (mock OpenAI-compatible provider).

Run:  .venv/bin/python -m unittest discover -s tests -v

No external network or real API credentials are used here. The local HTTP
server emulates an OpenAI-compatible ``/chat/completions`` endpoint.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import assistant  # noqa: E402
from core.export import results_csv_bytes  # noqa: E402
from core.graph import enrich_chains, find_mule_chains  # noqa: E402
from core.loader import load_csv  # noqa: E402
from core.scoring import score_accounts, score_transactions  # noqa: E402


def _demo():
    df, _ = load_csv(ROOT / "data" / "transactions.csv")
    tx = score_transactions(df)
    acc = score_accounts(df, tx)
    chains = find_mule_chains(df)
    score_map = {r.account_id: (int(r.score), list(r.reasons)) for r in acc.itertuples()}
    details = {c["chain_id"]: c for c in enrich_chains(df, chains, tx, score_map)}
    return df, tx, acc, chains, details


class _MockProvider:
    """Small local OpenAI-compatible server for deterministic assistant tests."""

    def __init__(self, status: int = 200, body: dict | bytes | None = None, delay: float = 0.0):
        self.status = status
        self.delay = delay
        if body is None:
            body = {
                "id": "mock-1",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "mock answer"}}],
            }
        if isinstance(body, dict):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.body = body
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except Exception:  # noqa: BLE001
                    parsed = None
                outer.requests.append({
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": parsed,
                    "raw": raw.decode("utf-8", errors="replace"),
                })
                if outer.delay:
                    time.sleep(outer.delay)
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(outer.body)

            def log_message(self, *args):  # noqa: D401
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/v1"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class AssistantTestBase(unittest.TestCase):
    def setUp(self):
        self._read_secrets_impl = assistant._read_secrets
        self.secrets: dict[str, object] = {}
        p = patch.object(assistant, "_read_secrets", side_effect=lambda: dict(self.secrets))
        p.start()
        self.addCleanup(p.stop)

    def configure(self, base_url: str, key: str = "sk-test-key",
                  model: str = "mock-model", timeout: str = "5",
                  effort: str = "") -> None:
        self.secrets[assistant.ENV_KEY] = key
        self.secrets[assistant.ENV_BASE_URL] = base_url
        self.secrets[assistant.ENV_MODEL] = model
        self.secrets[assistant.ENV_TIMEOUT] = timeout
        self.secrets[assistant.ENV_REASONING_EFFORT] = effort


class TestConfiguration(AssistantTestBase):
    def test_missing_config_is_clear_and_non_throwing(self):
        cfg = assistant.get_config()
        self.assertFalse(cfg["configured"])
        self.assertFalse(assistant.is_enabled())
        res = assistant.ask("Why is this risky?", {"dataset": {}})
        self.assertFalse(res.ok)
        self.assertIn(assistant.ENV_KEY, res.error or "")
        self.assertIn("не настроен", res.error or "")
        self.assertEqual(res.text, "")
        pub = assistant.public_config()
        self.assertNotIn("api_key", pub)

    def test_secrets_config_resolution_and_timeout_bounds(self):
        self.configure(
            "https://provider.example/v1/", key="sk-secret",
            model="my-model", timeout="999", effort="none",
        )
        cfg = assistant.get_config()
        self.assertTrue(cfg["configured"])
        self.assertTrue(assistant.is_enabled())
        self.assertEqual(cfg["base_url"], "https://provider.example/v1")
        self.assertEqual(cfg["model"], "my-model")
        self.assertEqual(cfg["timeout"], 300.0)
        self.assertEqual(cfg["reasoning_effort"], "none")

        self.secrets[assistant.ENV_TIMEOUT] = "not-a-number"
        self.assertEqual(assistant.get_config()["timeout"], assistant.DEFAULT_TIMEOUT_S)

    def test_flat_and_structured_secret_sources(self):
        flat = {
            assistant.ENV_KEY: "sk-from-secrets",
            assistant.ENV_BASE_URL: "https://secrets.example/v1",
            assistant.ENV_MODEL: "secret-model",
            assistant.ENV_TIMEOUT: "12",
        }
        with patch.dict(sys.modules, {"streamlit": SimpleNamespace(secrets=flat)}):
            parsed = self._read_secrets_impl()
            self.assertEqual(parsed, flat)
        self.secrets = flat
        cfg = assistant.get_config()
        self.assertEqual(cfg["api_key"], "sk-from-secrets")
        self.assertEqual(cfg["base_url"], "https://secrets.example/v1")
        self.assertEqual(cfg["model"], "secret-model")
        self.assertEqual(cfg["timeout"], 12.0)

        structured = {
            "llm": {
                "api_key": "sk-llm",
                "base_url": "https://llm.example/v1",
                "model": "llm-model",
                "timeout": 7,
                "reasoning_effort": "high",
            }
        }
        with patch.dict(sys.modules, {"streamlit": SimpleNamespace(secrets=structured)}):
            parsed = self._read_secrets_impl()
            self.assertEqual(parsed[assistant.ENV_KEY], "sk-llm")
            self.assertEqual(parsed[assistant.ENV_BASE_URL], "https://llm.example/v1")
            self.assertEqual(parsed[assistant.ENV_MODEL], "llm-model")
            self.assertEqual(parsed[assistant.ENV_TIMEOUT], "7")
            self.assertEqual(parsed[assistant.ENV_REASONING_EFFORT], "high")

    def test_unavailable_secrets_are_handled_gracefully(self):
        with patch.dict(sys.modules, {"streamlit": SimpleNamespace()}):
            self.assertEqual(self._read_secrets_impl(), {})
        with patch.object(assistant, "_read_secrets", return_value={}):
            cfg = assistant.get_config()
            self.assertFalse(cfg["configured"])
            self.assertIn("Streamlit Secrets", assistant.MISSING_CONFIG_MESSAGE)


class TestPrivacySafeContext(AssistantTestBase):
    def test_context_is_anonymised_and_bounded(self):
        df, tx, acc, chains, details = _demo()
        top_tx_row = tx.sort_values(["score", "transaction_id"], ascending=[False, True]).iloc[0]
        top_tx = str(top_tx_row["transaction_id"])
        top_acc = str(acc.iloc[0]["account_id"])
        chain = chains[0] if chains else None

        ctx, redactions = assistant.prepare_context_bundle(
            df, tx, acc, chains,
            tx_id=top_tx, account_id=top_acc,
            chain_id=chain["chain_id"] if chain else None,
            chain_details=details,
        )
        dump = json.dumps(ctx, ensure_ascii=False, sort_keys=True)
        self.assertLessEqual(len(dump), assistant.MAX_CONTEXT_CHARS)

        # Raw identifiers must not be transmitted.
        self.assertNotIn(top_acc, dump)
        self.assertNotIn(top_tx, dump)
        for acc_id in df["sender_account"].head(30):
            self.assertNotIn(str(acc_id), dump)
        for tid in df["transaction_id"].head(30):
            self.assertNotIn(str(tid), dump)
        # Unnecessary metadata: cities, channels and exact timestamps are excluded.
        for city in df["city"].dropna().unique().tolist():
            if city and city != "unknown":
                self.assertNotIn(str(city), dump)
        for channel in df["channel"].dropna().unique().tolist():
            self.assertNotIn(str(channel), dump)
        self.assertNotIn("2026-11-", dump)  # no exact timestamps/dates

        # Pseudonyms are stable and local redaction works.
        self.assertIn(top_acc, redactions)
        self.assertIn(top_tx, redactions)
        self.assertNotEqual(redactions[top_acc], top_acc)
        self.assertNotEqual(redactions[top_tx], top_tx)
        redacted = assistant._redact_text(f"check {top_acc} and {top_tx}", redactions)
        self.assertNotIn(top_acc, redacted)
        self.assertNotIn(top_tx, redacted)
        self.assertIn(redactions[top_acc], redacted)

        # Context is minimal: capped lists, no raw reason strings, no full CSV.
        self.assertIn("dataset", ctx)
        self.assertIn("selected_transaction", ctx)
        self.assertIn("selected_account", ctx)
        self.assertLessEqual(len(ctx["dataset"].get("top_high_risk_accounts", [])), 6)
        self.assertLessEqual(len(ctx["selected_account"].get("top_counterparties", [])), 5)
        if "selected_transaction" in ctx:
            self.assertLessEqual(len(ctx["selected_transaction"].get("pair_recent_or_top", [])), 8)
        if chain and "selected_chain" in ctx:
            self.assertLessEqual(len(ctx["selected_chain"].get("steps", [])), 12)

    def test_context_never_exceeds_small_limit(self):
        df, tx, acc, chains, details = _demo()
        ctx = assistant.prepare_context(
            df, tx, acc, chains,
            tx_id=str(tx.iloc[0]["transaction_id"]),
            account_id=str(acc.iloc[0]["account_id"]),
            chain_id=chains[0]["chain_id"] if chains else None,
            chain_details=details,
            max_chars=600,
        )
        self.assertLessEqual(len(json.dumps(ctx, ensure_ascii=False, sort_keys=True)), 600)
        self.assertIn("dataset", ctx)

    def test_make_aggregates_does_not_include_raw_account_id(self):
        agg = assistant.make_aggregates(
            "ACC-REAL-123", 85, "высокий", ["Крупная сумма"],
            {"out_count": 2, "in_count": 1, "unique_senders": 1, "unique_receivers": 2,
             "night_out_count": 1, "age_days": 10, "out_sum": 200000, "in_sum": 50000},
            n_chains=1,
        )
        dump = json.dumps(agg, ensure_ascii=False)
        self.assertNotIn("ACC-REAL-123", dump)
        self.assertNotIn("account_id", agg)


class TestMockProviderIntegration(AssistantTestBase):
    def test_success_payload_privacy_and_required_labels(self):
        df, tx, acc, chains, details = _demo()
        raw_acc = str(acc.iloc[0]["account_id"])
        raw_tx = str(tx.sort_values("score", ascending=False).iloc[0]["transaction_id"])
        ctx, redactions = assistant.prepare_context_bundle(
            df, tx, acc, chains, tx_id=raw_tx, account_id=raw_acc,
            chain_id=chains[0]["chain_id"] if chains else None, chain_details=details,
        )
        with _MockProvider() as provider:
            self.configure(provider.base_url, key="sk-test-key", model="mock-model",
                           effort="none")
            res = assistant.ask(
                f"Что не так со счётом {raw_acc} и транзакцией {raw_tx}?",
                ctx,
                history=[
                    {"role": "user", "content": f"Проверь {raw_tx}"},
                    {"role": "assistant", "content": "Краткий ответ."},
                ],
                redactions=redactions,
            )
            self.assertTrue(res.ok, msg=res.error)
            self.assertIn(assistant.DRAFT_LABEL, res.text)
            self.assertIn(assistant.AI_DISCLAIMER, res.text)
            self.assertIn("mock answer", res.text)
            self.assertEqual(len(provider.requests), 1)
            req = provider.requests[0]
            self.assertEqual(req["path"], "/v1/chat/completions")
            self.assertEqual(req["headers"]["authorization"], "Bearer sk-test-key")
            body = req["body"]
            self.assertEqual(body["model"], "mock-model")
            self.assertEqual(body["reasoning_effort"], "none")
            self.assertNotIn("stream", body)
            # Entire outgoing request must be free of raw identifiers and cities.
            raw_payload = json.dumps(body, ensure_ascii=False)
            self.assertNotIn(raw_acc, raw_payload)
            self.assertNotIn(raw_tx, raw_payload)
            for city in df["city"].dropna().unique().tolist():
                if city and city != "unknown":
                    self.assertNotIn(str(city), raw_payload)
            self.assertNotIn("sk-test-key", raw_payload)
            # Context is present as a system message and question is redacted.
            system_text = "\n".join(m["content"] for m in body["messages"] if m["role"] == "system")
            self.assertIn("Обезличенный аналитический контекст", system_text)
            user_msg = body["messages"][-1]["content"]
            self.assertEqual(user_msg, f"Что не так со счётом {redactions[raw_acc]} "
                                       f"и транзакцией {redactions[raw_tx]}?")

    def test_ai_cannot_modify_scoring_or_export(self):
        df, tx, acc, chains, details = _demo()
        before_results = results_csv_bytes(df, tx)
        before_scores = tx.copy()
        ctx, redactions = assistant.prepare_context_bundle(df, tx, acc, chains)
        with _MockProvider() as provider:
            self.configure(provider.base_url)
            res = assistant.ask("Объясни общую картину.", ctx, redactions=redactions)
            self.assertTrue(res.ok, msg=res.error)
        after = score_transactions(df)
        self.assertTrue(before_scores.equals(after))
        self.assertEqual(before_results, results_csv_bytes(df, after))
        self.assertEqual(results_csv_bytes(df, tx), before_results)

    def test_history_is_trimmed_and_redacted(self):
        df, tx, acc, chains, _ = _demo()
        raw_acc = str(acc.iloc[0]["account_id"])
        _, redactions = assistant.prepare_context_bundle(df, tx, acc, chains)
        history = []
        for i in range(10):
            role = "user" if i % 2 == 0 else "assistant"
            content = f"turn {i} {raw_acc} " + ("x" * 2500)
            history.append({"role": role, "content": content})
        history.insert(0, {"role": "system", "content": "should be dropped"})
        with _MockProvider() as provider:
            self.configure(provider.base_url)
            res = assistant.ask("What next?", {"dataset": {"transactions": 1}},
                                history=history, redactions=redactions)
            self.assertTrue(res.ok, msg=res.error)
            body = provider.requests[0]["body"]
            # system prompt + context + 6 history messages + user question
            self.assertEqual(len(body["messages"]), 2 + assistant.MAX_HISTORY_MESSAGES + 1)
            for msg in body["messages"][2:-1]:
                self.assertIn(msg["role"], ("user", "assistant"))
                self.assertNotIn(raw_acc, msg["content"])
                self.assertLessEqual(len(msg["content"]), assistant.MAX_HISTORY_CHARS + 1)
            self.assertEqual(body["messages"][-1]["role"], "user")

    def test_http_errors_are_handled_gracefully(self):
        cases = {
            401: "ключ API",
            404: "не найдены",
            429: "частоту запросов",
            503: "временно недоступен",
        }
        for status, needle in cases.items():
            with self.subTest(status=status):
                with _MockProvider(status=status,
                                   body={"error": {"message": "mock provider detail"}}) as provider:
                    self.configure(provider.base_url)
                    res = assistant.ask("Explain", {"dataset": {}})
                    self.assertFalse(res.ok)
                    self.assertIn(str(status), res.error or "")
                    self.assertIn(needle, res.error or "")
                    self.assertNotIn("mock provider detail", res.error or "") if status == 401 else None

    def test_malformed_and_empty_provider_responses(self):
        with _MockProvider(status=200, body=b"not-json") as provider:
            self.configure(provider.base_url)
            res = assistant.ask("Explain", {"dataset": {}})
            self.assertFalse(res.ok)
            self.assertIn("JSON", res.error or "")

        with _MockProvider(status=200, body={"choices": []}) as provider:
            self.configure(provider.base_url)
            res = assistant.ask("Explain", {"dataset": {}})
            self.assertFalse(res.ok)
            self.assertIn("неожиданный ответ", res.error or "")

        with _MockProvider(status=200, body={"choices": [
                {"message": {"role": "assistant", "content": "   "}}]}) as provider:
            self.configure(provider.base_url)
            res = assistant.ask("Explain", {"dataset": {}})
            self.assertFalse(res.ok)
            self.assertIn("пустой ответ", res.error or "")

    def test_connection_and_timeout_errors(self):
        # Closed local port -> connection error message, no exception.
        self.configure("http://127.0.0.1:1/v1", timeout="2")
        res = assistant.ask("Explain", {"dataset": {}})
        self.assertFalse(res.ok)
        self.assertIn("подключиться", res.error or "")

        with patch.object(assistant, "_post_chat", side_effect=TimeoutError):
            res = assistant.ask("Explain", {"dataset": {}})
            self.assertFalse(res.ok)
            self.assertIn(assistant.ENV_TIMEOUT, res.error or "")

    def test_empty_question_rejected_without_network(self):
        with _MockProvider() as provider:
            self.configure(provider.base_url)
            res = assistant.ask("   ", {"dataset": {}})
            self.assertFalse(res.ok)
            self.assertIn("Введите вопрос", res.error or "")
            self.assertEqual(provider.requests, [])

    def test_explain_account_backward_compatible(self):
        with _MockProvider() as provider:
            self.configure(provider.base_url)
            agg = assistant.make_aggregates(
                "ACC0042", 85, "высокий", ["Крупная сумма"],
                {"out_count": 2, "in_count": 1, "out_sum": 100000, "in_sum": 50000},
                n_chains=0,
            )
            text = assistant.explain_account(agg)
            self.assertIn(assistant.DRAFT_LABEL, text)
            self.assertIn(assistant.AI_DISCLAIMER, text)
            self.assertIn("mock answer", text)
            raw_payload = json.dumps(provider.requests[0]["body"], ensure_ascii=False)
            self.assertNotIn("ACC0042", raw_payload)


if __name__ == "__main__":
    unittest.main()
