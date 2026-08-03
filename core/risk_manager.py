"""
core/risk_manager.py

Phase 2 — [P2-5] Gestion du risque.

Trois garde-fous, orchestrés par l'UI (ui/main_window.py) :

1. LOT AUTOMATIQUE PAR % DE RISQUE — compute_volume()
   Calcule le volume tel que, si le SL est touché, la perte vaut
   exactement `risk_pct` % du solde du compte. Formule :

       valeur_par_point_par_lot = (tick_value / tick_size) * point
       montant_risqué           = solde * risk_pct / 100
       volume brut              = montant_risqué / (sl_points * vppl)

   puis arrondi PLANCHER au volume_step du broker (jamais d'arrondi
   au-dessus : on ne dépasse pas le risque demandé), borné par
   volume_min / volume_max. Si même le lot minimum dépasse le risque
   demandé, le calcul REFUSE (ok=False) plutôt que de trader trop gros.

   Ne fonctionne qu'avec un SL exprimé en POINTS : c'est la seule
   donnée qui permet une relation directe distance → risque. (En mode
   devise, la valeur SL dépend déjà du volume : le calcul serait
   circulaire.)

2. STOP DE PERTE DE SESSION — SessionLossGuard
   Mémorise l'équité au moment de l'armement (arm) puis, à chaque
   contrôle (check), déclenche UNE FOIS si le drawdown de session
   (référence - équité courante) atteint la limite. L'UI réagit en
   fermant tout et en verrouillant les boutons d'ordre.

   Choix assumé : garde de SESSION (référence = équité à l'armement)
   et non de journée calendaire — pas besoin d'accès à l'historique
   des deals MT5, comportement prévisible, ré-armable à volonté. Une
   vraie limite journalière (via history_deals_get) pourra s'ajouter
   plus tard sans casser cette API.

3. PLAFOND DE POSITIONS SIMULTANÉES — max_positions_reached()
   Simple comparaison, centralisée ici pour être testée.

Module PUR : aucun import MetaTrader5, aucun import Qt. Les données
symbole arrivent via le dataclass SymbolTradeInfo (rempli par
MT5Connector.get_symbol_trade_info()). Testable intégralement hors
Windows/MT5 — voir tests/test_risk_manager.py.
"""

import math
from dataclasses import dataclass
from typing import Optional


@dataclass
class SymbolTradeInfo:
    """
    Paramètres de trading d'un symbole, extraits de mt5.symbol_info().
    Défini ICI (module pur) et non dans mt5_connector pour que les
    tests puissent importer risk_manager sans le package MetaTrader5.
    """
    point: float        # taille d'un point (ex. 0.00001 sur EURUSD)
    tick_size: float    # trade_tick_size
    tick_value: float   # trade_tick_value (valeur d'un tick pour 1 lot, en devise du compte)
    volume_min: float   # lot minimum du broker
    volume_max: float   # lot maximum du broker
    volume_step: float  # pas de volume du broker
    digits: int         # décimales du prix


@dataclass
class LotResult:
    """Résultat du calcul de lot automatique."""
    ok: bool            # True = volume utilisable ; False = ordre à REFUSER
    volume: float       # volume calculé (0.0 si ok=False)
    risk_amount: float  # perte effective en devise si le SL est touché
    message: str        # explication affichable (statut / log)


def value_per_point_per_lot(sti: SymbolTradeInfo) -> float:
    """
    Valeur monétaire d'UN point de mouvement pour UN lot, en devise du
    compte. Retourne 0.0 si les infos symbole sont incomplètes.
    """
    if sti.tick_size <= 0 or sti.tick_value <= 0 or sti.point <= 0:
        return 0.0
    return (sti.tick_value / sti.tick_size) * sti.point


def compute_volume(
    balance: float,
    risk_pct: float,
    sl_points: float,
    sti: SymbolTradeInfo,
) -> LotResult:
    """
    Volume tel que (SL touché) → perte ≈ balance * risk_pct / 100.

    Garanties :
    - arrondi PLANCHER au volume_step → le risque effectif est toujours
      ≤ au risque demandé (jamais au-dessus) ;
    - si le lot minimum du broker dépasse déjà le risque demandé →
      REFUS explicite (ok=False) avec le risque minimal atteignable ;
    - plafonné à volume_max avec avertissement (risque effectif réduit).
    """
    if balance <= 0:
        return LotResult(False, 0.0, 0.0, "Solde du compte invalide.")
    if risk_pct <= 0:
        return LotResult(False, 0.0, 0.0, "Le % de risque doit être supérieur à 0.")
    if sl_points <= 0:
        return LotResult(False, 0.0, 0.0,
                         "Lot auto : un SL en points > 0 est requis.")

    vppl = value_per_point_per_lot(sti)
    if vppl <= 0:
        return LotResult(False, 0.0, 0.0,
                         "Infos symbole incomplètes (tick_size/tick_value/point).")

    risk_amount = balance * risk_pct / 100.0
    raw_volume  = risk_amount / (sl_points * vppl)

    step = sti.volume_step if sti.volume_step > 0 else 0.01
    volume = math.floor(raw_volume / step + 1e-9) * step
    volume = round(volume, 8)  # nettoie les résidus flottants du floor

    vol_min = sti.volume_min if sti.volume_min > 0 else step

    if volume < vol_min:
        min_risk = vol_min * sl_points * vppl
        return LotResult(
            False, 0.0, 0.0,
            f"Risque demandé ({risk_amount:.2f}) trop faible pour le lot "
            f"minimum {vol_min:g} : ce SL impose au moins {min_risk:.2f} "
            f"de risque. Réduis le SL ou augmente le % de risque."
        )

    capped = False
    if sti.volume_max > 0 and volume > sti.volume_max:
        volume = sti.volume_max
        capped = True

    effective = volume * sl_points * vppl
    msg = f"Lot auto : {volume:g} lot(s) — risque effectif {effective:.2f}"
    if capped:
        msg += f" (plafonné au lot max {sti.volume_max:g} du broker)"

    return LotResult(True, volume, effective, msg)


class SessionLossGuard:
    """
    Stop de perte de SESSION, basé sur l'équité.

    Cycle de vie :
        arm(equity)   → fixe la référence, réinitialise le déclencheur
        check(equity, limit) → True UNE SEULE FOIS quand
                               (référence - équité) >= limit
        disarm()      → désactive tout

    check() ne déclenche jamais deux fois : après un déclenchement,
    l'appelant doit ré-armer explicitement (décision humaine) pour
    reprendre la surveillance.
    """

    def __init__(self):
        self.reference: Optional[float] = None
        self.triggered: bool = False

    def arm(self, equity: float):
        self.reference = float(equity)
        self.triggered = False

    def disarm(self):
        self.reference = None
        self.triggered = False

    def is_armed(self) -> bool:
        return self.reference is not None

    def drawdown(self, equity: float) -> float:
        """Perte de session courante (positive = on perd). 0 si non armé."""
        if self.reference is None:
            return 0.0
        return self.reference - float(equity)

    def check(self, equity: float, limit: float) -> bool:
        """
        True si la limite vient d'être franchie (première fois uniquement).
        limit <= 0 = garde inactive.
        """
        if self.reference is None or self.triggered or limit <= 0:
            return False
        if self.drawdown(equity) >= limit:
            self.triggered = True
            return True
        return False


def max_positions_reached(open_count: int, max_positions: int) -> bool:
    """
    True si un NOUVEL ordre doit être refusé.
    max_positions <= 0 = illimité (garde inactive).
    """
    if max_positions <= 0:
        return False
    return open_count >= max_positions
