"""Statistiques et fichier de résultats lu par la page de suivi."""
import json
import math
import os
from dataclasses import asdict

DAY = 86400
FEE_LEVELS = [0.0, 0.02, 0.05, 0.10, 0.20, 0.35]


def stats_for(trades):
    n = len(trades)
    if n == 0:
        return {"n": 0}
    wins = [t["net"] for t in trades if t["net"] > 0]
    losses = [t["net"] for t in trades if t["net"] <= 0]
    gp, gl = sum(wins), -sum(losses)
    return {
        "n": n,
        "win_rate": round(len(wins) / n * 100, 1),
        "net": round(sum(t["net"] for t in trades), 2),
        "gross": round(sum(t["gross"] for t in trades), 2),
        "fees": round(sum(t["fees"] for t in trades), 2),
        "pf": round(gp / gl, 2) if gl > 0 else None,
        "avg_win": round(gp / len(wins), 2) if wins else 0.0,
        "avg_loss": round(-gl / len(losses), 2) if losses else 0.0,
        "avg_r": round(sum(t["r"] for t in trades) / n, 3),
        "expectancy": round(sum(t["net"] for t in trades) / n, 2),
        "best": round(max(t["net"] for t in trades), 2),
        "worst": round(min(t["net"] for t in trades), 2),
        "avg_hold_min": round(sum(t["hold_min"] for t in trades) / n, 1),
        "volume": round(sum(t["vol"] for t in trades), 0),
    }


def _group(trades, key):
    out = {}
    for t in trades:
        out.setdefault(t[key], []).append(t)
    return {k: stats_for(v) for k, v in sorted(out.items(), key=lambda kv: str(kv[0]))}


def daily_series(equity_curve, initial):
    """[jour UTC (ts), équité de fin de jour, P&L du jour]."""
    last = {}
    for ts, eq in equity_curve:
        last[ts // DAY] = eq
    out, prev = [], initial
    for d in sorted(last):
        out.append([d * DAY, last[d], round(last[d] - prev, 2)])
        prev = last[d]
    return out


def build_payload(eng, mode, sources, updated_ts, note=""):
    trades = eng.trades
    eq = eng.equity()
    maker, taker, tier = eng.fee_rates()
    daily = daily_series(eng.equity_curve, eng.initial)
    rets = []
    prev = eng.initial
    for _, e, _ in daily:
        if prev > 0:
            rets.append(e / prev - 1)
        prev = e
    sharpe = None
    if len(rets) >= 10:
        m = sum(rets) / len(rets)
        sd = math.sqrt(sum((x - m) ** 2 for x in rets) / (len(rets) - 1))
        sharpe = round(m / sd * math.sqrt(365), 2) if sd > 0 else None
    overall = stats_for(trades)
    gross_all = sum(t["gross"] for t in trades)
    vol_all = sum(t["vol"] for t in trades)
    span_days = max((updated_ts - eng.start_ts) / DAY, 1e-9) if eng.start_ts else 0
    base_risk = eng.risk["risk_per_trade_pct"]
    positions = []
    for p in eng.positions:
        last = eng.last_price.get(p.pair, p.entry)
        d = asdict(p)
        d.update(last=last, unreal=round(p.side * p.qty * (last - p.entry), 2),
                 notional=round(p.qty * last, 2))
        positions.append(d)
    return {
        "meta": {
            "mode": mode, "updated_ts": updated_ts, "start_ts": eng.start_ts,
            "pairs": eng.cfg["pairs"], "strategies": [s.name for s in eng.strats],
            "allow_short": eng.allow_short, "sources": sources, "note": note,
            "currency": eng.cfg["account"].get("currency", "USD"),
            "fee_model": eng.cfg["fees"].get("model", "kraken_pro_spot"),
            "slippage_pct": eng.slip * 100,
            "risk_cfg": eng.risk,
        },
        "account": {
            "initial": eng.initial, "equity": round(eq, 2), "balance": round(eng.balance, 2),
            "pnl": round(eq - eng.initial, 2), "pnl_pct": round((eq / eng.initial - 1) * 100, 3),
            "peak": round(eng.peak, 2), "dd_pct": round(eng.drawdown_pct(), 2),
            "max_dd_pct": round(eng.max_dd, 2), "exposure": round(eng.exposure(), 2),
            "day_pnl": round(eq - eng.day_start_eq, 2), "day_loss_pct": round(eng.day_loss_pct(), 2),
            "day_blocked": eng.day_loss_pct() >= eng.risk["daily_loss_limit_pct"],
            "fee_tier": tier, "maker_pct": round(maker * 100, 4), "taker_pct": round(taker * 100, 4),
            "vol30": round(eng.vol30(), 0),
            "risk_now": {s.name: round(base_risk * eng.risk_mult(s.name), 4) for s in eng.strats},
            "days": round(span_days, 2), "sharpe": sharpe,
            "trades_per_day": round(len(trades) / span_days, 2) if span_days >= 1 else None,
        },
        "stats": {
            "all": overall,
            "by_strat": _group(trades, "strat"),
            "by_pair": _group(trades, "pair"),
            "by_reason": _group(trades, "reason"),
            "by_side": _group(trades, "side"),
            "fee_sensitivity": [[f, round(gross_all - f / 100.0 * vol_all, 2)] for f in FEE_LEVELS],
            "skipped": eng.skipped,
        },
        "positions": positions,
        "orders": [asdict(o) for o in eng.orders],
        "trades": trades,
        "equity": eng.equity_curve,
        "daily": daily,
        "engine": eng.to_state(),
    }


def write_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, separators=(",", ":"))
    os.replace(tmp, path)
