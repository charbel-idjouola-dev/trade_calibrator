# Trade Calibrator — v0.6

Copilote de trading MT5 en PyQt6 : connexion temps réel au compte,
passage d'ordres manuels avec SL/TP automatique, garde-fous de gestion
du risque, fermeture automatique par seuils, détecteur de figures
chartistes W/M avec pont vers un Expert Advisor MQL5.

**Ce n'est pas un robot de trading autonome.** Tous les ordres partent
d'un clic humain (BUY/SELL) ; les automatismes (watcher de positions,
détecteur de figures, stop de perte de session) sont des garde-fous
optionnels, désactivés par défaut à chaque lancement.

## Pré-requis sur ta machine

1. **MetaTrader 5** installé et **ouvert**, connecté à ton compte
   (démo fortement recommandé pour tester — voir badge DÉMO/RÉEL
   ci-dessous).
2. Dans MT5 : `Outils > Options > Expert Advisors`, coche
   **"Autoriser le trading algorithmique"**.
3. Python 3.10+ installé (version 64 bits si ton MT5 est en 64 bits,
   et inversement).

## Installation

Ouvre un terminal dans le dossier `trade_calibrator/` et lance :

```bash
pip install -r requirements.txt
```

Pour lancer les tests unitaires, installe en plus `pytest` (non inclus
dans `requirements.txt`, qui ne liste que les dépendances de l'app) :

```bash
pip install pytest
```

## Lancement

```bash
python main.py
```

L'application se connecte automatiquement à MT5 et affiche ton compte,
tes positions ouvertes, et un badge **DÉMO** / **RÉEL** en haut à
gauche — vérifie-le avant tout clic BUY/SELL.

## Fonctionnalités

- **Connexion & santé** : connexion automatique au lancement, contrôle
  de santé et reconnexion automatique en continu (le statut passe au
  rouge si MT5 est fermé/planté, puis se rétablit seul).
- **Badge DÉMO / RÉEL** : indicateur visuel de la nature du compte
  connecté (`mt5.account_info().trade_mode`), affiché en évidence à
  côté du statut de connexion.
- **Ordres manuels** : BUY / SELL / CLOSE ALL, fermeture individuelle
  ou partielle (volume libre) par position.
- **SL/TP automatique à l'entrée** : mode "points" ou "devise", avec
  affichage en temps réel de la distance minimale acceptée par le
  broker pour le symbole sélectionné.
- **Gestion du risque** :
  - lot automatique par % de risque du solde (mode SL "points"
    uniquement — refuse l'ordre plutôt que de trader un lot par
    défaut si le calcul est impossible) ;
  - stop de perte de session (équité de référence figée à l'armement,
    CLOSE ALL + verrouillage BUY/SELL au franchissement de la
    limite — CLOSE ALL reste toujours disponible) ;
  - plafond de positions simultanées.
- **Fermeture automatique par seuils** : ferme chaque position dont le
  profit atteint un seuil de gain et/ou une perte maximale, en tâche
  de fond indépendante du rafraîchissement de l'UI.
- **Détecteur de setups (tendance + figures conditionnées)** : scan
  périodique qui identifie la tendance (structure de swings), les
  zones de support/résistance, puis ne remonte que les figures
  pertinentes vu ce contexte — retournement (M/ETE en tendance
  haussière, W/ETEi en baissière) ou continuation (drapeau/range
  aligné avec la tendance), chacune taguée CONFIRME/SIMPLE selon
  qu'elle tombe ou non dans une zone. Alertes (son, notification
  Windows, popup), journal détaillé (type, figure, tendance,
  confluence, niveau). Le pont vers l'EA `TradeCalibrator_Drawer.mq5`
  ne dessine encore que W/M sur le graphique MT5 — voir
  **"Détecteur de figures — état d'avancement"** ci-dessous.
- **Persistance** : réglages restaurés au lancement via QSettings
  (symbole, volume, SL/TP, seuils, géométrie de fenêtre...). Par
  sécurité, les cases "Activer" des automatismes ne sont **jamais**
  restaurées — tout repart désactivé à chaque lancement.
- **Journal** : `logs/trade_calibrator.log`, rotation à 1 Mo (5
  fichiers conservés), trace tous les ordres, fermetures, signaux et
  événements de connexion.

## Détecteur de figures — état d'avancement

Le détecteur de figures traduit la méthode de trading discrétionnaire
de l'utilisateur (tendance → zones → confluence → figure conditionnée
par la tendance → entrée sur retest) en fonctions pures, codées et
testées une par une dans `core/pattern_detector.py`, puis composées
par `scan_setups()` — **le seul point d'entrée que `pattern_watcher.py`
appelle désormais**.

| Fonction | Rôle | Branchée sur l'app ? |
|---|---|---|
| `scan_setups()` | Compose tout ce qui suit selon la tendance (voir plus bas) | ✅ Oui — `pattern_watcher.py` → `pattern_panel.py` → alertes + pont MQL5 (W/M seulement) |
| `detect_trend()` | Tendance UP/DOWN/RANGE via structure de swings (HH/HL vs LH/LL) | ✅ Oui (via `scan_setups()`) |
| `find_zones()` | Zones de support/résistance par clustering de pivots (WEAK/STRONG) | ✅ Oui (via `scan_setups()`) |
| `evaluate_confluence()` | Rôle d'une zone (support/résistance/AT) selon tendance + prix courant | ❌ Non — `scan_setups()` fait sa propre vérification de confluence (zone au niveau clé de la figure), plus adaptée qu'`evaluate_confluence()` pour ce cas |
| `find_ranges()` | Canal immédiat (plancher/plafond) entre les 2 zones les plus proches | ✅ Oui (via `scan_setups()`) |
| `detect_patterns()` | W (double creux) / M (double sommet), neckline plate, breakout + retest | ✅ Oui (via `scan_setups()`) — seule figure encore dessinée sur MT5 (pont MQL5) |
| `detect_head_and_shoulders()` | ETE (retournement baissier) / ETEi (retournement haussier), neckline inclinée | ✅ Oui (via `scan_setups()`) — pas encore dessinée sur MT5 |
| `find_flags()` | Drapeaux (pole + consolidation + cassure de continuation) | ✅ Oui (via `scan_setups()`) — pas encore dessinée sur MT5 |

**Comportement du détecteur branché** : seules les figures pertinentes
vu la tendance courante remontent une alerte — M/ETE en tendance
haussière (avertissement de retournement), W/ETEi en tendance
baissière, drapeau/range aligné avec la tendance (confirmation de
continuation). **Changement volontaire** : avant cette connexion,
l'app alertait sur tout W/M détecté sans regarder la tendance ; un W
en tendance haussière (hors contexte selon la méthode) n'est
désormais plus signalé du tout. La confluence (niveau clé de la
figure dans une zone S/R) est un **tag informatif** (CONFIRME/SIMPLE),
jamais un filtre — un signal sans confluence remonte quand même.

**Limite connue** : le pont MQL5 (`utils/mql5_bridge.py` +
`utils/TradeCalibrator_Drawer.mq5`) ne sait dessiner qu'une neckline
plate sur le graphique MT5 — il ne reçoit donc encore que les setups
W/M. ETE (neckline inclinée), drapeaux et ranges (bandes) restent
visibles uniquement dans le journal de l'app, pas sur le graphique.
Étendre l'EA pour ces formes est un chantier à part (langage MQL5,
autre boucle de test), volontairement pas fait dans cette session.

Tout `core/pattern_detector.py` reste **pur et testé**
(`TESTS/test_pattern_detector.py`, 55 tests) : chaque fonction prend
une liste de `Candle` et retourne des signaux typés, sans aucun appel
MT5 ni Qt — vérifiable en Python pur, sans lancer l'app ni ouvrir MT5.

Pour se remettre dans le contexte des choix de conception (pourquoi
telle tolérance, telle règle de neckline inclinée, pourquoi la
confluence est un tag et pas un filtre, etc.), chaque fonction
documente sa règle dans son propre docstring — mais le raisonnement
complet (alternatives envisagées, exemples chiffrés vérifiés) est dans
l'historique de la conversation qui a produit ce module, pas répété
ici.

## Structure du projet

```
trade_calibrator/
├── main.py                        # point d'entrée
├── core/                          # logique métier, aucun import Qt
│   ├── mt5_connector.py           # communication MT5 (verrouillée, thread-safe)
│   ├── risk_manager.py            # lot auto, stop de session, plafond — module pur
│   ├── pattern_detector.py        # détection W/M sur bougies OHLC — module pur
│   ├── position_watcher.py        # thread de fermeture auto par seuils
│   └── pattern_watcher.py         # thread de scan du détecteur de figures
├── ui/
│   ├── main_window.py             # orchestrateur : connecteur, watchers, garde-fous
│   └── panels/                    # un widget par bloc fonctionnel de l'interface
│       ├── status_panel.py        # connexion, badge DÉMO/RÉEL, infos compte
│       ├── trade_panel.py         # symbole, volume, BUY/SELL/CLOSE ALL
│       ├── sltp_panel.py          # SL/TP automatique à l'entrée
│       ├── risk_panel.py          # lot auto, stop de session, plafond
│       ├── watcher_panel.py       # fermeture auto par seuils
│       ├── pattern_panel.py       # détecteur de figures + journal
│       └── positions_panel.py     # tableau des positions ouvertes
├── utils/
│   ├── mql5_bridge.py             # pont fichier vers l'EA MQL5 — module pur
│   ├── TradeCalibrator_Drawer.mq5 # EA MQL5 (dessine les necklines détectées)
│   └── recaper.py                 # outil indépendant de génération de recap
├── TESTS/
│   ├── test_risk_manager.py       # tests unitaires (core/risk_manager.py)
│   ├── test_pattern_detector.py   # tests unitaires (core/pattern_detector.py)
│   ├── backtester.py              # backtest CLI du détecteur de figures
│   └── CHECKLIST_TEST_MT5.md      # checklist de test manuel (compte démo)
├── logs/
└── requirements.txt
```

Séparation des responsabilités : `core/` ne dépend ni de Qt ni de
l'UI ; `ui/panels/` ne dépend ni de MT5 ni de la logique métier (les
panneaux émettent des signaux et exposent des getters/setters, mais ne
décident rien) ; `ui/main_window.py` fait la colle entre les deux.

## Limites connues

Le **détecteur de figures W/M actuellement branché sur l'app**
(`detect_patterns()`) est une détection **géométrique pure** : pivots,
symétrie, breakout, retest — sans filtre de tendance, de volume ou de
contexte de marché. Il est donc susceptible de produire des signaux
fréquents et peu fiables sur un marché sans direction claire
("choppy"). Un filtre de tendance/zones existe désormais
(`detect_trend()`, `find_zones()`, `evaluate_confluence()`) mais n'est
pas encore appliqué aux signaux W/M en production — voir "Détecteur de
figures — état d'avancement" plus haut. Avant de faire confiance à
ses signaux sur un compte réel, valide ses réglages sur ton historique
avec le backtester (`TESTS/backtester.py`) :

```bash
python -m TESTS.backtester --demo               # vérifie la chaîne complète
python -m TESTS.backtester --mt5 XAUUSD --tf H1  # sur données réelles
```

Un stop de perte logiciel (watcher, stop de session) dépend de
l'application : PC allumé, app lancée, connexion vivante. Il ne
remplace pas un vrai SL posé sur l'ordre côté broker (panneau SL/TP),
qui reste actif même application fermée.

## Tests

```bash
pytest TESTS/test_risk_manager.py TESTS/test_pattern_detector.py -v
```

Ces tests couvrent les deux modules purs (`core/risk_manager.py`,
`core/pattern_detector.py`) sans nécessiter MT5 ni Windows.

Pour valider le reste de l'application (connexion, ordres, watchers,
persistance...), suis `TESTS/CHECKLIST_TEST_MT5.md` sur un **compte
démo** — MT5 doit être ouvert et le trading algorithmique autorisé.

## En cas d'erreur de connexion

- Vérifie que MT5 est bien ouvert AVANT de lancer `python main.py`.
- Vérifie que tu utilises bien la version 64 bits de Python si ton
  MT5 est en 64 bits (et inversement).
- Le message d'erreur affiché en bas de la fenêtre (barre de statut)
  donne le code d'erreur exact renvoyé par MT5, et la même ligne est
  tracée dans `logs/trade_calibrator.log`.
