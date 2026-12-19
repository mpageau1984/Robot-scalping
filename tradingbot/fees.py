"""Modèles de frais.

Grille Kraken Pro (spot) relevée sur kraken.com/ca/pro/fees le 2026-12-18.
Le palier est le meilleur des deux critères : volume 30 jours OU actifs détenus.
Colonnes : (volume 30 j min. USD, actifs min. USD ou None, maker %, taker %)
"""

KRAKEN_PRO_SPOT = [
    (0, None, 0.40, 0.80),
    (2_500, None, 0.30, 0.60),
    (10_000, 20_000, 0.22, 0.38),
    (25_000, 50_000, 0.20, 0.35),
    (50_000, 100_000, 0.15, 0.30),
    (100_000, 200_000, 0.12, 0.25),
    (250_000, 400_000, 0.10, 0.22),
    (500_000, 600_000, 0.08, 0.20),
    (1_000_000, 1_000_000, 0.06, 0.18),
    (2_500_000, 2_500_000, 0.04, 0.15),
    (5_000_000, 5_000_000, 0.02, 0.12),
    (10_000_000, 10_000_000, 0.00, 0.10),
    (50_000_000, 20_000_000, 0.00, 0.09),
    (100_000_000, 25_000_000, 0.00, 0.08),
    (250_000_000, 50_000_000, 0.00, 0.07),
    (400_000_000, 80_000_000, 0.00, 0.06),
    (500_000_000, 100_000_000, 0.00, 0.05),
]


def kraken_tier(volume_30d, assets):
    """Retourne (numéro de palier 1..17, maker %, taker %)."""
    idx = 0
    for i, (vmin, amin, _, _) in enumerate(KRAKEN_PRO_SPOT):
        if volume_30d >= vmin or (amin is not None and assets >= amin):
            idx = i
    _, _, maker, taker = KRAKEN_PRO_SPOT[idx]
    return idx + 1, maker, taker


def rates(fee_cfg, volume_30d, assets):
    """Retourne (maker, taker, palier) en fractions (0.001 = 0,10 %)."""
    if fee_cfg.get("model") == "fixed":
        return fee_cfg["maker_pct"] / 100.0, fee_cfg["taker_pct"] / 100.0, 0
    tier, maker, taker = kraken_tier(volume_30d, assets)
    return maker / 100.0, taker / 100.0, tier
