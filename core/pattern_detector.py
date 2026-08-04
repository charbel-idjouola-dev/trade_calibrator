"""
core/pattern_detector.py

Module pur (aucun appel MT5, aucun import Qt) : prend une liste de
Candle (OHLC) en entrée, retourne des signaux typés. Toutes les
fonctions ci-dessous partagent la même base de pivots (fractales,
find_pivots + _clean_alternating) — aucune notion de pivot séparée
d'une fonction à l'autre.

Toutes les fonctions ci-dessous sont branchées dans l'app via
scan_setups(), le seul point d'entrée que core/pattern_watcher.py
appelle (cf. README pour le détail du câblage et le comportement) :
- detect_trend()              → structure de swings HH/HL vs LH/LL.
- find_zones()                → clustering de pivots en zones S/R.
- evaluate_confluence()       → rôle d'une zone (support/résistance/
  AT) selon la tendance + le prix courant ; combine les deux ci-dessus.
  Non utilisée par scan_setups(), qui fait sa propre vérification de
  confluence (zone au niveau clé de la figure) — cf. son docstring.
- find_ranges()                → canal immédiat (plancher/plafond)
  entre les 2 zones les plus proches du prix, agnostique à la tendance.
- detect_patterns()  → W (double creux) / M (double sommet), neckline
  PLATE, breakout + retest.
- detect_head_and_shoulders() → ETE / ETEi, neckline INCLINÉE (pas
  plate comme W/M), même moteur breakout/retest généralisé.
- find_flags()                 → drapeaux (pole + consolidation +
  cassure de continuation), réutilise les jambes de pivots.
- scan_setups()                → compose tout ce qui précède selon la
  tendance (retournement M/ETE en UP, W/ETEi en DOWN ; continuation
  drapeau/range alignés avec la tendance) + tag de confluence.

Seul le pont vers l'EA MQL5 (utils/mql5_bridge.py +
utils/TradeCalibrator_Drawer.mq5) reste limité à W/M — il ne sait
dessiner qu'une neckline plate, ETE/drapeaux/range restent visibles
dans le journal de l'app mais pas sur le graphique MT5 pour l'instant.

Historique des décisions de conception (tolérances, définitions
exactes) : voir la conversation qui a produit ce module — chaque
fonction documente sa règle dans son propre docstring, mais le POURQUOI
de chaque seuil (ex. 2 pivots vs 3, neckline inclinée vs plate) a été
tranché en discussion avec l'utilisateur avant d'être codé.

Limites connues (v1 W/M) : les seuils par défaut sont des valeurs de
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
    HEAD_SHOULDERS = "ETE"        # retournement baissier, attendu en tendance haussière
    INV_HEAD_SHOULDERS = "ETEi"   # retournement haussier, attendu en tendance baissière
    BEAR_FLAG = "DRAPEAU_BAISSIER"  # pole haussier + canal baissier → continuation haussière
    BULL_FLAG = "DRAPEAU_HAUSSIER"  # pole baissier + canal haussier → continuation baissière


class Trend(Enum):
    UP = "UP"
    DOWN = "DOWN"
    RANGE = "RANGE"


class ZoneStrength(Enum):
    WEAK = "WEAK"       # 2 touches
    STRONG = "STRONG"   # 3+ touches


class SetupKind(Enum):
    REVERSAL_WARNING = "REVERSAL_WARNING"                   # M/ETE en UP, W/ETEi en DOWN
    CONTINUATION_CONFIRMATION = "CONTINUATION_CONFIRMATION" # range/drapeau aligné avec la tendance


class ConfluenceTag(Enum):
    CONFIRME = "CONFIRME"   # niveau clé de la figure dans une zone S/R
    SIMPLE = "SIMPLE"       # pas de zone à ce niveau
    NA = "NA"               # non applicable (range : déjà encadrée par 2 zones)


class ZoneRole(Enum):
    SUPPORT = "SUPPORT"       # zone sous le prix courant, tendance haussière
    RESISTANCE = "RESISTANCE" # zone au-dessus du prix courant, tendance baissière
    AT = "AT"                 # le prix courant est DANS la zone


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
class TrendState:
    trend: Trend
    # Les 2 derniers pivots de chaque côté ayant servi au verdict —
    # None si insuffisamment de pivots pour juger (→ trend = RANGE).
    # Conservés pour un futur tracé (ligne de structure haussière/
    # baissière) plutôt que recalculés ailleurs.
    last_high: "Pivot | None" = None
    prev_high: "Pivot | None" = None
    last_low: "Pivot | None" = None
    prev_low: "Pivot | None" = None


@dataclass
class Zone:
    price_low: float
    price_high: float
    level: float                 # moyenne des pivots du cluster
    touches: int
    strength: ZoneStrength
    pivot_indices: list[int]     # indices chronologiques (ordre croissant)


@dataclass
class Confluence:
    trend: Trend
    relevant_zone: "Zone | None"   # None si RANGE ou aucune zone qualifiante
    role: "ZoneRole | None"
    in_confluence: bool            # prix courant DANS relevant_zone


@dataclass
class RangeSignal:
    floor: Zone
    ceiling: Zone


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


@dataclass
class HeadShouldersSignal:
    """
    ETE/ETEi : 5 pivots (épaule G, creux/sommet 1, tête, creux/sommet
    2, épaule D). Neckline INCLINÉE reliant les points 1 et 2 (pas un
    niveau plat comme W/M) — d'où les 2 prix/index distincts plutôt
    qu'un seul neckline_price.
    """
    pattern_type: PatternType
    shoulder1_price: float
    head_price: float
    shoulder2_price: float
    neckline_price_1: float
    neckline_price_2: float
    shoulder1_index: int
    neckline1_index: int
    head_index: int
    neckline2_index: int
    shoulder2_index: int
    breakout_index: int
    retest_index: int
    retest_time: int


@dataclass
class FlagSignal:
    """
    Drapeau (pole + consolidation étroite + cassure de continuation) :
    4 pivots — p1 (début du pole), p2 (fin du pole = niveau de
    cassure), p3/p4 (les 2 pivots de la consolidation). Un 5e pivot
    (p0, avant p1) sert uniquement de référence pour juger si la
    jambe p1->p2 est bien une "impulsion" (cf. find_flags) — pas
    conservé ici, il n'appartient pas à la figure elle-même.
    """
    pattern_type: PatternType         # BEAR_FLAG ou BULL_FLAG
    pole_start_price: float
    pole_end_price: float             # niveau de cassure (constant, comme neckline W/M)
    flag_price_1: float
    flag_price_2: float
    pole_start_index: int
    pole_end_index: int
    flag1_index: int
    flag2_index: int
    breakout_index: int
    retest_index: int
    retest_time: int


@dataclass
class Setup:
    """
    Figure brute (W/M/ETE/ETEi/drapeau/range) reclassée selon la
    tendance courante — le cœur de la méthode de trading discutée avec
    l'utilisateur (tendance → figure conditionnée → confluence).
    Produit par scan_setups(), jamais construit directement.
    """
    kind: SetupKind
    trend: Trend
    label: str            # "W" / "M" / "ETE" / "ETEi" / "DRAPEAU_BAISSIER" / "DRAPEAU_HAUSSIER" / "RANGE"
    confluence: ConfluenceTag
    key_price: "float | None"   # None pour RANGE (confluence non applicable)
    signal: object               # signal d'origine (PatternSignal / HeadShouldersSignal / FlagSignal / RangeSignal)


# ─────────────────────────────────────────────────────────────────
# Paramètres par défaut (ajustables par l'appelant)
# ─────────────────────────────────────────────────────────────────

DEFAULT_FRACTAL_DEPTH      = 3       # bougies de chaque côté pour valider un pivot
DEFAULT_SYMMETRY_TOL       = 0.0015  # 0.15% — écart max toléré entre A et C
DEFAULT_RETEST_WINDOW      = 20      # bougies max entre breakout et retest
DEFAULT_RETEST_TOL         = 0.0010  # 0.10% — distance max au neckline pour valider le retest
DEFAULT_INVALIDATION_TOL   = 0.0015  # au-delà, le candidat est abandonné
DEFAULT_TREND_PIVOT_COUNT  = 3       # nombre mini de pivots par côté pour juger une tendance
DEFAULT_ZONE_TOL           = 0.0020  # 0.20% — écart max (vs moyenne courante) pour rejoindre une zone
DEFAULT_ZONE_STRONG_TOUCHES = 3      # nombre de touches à partir duquel une zone est STRONG (sinon WEAK dès 2)
DEFAULT_IMPULSE_RATIO       = 2.0    # jambe >= 2x la précédente pour compter comme impulsion (pole)
DEFAULT_FLAG_MAX_RETRACEMENT = 0.50  # 50% — au-delà, la consolidation n'est plus un simple drapeau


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
# 2) Tendance (structure de swings HH/HL vs LH/LL)
# ─────────────────────────────────────────────────────────────────

def detect_trend(
    candles: list[Candle],
    depth: int = DEFAULT_FRACTAL_DEPTH,
    min_pivots: int = DEFAULT_TREND_PIVOT_COUNT,
) -> TrendState:
    """
    Classe la tendance à partir de la structure des pivots (mêmes
    pivots que ceux utilisés pour W/M — aucune notion séparée).

    Règle (fixée en discussion avec l'utilisateur, cf. historique) :
    on ne compare QUE la transition la plus récente de chaque côté
    (dernier pivot haut vs précédent, dernier pivot bas vs précédent).
    Un accroc sur la transition D'AVANT est toléré tant qu'il a déjà
    été rattrapé par la transition la plus récente — mais si la
    transition la PLUS RÉCENTE casse elle-même la structure, aucune
    tolérance : verdict RANGE côté concerné.

        Haussier : dernier haut > précédent haut  ET
                   dernier bas  > précédent bas
        Baissier : dernier haut < précédent haut  ET
                   dernier bas  < précédent bas
        Sinon (mixte, égalité, ou pas assez de pivots) → RANGE

    `min_pivots` (défaut 3) est un plancher de données minimum avant
    de se prononcer — un marché qui vient de démarrer avec 2 pivots
    d'un côté n'a pas assez de structure pour juger une tendance,
    même si la seule comparaison utilisée porte sur les 2 derniers.
    """
    pivots = _clean_alternating(find_pivots(candles, depth))
    highs = [p for p in pivots if p.type == PivotType.HIGH]
    lows  = [p for p in pivots if p.type == PivotType.LOW]

    if len(highs) < min_pivots or len(lows) < min_pivots:
        return TrendState(Trend.RANGE)

    prev_high, last_high = highs[-2], highs[-1]
    prev_low,  last_low  = lows[-2],  lows[-1]

    high_up   = last_high.price > prev_high.price
    high_down = last_high.price < prev_high.price
    low_up    = last_low.price  > prev_low.price
    low_down  = last_low.price  < prev_low.price

    if high_up and low_up:
        trend = Trend.UP
    elif high_down and low_down:
        trend = Trend.DOWN
    else:
        trend = Trend.RANGE

    return TrendState(trend, last_high, prev_high, last_low, prev_low)


# ─────────────────────────────────────────────────────────────────
# 3) Zones de support/résistance
# ─────────────────────────────────────────────────────────────────

def find_zones(
    candles: list[Candle],
    depth: int = DEFAULT_FRACTAL_DEPTH,
    zone_tol: float = DEFAULT_ZONE_TOL,
    strong_touches: int = DEFAULT_ZONE_STRONG_TOUCHES,
) -> list[Zone]:
    """
    Regroupe les pivots (hauts ET bas confondus — un ancien support
    peut devenir résistance et inversement, donc pas de séparation par
    type) par proximité de prix en zones de support/résistance.

    Algorithme (fixé en discussion avec l'utilisateur) : tri de tous
    les pivots par prix, puis regroupement séquentiel — un pivot
    rejoint le cluster courant si son prix est à moins de `zone_tol`
    (relatif) de la MOYENNE COURANTE du cluster, recalculée à chaque
    ajout (pas figée sur le premier point, pour éviter la dérive au
    fil des fusions). Un cluster ne devient une zone qu'à partir de 2
    pivots (WEAK) ; à partir de `strong_touches` (défaut 3), STRONG.

    Fonction pure de clustering : ne juge PAS si une zone est encore
    "active" par rapport au prix courant — aucune notion de cassure
    ici (décidé en discussion, à traiter dans une étape ultérieure de
    confluence/contexte).
    """
    pivots = _clean_alternating(find_pivots(candles, depth))
    if not pivots:
        return []

    ordered = sorted(pivots, key=lambda p: p.price)

    clusters: list[list[Pivot]] = []
    current: list[Pivot] = [ordered[0]]

    for p in ordered[1:]:
        mean = sum(x.price for x in current) / len(current)
        same_zone = (p.price == mean) if mean == 0 else (abs(p.price - mean) / mean <= zone_tol)
        if same_zone:
            current.append(p)
        else:
            clusters.append(current)
            current = [p]
    clusters.append(current)

    zones: list[Zone] = []
    for cluster in clusters:
        if len(cluster) < 2:
            continue
        prices = [p.price for p in cluster]
        zones.append(Zone(
            price_low=min(prices),
            price_high=max(prices),
            level=sum(prices) / len(prices),
            touches=len(cluster),
            strength=ZoneStrength.STRONG if len(cluster) >= strong_touches else ZoneStrength.WEAK,
            pivot_indices=sorted(p.index for p in cluster),
        ))

    zones.sort(key=lambda z: z.level)
    return zones


# ─────────────────────────────────────────────────────────────────
# 4) Confluence zone / tendance
# ─────────────────────────────────────────────────────────────────

def evaluate_confluence(
    candles: list[Candle],
    depth: int = DEFAULT_FRACTAL_DEPTH,
    trend_min_pivots: int = DEFAULT_TREND_PIVOT_COUNT,
    zone_tol: float = DEFAULT_ZONE_TOL,
    zone_strong_touches: int = DEFAULT_ZONE_STRONG_TOUCHES,
) -> Confluence:
    """
    Compose detect_trend() + find_zones() : le rôle d'une zone n'est
    pas fixe, il dépend de sa position par rapport au prix courant ET
    de la tendance (règle fixée en discussion avec l'utilisateur) :

    - Tendance UP  : on cherche la zone qualifiante la plus PROCHE du
      prix courant parmi celles situées à ou sous ce prix (support).
    - Tendance DOWN : symétrique, zone la plus proche à ou au-dessus
      du prix (résistance).
    - Tendance RANGE : aucun rôle directionnel n'a de sens → pas de
      zone pertinente.

    "Prix courant" = clôture de la dernière bougie fournie. WEAK et
    STRONG comptent toutes les deux comme zones qualifiantes — le
    champ `strength` de la zone retournée reste consultable par
    l'appelant pour juger la qualité lui-même.

    in_confluence = True si ce prix tombe DANS la bande
    [price_low, price_high] de la zone retenue (role = AT dans ce
    cas) — la largeur de la zone sert déjà de marge, aucune tolérance
    supplémentaire n'est appliquée ici.
    """
    trend_state = detect_trend(candles, depth=depth, min_pivots=trend_min_pivots)

    if not candles or trend_state.trend == Trend.RANGE:
        return Confluence(trend_state.trend, None, None, False)

    current_price = candles[-1].close
    zones = find_zones(candles, depth=depth, zone_tol=zone_tol, strong_touches=zone_strong_touches)

    if trend_state.trend == Trend.UP:
        candidates = [z for z in zones if z.price_low <= current_price]

        def distance(z: Zone) -> float:
            return 0.0 if z.price_high >= current_price else current_price - z.price_high

        role_outside = ZoneRole.SUPPORT
    else:  # Trend.DOWN
        candidates = [z for z in zones if z.price_high >= current_price]

        def distance(z: Zone) -> float:
            return 0.0 if z.price_low <= current_price else z.price_low - current_price

        role_outside = ZoneRole.RESISTANCE

    if not candidates:
        return Confluence(trend_state.trend, None, None, False)

    relevant = min(candidates, key=distance)
    straddling = relevant.price_low <= current_price <= relevant.price_high
    role = ZoneRole.AT if straddling else role_outside

    return Confluence(trend_state.trend, relevant, role, straddling)


# ─────────────────────────────────────────────────────────────────
# 5) Range (canal immédiat entre 2 zones)
# ─────────────────────────────────────────────────────────────────

def find_ranges(
    candles: list[Candle],
    depth: int = DEFAULT_FRACTAL_DEPTH,
    zone_tol: float = DEFAULT_ZONE_TOL,
    zone_strong_touches: int = DEFAULT_ZONE_STRONG_TOUCHES,
) -> list[RangeSignal]:
    """
    Repère le canal immédiat encadrant le prix courant : la zone la
    plus proche EN DESSOUS (plancher) et la plus proche AU-DESSUS
    (plafond), toutes deux tirées de find_zones().

    Fonction pure, AGNOSTIQUE à la tendance (décidé en discussion avec
    l'utilisateur) — reporte le canal dès que 2 zones qualifiantes
    encadrent le prix, sans juger si c'est une continuation ou un
    retournement. Combiner avec la tendance ANTÉRIEURE (avant que la
    range ne se forme) relève d'une étape ultérieure, sur le même
    principe qu'evaluate_confluence combine zones + tendance actuelle.

    Une zone où le prix est actuellement DEDANS (straddling) ne compte
    ni comme plancher ni comme plafond : une range se définit par un
    prix ENTRE deux zones distinctes, pas à l'intérieur de l'une
    d'elles (ce cas-là, c'est le rôle AT d'evaluate_confluence).
    """
    if not candles:
        return []

    zones = find_zones(candles, depth=depth, zone_tol=zone_tol, strong_touches=zone_strong_touches)
    if len(zones) < 2:
        return []

    current_price = candles[-1].close
    below = [z for z in zones if z.price_high <= current_price]
    above = [z for z in zones if z.price_low >= current_price]
    if not below or not above:
        return []

    floor = max(below, key=lambda z: z.price_high)
    ceiling = min(above, key=lambda z: z.price_low)
    return [RangeSignal(floor=floor, ceiling=ceiling)]


# ─────────────────────────────────────────────────────────────────
# 6) Breakout + retest
# ─────────────────────────────────────────────────────────────────

def _constant(value: float):
    """Neckline plate (W/M) exprimée comme fonction d'index — même
    interface que la neckline inclinée (ETE/ETEi) sans dupliquer
    _find_breakout/_find_retest pour les deux cas."""
    return lambda _index: value


def _neckline_price_at(index: int, p1: Pivot, p2: Pivot) -> float:
    """
    Prix de la neckline INCLINÉE (droite p1-p2) interpolé/extrapolé à
    `index`. p1.index == p2.index ne devrait jamais arriver (deux
    pivots distincts alternés) ; gardé par sécurité (droite plate).
    """
    if p2.index == p1.index:
        return p1.price
    slope = (p2.price - p1.price) / (p2.index - p1.index)
    return p1.price + slope * (index - p1.index)


def _find_breakout(candles: list[Candle], start_index: int, neckline_at,
                    bullish: bool) -> int | None:
    """
    Cherche la première bougie après `start_index` dont la clôture
    casse la neckline (au-dessus pour W/ETEi, en dessous pour M/ETE).
    `neckline_at(index)` : niveau de la neckline à cet index — plat
    (W/M, via _constant) ou incliné (ETE/ETEi, via _neckline_price_at).
    Retourne son index, ou None si pas encore cassée.
    """
    for j in range(start_index + 1, len(candles)):
        c = candles[j]
        level = neckline_at(j)
        if bullish and c.close > level:
            return j
        if not bullish and c.close < level:
            return j
    return None


def _find_retest(candles: list[Candle], breakout_index: int, neckline_at,
                  origin_price: float, bullish: bool,
                  retest_window: int, retest_tol: float,
                  invalidation_tol: float) -> tuple[int, int] | None:
    """
    Cherche, dans les `retest_window` bougies suivant le breakout, un
    retour du prix près de la neckline sans invalidation du pattern.

    Invalidation : une clôture qui repasse nettement au-delà du point
    d'origine (A pour W/M, épaule G pour ETE/ETEi) annule le candidat
    — ça signifie que le breakout était un faux départ.

    Retourne (index, time) de la bougie de retest confirmée, ou None.
    """
    limit = min(len(candles), breakout_index + 1 + retest_window)

    for j in range(breakout_index + 1, limit):
        c = candles[j]
        level = neckline_at(j)

        if bullish:
            # invalidation : on retombe sous le point d'origine
            if c.close < origin_price * (1 - invalidation_tol):
                return None
            touched = c.low <= level * (1 + retest_tol)
            held    = c.close >= level * (1 - invalidation_tol)
            if touched and held:
                return j, c.time
        else:
            if c.close > origin_price * (1 + invalidation_tol):
                return None
            touched = c.high >= level * (1 - retest_tol)
            held    = c.close <= level * (1 + invalidation_tol)
            if touched and held:
                return j, c.time

    return None


# ─────────────────────────────────────────────────────────────────
# 7) ETE / ETEi (Épaule-Tête-Épaule et son inverse)
# ─────────────────────────────────────────────────────────────────

def detect_head_and_shoulders(
    candles: list[Candle],
    depth: int = DEFAULT_FRACTAL_DEPTH,
    symmetry_tol: float = DEFAULT_SYMMETRY_TOL,
    retest_window: int = DEFAULT_RETEST_WINDOW,
    retest_tol: float = DEFAULT_RETEST_TOL,
    invalidation_tol: float = DEFAULT_INVALIDATION_TOL,
) -> list[HeadShouldersSignal]:
    """
    ETE (retournement baissier, attendu en tendance haussière) : 5
    pivots alternés haut-bas-haut-bas-haut — épaule G, creux 1, tête,
    creux 2, épaule D. Tête strictement plus haute que les 2 épaules ;
    épaules symétriques (même tolérance que A/C pour W/M, fixé en
    discussion avec l'utilisateur).

    ETEi (retournement haussier, attendu en tendance baissière) :
    miroir exact, bas-haut-bas-haut-bas.

    Neckline INCLINÉE (pas plate comme W/M) reliant creux 1 et creux 2
    (ETE) ou sommet 1 et sommet 2 (ETEi) — la cassure et le retest sont
    jugés contre le prix de la neckline interpolé/extrapolé à chaque
    bougie (_neckline_price_at), pas un niveau fixe. Invalidation
    référencée sur l'épaule G (équivalent du point A pour W/M).
    """
    if len(candles) < depth * 2 + 5:
        return []

    pivots = _clean_alternating(find_pivots(candles, depth))
    signals: list[HeadShouldersSignal] = []

    for i in range(len(pivots) - 4):
        p1, p2, p3, p4, p5 = pivots[i:i + 5]

        # ── ETE : haut(épaule G) - bas(creux1) - haut(tête) - bas(creux2) - haut(épaule D)
        if (p1.type == PivotType.HIGH and p2.type == PivotType.LOW and
                p3.type == PivotType.HIGH and p4.type == PivotType.LOW and
                p5.type == PivotType.HIGH):
            if p1.price == 0:
                continue
            if not (p3.price > p1.price and p3.price > p5.price):
                continue
            symmetry = abs(p5.price - p1.price) / p1.price
            if symmetry > symmetry_tol:
                continue

            def neckline_at(idx, _p2=p2, _p4=p4):
                return _neckline_price_at(idx, _p2, _p4)

            breakout_idx = _find_breakout(candles, p5.index, neckline_at, bullish=False)
            if breakout_idx is None:
                continue

            retest = _find_retest(
                candles, breakout_idx, neckline_at, p1.price, bullish=False,
                retest_window=retest_window, retest_tol=retest_tol,
                invalidation_tol=invalidation_tol,
            )
            if retest is None:
                continue

            retest_idx, retest_time = retest
            signals.append(HeadShouldersSignal(
                pattern_type=PatternType.HEAD_SHOULDERS,
                shoulder1_price=p1.price, head_price=p3.price, shoulder2_price=p5.price,
                neckline_price_1=p2.price, neckline_price_2=p4.price,
                shoulder1_index=p1.index, neckline1_index=p2.index,
                head_index=p3.index, neckline2_index=p4.index, shoulder2_index=p5.index,
                breakout_index=breakout_idx,
                retest_index=retest_idx,
                retest_time=retest_time,
            ))

        # ── ETEi : bas(épaule G) - haut(sommet1) - bas(tête) - haut(sommet2) - bas(épaule D)
        elif (p1.type == PivotType.LOW and p2.type == PivotType.HIGH and
                p3.type == PivotType.LOW and p4.type == PivotType.HIGH and
                p5.type == PivotType.LOW):
            if p1.price == 0:
                continue
            if not (p3.price < p1.price and p3.price < p5.price):
                continue
            symmetry = abs(p5.price - p1.price) / p1.price
            if symmetry > symmetry_tol:
                continue

            def neckline_at(idx, _p2=p2, _p4=p4):
                return _neckline_price_at(idx, _p2, _p4)

            breakout_idx = _find_breakout(candles, p5.index, neckline_at, bullish=True)
            if breakout_idx is None:
                continue

            retest = _find_retest(
                candles, breakout_idx, neckline_at, p1.price, bullish=True,
                retest_window=retest_window, retest_tol=retest_tol,
                invalidation_tol=invalidation_tol,
            )
            if retest is None:
                continue

            retest_idx, retest_time = retest
            signals.append(HeadShouldersSignal(
                pattern_type=PatternType.INV_HEAD_SHOULDERS,
                shoulder1_price=p1.price, head_price=p3.price, shoulder2_price=p5.price,
                neckline_price_1=p2.price, neckline_price_2=p4.price,
                shoulder1_index=p1.index, neckline1_index=p2.index,
                head_index=p3.index, neckline2_index=p4.index, shoulder2_index=p5.index,
                breakout_index=breakout_idx,
                retest_index=retest_idx,
                retest_time=retest_time,
            ))

    return signals


# ─────────────────────────────────────────────────────────────────
# 8) Drapeaux (pole + consolidation étroite + cassure de continuation)
# ─────────────────────────────────────────────────────────────────

def find_flags(
    candles: list[Candle],
    depth: int = DEFAULT_FRACTAL_DEPTH,
    impulse_ratio: float = DEFAULT_IMPULSE_RATIO,
    max_retracement: float = DEFAULT_FLAG_MAX_RETRACEMENT,
    retest_window: int = DEFAULT_RETEST_WINDOW,
    retest_tol: float = DEFAULT_RETEST_TOL,
    invalidation_tol: float = DEFAULT_INVALIDATION_TOL,
) -> list[FlagSignal]:
    """
    Réutilise les jambes de pivots (pas de nouvelle notion de canal ou
    de trendline) : 5 pivots consécutifs p0-p1-p2-p3-p4.

    - p1->p2 = impulsion candidate ("pole") : sa jambe doit être au
      moins `impulse_ratio` fois plus grande que la jambe précédente
      p0->p1 (mesure RELATIVE, pas de seuil absolu — p0 ne sert qu'à
      cette comparaison, il n'appartient pas à la figure retournée).
    - p3, p4 = les 2 pivots de la consolidation ("drapeau") : doivent
      rester du côté opposé au sens du pole (canal baissier après un
      pole haussier = "drapeau baissier", et inversement) sans
      retracer au-delà de `max_retracement` de l'impulsion.
    - Cassure + retest : prix qui revient casser au-delà de p2 (fin du
      pole) dans le MÊME sens que l'impulsion (continuation, pas
      retournement) — réutilise _find_breakout/_find_retest avec une
      neckline plate au niveau p2 (_constant), origine p1 pour le
      test d'invalidation (même logique que l'épaule G pour ETE/ETEi).
    """
    if len(candles) < depth * 2 + 5:
        return []

    pivots = _clean_alternating(find_pivots(candles, depth))
    signals: list[FlagSignal] = []

    for i in range(len(pivots) - 4):
        p0, p1, p2, p3, p4 = pivots[i:i + 5]

        prev_leg = abs(p1.price - p0.price)
        impulse_leg = abs(p2.price - p1.price)
        if prev_leg == 0 or impulse_leg < impulse_ratio * prev_leg:
            continue

        # ── Pole haussier (p1 bas -> p2 haut) : drapeau baissier attendu ──
        if p1.type == PivotType.LOW and p2.type == PivotType.HIGH:
            retracement_floor = p2.price - max_retracement * impulse_leg
            if not (p3.price < p2.price and p3.price >= retracement_floor and p4.price < p2.price):
                continue

            breakout_idx = _find_breakout(candles, p4.index, _constant(p2.price), bullish=True)
            if breakout_idx is None:
                continue

            retest = _find_retest(
                candles, breakout_idx, _constant(p2.price), p1.price, bullish=True,
                retest_window=retest_window, retest_tol=retest_tol,
                invalidation_tol=invalidation_tol,
            )
            if retest is None:
                continue

            retest_idx, retest_time = retest
            signals.append(FlagSignal(
                pattern_type=PatternType.BEAR_FLAG,
                pole_start_price=p1.price, pole_end_price=p2.price,
                flag_price_1=p3.price, flag_price_2=p4.price,
                pole_start_index=p1.index, pole_end_index=p2.index,
                flag1_index=p3.index, flag2_index=p4.index,
                breakout_index=breakout_idx,
                retest_index=retest_idx,
                retest_time=retest_time,
            ))

        # ── Pole baissier (p1 haut -> p2 bas) : drapeau haussier attendu ──
        elif p1.type == PivotType.HIGH and p2.type == PivotType.LOW:
            retracement_ceiling = p2.price + max_retracement * impulse_leg
            if not (p3.price > p2.price and p3.price <= retracement_ceiling and p4.price > p2.price):
                continue

            breakout_idx = _find_breakout(candles, p4.index, _constant(p2.price), bullish=False)
            if breakout_idx is None:
                continue

            retest = _find_retest(
                candles, breakout_idx, _constant(p2.price), p1.price, bullish=False,
                retest_window=retest_window, retest_tol=retest_tol,
                invalidation_tol=invalidation_tol,
            )
            if retest is None:
                continue

            retest_idx, retest_time = retest
            signals.append(FlagSignal(
                pattern_type=PatternType.BULL_FLAG,
                pole_start_price=p1.price, pole_end_price=p2.price,
                flag_price_1=p3.price, flag_price_2=p4.price,
                pole_start_index=p1.index, pole_end_index=p2.index,
                flag1_index=p3.index, flag2_index=p4.index,
                breakout_index=breakout_idx,
                retest_index=retest_idx,
                retest_time=retest_time,
            ))

    return signals


# ─────────────────────────────────────────────────────────────────
# 9) Détection complète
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

            breakout_idx = _find_breakout(candles, p_c.index, _constant(p_b.price), bullish=True)
            if breakout_idx is None:
                continue

            retest = _find_retest(
                candles, breakout_idx, _constant(p_b.price), p_a.price, bullish=True,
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

            breakout_idx = _find_breakout(candles, p_c.index, _constant(p_b.price), bullish=False)
            if breakout_idx is None:
                continue

            retest = _find_retest(
                candles, breakout_idx, _constant(p_b.price), p_a.price, bullish=False,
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


# ─────────────────────────────────────────────────────────────────
# 10) Setups (catalogue de figures conditionné par la tendance)
# ─────────────────────────────────────────────────────────────────

def scan_setups(
    candles: list[Candle],
    depth: int = DEFAULT_FRACTAL_DEPTH,
    symmetry_tol: float = DEFAULT_SYMMETRY_TOL,
    retest_window: int = DEFAULT_RETEST_WINDOW,
    retest_tol: float = DEFAULT_RETEST_TOL,
    invalidation_tol: float = DEFAULT_INVALIDATION_TOL,
    trend_min_pivots: int = DEFAULT_TREND_PIVOT_COUNT,
    zone_tol: float = DEFAULT_ZONE_TOL,
    zone_strong_touches: int = DEFAULT_ZONE_STRONG_TOUCHES,
    impulse_ratio: float = DEFAULT_IMPULSE_RATIO,
    max_retracement: float = DEFAULT_FLAG_MAX_RETRACEMENT,
) -> list[Setup]:
    """
    Compose TOUS les détecteurs ci-dessus selon la méthode discutée
    avec l'utilisateur : tendance → figure conditionnée → confluence.

    - RANGE : aucun setup — la méthode ne définit ces figures que dans
      un contexte de tendance établi (comme evaluate_confluence).
    - UP : M / ETE = alerte de retournement (contre-tendance, à
      surveiller) ; drapeau baissier / range = confirmation de
      continuation.
    - DOWN : symétrique — W / ETEi = alerte de retournement ; drapeau
      haussier / range = confirmation de continuation.

    Confluence (décidé en discussion) : TAG informatif, jamais un
    filtre — un signal sans confluence remonte quand même (CONFIRME si
    le niveau clé de la figure tombe dans une zone S/R, SIMPLE sinon).
    Niveau clé vérifié : point C pour W/M (le sommet/creux qui vient
    de se former, pas la neckline — qui pour M est un CREUX, donc pas
    un niveau de résistance pertinent), tête pour ETE/ETEi, fin de
    pole pour un drapeau. Non applicable pour une range (déjà
    encadrée par 2 zones par construction).
    """
    trend_state = detect_trend(candles, depth=depth, min_pivots=trend_min_pivots)
    if trend_state.trend == Trend.RANGE:
        return []

    zones = find_zones(candles, depth=depth, zone_tol=zone_tol, strong_touches=zone_strong_touches)

    def confluence_for(price: float) -> ConfluenceTag:
        for z in zones:
            if z.price_low <= price <= z.price_high:
                return ConfluenceTag.CONFIRME
        return ConfluenceTag.SIMPLE

    patterns = detect_patterns(
        candles, depth=depth, symmetry_tol=symmetry_tol, retest_window=retest_window,
        retest_tol=retest_tol, invalidation_tol=invalidation_tol,
    )
    hs_patterns = detect_head_and_shoulders(
        candles, depth=depth, symmetry_tol=symmetry_tol, retest_window=retest_window,
        retest_tol=retest_tol, invalidation_tol=invalidation_tol,
    )
    flags = find_flags(
        candles, depth=depth, impulse_ratio=impulse_ratio, max_retracement=max_retracement,
        retest_window=retest_window, retest_tol=retest_tol, invalidation_tol=invalidation_tol,
    )
    ranges = find_ranges(candles, depth=depth, zone_tol=zone_tol, zone_strong_touches=zone_strong_touches)

    reversal_pattern = PatternType.M_TOP if trend_state.trend == Trend.UP else PatternType.W_BOTTOM
    reversal_label = "M" if trend_state.trend == Trend.UP else "W"
    reversal_hs = PatternType.HEAD_SHOULDERS if trend_state.trend == Trend.UP else PatternType.INV_HEAD_SHOULDERS
    reversal_hs_label = "ETE" if trend_state.trend == Trend.UP else "ETEi"
    continuation_flag = PatternType.BEAR_FLAG if trend_state.trend == Trend.UP else PatternType.BULL_FLAG
    continuation_flag_label = "DRAPEAU_BAISSIER" if trend_state.trend == Trend.UP else "DRAPEAU_HAUSSIER"

    setups: list[Setup] = []

    for sig in patterns:
        if sig.pattern_type != reversal_pattern:
            continue
        key = sig.point_c_price
        setups.append(Setup(SetupKind.REVERSAL_WARNING, trend_state.trend, reversal_label,
                             confluence_for(key), key, sig))

    for sig in hs_patterns:
        if sig.pattern_type != reversal_hs:
            continue
        key = sig.head_price
        setups.append(Setup(SetupKind.REVERSAL_WARNING, trend_state.trend, reversal_hs_label,
                             confluence_for(key), key, sig))

    for sig in flags:
        if sig.pattern_type != continuation_flag:
            continue
        key = sig.pole_end_price
        setups.append(Setup(SetupKind.CONTINUATION_CONFIRMATION, trend_state.trend,
                             continuation_flag_label, confluence_for(key), key, sig))

    for sig in ranges:
        setups.append(Setup(SetupKind.CONTINUATION_CONFIRMATION, trend_state.trend,
                             "RANGE", ConfluenceTag.NA, None, sig))

    return setups

