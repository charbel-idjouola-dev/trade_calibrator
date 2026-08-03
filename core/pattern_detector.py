"""
core/pattern_detector.py

Étape 5 : détection de figures chartistes en double creux/sommet
avec retest de la ligne de cou (neckline).

- "W" (double bottom, retournement haussier) :
    A (creux) -> B (sommet = neckline) -> C (creux proche de A)
    -> cassure au-dessus de B -> retest de B par le dessus.
- "M" (double top, retournement baissier) : miroir exact de W.

Algorithme :
1. Détection des pivots (fractales) sur une série de bougies OHLC —
   un pivot haut/bas est confirmé si son extrême dépasse celui des
   `depth` bougies de chaque côté (fractale standard).
2. Nettoyage : les pivots doivent alterner haut/bas ; en cas de
   pivots consécutifs du même type (bruit), on ne garde que le plus
   extrême.
3. Recherche de triplets alternés (bas-haut-bas pour W, haut-bas-haut
   pour M) respectant une tolérance de symétrie entre A et C.
4. Pour chaque triplet valide : recherche d'une cassure de la
   neckline puis d'un retest dans une fenêtre de bougies limitée.

Module pur : aucun appel MT5 ici. Prend une liste de Candle en entrée,
retourne une liste de PatternSignal. Facilite les tests et l'usage
dans le thread de scan (core/pattern_watcher.py).

Limites connues (v1) : les seuils par défaut sont des valeurs de
départ empiriques (tolérance de symétrie, fenêtre de retest) — à
affiner une fois observés sur des données réelles V25/V100/XAUUSD.
"""

from dataclasses import dataclass
from enum import Enum


class PivotType(Enum):
    HIGH = "HIGH"
    LOW = "LOW"


class PatternType(Enum):
    W_BOTTOM = "W"
    M_TOP = "M"


@dataclass
class Candle:
    time: int        # timestamp epoch (secondes, UTC serveur MT5)
    open: float
    high: float
    low: float
    close: float


@dataclass
class Pivot:
    index: int        # index dans la liste de bougies fournie
    time: int
    price: float
    type: PivotType


@dataclass
class PatternSignal:
    pattern_type: PatternType
    neckline_price: float
    point_a_price: float
    point_c_price: float
    a_index: int
    b_index: int
    c_index: int
    breakout_index: int
    retest_index: int
    retest_time: int


# ─────────────────────────────────────────────────────────────────
# Paramètres par défaut (ajustables par l'appelant)
# ─────────────────────────────────────────────────────────────────

DEFAULT_FRACTAL_DEPTH      = 3       # bougies de chaque côté pour valider un pivot
DEFAULT_SYMMETRY_TOL       = 0.0015  # 0.15% — écart max toléré entre A et C
DEFAULT_RETEST_WINDOW      = 20      # bougies max entre breakout et retest
DEFAULT_RETEST_TOL         = 0.0010  # 0.10% — distance max au neckline pour valider le retest
DEFAULT_INVALIDATION_TOL   = 0.0015  # au-delà, le candidat est abandonné


# ─────────────────────────────────────────────────────────────────
# 1) Détection des pivots
# ─────────────────────────────────────────────────────────────────

def find_pivots(candles: list[Candle], depth: int = DEFAULT_FRACTAL_DEPTH) -> list[Pivot]:
    """
    Détecte les pivots (fractales) hauts et bas.

    Pivot haut à l'index i : candles[i].high strictement supérieur au
    high de chacune des `depth` bougies précédentes ET suivantes.
    Pivot bas : symétrique sur les low.
    """
    pivots: list[Pivot] = []
    n = len(candles)

    for i in range(depth, n - depth):
        c = candles[i]
        left  = candles[i - depth:i]
        right = candles[i + 1:i + depth + 1]

        if all(c.high > x.high for x in left) and all(c.high > x.high for x in right):
            pivots.append(Pivot(i, c.time, c.high, PivotType.HIGH))
        elif all(c.low < x.low for x in left) and all(c.low < x.low for x in right):
            pivots.append(Pivot(i, c.time, c.low, PivotType.LOW))

    return pivots


def _clean_alternating(pivots: list[Pivot]) -> list[Pivot]:
    """
    Force l'alternance stricte HAUT/BAS/HAUT/BAS... En cas de deux
    pivots consécutifs du même type (fréquent en zone de bruit), on
    ne garde que le plus extrême des deux (le plus haut pour un HIGH,
    le plus bas pour un LOW).
    """
    if not pivots:
        return []

    cleaned: list[Pivot] = [pivots[0]]
    for p in pivots[1:]:
        last = cleaned[-1]
        if p.type == last.type:
            if (p.type == PivotType.HIGH and p.price > last.price) or \
               (p.type == PivotType.LOW and p.price < last.price):
                cleaned[-1] = p
            # sinon on ignore p (moins extrême que le pivot déjà gardé)
        else:
            cleaned.append(p)
    return cleaned


# ─────────────────────────────────────────────────────────────────
# 2) Breakout + retest
# ─────────────────────────────────────────────────────────────────

def _find_breakout(candles: list[Candle], start_index: int, neckline: float,
                    bullish: bool) -> int | None:
    """
    Cherche la première bougie après `start_index` dont la clôture
    casse la neckline (au-dessus pour W, en dessous pour M).
    Retourne son index, ou None si pas encore cassée.
    """
    for j in range(start_index + 1, len(candles)):
        c = candles[j]
        if bullish and c.close > neckline:
            return j
        if not bullish and c.close < neckline:
            return j
    return None


def _find_retest(candles: list[Candle], breakout_index: int, neckline: float,
                  origin_price: float, bullish: bool,
                  retest_window: int, retest_tol: float,
                  invalidation_tol: float) -> tuple[int, int] | None:
    """
    Cherche, dans les `retest_window` bougies suivant le breakout, un
    retour du prix près de la neckline sans invalidation du pattern.

    Invalidation : une clôture qui repasse nettement au-delà du point
    d'origine (A pour W, A pour M) annule le candidat — ça signifie
    que le breakout était un faux départ.

    Retourne (index, time) de la bougie de retest confirmée, ou None.
    """
    limit = min(len(candles), breakout_index + 1 + retest_window)

    for j in range(breakout_index + 1, limit):
        c = candles[j]

        if bullish:
            # invalidation : on retombe sous le point A d'origine
            if c.close < origin_price * (1 - invalidation_tol):
                return None
            touched = c.low <= neckline * (1 + retest_tol)
            held    = c.close >= neckline * (1 - invalidation_tol)
            if touched and held:
                return j, c.time
        else:
            if c.close > origin_price * (1 + invalidation_tol):
                return None
            touched = c.high >= neckline * (1 - retest_tol)
            held    = c.close <= neckline * (1 + invalidation_tol)
            if touched and held:
                return j, c.time

    return None


# ─────────────────────────────────────────────────────────────────
# 3) Détection complète
# ─────────────────────────────────────────────────────────────────

def detect_patterns(
    candles: list[Candle],
    depth: int = DEFAULT_FRACTAL_DEPTH,
    symmetry_tol: float = DEFAULT_SYMMETRY_TOL,
    retest_window: int = DEFAULT_RETEST_WINDOW,
    retest_tol: float = DEFAULT_RETEST_TOL,
    invalidation_tol: float = DEFAULT_INVALIDATION_TOL,
) -> list[PatternSignal]:
    """
    Analyse une série de bougies et retourne tous les signaux W/M
    validés (breakout + retest confirmés) trouvés dans cette série.
    """
    if len(candles) < depth * 2 + 3:
        return []

    pivots = _clean_alternating(find_pivots(candles, depth))
    signals: list[PatternSignal] = []

    for i in range(len(pivots) - 2):
        p_a, p_b, p_c = pivots[i], pivots[i + 1], pivots[i + 2]

        # ── Candidat "W" : bas - haut - bas ──────────────────────
        if p_a.type == PivotType.LOW and p_b.type == PivotType.HIGH and p_c.type == PivotType.LOW:
            if p_a.price == 0:
                continue
            symmetry = abs(p_c.price - p_a.price) / p_a.price
            if symmetry > symmetry_tol:
                continue

            breakout_idx = _find_breakout(candles, p_c.index, p_b.price, bullish=True)
            if breakout_idx is None:
                continue

            retest = _find_retest(
                candles, breakout_idx, p_b.price, p_a.price, bullish=True,
                retest_window=retest_window, retest_tol=retest_tol,
                invalidation_tol=invalidation_tol,
            )
            if retest is None:
                continue

            retest_idx, retest_time = retest
            signals.append(PatternSignal(
                pattern_type=PatternType.W_BOTTOM,
                neckline_price=p_b.price,
                point_a_price=p_a.price,
                point_c_price=p_c.price,
                a_index=p_a.index, b_index=p_b.index, c_index=p_c.index,
                breakout_index=breakout_idx,
                retest_index=retest_idx,
                retest_time=retest_time,
            ))

        # ── Candidat "M" : haut - bas - haut ─────────────────────
        elif p_a.type == PivotType.HIGH and p_b.type == PivotType.LOW and p_c.type == PivotType.HIGH:
            if p_a.price == 0:
                continue
            symmetry = abs(p_c.price - p_a.price) / p_a.price
            if symmetry > symmetry_tol:
                continue

            breakout_idx = _find_breakout(candles, p_c.index, p_b.price, bullish=False)
            if breakout_idx is None:
                continue

            retest = _find_retest(
                candles, breakout_idx, p_b.price, p_a.price, bullish=False,
                retest_window=retest_window, retest_tol=retest_tol,
                invalidation_tol=invalidation_tol,
            )
            if retest is None:
                continue

            retest_idx, retest_time = retest
            signals.append(PatternSignal(
                pattern_type=PatternType.M_TOP,
                neckline_price=p_b.price,
                point_a_price=p_a.price,
                point_c_price=p_c.price,
                a_index=p_a.index, b_index=p_b.index, c_index=p_c.index,
                breakout_index=breakout_idx,
                retest_index=retest_idx,
                retest_time=retest_time,
            ))

    return signals

