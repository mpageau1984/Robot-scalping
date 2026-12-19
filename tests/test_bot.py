"""Tests du moteur papier. Lancer : python -m unittest discover -s tests"""
import copy
import json
import math
import os
import random
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tradingbot import data, fees  # noqa: E402
from tradingbot.backtest import run_backtest  # noqa: E402
from tradingbot.engine import Engine  # noqa: E402
from tradingbot.indicators import ATR, EMA, RSI, BarAggregator, Window  # noqa: E402
from tradingbot.report import build_payload  # noqa: E402
from tradingbot.run import step  # noqa: E402

CFG = json.load(open(os.path.join(ROOT, "config.json")))


def cfg_fixed(maker=0.1, taker=0.2, slip=0.0, **risk):
    c = copy.deepcopy(CFG)
    c["pairs"] = ["BTC-USD"]
    c["fees"] = {"model": "fixed", "maker_pct": maker, "taker_pct": taker, "slippage_pct": slip}
    c["strategies"] = {}
    c["risk"].update(risk)
    return c


def feed(eng, ts, o, h, l, c, v=1.0, pair="BTC-USD"):
    eng.on_candle(pair, ts, o, h, l, c, v, True)


def synthetic(n, seed=7, start=1_700_000_040, price=50_000.0):
    """Marche aléatoire avec bouffées de volatilité (déterministe)."""
    rnd = random.Random(seed)
    rows, vol = [], 0.0006
    for i in range(n):
        if rnd.random() < 0.01:
            vol = rnd.choice([0.0004, 0.0008, 0.002, 0.004])
        o = price
        c = o * math.exp(rnd.gauss(0, vol))
        h = max(o, c) * (1 + abs(rnd.gauss(0, vol / 2)))
        l = min(o, c) * (1 - abs(rnd.gauss(0, vol / 2)))
        rows.append((start + i * 60, o, h, l, c, rnd.uniform(0.1, 5) * (vol / 0.0006)))
        price = c
    return rows


class TestIndicators(unittest.TestCase):
    def test_aggregator(self):
        agg = BarAggregator(300)
        out = []
        for i in range(5):
            out += agg.update(600 + i * 60, 10 + i, 11 + i, 9 + i, 10.5 + i, 2.0)
        self.assertEqual(out, [(600, 10, 15, 9, 14.5, 10.0)])

    def test_aggregator_missing_last_minute(self):
        agg = BarAggregator(300)
        out = []
        for ts in (600, 660, 720):
            out += agg.update(ts, 10, 11, 9, 10, 1.0)
        self.assertEqual(out, [])
        out += agg.update(900, 12, 13, 12, 12.5, 1.0)  # la minute 840 manque
        self.assertEqual(out, [(600, 10, 11, 9, 10, 3.0)])

    def test_ema_atr_rsi_window(self):
        e = EMA(3)
        for x in (1, 2, 3):
            v = e.update(x)
        self.assertAlmostEqual(v, 2.25)
        a = ATR(2)
        a.update(10, 8, 9)
        self.assertAlmostEqual(a.update(12, 9, 11), 2.5)   # TR = 2 puis 3
        self.assertAlmostEqual(a.update(11, 10, 10), 1.75)  # Wilder : (2.5 + 1) / 2
        r = RSI(2)
        for x in (10, 11, 12):
            v = r.update(x)
        self.assertEqual(v, 100.0)
        w = Window(3)
        for x in (1, 2, 3, 4):
            w.push(x)
        self.assertAlmostEqual(w.mean(), 3.0)
        self.assertAlmostEqual(w.std(), math.sqrt(2 / 3))
        self.assertEqual((w.max(), w.min()), (4, 2))


class TestFees(unittest.TestCase):
    def test_kraken_tiers(self):
        self.assertEqual(fees.kraken_tier(0, 50_000), (4, 0.20, 0.35))
        self.assertEqual(fees.kraken_tier(0, 49_999), (3, 0.22, 0.38))
        self.assertEqual(fees.kraken_tier(1_000_000, 0), (9, 0.06, 0.18))
        self.assertEqual(fees.kraken_tier(0, 0), (1, 0.40, 0.80))
        self.assertEqual(fees.kraken_tier(6_000_000, 40_000), (11, 0.02, 0.12))


class TestEngine(unittest.TestCase):
    def test_market_entry_and_stop_is_minus_one_r(self):
        eng = Engine(cfg_fixed(maker=0.1, taker=0.2, slip=0.05))
        feed(eng, 0, 100, 100, 100, 100)
        eng.submit("BTC-USD", "t", 1, "market", stop=99.0, tp=None, expire=600)
        feed(eng, 60, 100, 100.5, 99.5, 100)             # exécution à l'ouverture + glissement
        pos = eng.positions[0]
        self.assertAlmostEqual(pos.entry, 100 * 1.0005)
        unit_loss = (100.05 - 99) + 100.05 * 0.002 + 99 * (0.002 + 0.0005)   # distance + frais + glissement
        self.assertAlmostEqual(pos.qty, 250 / unit_loss, places=6)            # risque visé : 0,5 % = 250 $
        feed(eng, 120, 100, 100.2, 98.5, 98.8)            # le stop est touché
        t = eng.trades[0]
        self.assertEqual(t["reason"], "stop")
        self.assertAlmostEqual(t["exit"], 99.0 * 0.9995, places=5)
        self.assertAlmostEqual(t["r"], -1.0, delta=0.01)   # perte = risque prévu, frais inclus
        self.assertAlmostEqual(eng.balance, 50_000 + t["net"], delta=0.02)
        self.assertEqual(eng.equity(), eng.balance)

    def test_position_is_capped_at_40_pct_of_equity(self):
        eng = Engine(cfg_fixed(maker=0, taker=0, slip=0))
        feed(eng, 0, 100, 100, 100, 100)
        eng.submit("BTC-USD", "t", 1, "market", stop=99.9, tp=None, expire=600)   # stop très serré
        feed(eng, 60, 100, 100, 100, 100)
        pos = eng.positions[0]
        self.assertAlmostEqual(pos.qty * pos.entry, 20_000)
        self.assertAlmostEqual(pos.risk_usd, 20)                                  # risque réel réduit d'autant

    def test_sizing_uses_risk_when_stop_is_wide(self):
        eng = Engine(cfg_fixed(maker=0.0, taker=0.0, slip=0.0))
        feed(eng, 0, 100, 100, 100, 100)
        eng.submit("BTC-USD", "t", 1, "market", stop=95.0, tp=None, expire=600)
        feed(eng, 60, 100, 100, 100, 100)
        pos = eng.positions[0]
        self.assertAlmostEqual(pos.qty, 250 / 5)           # 0,5 % de 50 000 $ = 250 $ pour 5 $ de distance
        self.assertAlmostEqual(pos.risk_usd, 250)

    def test_gap_through_stop_fills_at_open(self):
        eng = Engine(cfg_fixed(maker=0, taker=0, slip=0))
        feed(eng, 0, 100, 100, 100, 100)
        eng.submit("BTC-USD", "t", 1, "market", stop=95.0, tp=None, expire=600)
        feed(eng, 60, 100, 100, 100, 100)
        feed(eng, 120, 90, 91, 89, 90)
        self.assertAlmostEqual(eng.trades[0]["exit"], 90)
        self.assertAlmostEqual(eng.trades[0]["r"], -2.0, delta=0.01)

    def test_limit_needs_trade_through_and_no_target_on_entry_candle(self):
        eng = Engine(cfg_fixed(maker=0.1, taker=0.2, slip=0))
        feed(eng, 0, 100, 100, 100, 100)
        eng.submit("BTC-USD", "t", 1, "limit", limit=99.0, stop=97.0, tp=100.0, expire=600)
        feed(eng, 60, 100, 100, 99.0, 99.5)                # touche la limite sans la traverser
        self.assertEqual(len(eng.positions), 0)
        feed(eng, 120, 99.5, 100.5, 98.9, 99.2)            # traverse : exécuté ; la cible attend
        self.assertEqual(len(eng.positions), 1)
        self.assertAlmostEqual(eng.positions[0].entry, 99.0)
        feed(eng, 180, 99.2, 100.4, 99.1, 100.2)           # cible atteinte (frais maker)
        t = eng.trades[0]
        self.assertEqual(t["reason"], "cible")
        self.assertAlmostEqual(t["exit"], 100.0)
        qty = t["qty"]
        self.assertAlmostEqual(t["fees"], qty * 99 * 0.001 + qty * 100 * 0.001, delta=0.01)
        self.assertAlmostEqual(t["net"], qty * 1.0 - t["fees"], delta=0.01)

    def test_limit_already_crossed_fills_at_market_with_taker_fee(self):
        eng = Engine(cfg_fixed(maker=0.1, taker=0.2, slip=0))
        feed(eng, 0, 100, 100, 100, 100)
        eng.submit("BTC-USD", "t", 1, "limit", limit=100.0, stop=97.0, tp=103.0, expire=600)
        feed(eng, 60, 99.0, 99.5, 98.8, 99.2)              # ouverture sous la limite : on paie le prix du marché
        pos = eng.positions[0]
        self.assertAlmostEqual(pos.entry, 99.0)
        self.assertAlmostEqual(pos.entry_fee, pos.qty * 99.0 * 0.002)

    def test_stop_wins_when_stop_and_target_in_same_candle(self):
        eng = Engine(cfg_fixed(maker=0, taker=0, slip=0))
        feed(eng, 0, 100, 100, 100, 100)
        eng.submit("BTC-USD", "t", 1, "market", stop=99.0, tp=101.0, expire=600)
        feed(eng, 60, 100, 100, 100, 100)
        feed(eng, 120, 100, 102, 98, 100)
        self.assertEqual(eng.trades[0]["reason"], "stop")

    def test_order_expires(self):
        eng = Engine(cfg_fixed())
        feed(eng, 0, 100, 100, 100, 100)
        eng.submit("BTC-USD", "t", 1, "limit", limit=90.0, stop=85.0, tp=100.0, expire=120)
        feed(eng, 60, 100, 100, 99, 100)
        feed(eng, 180, 100, 100, 89, 100)
        self.assertEqual((len(eng.orders), len(eng.positions)), (0, 0))

    def test_daily_loss_limit_blocks_entries(self):
        eng = Engine(cfg_fixed(maker=0, taker=0, slip=0, max_position_pct=100))
        feed(eng, 0, 100, 100, 100, 100)
        eng.submit("BTC-USD", "t", 1, "market", stop=95.0, tp=None, expire=600)
        feed(eng, 60, 100, 100, 100, 100)
        eng.positions[0].qty = 200.0                        # force une grosse perte : 200 x 5 $ = 2 %
        feed(eng, 120, 100, 100, 94, 95)
        self.assertGreaterEqual(eng.day_loss_pct(), 1.5)
        self.assertFalse(eng.submit("BTC-USD", "t", 1, "market", stop=90.0, tp=None, expire=600))
        self.assertEqual(eng.skipped.get("limite_perte_jour"), 1)
        feed(eng, 86_400 + 60, 95, 95, 95, 95)              # nouveau jour UTC : on repart
        self.assertTrue(eng.submit("BTC-USD", "t", 1, "market", stop=90.0, tp=None, expire=86_400 + 600))

    def test_drawdown_throttle_and_adaptive_risk(self):
        eng = Engine(cfg_fixed())
        self.assertEqual(eng.risk_mult("x"), 1.0)
        eng.peak = 50_000 / 0.93                            # drawdown de 7 %
        self.assertEqual(eng.risk_mult("x"), 0.25)
        eng.peak = 50_000
        from collections import deque
        eng.recent_r["x"] = deque([-0.5] * 20, maxlen=20)   # stratégie en perte : risque réduit de moitié
        self.assertEqual(eng.risk_mult("x"), 0.5)
        eng.recent_r["x"] = deque([0.5] * 20, maxlen=20)
        self.assertEqual(eng.risk_mult("x"), 1.25)

    def test_short_position_accounting(self):
        c = cfg_fixed(maker=0, taker=0, slip=0)
        c["allow_short"] = True
        eng = Engine(c)
        feed(eng, 0, 100, 100, 100, 100)
        eng.submit("BTC-USD", "t", -1, "market", stop=105.0, tp=90.0, expire=600)
        feed(eng, 60, 100, 100, 100, 100)
        feed(eng, 120, 99, 99, 89, 90)
        t = eng.trades[0]
        self.assertEqual(t["reason"], "cible")
        self.assertAlmostEqual(t["net"], 50 * 10)
        self.assertAlmostEqual(t["r"], 2.0)


class TestStrategiesAndPersistence(unittest.TestCase):
    def setUp(self):
        self.rows = synthetic(40_000)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["pairs"] = ["BTC-USD"]
        self.cfg["warmup_minutes"] = 4500
        self.cfg["fees"] = {"model": "fixed", "maker_pct": 0.01, "taker_pct": 0.02, "slippage_pct": 0.01}

    def test_backtest_runs_and_accounts_balance(self):
        start = self.rows[4500][0]
        eng = run_backtest(self.cfg, {"BTC-USD": self.rows}, start)
        self.assertGreater(len(eng.trades), 10)
        self.assertEqual({t["strat"] for t in eng.trades}, {"cassure", "retour"})
        realised = sum(t["net"] for t in eng.trades) - sum(p.entry_fee for p in eng.positions)
        self.assertAlmostEqual(eng.balance, eng.initial + realised, delta=0.05 * len(eng.trades))
        p = build_payload(eng, "backtest", {"BTC-USD": "test"}, self.rows[-1][0])
        self.assertEqual(p["stats"]["all"]["n"], len(eng.trades))
        self.assertAlmostEqual(p["stats"]["fee_sensitivity"][0][1], sum(t["gross"] for t in eng.trades), delta=0.01)
        for t in eng.trades:  # aucune position ne dépasse le plafond de 40 % du capital
            self.assertLessEqual(t["notional"], 0.4 * 60_000)

    def test_live_passes_match_continuous_backtest(self):
        """Des passes toutes les 7 minutes (avec sauvegarde/reprise) donnent le même résultat qu'un rejeu continu."""
        rows = self.rows
        by_ts = {r[0]: r for r in rows}
        start_i = 7300                     # fenêtre qui contient des transactions des deux stratégies
        end_i = 8500

        def fake_fetch(pair, start, end, sources=None):
            got = [by_ts[t] for t in range(start - start % 60, end + 1, 60) if t in by_ts and start <= t <= end]
            return got, "test"

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "state.json")
            i = start_i
            while i <= end_i:
                now = rows[i][0] + 60 + 6          # la bougie i vient de fermer
                step(self.cfg, path, now=now, fetch=fake_fetch, log=lambda *_: None)
                i += 7
            with open(path) as f:
                live = json.load(f)
        last_ts = live["engine"]["last_ts"]["BTC-USD"]
        eng = run_backtest({**self.cfg, "equity_sample_min": 15},
                           {"BTC-USD": [r for r in rows if r[0] <= last_ts]}, rows[start_i][0] + 60)
        self.assertGreaterEqual(len(eng.trades), 2)
        self.assertEqual(len(live["positions"]), len(eng.positions))
        self.assertEqual(len(live["trades"]), len(eng.trades))
        for a, b in zip(live["trades"], eng.trades):
            self.assertEqual((a["entry_ts"], a["exit_ts"], a["reason"], a["strat"]),
                             (b["entry_ts"], b["exit_ts"], b["reason"], b["strat"]))
            self.assertAlmostEqual(a["net"], b["net"], delta=max(0.5, abs(b["net"]) * 0.01))
        self.assertAlmostEqual(live["account"]["equity"], eng.equity(), delta=5.0)


class TestParsers(unittest.TestCase):
    def test_bitstamp(self):
        p = {"data": {"pair": "BTC/USD", "ohlc": [{"timestamp": "1797562020", "open": "44336.84", "high": "44352.7",
                                                    "low": "44305.56", "close": "44352.7", "volume": "0.567"}]}}
        self.assertEqual(data.parse_bitstamp(p), [(1797562020, 44336.84, 44352.7, 44305.56, 44352.7, 0.567)])

    def test_coinbase(self):
        p = [[1797562020, 44305.56, 44352.7, 44336.84, 44352.7, 0.567]]
        self.assertEqual(data.parse_coinbase(p), [(1797562020, 44336.84, 44352.7, 44305.56, 44352.7, 0.567)])

    def test_kraken(self):
        p = {"error": [], "result": {"XXBTZUSD": [[1797562020, "44336.8", "44352.7", "44305.5", "44352.7",
                                                    "44330.1", "0.567", 12]], "last": 1797561960}}
        self.assertEqual(data.parse_kraken(p), [(1797562020, 44336.8, 44352.7, 44305.5, 44352.7, 0.567)])

    def test_fetch_falls_back_to_next_source(self):
        calls = []

        def get(url):
            calls.append(url)
            if "bitstamp" in url:
                raise OSError("hors service")
            return [[1200, 9, 11, 10, 10.5, 1.0], [1260, 10, 12, 10.5, 11, 2.0]]

        rows, src = data.fetch_candles("BTC-USD", 1200, 1260, ("bitstamp", "coinbase"), get=get)
        self.assertEqual(src, "coinbase")
        self.assertEqual([r[0] for r in rows], [1200, 1260])

    def test_last_closed_ts(self):
        self.assertEqual(data.last_closed_ts(1_000_020 + 30), 999_960)   # 1 000 020 est encore en cours
        self.assertEqual(data.last_closed_ts(1_000_020 + 3), 999_900)    # marge de 5 s après la minute


if __name__ == "__main__":
    unittest.main()
