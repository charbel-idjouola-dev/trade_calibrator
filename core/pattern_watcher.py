"""
core/pattern_watcher.py

Étape 5 : thread de fond qui scanne périodiquement une liste de
symboles (max 3 : V25, V100, XAUUSD par défaut) sur un timeframe donné
(M15 ou H1) à la recherche de setups de trading — voir
core/pattern_detector.py::scan_setups() pour l'algorithme complet
(tendance → figure conditionnée par la tendance → confluence).

[Connexion scan_setups()] Ce watcher appelait auparavant
detect_patterns() directement (W/M bruts, sans filtre de tendance) ;
il appelle désormais scan_setups(), qui ne remonte QUE les figures
pertinentes vu la tendance courante (M/ETE en tendance haussière,
W/ETEi en tendance baissière, drapeaux/range alignés avec elle) —
changement de comportement assumé (décidé avec l'utilisateur) : un W
en tendance haussière, par exemple, n'est plus alerté du tout, hors
contexte selon la méthode de trading appliquée ici.

Contrairement au PositionWatcher (Étape 4, poll 250ms), pas besoin de
réactivité sub-seconde ici : une bougie H1/M15 ne se termine pas
souvent. Scan par défaut toutes les 60s.

Déduplication : un signal n'est émis qu'une seule fois par
(symbole, label de figure, niveau clé arrondi) tant que le watcher
tourne, pour éviter le spam si le prix oscille autour du niveau. Une
range n'a pas de niveau clé unique (elle est encadrée par 2 zones) —
sa clé de dédup utilise plancher+plafond arrondis à la place.

─────────────────────────────────────────────────────────────────────────
MISE À JOUR Phase 1 :

[P1-7] DÉDUPLICATION ADAPTÉE AU SYMBOLE. L'ancienne clé arrondissait
       la neckline à 2 décimales fixes — correct pour XAUUSD (~2300.xx)
       ou les indices Volatility, mais beaucoup trop grossier pour une
       paire forex à 5 digits : sur EURUSD, deux necklines distinctes
       à 1.0801 et 1.0849 étaient fusionnées en une seule clé (1.08)
       → des signaux légitimes étaient silencieusement avalés.

       La neckline est désormais arrondie à (digits - 1) décimales du
       symbole, obtenues via connector.get_symbol_digits() et mises en
       cache par symbole. Le "-1" conserve volontairement une petite
       zone de regroupement : deux détections à moins d'un demi-point
       du même niveau restent considérées comme le MÊME signal (c'est
       le but de la dédup — absorber l'oscillation autour du niveau),
       mais des necklines réellement différentes ne se masquent plus.

       Exemples de granularité de clé :
       - EURUSD  (5 digits) → arrondi à 4 décimales (0.0001 = 1 pip)
       - USDJPY  (3 digits) → arrondi à 2 décimales
       - XAUUSD  (2 digits) → arrondi à 1 décimale
       - Volatility 100 (2 digits) → arrondi à 1 décimale

       Le cache des digits est vidé quand la liste de symboles change
       (set_symbols) — même cycle de vie que le set _alerted.

       Note anti-repaint : depuis la mise à jour du connecteur [P1-3],
       get_candles() ne retourne que des bougies CLOSES ; un signal émis
       ici est donc définitif et ne peut plus "disparaître" au scan
       suivant à cause d'une bougie en formation.
─────────────────────────────────────────────────────────────────────────
"""

from PyQt6.QtCore import QThread, pyqtSignal

from core.mt5_connector import MT5Connector
from core.pattern_detector import scan_setups


class PatternWatcher(QThread):

    # symbole, Setup — objet complet (pas des floats/int éclatés) :
    # object plutôt que des types Qt primitifs, pour ne jamais risquer
    # de troncature (cf. la correction faite sur les tickets MT5, où
    # pyqtSignal(int) tronquait silencieusement les grands nombres).
    setup_found = pyqtSignal(str, object)
    scan_error = pyqtSignal(str)

    def __init__(
        self,
        connector: MT5Connector,
        symbols: list[str],
        timeframe: str = "H1",
        scan_interval_s: int = 60,
        candle_count: int = 300,
    ):
        super().__init__()
        self.connector = connector
        self.symbols = list(symbols)
        self.timeframe = timeframe
        self.scan_interval_s = scan_interval_s
        self.candle_count = candle_count
        self._active = False

        # symbole -> set de clés de dédup déjà alertées : (label, niveau
        # arrondi) pour la plupart des figures, (label, plancher, plafond)
        # arrondis pour une range (pas de niveau clé unique).
        self._alerted: dict[str, set[tuple]] = {}

        # [P1-7] symbole -> nombre de décimales pour la clé de dédup.
        # Rempli à la demande (1er scan du symbole), vidé avec _alerted.
        self._digits_cache: dict[str, int] = {}

    # ------------------------------------------------------------------
    # Configuration à chaud
    # ------------------------------------------------------------------

    def set_symbols(self, symbols: list[str]):
        self.symbols = list(symbols)
        self._alerted.clear()       # nouvelle liste = on repart propre
        self._digits_cache.clear()  # [P1-7] même cycle de vie

    def set_timeframe(self, timeframe: str):
        if timeframe != self.timeframe:
            self.timeframe = timeframe
            self._alerted.clear()  # neckline pertinente change avec le TF

    def start_watching(self):
        self._active = True
        if not self.isRunning():
            self.start()

    def stop_watching(self):
        self._active = False

    def request_stop(self):
        self._active = False
        self.requestInterruption()

    def is_watching(self) -> bool:
        return self._active

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _dedup_digits(self, symbol: str) -> int:
        """
        [P1-7] Nombre de décimales de la clé de déduplication pour ce
        symbole : digits du symbole - 1 (plancher 0), mis en cache.
        get_symbol_digits() retourne 5 par défaut si le symbole est
        inconnu → clé à 4 décimales, granularité raisonnable.
        """
        digits = self._digits_cache.get(symbol)
        if digits is None:
            digits = max(0, self.connector.get_symbol_digits(symbol) - 1)
            self._digits_cache[symbol] = digits
        return digits

    # ------------------------------------------------------------------
    # Boucle du thread
    # ------------------------------------------------------------------

    def run(self):
        elapsed_since_scan = self.scan_interval_s  # scan immédiat au 1er tour actif
        tick_ms = 500

        while not self.isInterruptionRequested():
            if self._active and self.connector.is_connected():
                elapsed_since_scan += tick_ms / 1000
                if elapsed_since_scan >= self.scan_interval_s:
                    elapsed_since_scan = 0
                    self._scan_once()
            else:
                elapsed_since_scan = self.scan_interval_s

            self.msleep(tick_ms)

    def _scan_once(self):
        for symbol in self.symbols:
            try:
                candles = self.connector.get_candles(symbol, self.timeframe, self.candle_count)
                if not candles:
                    continue
                setups = scan_setups(candles)
                dedup_digits = self._dedup_digits(symbol)   # [P1-7]
            except Exception as e:
                self.scan_error.emit(f"{symbol} : {e}")
                continue

            seen = self._alerted.setdefault(symbol, set())
            for setup in setups:
                # [P1-7] clé arrondie selon les digits du symbole
                if setup.key_price is not None:
                    key = (setup.label, round(setup.key_price, dedup_digits))
                else:
                    # Range : pas de niveau clé unique, dédup sur plancher+plafond.
                    key = (
                        setup.label,
                        round(setup.signal.floor.level, dedup_digits),
                        round(setup.signal.ceiling.level, dedup_digits),
                    )
                if key in seen:
                    continue
                seen.add(key)
                self.setup_found.emit(symbol, setup)
