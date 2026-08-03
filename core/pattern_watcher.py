"""
core/pattern_watcher.py

Étape 5 : thread de fond qui scanne périodiquement une liste de
symboles (max 3 : V25, V100, XAUUSD par défaut) sur un timeframe donné
(M15 ou H1) à la recherche de figures W (double bottom) / M (double
top) avec retest confirmé — voir core/pattern_detector.py pour
l'algorithme.

Contrairement au PositionWatcher (Étape 4, poll 250ms), pas besoin de
réactivité sub-seconde ici : une bougie H1/M15 ne se termine pas
souvent. Scan par défaut toutes les 60s.

Déduplication : un signal n'est émis qu'une seule fois par
(symbole, type de figure, neckline arrondie) tant que le watcher
tourne, pour éviter le spam si le prix oscille autour du niveau.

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
from core.pattern_detector import detect_patterns


class PatternWatcher(QThread):

    # symbole, type de figure ("W"/"M"), neckline, point A, point C
    pattern_found = pyqtSignal(str, str, float, float, float)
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

        # symbole -> set de (pattern_type, neckline arrondie) déjà alertés
        self._alerted: dict[str, set[tuple[str, float]]] = {}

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
                signals = detect_patterns(candles)
                dedup_digits = self._dedup_digits(symbol)   # [P1-7]
            except Exception as e:
                self.scan_error.emit(f"{symbol} : {e}")
                continue

            seen = self._alerted.setdefault(symbol, set())
            for sig in signals:
                # [P1-7] clé arrondie selon les digits du symbole
                key = (sig.pattern_type.value, round(sig.neckline_price, dedup_digits))
                if key in seen:
                    continue
                seen.add(key)
                self.pattern_found.emit(
                    symbol, sig.pattern_type.value,
                    sig.neckline_price, sig.point_a_price, sig.point_c_price,
                )
