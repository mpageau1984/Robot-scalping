# Robot de scalping crypto — compte papier

Robot de trading qui tourne **uniquement en mode papier** : compte virtuel de 50 000 $ US, prix réels,
exécutions simulées avec frais et glissement. Aucun ordre réel n'est envoyé, aucune clé API n'est nécessaire.

## Ce qu'il fait

- Lit les bougies 1 minute publiques de BTC-USD, ETH-USD et SOL-USD (Bitstamp, puis Coinbase et Kraken en secours).
- Fait tourner deux stratégies en parallèle :
  - **Cassure (momentum)** : achat quand le prix casse le plus haut des 12 dernières heures, en tendance haussière, avec du volume. Stop suiveur.
  - **Retour à la moyenne** : achat par ordre limite après un excès de baisse (3 écarts-types, RSI survendu), sortie à la moyenne.
- Dimensionne chaque position tout seul (voir plus bas).
- Applique la grille de frais Kraken Pro (spot) selon le volume des 30 derniers jours et le capital.
- Publie une page de suivi : capital, positions, transactions, résultats par stratégie, effet des frais.

## Comment il tourne 24 h sur 24

GitHub Actions lance une passe aux 10 minutes (`.github/workflows/robot.yml`). Chaque passe :

1. recharge l'état du compte ;
2. télécharge les bougies 1 minute fermées depuis la passe précédente ;
3. les rejoue une à une, comme si le robot n'avait jamais arrêté (testé : le résultat est identique à un rejeu continu) ;
4. sauvegarde l'état et met la page à jour sur la branche `gh-pages`.

Si GitHub retarde ou saute des passes, rien n'est perdu : la passe suivante rattrape toutes les minutes manquées.

### Mise en route

1. Créer un dépôt **public** sur GitHub (les minutes Actions y sont gratuites) et y pousser ce dossier.
2. Onglet **Actions** : lancer « Robot papier » une première fois (Run workflow). La première passe fait aussi une simulation historique de 90 jours.
3. **Settings → Pages** : Source « Deploy from a branch », branche `gh-pages`, dossier `/ (root)`.
4. La page est en ligne à `https://<compte>.github.io/<dépôt>/`.

### Sous-domaine (ex. tradingbot.pageau.ai)

1. Chez le fournisseur DNS de `pageau.ai` : enregistrement **CNAME** `tradingbot` → `<compte>.github.io`.
2. Dans `config.json` : `"custom_domain": "tradingbot.pageau.ai"`.
3. Settings → Pages : cocher « Enforce HTTPS » quand le certificat est prêt.

## Taille des positions et gestion du risque

| Règle | Valeur par défaut |
|---|---|
| Risque par transaction | 0,5 % du capital, perte au stop **frais inclus** |
| Plafond par position | 40 % du capital |
| Capital engagé au total | 100 % (pas de levier), 3 positions max |
| Frein sur recul | risque ÷ 2 à −3 %, ÷ 4 à −6 %, ÷ 10 à −10 % du sommet |
| Ajustement par stratégie | risque ÷ 2 si les 20 dernières transactions perdent, × 1,25 si elles gagnent |
| Limite de perte par jour | 1,5 % : plus d'entrées jusqu'au lendemain (UTC) |
| Pause après une perte | 30 minutes sur la même paire et la même stratégie |

Les stops et les cibles s'élargissent d'eux-mêmes quand les frais sont élevés : un stop plus serré que
quelques fois le coût d'un aller-retour ne peut pas être rentable.

## Règles d'exécution simulée (prudentes)

- Ordre au marché : ouverture de la bougie suivante, glissement de 0,02 %, frais taker.
- Ordre limite : exécuté seulement si le prix **traverse** la limite, frais maker. Si le marché a déjà dépassé la limite, l'ordre part au prix du marché, frais taker.
- Stop : au prix du stop avec glissement, ou à l'ouverture si le prix saute par-dessus.
- Stop et cible dans la même bougie : c'est le stop qui compte.

## Commandes

```bash
python -m unittest discover -s tests                 # 22 tests du moteur
python -m tradingbot.backtest --days 90              # simulation historique -> site/data/backtest.json
python -m tradingbot.run --site-dir site             # une passe du compte papier -> site/data/state.json
python -m http.server -d site                        # voir la page en local
```

Python 3.10 ou plus, aucune dépendance à installer.

## Réglages (`config.json`)

- `pairs` : paires suivies. `allow_short` : autoriser les ventes à découvert (désactivé : spot seulement).
- `fees` : `"model": "kraken_pro_spot"` (paliers dynamiques) ou `"model": "fixed"` avec `maker_pct` / `taker_pct`.
- `risk` : toutes les règles du tableau ci-dessus.
- `strategies` : paramètres de chaque stratégie, `"enabled": false` pour en couper une.

Pour repartir d'un compte neuf : supprimer `data/state.json` sur la branche `gh-pages`.

## Ajouter une stratégie

Créer une classe dans `tradingbot/strategies.py` (modèle : `Breakout` ou `Reversion`), l'ajouter à `REGISTRY`
et à `config.json`. La stratégie dépose des ordres avec un stop ; le moteur s'occupe de la taille, des frais et du suivi.

## Limites à connaître

- Les bougies ne montrent pas le carnet d'ordres : la file d'attente des ordres limites et l'écart acheteur-vendeur
  sont approximés par les règles prudentes ci-dessus.
- GitHub désactive les tâches planifiées d'un dépôt public après 60 jours sans activité ; un courriel prévient avant.
- Le compte est en USD.
