"""Tests für die KI-Lernrunde: Prompt/Grundwissen, Journal, Lektionen, Vortraining, Vorsichtsmode."""

from __future__ import annotations

import threading
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile

from candlepilot.account import PaperAccount
from candlepilot.config import AppConfig
from candlepilot.engine import TradingEngine, build_engine
from candlepilot.learning import (
    CHECK_STEPS,
    KNOWLEDGE_BLOCK,
    SELF_QUESTION,
    Journal,
    JournalEntry,
    ai_caution,
    build_system_prompt,
    compute_lessons,
    prompt_summary,
)
from candlepilot.lmstudio import LmStudioError, LmStudioStrategy, LmVeto, build_market_context, build_messages
from candlepilot.models import Candle, Signal
from candlepilot.pretrain import (
    Pretrainer,
    parse_forecast,
    pretrain_lessons,
    stats_summary,
)
from candlepilot.risk import RiskManager
from candlepilot.strategy import Strategy, StrategyContext, create_strategy
from tests.helpers import make_trade, ms

START = ms(2026, 6, 15, 10, 0, 0)
H4 = 14_400_000
SYM = "BTC/USDT"


def candles4h(closes, range_pct=0.5, start=None):
    start = start if start is not None else ms(2025, 1, 1, 12, 0, 0)
    out = []
    prev = closes[0]
    for i, close in enumerate(closes):
        op = prev
        hi = max(op, close) * (1 + range_pct / 100.0)
        lo = min(op, close) * (1 - range_pct / 100.0)
        out.append(Candle(time=start + i * H4, open=op, high=hi, low=lo, close=close, volume=1.0))
        prev = close
    return out


def trend_series(n=160, step=0.4):
    return [100.0 + i * step for i in range(n)]


class FakeModel:
    """Fake-Modell für das Vortraining (keine echten Modellaufrufe)."""

    model = "fake-modell"

    def __init__(self, replies=None, default=None, error=None):
        self.replies = list(replies or [])
        self.default = default
        self.error = error
        self.calls: list[list[dict]] = []

    def chat(self, messages, temperature=0.0, max_tokens=120):
        self.calls.append(messages)
        if self.error is not None:
            raise self.error
        if self.replies:
            return self.replies.pop(0)
        if self.default is not None:
            return self.default
        return '{"direction": "up", "confidence": 0.6, "reason": "Trend steigt."}'


class PromptTests(unittest.TestCase):
    def setUp(self):
        self.cfg = AppConfig(timeframe="4h")
        self.candles = candles4h(trend_series(240))

    def test_system_prompt_contains_knowledge_self_question_and_checks(self):
        text = build_system_prompt("BASIS", ["Lektion A"])
        self.assertIn("BASIS", text)
        self.assertIn("FESTES GRUNDWISSEN", text)
        self.assertIn("0,25–0,35 %", text)
        self.assertIn("Donchian", text)
        self.assertIn("Veto", text)
        self.assertIn("Anfängerfehler", text)
        self.assertIn("nicht handeln", text)
        self.assertIn(SELF_QUESTION, text)
        self.assertIn("Was braucht man hier noch, um den meisten Gewinn zu erzielen, und was spricht dagegen?", text)
        for step in CHECK_STEPS:
            self.assertIn(step, text)
        self.assertIn("Lektion A", text)
        self.assertIn("Noch keine Lektionen", build_system_prompt("BASIS"))

    def test_build_messages_includes_knowledge_and_lessons(self):
        messages = build_messages(self.candles, SYM, "4h", self.cfg, lessons=["Vortraining: 40 % Trefferquote."])
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        system = messages[0]["content"]
        self.assertIn("FESTES GRUNDWISSEN", system)
        self.assertIn(SELF_QUESTION, system)
        self.assertIn("Vortraining: 40 % Trefferquote.", system)
        self.assertIn("Antworte jetzt nur mit dem JSON-Objekt", messages[1]["content"])

    def test_market_context_is_structured(self):
        trade = TradeFactory.open_trade()
        ctx = StrategyContext(
            symbol=SYM, timeframe="4h", position=trade, halted=False, pause_reason="",
            trades_today=2, trades_last_hour=1, daily_pnl=-0.02, last_price=190.0, loss_streak=1,
            recent_results=("#1 +0.12 € (Take-Profit)", "#2 -0.08 € (Stop-Loss)"),
            rule_signal="BUY: EMA-Kreuzung", model="qwen-test",
        )
        text = build_market_context(self.candles, SYM, "4h", self.cfg, context=ctx, candles_in_prompt=4)
        for needle in (
            "Symbol: BTC/USDT", "Zeitrahmen: 4 Stunden (4h)", "ATR(14):", "% des Kurses",
            "Spread:", "Kosten hin und zurück:", "EMA 200:", "Uhrzeit:", "Aktives Modell: qwen-test",
            "Letzte 5 Trade-Ergebnisse: #1 +0.12 € (Take-Profit) · #2 -0.08 € (Stop-Loss)",
            "Geplante Signale der Regelstrategie: BUY: EMA-Kreuzung",
            "Offene Position: Long BTC/USDT", "Risiko-Lage:", "Trades heute",
        ):
            self.assertIn(needle, text)
        self.assertEqual(len([l for l in text.splitlines() if l.startswith("  ")]), 4)

    def test_market_context_without_data_is_honest(self):
        ctx = StrategyContext(symbol=SYM, timeframe="4h")
        text = build_market_context(self.candles[:50], SYM, "4h", self.cfg, context=ctx, candles_in_prompt=3)
        self.assertIn("EMA 200: nicht verfügbar", text)
        self.assertIn("keine (kein Signal)", text)
        self.assertIn("keine (noch keine abgeschlossenen Trades)", text)

    def test_prompt_summary_for_ui(self):
        text = prompt_summary(["Lektion X"])
        self.assertIn("0,25–0,35 %", text)
        self.assertIn(SELF_QUESTION, text)
        self.assertIn("Lektion X", text)
        self.assertIn("noch nichts", prompt_summary(None))


class TradeFactory:
    @staticmethod
    def open_trade():
        return make_trade(1, START, None, None, SYM)


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "journal.jsonl"
        self.journal = Journal(self.path)

    def test_add_read_filter_and_persistence(self):
        e1 = self.journal.add(JournalEntry(kind="trade", strategy="A", symbol=SYM, outcome="win", result_eur=0.5))
        self.assertTrue(e1.id)
        self.journal.add(JournalEntry(kind="trade", strategy="B", symbol=SYM, outcome="loss", result_eur=-0.2,
                                      reason="Stop-Loss", duration_ms=5000))
        self.journal.add(JournalEntry(kind="reject", strategy="A", outcome="blocked", reason="Chop"))
        again = Journal(self.path)
        items = again.read()
        self.assertEqual(len(items), 3)
        self.assertEqual(len(again.filter(strategy="A")), 2)
        self.assertEqual(len(again.filter(outcome="loss")), 1)
        self.assertEqual(len(again.filter(kind="trade")), 2)
        self.assertEqual(items[1]["duration_ms"], 5000)
        self.assertEqual(again.read(limit=1)[0]["strategy"], "A")

    def test_update_and_corrupt_lines(self):
        entry = self.journal.add(JournalEntry(kind="veto", outcome="blocked", reason="zu riskant"))
        self.assertTrue(self.journal.update(entry.id, outcome="wrong", note="Kurs stieg"))
        self.assertFalse(self.journal.update("gibt-es-nicht", outcome="right"))
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write("kein json\n")
            fh.write('{"id": "x", "kind": "trade", "outcome": "win"}\n')
        items = self.journal.read()
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["outcome"], "wrong")
        self.assertEqual(items[0]["note"], "Kurs stieg")
        self.assertEqual(items[1]["id"], "x")

    def test_entry_roundtrip_and_defaults(self):
        data = {"id": "abc", "time_ms": 123, "kind": "trade", "strategy": "S", "outcome": "loss",
                "result_eur": "-0.10", "context": {"x": 1}, "mode": "live", "unbekannt": 5}
        entry = JournalEntry.from_dict(data)
        self.assertEqual(entry.mode, "live")
        self.assertAlmostEqual(entry.result_eur, -0.10)
        self.assertEqual(entry.context, {"x": 1})
        restored = JournalEntry.from_dict(entry.to_dict())
        self.assertEqual(restored.to_dict(), entry.to_dict())


def trade_entry(i, outcome, strategy="Trend/DCA (EMA-200-Filter)", hour=None, result=None, ai=False):
    # Stunden sind UTC (compute_lessons rechnet in UTC) – unabhängig von der PC-Zeitzone.
    ts = int(
        datetime(
            2026, 6, 10 + (i % 10), hour if hour is not None else (i % 24), 0, 0, tzinfo=timezone.utc
        ).timestamp()
        * 1000
    )
    if result is None:
        result = 0.2 if outcome == "win" else -0.1
    return {
        "id": f"t{i}", "time_ms": ts, "kind": "trade", "strategy": "Lokale KI (LM Studio)" if ai else strategy,
        "outcome": outcome, "result_eur": result, "symbol": SYM, "timeframe": "4h",
    }


class LessonsTests(unittest.TestCase):
    def test_empty_journal_gives_no_lessons(self):
        self.assertEqual(compute_lessons([]), [])
        self.assertEqual(compute_lessons([{"kind": "reject", "outcome": "blocked"}]), [])

    def test_last_twenty_trades_and_streak(self):
        entries = [trade_entry(i, "win" if i % 3 == 0 else "loss") for i in range(20)]
        lessons = compute_lessons(entries)
        joined = " | ".join(lessons)
        self.assertIn("Letzte 20 Trades: Trefferquote 35 %", joined)
        self.assertIn("Nach 2 Verlusten in Folge", joined)

    def test_best_and_worst_hour(self):
        entries = []
        for i in range(4):
            entries.append(trade_entry(i, "win", hour=14))
            entries.append(trade_entry(10 + i, "loss", hour=3))
        lessons = compute_lessons(entries)
        text = " | ".join(lessons)
        self.assertIn("beste 14 Uhr mit 100 %", text)
        self.assertIn("schwächste 03 Uhr mit 0 %", text)

    def test_strategy_profit_factor(self):
        entries = [trade_entry(i, "win" if i < 3 else "loss", result=0.3 if i < 3 else -0.1) for i in range(6)]
        lessons = compute_lessons(entries)
        text = " | ".join(lessons)
        self.assertIn("Strategie Trend/DCA (EMA-200-Filter): Profitfaktor 3.00 bei 6 Trades.", text)

    def test_veto_lessons_and_pretrain_lessons(self):
        entries = [
            {"id": "v1", "kind": "veto_result", "outcome": "right", "time_ms": START},
            {"id": "v2", "kind": "veto_result", "outcome": "wrong", "time_ms": START},
            {"id": "p1", "kind": "pretrain_lesson", "note": "Vortraining: 31 % Trefferquote bei 40 Prognosen.", "time_ms": START},
        ]
        lessons = compute_lessons(entries)
        self.assertTrue(lessons[0].startswith("Vortraining: 31 %"))
        self.assertIn("KI-Veto: in 1 Fällen richtig (Kurs fiel danach), in 1 Fällen falsch", " ".join(lessons))

    def test_max_lessons_limit(self):
        entries = [trade_entry(i, "win" if i % 2 == 0 else "loss") for i in range(20)]
        self.assertLessEqual(len(compute_lessons(entries, max_lessons=2)), 2)

    def test_ai_caution_from_wrong_vetoes(self):
        entries = [{"id": str(i), "kind": "veto_result", "outcome": "wrong"} for i in range(3)]
        active, reason = ai_caution(entries)
        self.assertTrue(active)
        self.assertIn("3 von 3", reason)
        entries_ok = [{"id": str(i), "kind": "veto_result", "outcome": "right"} for i in range(4)]
        self.assertEqual(ai_caution(entries_ok), (False, ""))

    def test_ai_caution_from_bad_ai_trades(self):
        entries = [trade_entry(i, "loss" if i < 4 else "win", ai=True) for i in range(6)]
        active, reason = ai_caution(entries)
        self.assertTrue(active)
        self.assertIn("KI-Trades", reason)
        good = [trade_entry(i, "win", ai=True) for i in range(6)]
        self.assertFalse(ai_caution(good)[0])


class PretrainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.cfg = AppConfig(timeframe="4h", symbol=SYM, lm_model="fake-modell")

    def make(self, model, closes=None, journal=True, progress=None, cancel=None, **kw):
        range_pct = kw.pop("range_pct", 0.5)
        candles = candles4h(closes if closes is not None else trend_series(100, step=0.5), range_pct=range_pct)
        return Pretrainer(
            candles, self.cfg, model, self.dir / "pretrain.json",
            journal=Journal(self.dir / "journal.jsonl") if journal else None,
            symbol=SYM, timeframe="4h", min_context=60, progress=progress, cancel=cancel, **kw
        )

    def test_parse_forecast_valid_and_invalid(self):
        self.assertEqual(parse_forecast('{"direction": "DOWN", "confidence": 0.7, "reason": "fällt"}')[0], "down")
        for bad in ("kein json", '{"direction": "links", "confidence": 0.5, "reason": "x"}',
                    '{"direction": "up", "confidence": "viel", "reason": "x"}',
                    '{"direction": "up", "confidence": 2, "reason": "x"}',
                    '{"direction": "up", "confidence": 0.5, "reason": ""}'):
            with self.assertRaises(ValueError):
                parse_forecast(bad)

    def test_run_saves_progress_and_resumes(self):
        model = FakeModel()
        progress_calls = []
        p = self.make(model, progress=lambda done, total, stats: progress_calls.append((done, total)))
        stats = p.run(max_predictions=5)
        self.assertEqual(stats["predictions"], 5)
        self.assertEqual(stats["cursor"], 65)
        self.assertEqual(stats["done"], 5)
        self.assertEqual(stats["total"], 36)
        self.assertFalse(stats["completed"])
        self.assertEqual(progress_calls[0], (1, 36))
        self.assertEqual(len(model.calls), 5)
        # Fortsetzen: neue Instanz lädt den Zustand und macht weiter
        model2 = FakeModel()
        stats2 = self.make(model2).run(max_predictions=3)
        self.assertEqual(stats2["cursor"], 68)
        self.assertEqual(stats2["predictions"], 8)
        self.assertEqual(len(model2.calls), 3)
        self.assertEqual(len(Journal(self.dir / "journal.jsonl").filter(kind="prediction")), 8)
        # Bis zum Ende laufen lassen
        stats3 = self.make(FakeModel()).run()
        self.assertTrue(stats3["done"])
        self.assertEqual(stats3["done"], stats3["total"])
        self.assertEqual(stats3["cursor"], 96)

    def test_no_future_data_in_prompt(self):
        model = FakeModel()
        self.make(model).run(max_predictions=1)
        prompt = model.calls[0][1]["content"]
        self.assertIn("60 abgeschlossene Kerzen", prompt)
        self.assertNotIn("61 abgeschlossene Kerzen", prompt)
        # Die letzte Kerze im Prompt ist Kerze 59 (Index 59), nicht die Zukunft
        import time as _time
        expected_last = _time.strftime("%d.%m. %H:%M", _time.gmtime((START + 0) / 1000.0))
        self.assertIn("Prognose: Wohin bewegt sich der Kurs in den nächsten 4 Kerzen?", prompt)
        self.assertNotIn(expected_last, prompt)

    def test_cancel_and_resume(self):
        cancel = threading.Event()
        calls = {"n": 0}

        def progress(done, total, stats):
            calls["n"] += 1
            if done >= 2:
                cancel.set()

        stats = self.make(FakeModel(), progress=progress, cancel=cancel).run()
        self.assertFalse(stats["completed"])
        self.assertEqual(stats["cursor"], 62)
        self.assertEqual(calls["n"], 2)
        stats2 = self.make(FakeModel()).run(max_predictions=2)
        self.assertEqual(stats2["cursor"], 64)
        self.assertEqual(stats2["predictions"], 4)

    def test_invalid_and_broken_answers_are_counted(self):
        replies = [
            "kein json",
            '{"direction": "up", "confidence": 2, "reason": "x"}',
            '{"direction": "up", "confidence": 0.6, "reason": "steigt"}',
        ]
        model = FakeModel(replies=replies)
        stats = self.make(model).run(max_predictions=4)
        self.assertEqual(stats["invalid"], 2)
        self.assertEqual(stats["predictions"], 2)  # 3. Antwort ok, 4. Default ok
        self.assertEqual(stats["correct"], 2)

    def test_model_error_does_not_crash(self):
        model = FakeModel(error=LmStudioError("LM Studio nicht erreichbar", kind="connection"))
        stats = self.make(model).run(max_predictions=3)
        self.assertEqual(stats["invalid"], 3)
        self.assertEqual(stats["predictions"], 0)
        self.assertEqual(stats["hit_rate_pct"], 0.0)

    def test_honest_hit_rate_against_random_and_buy_hold(self):
        # Kurse steigen ständig → tatsächlich immer "up"
        closes = trend_series(100, step=0.5)
        stats_up = self.make(FakeModel(default='{"direction": "up", "confidence": 0.8, "reason": "Trend"}'), closes).run(max_predictions=10, resume=False)
        self.assertEqual(stats_up["hit_rate_pct"], 100.0)
        self.assertAlmostEqual(stats_up["random_pct"], 33.3333, places=3)
        self.assertEqual(stats_up["majority_pct"], 100.0)
        self.assertEqual(stats_up["buy_hold_up_pct"], 100.0)
        stats_down = self.make(FakeModel(default='{"direction": "down", "confidence": 0.8, "reason": "fällt"}'), closes).run(max_predictions=10, resume=False)
        self.assertEqual(stats_down["hit_rate_pct"], 0.0)

    def test_low_atr_lesson_and_journal_lesson_entries(self):
        # Sehr enge Kerzen (ATR < 0,5 %), Kurs steigt leicht; Modell sagt immer "down" → falsch
        closes = [100.0 + i * 0.05 for i in range(100)]
        model = FakeModel(default='{"direction": "down", "confidence": 0.8, "reason": "fällt"}')
        stats = self.make(model, closes, range_pct=0.01).run(max_predictions=8)
        self.assertIn("niedrigem ATR", " ".join(stats["lessons"]))
        journal = Journal(self.dir / "journal.jsonl")
        notes = [e["note"] for e in journal.filter(kind="pretrain_lesson")]
        self.assertTrue(any("niedrigem ATR" in n for n in notes))
        self.assertTrue(any("Vortraining:" in n for n in notes))
        lessons = compute_lessons(journal.read())
        self.assertTrue(any("niedrigem ATR" in l for l in lessons))
        self.assertTrue(any("hoher Konfidenz" in l for l in lessons))

    def test_falling_trend_optimism_lesson(self):
        # Aufwärtstrend, dann Abwärtstrend (unter EMA 200); Modell sagt immer "up"
        closes = trend_series(220, step=0.2) + [244.0 - i * 0.4 for i in range(1, 400)]
        model = FakeModel(default='{"direction": "up", "confidence": 0.9, "reason": "steigt"}')
        with tempfile.TemporaryDirectory() as tmp:
            p = Pretrainer(
                candles4h(closes), self.cfg, model, Path(tmp) / "p.json", symbol=SYM, timeframe="4h",
                min_context=60, progress=None,
            )
            stats = p.run()
        text = " ".join(stats["lessons"])
        self.assertIn("fallenden Trends", text)
        self.assertIn("hoher Konfidenz", text)

    def test_stats_summary_without_predictions(self):
        s = stats_summary({"predictions": 0})
        self.assertEqual(s["hit_rate_pct"], 0.0)
        self.assertEqual(s["random_pct"], 100.0 / 3.0)
        self.assertEqual(pretrain_lessons({"predictions": 0}), [])


class EngineJournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.journal = Journal(self.dir / "journal.jsonl")

    def _engine(self, strategy=None, veto=None):
        cfg = AppConfig(strategy_mode="rules", ai_veto=False, stake_eur=10.0, starting_balance=100.0,
                        fee_rate_pct=0.10, spread_pct=0.05, stop_loss_pct=5.0, take_profit_pct=5.0)
        account = PaperAccount(cfg.starting_balance, cfg.fee_rate_pct, cfg.spread_pct)
        strategy = strategy or create_strategy(cfg)
        return TradingEngine(cfg, account, strategy, RiskManager(cfg), None, veto=veto, journal=self.journal)

    def test_trade_is_written_to_journal_with_result_and_duration(self):
        eng = self._engine()
        trade = eng.open_position(SYM, "4h", 100.0, START)
        eng.close_open_position(102.0, START + 3_600_000, "take_profit")
        entries = self.journal.filter(kind="trade")
        self.assertEqual(len(entries), 1)
        item = entries[0]
        self.assertEqual(item["symbol"], SYM)
        self.assertEqual(item["strategy"], eng.strategy.name)
        self.assertEqual(item["mode"], "test")
        self.assertEqual(item["duration_ms"], 3_600_000)
        self.assertEqual(item["outcome"], "win")
        self.assertGreater(item["result_eur"], 0)
        self.assertEqual(item["context"]["exit_reason"], "take_profit")
        self.assertEqual(item["reason"], "Take-Profit")

    def test_live_trade_is_marked_live(self):
        eng = self._engine()
        eng.mode = "live"
        trade = make_trade(5, START, START + 1000, -0.25, SYM)
        eng._journal_trade(trade)
        item = self.journal.filter(kind="trade")[0]
        self.assertEqual(item["mode"], "live")
        self.assertEqual(item["outcome"], "loss")
        self.assertAlmostEqual(item["result_eur"], -0.25)

    def test_block_note_and_risk_reject_go_to_journal(self):
        class BuyOnce(Strategy):
            name = "Testkauf"

            def on_candles(self, candles):
                return Signal(action="buy", time=candles[-1].time, price=candles[-1].close, reason="Test")

        eng = self._engine(strategy=BuyOnce())
        eng.halted = True  # Not-Aus → Risiko-Prüfung lehnt ab
        eng.last_closed["4h"] = START
        eng.evaluate_at(SYM, "4h", [Candle(START, 100, 100, 100, 100, 1.0)], 100.0, START)
        rejects = self.journal.filter(kind="reject")
        self.assertEqual(len(rejects), 1)
        self.assertEqual(rejects[0]["outcome"], "blocked")
        self.assertIn("Not-Aus", rejects[0]["reason"])
        self.assertEqual(rejects[0]["context"]["filter"], "risk")

    def test_veto_written_and_evaluated_after_horizon(self):
        class BuyOnce(Strategy):
            name = "Testkauf"

            def on_candles(self, candles):
                return Signal(action="buy", time=candles[-1].time, price=candles[-1].close, reason="Test")

        class VetoNo:
            def review(self, signal, candles=None):
                return False, "zu riskant"

        eng = self._engine(strategy=BuyOnce(), veto=VetoNo())
        candles = [Candle(START + i * 60_000, 100, 100 + i * 0.1, 99, 100 + i * 0.1, 1.0) for i in range(20)]
        eng.last_closed["1m"] = candles[0].time
        sig = eng.evaluate_at(SYM, "1m", [candles[0]], 100.0, candles[0].time)
        self.assertIn("Kein Trade: KI-Veto", sig.note)
        veto_entries = self.journal.filter(kind="veto")
        self.assertEqual(len(veto_entries), 1)
        self.assertEqual(veto_entries[0]["outcome"], "blocked")
        # 12 Kerzen später: Kurs ist um 1,9 % gestiegen → Veto falsch (verpasste Chance)
        eng.evaluate_at(SYM, "1m", candles, float(candles[-1].close), candles[-1].time)
        results = self.journal.filter(kind="veto_result")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["outcome"], "wrong")
        self.assertIn("verpasste Chance", results[0]["note"])
        updated = self.journal.filter(kind="veto")[0]
        self.assertEqual(updated["outcome"], "wrong")
        self.assertIn("KI-Veto", " ".join(compute_lessons(self.journal.read())))

    def test_veto_right_when_price_falls_and_caution_turns_on(self):
        class BuyOnce(Strategy):
            name = "Testkauf"

            def on_candles(self, candles):
                return Signal(action="buy", time=candles[-1].time, price=candles[-1].close, reason="Test")

        class VetoNo:
            def review(self, signal, candles=None):
                return False, "zu riskant"

        eng = self._engine(strategy=BuyOnce(), veto=VetoNo())
        candles = [Candle(START + i * 60_000, 100, 100, 99, 100 - i * 0.1, 1.0) for i in range(20)]
        for _ in range(3):
            eng._pending_vetoes.append({"id": f"x{_}", "time_ms": START, "price": 100.0, "symbol": SYM, "timeframe": "1m"})
        eng.last_closed["1m"] = candles[0].time
        eng.evaluate_at(SYM, "1m", [candles[0]], 100.0, candles[0].time)
        # 12 Kerzen später ist der Kurs gefallen → Veto richtig
        eng.evaluate_at(SYM, "1m", candles, float(candles[-1].close), candles[-1].time)
        results = self.journal.filter(kind="veto_result")
        self.assertGreaterEqual(len(results), 3)
        self.assertTrue(all(r["outcome"] == "right" for r in results))
        self.assertFalse(ai_caution(self.journal.read())[0])

    def test_build_engine_applies_lessons_and_caution(self):
        for i in range(3):
            self.journal.add(JournalEntry(kind="veto_result", outcome="wrong", reason="Veto falsch"))
        cfg = AppConfig(strategy_mode="rules", ai_veto=True)
        with tempfile.TemporaryDirectory() as tmp:
            from candlepilot.storage import Storage

            storage = Storage(Path(tmp))
            Journal(storage.journal_path).add(JournalEntry(kind="veto_result", outcome="wrong"))
            Journal(storage.journal_path).add(JournalEntry(kind="veto_result", outcome="wrong"))
            Journal(storage.journal_path).add(JournalEntry(kind="veto_result", outcome="wrong"))
            eng = build_engine(cfg, storage)
            self.assertIsNotNone(eng.veto)
            self.assertTrue(eng.veto.caution_active)
            self.assertTrue(eng.veto.lessons)
            self.assertIsInstance(eng.journal, Journal)


class FakeVetoClient:
    model = "fake-veto"

    def __init__(self, replies=None, model_name="fake-veto"):
        self.replies = list(replies or ['{"allow": true, "confidence": 0.9, "reason": "ok"}'])
        self.model = model_name
        self.calls: list[list[dict]] = []

    def check(self):
        from candlepilot.lmstudio import ConnectionResult

        return ConnectionResult(True, f"Verbunden · Antwortendes Modell: {self.model}", model=self.model, models=(self.model,))

    def list_models(self):
        return [self.model]

    def chat(self, messages, temperature=0.0, max_tokens=120):
        self.calls.append(messages)
        return self.replies.pop(0) if self.replies else '{"allow": true, "confidence": 0.9, "reason": "ok"}'


class VetoLearningTests(unittest.TestCase):
    def setUp(self):
        self.cfg = AppConfig(strategy_mode="rules", ai_veto=True, lm_timeout=2.0)
        self.signal = Signal(action="buy", time=START, price=100.0, reason="Test")

    def test_prompt_has_knowledge_self_question_context_and_lessons(self):
        client = FakeVetoClient()
        veto = LmVeto(self.cfg, client=client, lessons=["Vortraining: 40 % Trefferquote."])
        veto.set_context(StrategyContext(symbol=SYM, timeframe="4h", trades_today=2, daily_pnl=-0.05,
                                         recent_results=("#1 -0.10 € (Stop-Loss)",)))
        candles = candles4h(trend_series(240))
        allowed, reason = veto.review(self.signal, candles)
        self.assertTrue(allowed)
        system = client.calls[0][0]["content"]
        prompt = client.calls[0][1]["content"]
        self.assertIn("FESTES GRUNDWISSEN", system)
        self.assertIn(SELF_QUESTION, system)
        self.assertIn("Vortraining: 40 % Trefferquote.", system)
        for needle in ("ATR(14):", "EMA 200:", "Uhrzeit:", "Aktives Modell:", "Trades heute: 2",
                       "Tagesergebnis: -0.0500 €", "Letzte 5 Trade-Ergebnisse: #1 -0.10 € (Stop-Loss)"):
            self.assertIn(needle, prompt)

    def test_caution_mode_requires_high_confidence(self):
        client = FakeVetoClient(['{"allow": true, "confidence": 0.5, "reason": "maybe"}',
                                 '{"allow": true, "confidence": 0.9, "reason": "sicher"}',
                                 '{"allow": true, "reason": "ohne konfidenz"}'])
        veto = LmVeto(self.cfg, client=client)
        veto.set_caution(True, "KI-Veto lag in 3 von 4 Fällen falsch – Freigabe nur noch mit hoher KI-Konfidenz.")
        allowed, reason = veto.review(self.signal)
        self.assertFalse(allowed)
        self.assertIn("Vorsichtsmode", reason)
        self.assertIn("unter 0,75", reason)
        allowed, _ = veto.review(self.signal)
        self.assertTrue(allowed)
        allowed, reason = veto.review(self.signal)
        self.assertFalse(allowed)
        self.assertIn("fehlt", reason)
        # Der Vorsichtshinweis steht im Prompt
        self.assertIn("VORSICHT AKTIV", client.calls[0][1]["content"])

    def test_invalid_confidence_is_veto(self):
        veto = LmVeto(self.cfg, client=FakeVetoClient(['{"allow": true, "confidence": "hoch", "reason": "x"}']))
        allowed, reason = veto.review(self.signal)
        self.assertFalse(allowed)
        self.assertIn("ungültige KI-Antwort", reason)

    def test_strategy_sends_lessons_in_system_prompt(self):
        class FakeClient:
            model = "fake"
            timeout = 2.0

            def __init__(self):
                self.messages = []

            def chat(self, messages, temperature=0.0, max_tokens=350):
                self.messages.append(messages)
                return '{"action": "HOLD", "confidence": 0.2, "reason": "Abwarten."}'

        cfg = AppConfig(strategy_mode="lmstudio")
        client = FakeClient()
        strategy = LmStudioStrategy(cfg, client=client)
        strategy.lessons = ["Strategie X: Profitfaktor 0.40 bei 10 Trades."]
        candles = candles4h(trend_series(100))
        ctx = StrategyContext(symbol=SYM, timeframe="4h", last_price=candles[-1].close)
        strategy.set_context(ctx)
        strategy.on_candles(candles)
        self.assertTrue(strategy.wait_idle(3.0))
        system = client.messages[0][0]["content"]
        user = client.messages[0][1]["content"]
        self.assertIn("FESTES GRUNDWISSEN", system)
        self.assertIn(SELF_QUESTION, system)
        self.assertIn("Strategie X: Profitfaktor 0.40", system)
        self.assertIn("ATR(14):", user)
        self.assertIn("EMA 200:", user)


if __name__ == "__main__":
    unittest.main()
