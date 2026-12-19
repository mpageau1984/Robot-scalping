"""Passe « en direct » du compte papier.

À chaque exécution (aux 5 minutes via GitHub Actions) :
  1. recharge l'état du compte (positions, ordres, historique) ;
  2. télécharge les bougies 1 minute fermées depuis la dernière passe ;
  3. les rejoue une à une dans le moteur, comme si le robot avait tourné sans arrêt ;
  4. sauvegarde l'état et les résultats pour la page de suivi.

Aucun ordre réel n'est jamais envoyé : le robot ne fait que lire des prix publics.
"""
import argparse
import json
import os
import shutil
import sys
import time

from .data import fetch_candles, last_closed_ts
from .engine import Engine
from .report import build_payload, write_json


def step(cfg, state_path, now=None, fetch=fetch_candles, log=print):
    eng = Engine(cfg)
    end = last_closed_ts(now)
    prev = None
    if os.path.exists(state_path):
        with open(state_path) as f:
            prev = json.load(f)
        eng.load_state(prev["engine"], prev["trades"], prev["equity"])
    warm = int(cfg.get("warmup_minutes", 3000)) * 60
    events, sources, fresh = [], {}, []
    for pair in cfg["pairs"]:
        last = eng.last_ts.get(pair)
        is_new = last is None
        if is_new:
            last = end
        try:
            rows, src = fetch(pair, last - warm, end, cfg.get("data_sources", ("bitstamp", "coinbase", "kraken")))
        except Exception as ex:
            log(f"[avertissement] {ex}")
            continue
        sources[pair] = src
        if is_new:
            fresh.append((pair, rows[-1][0]))
        events.extend((r[0], pair, r, r[0] > last) for r in rows)
    if not sources:
        raise RuntimeError("Aucune donnée de marché disponible pour cette passe.")
    events.sort(key=lambda e: (e[0], e[1]))
    n_live = 0
    for ts, pair, r, live in events:
        eng.on_candle(pair, r[0], r[1], r[2], r[3], r[4], r[5], live)
        n_live += live
    for pair, ts in fresh:  # nouvelle paire : le trading commence à la prochaine bougie
        eng.last_ts[pair] = ts
    if eng.start_ts is None:
        eng.start_ts = end
        eng.equity_curve.append([end, round(eng.equity(), 2)])
    payload = build_payload(eng, "live", sources, end)
    write_json(state_path, payload)
    acc = payload["account"]
    log(f"{n_live} bougies traitées | équité {acc['equity']:.2f} $ ({acc['pnl']:+.2f}) | "
        f"{len(eng.positions)} position(s) | {len(eng.trades)} transaction(s) | palier de frais {acc['fee_tier']}")
    return payload


def publish_site(cfg, site_dir, root):
    """Copie la page de suivi et écrit le fichier CNAME (sous-domaine personnalisé)."""
    os.makedirs(site_dir, exist_ok=True)
    shutil.copyfile(os.path.join(root, "dashboard", "index.html"), os.path.join(site_dir, "index.html"))
    open(os.path.join(site_dir, ".nojekyll"), "w").close()
    cname = os.path.join(site_dir, "CNAME")
    domain = (cfg.get("custom_domain") or "").strip()
    if domain:
        with open(cname, "w") as f:
            f.write(domain + "\n")
    elif os.path.exists(cname):
        os.remove(cname)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Passe en direct du compte papier")
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--site-dir", default="site")
    a = ap.parse_args(argv)
    with open(a.config) as f:
        cfg = json.load(f)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    publish_site(cfg, a.site_dir, root)
    try:
        step(cfg, os.path.join(a.site_dir, "data", "state.json"))
    except Exception as ex:
        print(f"[erreur] {ex}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
