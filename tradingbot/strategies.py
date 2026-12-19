"""Stratégies de scalping.

Chaque stratégie reçoit les bougies 1 minute, construit ses propres barres
(5 minutes par défaut) et dépose des ordres dans le moteur. Elle ne connaît
ni la taille des positions ni le capital : c'est le moteur qui dimensionne.

Les deux stratégies élargissent d'elles-mêmes leurs stops et cibles quand les
frais sont élevés (`cost_mult`) : un stop plus serré que quelques fois le coût
d'un aller-retour ne peut pas être rentable.
"""
from .indicators import EMA, ATR, RSI, Window, BarAggregator


class _PairState:
    pass


class Strategy:
    name = "base"
    defaults = {}

    def __init__(self, params, engine):
        self.p = dict(self.defaults)
        self.p.update(params or {})
        self.eng = engine
        self._st = {}

    def st(self, pair):
        s = self._st.get(pair)
        if s is None:
            s = self._st[pair] = self.new_state()
        return s

    def on_candle(self, pair, ts, o, h, l, c, v):
        s = self.st(pair)
        for bar in s.agg.update(ts, o, h, l, c, v):
            self.on_bar(pair, s, bar, ts)


class Breakout(Strategy):
    """Cassure de range dans le sens de la tendance (momentum).

    Entrée : la barre clôture au-dessus du plus haut des `don_n` barres précédentes,
    tendance haussière (EMA rapide > EMA lente) et volume supérieur à la moyenne.
    Sortie : stop initial à `stop_atr` x ATR, puis stop suiveur ; durée maximale.
    """
    name = "cassure"
    defaults = dict(tf_min=5, don_n=36, ema_fast=50, ema_slow=200, atr_n=14,
                    stop_atr=2.0, trail_atr=3.0, max_hold_bars=72,
                    vol_n=20, vol_mult=1.2, cost_mult=1.5, max_stop_pct=3.0)

    def new_state(self):
        p = self.p
        s = _PairState()
        s.agg = BarAggregator(p["tf_min"] * 60)
        s.ema_f = EMA(p["ema_fast"])
        s.ema_s = EMA(p["ema_slow"])
        s.atr = ATR(p["atr_n"])
        s.highs = Window(p["don_n"])
        s.lows = Window(p["don_n"])
        s.vols = Window(p["vol_n"])
        return s

    def on_bar(self, pair, s, bar, now):
        p, eng = self.p, self.eng
        _, o, h, l, c, v = bar
        prev_hi = s.highs.max() if s.highs.full else None
        prev_lo = s.lows.min() if s.lows.full else None
        avg_v = s.vols.mean() if s.vols.full else None
        ef = s.ema_f.update(c)
        es = s.ema_s.update(c)
        atr = s.atr.update(h, l, c)
        s.highs.push(h)
        s.lows.push(l)
        s.vols.push(v)
        if not eng.live:
            return

        open_pos = eng.positions_of(pair, self.name)
        for pos in open_pos:
            pos.bars += 1
            trail = max(p["trail_atr"] * atr, pos.trail_min)
            if pos.side > 0:
                pos.hi = max(pos.hi, h)
                if pos.hi - trail > pos.stop:
                    pos.stop = pos.hi - trail
            else:
                pos.lo = min(pos.lo, l)
                if pos.lo + trail < pos.stop:
                    pos.stop = pos.lo + trail
            if pos.bars >= p["max_hold_bars"] and not pos.exit_req:
                eng.request_exit(pos, "temps")

        if open_pos or eng.has_pending(pair, self.name):
            return
        if prev_hi is None or avg_v is None or not s.ema_s.ready or not s.atr.ready:
            return
        if v < p["vol_mult"] * avg_v:
            return
        side = 0
        if c > prev_hi and ef > es and c > es:
            side = 1
        elif eng.allow_short and c < prev_lo and ef < es and c < es:
            side = -1
        if side == 0:
            return
        # Distance du stop : volatilité (ATR), avec un plancher lié au coût d'un aller-retour
        maker, taker, _ = eng.fee_rates()
        cost_rt = 2 * (taker + eng.slip)
        dist = max(p["stop_atr"] * atr, p["cost_mult"] * cost_rt * c)
        if dist / c * 100 > p["max_stop_pct"]:
            eng.skip("stop_trop_large")
            return
        eng.submit(pair, self.name, side, "market", stop=c - side * dist, tp=None,
                   expire=now + 180, trail_min=dist * 1.25)


class Reversion(Strategy):
    """Retour à la moyenne après un excès (achat de creux par ordre limite).

    Entrée : le prix clôture à plus de `z_entry` écarts-types sous sa moyenne
    (`ma_n` barres) avec un RSI survendu ; un ordre limite est posé au prix de clôture.
    Sortie : ordre limite à la moyenne (cible mobile), stop à `stop_atr` x ATR, durée maximale.
    """
    name = "retour"
    defaults = dict(tf_min=5, ma_n=48, z_entry=2.5, rsi_n=14, rsi_max=28.0, atr_n=14,
                    stop_atr=2.5, max_hold_bars=36, order_valid_min=10,
                    edge_mult=2.5, cost_mult=1.5, max_stop_pct=3.0)

    def new_state(self):
        p = self.p
        s = _PairState()
        s.agg = BarAggregator(p["tf_min"] * 60)
        s.closes = Window(p["ma_n"])
        s.rsi = RSI(p["rsi_n"])
        s.atr = ATR(p["atr_n"])
        return s

    def on_bar(self, pair, s, bar, now):
        p, eng = self.p, self.eng
        _, o, h, l, c, v = bar
        s.closes.push(c)
        rsi = s.rsi.update(c)
        atr = s.atr.update(h, l, c)
        if not s.closes.full:
            return
        mean = s.closes.mean()
        std = s.closes.std()
        if not eng.live:
            return

        open_pos = eng.positions_of(pair, self.name)
        for pos in open_pos:
            pos.bars += 1
            pos.tp = mean  # la cible suit la moyenne
            if pos.bars >= p["max_hold_bars"] and not pos.exit_req:
                eng.request_exit(pos, "temps")

        if open_pos or eng.has_pending(pair, self.name):
            return
        if rsi is None or std <= 0 or not s.atr.ready:
            return
        z = (c - mean) / std
        side = 0
        if z <= -p["z_entry"] and rsi <= p["rsi_max"]:
            side = 1
        elif eng.allow_short and z >= p["z_entry"] and rsi >= 100 - p["rsi_max"]:
            side = -1
        if side == 0:
            return
        maker, taker, _ = eng.fee_rates()
        # Le gain visé (retour à la moyenne) doit couvrir plusieurs fois les frais d'entrée et de sortie
        if abs(mean - c) / c < p["edge_mult"] * 2 * maker:
            eng.skip("gain_trop_petit_vs_frais")
            return
        cost_rt = maker + taker + eng.slip
        dist = max(p["stop_atr"] * atr, p["cost_mult"] * cost_rt * c)
        if dist / c * 100 > p["max_stop_pct"]:
            eng.skip("stop_trop_large")
            return
        eng.submit(pair, self.name, side, "limit", limit=c, stop=c - side * dist, tp=mean,
                   expire=now + p["order_valid_min"] * 60, trail_min=0.0)


REGISTRY = {"cassure": Breakout, "retour": Reversion}


def build_strategies(cfg, engine):
    out = []
    for name, params in cfg.get("strategies", {}).items():
        params = dict(params)
        if not params.pop("enabled", True):
            continue
        out.append(REGISTRY[name](params, engine))
    return out
