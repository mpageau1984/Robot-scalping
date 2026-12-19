"""Moteur : courtier papier, dimensionnement des positions et gestion du risque.

Le moteur rejoue les bougies 1 minute une à une, exactement de la même façon
en backtest et en direct. Règles d'exécution (volontairement prudentes) :

- ordre au marché : exécuté à l'ouverture de la bougie suivante, avec glissement, frais taker ;
- ordre limite : exécuté seulement si le prix traverse la limite, frais maker
  (si le marché a déjà dépassé la limite à l'arrivée de l'ordre : prix du marché, frais taker) ;
- stop : exécuté au prix du stop avec glissement (ou à l'ouverture en cas de saut), frais taker ;
- si le stop et la cible sont touchés dans la même bougie, c'est le stop qui compte ;
- la taille est calculée pour que la perte au stop, frais inclus, égale le risque visé.
"""
from collections import deque
from dataclasses import dataclass, asdict
from typing import Optional

from . import fees as feesmod
from .strategies import build_strategies

DAY = 86400


@dataclass
class Position:
    id: int
    pair: str
    strat: str
    side: int
    qty: float
    entry: float
    entry_ts: int
    stop: float
    init_stop: float
    tp: Optional[float]
    risk_usd: float
    entry_fee: float
    hi: float
    lo: float
    entry_type: str = "market"
    trail_min: float = 0.0
    bars: int = 0
    exit_req: Optional[str] = None


@dataclass
class Order:
    pair: str
    strat: str
    side: int
    type: str
    stop: float
    tp: Optional[float]
    created: int
    expire: int
    limit: Optional[float] = None
    trail_min: float = 0.0


class Engine:
    def __init__(self, cfg):
        self.cfg = cfg
        self.risk = cfg["risk"]
        self.initial = float(cfg["account"]["initial_equity"])
        self.balance = self.initial
        self.allow_short = bool(cfg.get("allow_short", False))
        self.slip = cfg["fees"].get("slippage_pct", 0.02) / 100.0
        self.positions = []
        self.orders = []
        self.trades = []
        self.equity_curve = []
        self.last_price = {}
        self.last_ts = {}
        self.peak = self.initial
        self.max_dd = 0.0
        self.day = None
        self.day_start_eq = self.initial
        self.vol_by_day = {}
        self.next_id = 1
        self.cooldown = {}
        self.skipped = {}
        self.start_ts = None
        self.now = 0
        self.live = False
        self.sample_sec = int(cfg.get("equity_sample_min", 15)) * 60
        self._last_sample = None
        win = self.risk.get("adaptive", {}).get("window", 20)
        self.recent_r = {}
        self._win = win
        self.strats = build_strategies(cfg, self)

    # ------------------------------------------------------------------ état du compte
    def equity(self):
        eq = self.balance
        for p in self.positions:
            eq += p.side * p.qty * (self.last_price.get(p.pair, p.entry) - p.entry)
        return eq

    def exposure(self):
        return sum(p.qty * self.last_price.get(p.pair, p.entry) for p in self.positions)

    def vol30(self):
        d0 = self.now // DAY - 29
        return sum(v for d, v in self.vol_by_day.items() if int(d) >= d0)

    def fee_rates(self):
        return feesmod.rates(self.cfg["fees"], self.vol30(), self.equity())

    def drawdown_pct(self):
        eq = self.equity()
        return max(0.0, (self.peak - eq) / self.peak * 100.0) if self.peak > 0 else 0.0

    def risk_mult(self, strat):
        """Multiplicateur de risque : freins sur drawdown + ajustement selon les résultats récents."""
        m = 1.0
        dd = self.drawdown_pct()
        for th, mult in self.risk.get("dd_throttle", []):
            if dd >= th:
                m = min(m, mult)
        a = self.risk.get("adaptive")
        if a:
            rs = self.recent_r.get(strat)
            if rs and len(rs) >= a["window"]:
                avg = sum(rs) / len(rs)
                if avg < a["probation_below_r"]:
                    m *= a["probation_mult"]
                elif avg > a["boost_above_r"]:
                    m *= a["boost_mult"]
        return m

    def day_loss_pct(self):
        if self.day_start_eq <= 0:
            return 0.0
        return max(0.0, (self.day_start_eq - self.equity()) / self.day_start_eq * 100.0)

    # ------------------------------------------------------------------ interface stratégies
    def positions_of(self, pair, strat):
        return [p for p in self.positions if p.pair == pair and p.strat == strat]

    def has_pending(self, pair, strat):
        return any(o.pair == pair and o.strat == strat for o in self.orders)

    def request_exit(self, pos, reason):
        pos.exit_req = reason

    def skip(self, reason):
        self.skipped[reason] = self.skipped.get(reason, 0) + 1

    def _blocked(self, pair, strat):
        r = self.risk
        if self.day_loss_pct() >= r["daily_loss_limit_pct"]:
            return "limite_perte_jour"
        if len(self.positions) + len(self.orders) >= r["max_open_positions"]:
            return "max_positions"
        if self.cooldown.get(pair + "|" + strat, 0) > self.now:
            return "pause_apres_perte"
        return None

    def submit(self, pair, strat, side, type, stop, tp, expire, limit=None, trail_min=0.0):
        why = self._blocked(pair, strat)
        if why:
            self.skip(why)
            return False
        self.orders.append(Order(pair, strat, side, type, stop, tp, self.now, expire, limit, trail_min))
        return True

    # ------------------------------------------------------------------ boucle principale
    def on_candle(self, pair, ts, o, h, l, c, v, live=True):
        self.live = live
        self.now = ts
        if live:
            if self.start_ts is None:
                self.start_ts = ts
            d = ts // DAY
            if d != self.day:
                self.day = d
                self.day_start_eq = self.equity()
                self.vol_by_day = {k: x for k, x in self.vol_by_day.items() if int(k) >= d - 31}
            self._fill_orders(pair, ts, o, h, l)
            self._check_exits(pair, ts, o, h, l)
        self.last_price[pair] = c
        for s in self.strats:
            s.on_candle(pair, ts, o, h, l, c, v)
        if live:
            self.last_ts[pair] = ts
            eq = self.equity()
            if eq > self.peak:
                self.peak = eq
            dd = (self.peak - eq) / self.peak * 100.0
            if dd > self.max_dd:
                self.max_dd = dd
            b = ts // self.sample_sec
            if b != self._last_sample:
                self._last_sample = b
                self.equity_curve.append([ts, round(eq, 2)])

    # ------------------------------------------------------------------ exécution
    def _fill_orders(self, pair, ts, o, h, l):
        keep = []
        for od in self.orders:
            if od.pair != pair:
                keep.append(od)
                continue
            if ts > od.expire:
                self.skip("ordre_expire")
                continue
            if od.type == "market":
                self._open(od, o * (1 + self.slip * od.side), ts, taker=True)
            elif ts - od.created <= 60 and ((od.side > 0 and o < od.limit) or (od.side < 0 and o > od.limit)):
                # Le marché a déjà dépassé la limite quand l'ordre arrive : il part au prix du marché, frais taker
                self._open(od, o * (1 + self.slip * od.side), ts, taker=True)
            elif (od.side > 0 and l < od.limit) or (od.side < 0 and h > od.limit):
                self._open(od, od.limit, ts, taker=False)
            else:
                keep.append(od)
        self.orders = keep

    def _open(self, od, px, ts, taker):
        r = self.risk
        if self.day_loss_pct() >= r["daily_loss_limit_pct"]:
            return self.skip("limite_perte_jour")
        maker, taker_rate, _ = self.fee_rates()
        fee_rate = taker_rate if taker else maker
        dist = (px - od.stop) * od.side
        if dist <= 0:
            return self.skip("stop_invalide")
        eq = self.equity()
        mult = self.risk_mult(od.strat)
        risk_usd = eq * r["risk_per_trade_pct"] / 100.0 * mult
        # Perte par unité si le stop est touché : distance + frais d'entrée + frais et glissement de sortie
        unit_loss = dist + px * fee_rate + od.stop * (taker_rate + self.slip)
        qty = risk_usd / unit_loss
        cap = min(eq * r["max_position_pct"] / 100.0,
                  eq * r["max_total_exposure_pct"] / 100.0 - self.exposure())
        if qty * px > cap:
            qty = cap / px
        notional = qty * px
        if notional < r.get("min_notional", 250.0):
            return self.skip("taille_trop_petite")
        fee = notional * fee_rate
        self.balance -= fee
        self._add_volume(ts, notional)
        self.positions.append(Position(
            id=self.next_id, pair=od.pair, strat=od.strat, side=od.side, qty=qty, entry=px,
            entry_ts=ts, stop=od.stop, init_stop=od.stop, tp=od.tp, risk_usd=qty * unit_loss,
            entry_fee=fee, hi=px, lo=px, entry_type=od.type, trail_min=od.trail_min))
        self.next_id += 1

    def _check_exits(self, pair, ts, o, h, l):
        for pos in [p for p in self.positions if p.pair == pair]:
            px = None
            reason = None
            taker = True
            s = pos.side
            if pos.exit_req and pos.entry_ts < ts:
                px, reason = o * (1 - self.slip * s), pos.exit_req
            elif (s > 0 and o <= pos.stop) or (s < 0 and o >= pos.stop):
                px, reason = o * (1 - self.slip * s), "stop"
            elif (s > 0 and l <= pos.stop) or (s < 0 and h >= pos.stop):
                px, reason = pos.stop * (1 - self.slip * s), "stop"
            elif pos.tp is not None and not (pos.entry_type == "limit" and pos.entry_ts == ts):
                if (s > 0 and o >= pos.tp) or (s < 0 and o <= pos.tp):
                    px, reason, taker = o, "cible", False
                elif (s > 0 and h > pos.tp) or (s < 0 and l < pos.tp):
                    px, reason, taker = pos.tp, "cible", False
            if px is not None:
                if reason == "stop" and pos.stop != pos.init_stop:
                    reason = "stop suiveur"
                self._close(pos, px, ts, reason, taker)

    def _close(self, pos, px, ts, reason, taker):
        maker, taker_rate, tier = self.fee_rates()
        rate = taker_rate if taker else maker
        out = pos.qty * px
        fee = out * rate
        gross = pos.side * pos.qty * (px - pos.entry)
        self.balance += gross - fee
        self._add_volume(ts, out)
        self.positions.remove(pos)
        net = gross - fee - pos.entry_fee
        rr = net / pos.risk_usd if pos.risk_usd > 0 else 0.0
        self.trades.append({
            "id": pos.id, "pair": pos.pair, "strat": pos.strat, "side": pos.side,
            "qty": round(pos.qty, 8), "entry_ts": pos.entry_ts, "entry": round(pos.entry, 6),
            "exit_ts": ts, "exit": round(px, 6), "reason": reason,
            "gross": round(gross, 2), "fees": round(fee + pos.entry_fee, 2), "net": round(net, 2),
            "r": round(rr, 3), "risk": round(pos.risk_usd, 2),
            "notional": round(pos.qty * pos.entry, 2), "vol": round(pos.qty * pos.entry + out, 2),
            "hold_min": (ts - pos.entry_ts) // 60, "tier": tier, "eq": round(self.equity(), 2),
        })
        self.recent_r.setdefault(pos.strat, deque(maxlen=self._win)).append(rr)
        if net < 0:
            self.cooldown[pos.pair + "|" + pos.strat] = ts + int(self.risk.get("cooldown_min", 30)) * 60

    def _add_volume(self, ts, notional):
        k = str(ts // DAY)
        self.vol_by_day[k] = self.vol_by_day.get(k, 0.0) + notional

    # ------------------------------------------------------------------ sauvegarde / reprise
    def to_state(self):
        return {
            "balance": self.balance, "peak": self.peak, "max_dd": self.max_dd,
            "day": self.day, "day_start_eq": self.day_start_eq, "vol_by_day": self.vol_by_day,
            "next_id": self.next_id, "cooldown": self.cooldown, "skipped": self.skipped,
            "start_ts": self.start_ts, "last_ts": self.last_ts, "last_price": self.last_price,
            "last_sample": self._last_sample,
            "positions": [asdict(p) for p in self.positions],
            "orders": [asdict(o) for o in self.orders],
        }

    def load_state(self, st, trades, equity_curve):
        self.balance = st["balance"]
        self.peak = st["peak"]
        self.max_dd = st["max_dd"]
        self.day = st["day"]
        self.day_start_eq = st["day_start_eq"]
        self.vol_by_day = st["vol_by_day"]
        self.next_id = st["next_id"]
        self.cooldown = st["cooldown"]
        self.skipped = st.get("skipped", {})
        self.start_ts = st["start_ts"]
        self.last_ts = st["last_ts"]
        self.last_price = st["last_price"]
        self._last_sample = st.get("last_sample")
        self.positions = [Position(**p) for p in st["positions"]]
        self.orders = [Order(**o) for o in st["orders"]]
        self.trades = trades
        self.equity_curve = equity_curve
        self.recent_r = {}
        for t in trades:
            self.recent_r.setdefault(t["strat"], deque(maxlen=self._win)).append(t["r"])
