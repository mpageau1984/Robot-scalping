"""Données de marché : bougies 1 minute publiques (aucune clé API, lecture seule).

Sources essayées dans l'ordre : Bitstamp, Coinbase Exchange, Kraken.
Une bougie = (ts, open, high, low, close, volume), ts = début de la minute (secondes UTC).
"""
import csv
import json
import time
import urllib.request
from datetime import datetime, timezone

HEADERS = {"User-Agent": "robot-scalping-papier/1.0", "Accept": "application/json"}
KRAKEN_SYMBOLS = {"BTC-USD": "XBTUSD", "ETH-USD": "ETHUSD", "SOL-USD": "SOLUSD"}


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def last_closed_ts(now=None):
    """Début de la dernière bougie 1 minute complètement fermée."""
    now = time.time() if now is None else now
    return int((now - 5) // 60) * 60 - 60


# ----------------------------------------------------------------------------- Bitstamp
def parse_bitstamp(payload):
    return [(int(x["timestamp"]), float(x["open"]), float(x["high"]), float(x["low"]),
             float(x["close"]), float(x["volume"])) for x in payload["data"]["ohlc"]]


def fetch_bitstamp(pair, start, end, get=_get, pause=0.12):
    sym = pair.replace("-", "").lower()
    out = {}
    cur = start
    while cur <= end:
        url = f"https://www.bitstamp.net/api/v2/ohlc/{sym}/?step=60&limit=1000&start={cur}"
        rows = parse_bitstamp(get(url))
        if not rows:
            break
        for r in rows:
            out[r[0]] = r
        last = max(r[0] for r in rows)
        if last < cur:
            break
        cur = last + 60
        if len(rows) < 1000:
            break
        time.sleep(pause)
    return out


# ----------------------------------------------------------------------------- Coinbase Exchange
def parse_coinbase(payload):
    # [time, low, high, open, close, volume], du plus récent au plus ancien
    return [(int(x[0]), float(x[3]), float(x[2]), float(x[1]), float(x[4]), float(x[5])) for x in payload]


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_coinbase(pair, start, end, get=_get, pause=0.12):
    out = {}
    s = start
    while s <= end:
        e = min(end, s + 299 * 60)
        url = (f"https://api.exchange.coinbase.com/products/{pair}/candles"
               f"?granularity=60&start={_iso(s)}&end={_iso(e)}")
        for r in parse_coinbase(get(url)):
            out[r[0]] = r
        s = e + 60
        time.sleep(pause)
    return out


# ----------------------------------------------------------------------------- Kraken
def parse_kraken(payload):
    if payload.get("error"):
        raise RuntimeError("Kraken: " + ",".join(payload["error"]))
    res = payload["result"]
    key = next(k for k in res if k != "last")
    return [(int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[6])) for x in res[key]]


def fetch_kraken(pair, start, end, get=_get, pause=0.0):
    # Kraken ne renvoie que les 720 dernières bougies : suffisant en direct, pas pour un long historique
    sym = KRAKEN_SYMBOLS.get(pair, pair.replace("-", ""))
    url = f"https://api.kraken.com/0/public/OHLC?pair={sym}&interval=1&since={start - 60}"
    return {r[0]: r for r in parse_kraken(get(url))}


FETCHERS = {"bitstamp": fetch_bitstamp, "coinbase": fetch_coinbase, "kraken": fetch_kraken}


def fetch_candles(pair, start, end, sources=("bitstamp", "coinbase", "kraken"), get=_get, max_lag=900):
    """Bougies fermées de `start` à `end` inclus. Retourne (liste triée, nom de la source)."""
    errors = []
    for name in sources:
        try:
            got = FETCHERS[name](pair, start, end, get=get)
            rows = sorted(r for ts, r in got.items() if start <= ts <= end)
            if not rows:
                raise RuntimeError("aucune bougie")
            if end - rows[-1][0] > max_lag:
                raise RuntimeError("données en retard de %d s" % (end - rows[-1][0]))
            return rows, name
        except Exception as ex:  # on passe à la source suivante
            errors.append(f"{name}: {ex}")
    raise RuntimeError(f"{pair}: aucune source disponible ({' | '.join(errors)})")


# ----------------------------------------------------------------------------- CSV (backtest hors ligne)
def load_csv(path, start=None, end=None):
    """CSV avec colonnes timestamp,open,high,low,close,volume (timestamp en secondes)."""
    out = []
    with open(path, newline="") as f:
        rd = csv.reader(f)
        next(rd)
        for row in rd:
            ts = int(float(row[0]))
            if start is not None and ts < start:
                continue
            if end is not None and ts > end:
                break
            out.append((ts, float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])))
    return out
