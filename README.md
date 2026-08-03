# Trade Calibrator — Étape 0

Premier socle du projet : connexion entre Python et MetaTrader 5,
affichage en temps réel du compte et des positions ouvertes.

## Pré-requis sur ta machine

1. **MetaTrader 5** installé et **ouvert**, connecté à ton compte **démo**.
2. Dans MT5 : `Outils > Options > Expert Advisors`, coche
   **"Autoriser le trading algorithmique"**. (Indispensable même pour
   l'étape 0 si tu veux que les prochaines étapes — passage d'ordres —
   fonctionnent sans devoir tout reconfigurer.)
3. Python 3.10+ installé.

## Installation

Ouvre un terminal dans le dossier `trade_calibrator/` et lance :

```bash
pip install -r requirements.txt
```

## Lancement

```bash
python main.py
```

Une fenêtre doit s'ouvrir, se connecter automatiquement à MT5,
et afficher :
- ton solde, ton équité, ta marge libre, ton profit flottant
- le tableau de tes positions ouvertes (rafraîchi chaque seconde)

## En cas d'erreur de connexion

- Vérifie que MT5 est bien ouvert AVANT de lancer `python main.py`.
- Vérifie que tu utilises bien la version 64 bits de Python si ton
  MT5 est en 64 bits (et inversement).
- Le message d'erreur affiché en bas de la fenêtre (barre de statut)
  te donnera le code d'erreur exact renvoyé par MT5 — dis-le-moi si
  ça bloque, on debug ensemble.

## Structure du projet

```
trade_calibrator/
├── main.py                  # point d'entrée
├── core/
│   └── mt5_connector.py     # toute la communication avec MT5
├── ui/
│   └── main_window.py       # interface PyQt
├── utils/                   # (vide pour l'instant, étapes suivantes)
└── requirements.txt
```

## Prochaine étape

Une fois que cette base fonctionne chez toi (tu vois bien ton compte
et tes positions), on passe à l'Étape 1 : boutons Buy/Sell qui
envoient de vrais ordres au marché sur ton compte démo.

