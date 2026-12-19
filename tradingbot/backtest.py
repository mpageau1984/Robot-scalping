"""Backtest : rejoue le robot sur un historique de bougies 1 minute.

Exemples :
  python -m tradingbot.backtest --days 90 --out site/data/backtest.json
  python -m tradingbot.backtest --csv BTC-USD=btc.csv --start 2026-06-18 --end 2026-12-18
"""
import argparse
import json
import sys
import time
from datetime import datetime, timezone

from .data import fetch_candles, load_csv, last_closed_ts
from .engine import Engine
from .report import build_payload, write_json


def _ts(s):
    return int(datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def run_backtest(cfg, candles_by_pair, start, sample_min=60):
    """candles_by_pair : {paire: [bougies]} incluant la période de chauffe avant `start`."""
    cfg = json.loads(json.dumps(cfg))
    cfg["equity_sample_min"] = sample_min
    cfg["pairs"] = list(candles_by_pair)
    eng = Engine(cfg)
    events = []
    for pair, rows in candles_by_pair.items():
        events.extend((r[0], pair, r) for r in rows)
    events.sort(key=lambda e: (e[0], e[1]))
    on = eng.on_candle
    for ts, pair, r in events:
        on(pair, r[0], r[1], r[2], r[3], r[4], r[5], ts >= start)
    return eng


def main(argv=None):
    ap = argparse.ArgumentParser(description="Backtest du robot de scalping (papier)")
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--csv", action="append", default=[], help="PAIRE=fichier.csv (hors ligne)")
    ap.add_argument("--days", type=int, default=60)
    ap.add_argument("--start", help="AAAA-MM-JJ (UTC)")
    ap.add_argument("--end", help="AAAA-MM-JJ (UTC)")
    ap.add_argument("--out", default="site/data/backtest.json")
    ap.add_argument("--note", default="")
    ap.add_argument("--csv-label", default="csv", help="nom de la source affiché pour les fichiers CSV")
    a = ap.parse_args(argv)
    with open(a.config) as f:
        cfg = json.load(f)
    warm = int(cfg.get("warmup_minutes", 3000)) * 60
    end = _ts(a.end) - 60 if a.end else last_closed_ts()
    start = _ts(a.start) if a.start else end - a.days * 86400
    candles, sources = {}, {}
    if a.csv:
        for item in a.csv:
            pair, path = item.split("=", 1)
            candles[pair] = load_csv(path, start - warm, end)
            sources[pair] = a.csv_label
    else:
        for pair in cfg["pairs"]:
            try:
                rows, src = fetch_candles(pair, start - warm, end, cfg.get("data_sources", ("bitstamp", "coinbase")))
                candles[pair], sources[pair] = rows, src
                print(f"{pair}: {len(rows)} bougies ({src})")
            except Exception as ex:
                print(f"{pair}: ignorée ({ex})", file=sys.stderr)
    if not candles:
        sys.exit("Aucune donnée disponible.")
    t0 = time.time()
    eng = run_backtest(cfg, candles, start)
    payload = build_payload(eng, "backtest", sources, end, a.note)
    write_json(a.out, payload)
    s, acc = payload["stats"]["all"], payload["account"]
    print(f"Backtest terminé en {time.time() - t0:.1f} s — {acc['days']:.0f} jours, "
          f"{s.get('n', 0)} transactions, P&L net {acc['pnl']:+.2f} $ ({acc['pnl_pct']:+.2f} %), "
          f"drawdown max {acc['max_dd_pct']:.2f} %")


if __name__ == "__main__":
    main()
