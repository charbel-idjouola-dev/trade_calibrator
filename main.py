"""
main.py

Point d'entrée de Trade Calibrator.
Lance l'interface PyQt définie dans ui/main_window.py.

Pré-requis :
- Le terminal MetaTrader 5 doit être installé et déjà ouvert
  (connecté à ton compte démo) AVANT de lancer ce script.
- Le "Trading algorithmique" doit être autorisé dans MT5
  (Outils > Options > Expert Advisors > Autoriser le trading algorithmique).
"""

from ui.main_window import run

if __name__ == "__main__":
    run()

