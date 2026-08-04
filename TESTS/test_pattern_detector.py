"""
tests/test_pattern_detector.py

Phase 3 — Tests unitaires du détecteur de figures W/M
(core/pattern_detector.py, module pur : aucun MT5 requis).

Lancer depuis la racine du projet :
    python -m pytest tests/ -v

Principe : on construit des séries de bougies SYNTHÉTIQUES dont on
connaît exactement la géométrie (bougies "dégénérées" : open = high =
low = close = prix). Le détecteur travaillant sur les extrêmes et les
clôtures, cela permet de contrôler précisément pivots, breakouts,
retests et invalidations, et de vérifier chaque champ du signal émis.

Rappel des paramètres par défaut testés :
    depth=3, symmetry_tol=0.15%, retest_window=20,
    retest_tol=0.10%, invalidation_tol=0.15%.
"""

import pytest

from core.pattern_detector import (
    Candle, Pivot, PivotType, PatternType, Trend, ZoneStrength, ZoneRole,
    find_pivots, _clean_alternating, detect_patterns, detect_trend, find_zones,
    evaluate_confluence, detect_head_and_shoulders, find_ranges, find_flags,
    scan_setups, SetupKind, ConfluenceTag,
)


# ─────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────

def mk(prices: list[float], start_time: int = 1_700_000_000,
       step_s: int = 3600) -> list[Candle]:
    """Bougies dégénérées (O=H=L=C=prix) espacées d'une heure."""
    return [
        Candle(time=start_time + i * step_s, open=p, high=p, low=p, close=p)
        for i, p in enumerate(prices)
    ]


# Chemin de prix formant un W parfait autour de 100 (depth=3) :
#   A = 100.00 (idx 5), B/neckline = 100.50 (idx 8), C = 100.05 (idx 12,
#   symétrie 0.05% < 0.15%), breakout clôture 100.55 (idx 16),
#   retest 100.60 (idx 18 : low <= neckline*1.001 = 100.6005, tenu).
W_PATH = [
    101.2, 101.0, 100.8, 100.5, 100.2,
    100.0,                    # idx 5  → point A
    100.2, 100.35,
    100.5,                    # idx 8  → point B (neckline)
    100.4, 100.3, 100.1,
    100.05,                   # idx 12 → point C
    100.2, 100.3, 100.45,
    100.55,                   # idx 16 → breakout (close > 100.5)
    100.7,
    100.6,                    # idx 18 → retest (100.6 <= 100.6005) et tenu
    100.52,
]

# Miroir exact autour de 100.25 : p -> 200.5 - p  → M parfait.
M_PATH = [round(200.5 - p, 6) for p in W_PATH]


# ─────────────────────────────────────────────────────────────────
# 1) Pivots
# ─────────────────────────────────────────────────────────────────

def test_find_pivots_w_path():
    pivots = find_pivots(mk(W_PATH), depth=3)
    kinds = [(p.index, p.type) for p in pivots]
    assert (5, PivotType.LOW) in kinds
    assert (8, PivotType.HIGH) in kinds
    assert (12, PivotType.LOW) in kinds


def test_find_pivots_flat_series_none():
    assert find_pivots(mk([100.0] * 30), depth=3) == []


def test_clean_alternating_keeps_most_extreme():
    # Deux LOW consécutifs → seul le plus bas survit ; alternance stricte.
    raw = [
        Pivot(0, 0, 100.0, PivotType.LOW),
        Pivot(1, 1, 99.5, PivotType.LOW),    # plus bas → remplace
        Pivot(2, 2, 101.0, PivotType.HIGH),
        Pivot(3, 3, 100.8, PivotType.HIGH),  # moins haut → ignoré
        Pivot(4, 4, 99.9, PivotType.LOW),
    ]
    cleaned = _clean_alternating(raw)
    assert [(p.price, p.type) for p in cleaned] == [
        (99.5, PivotType.LOW), (101.0, PivotType.HIGH), (99.9, PivotType.LOW),
    ]
    types = [p.type for p in cleaned]
    assert all(a != b for a, b in zip(types, types[1:]))  # alternance


# ─────────────────────────────────────────────────────────────────
# 2) Signal W complet (breakout + retest)
# ─────────────────────────────────────────────────────────────────

def test_w_pattern_full_signal():
    signals = detect_patterns(mk(W_PATH))
    assert len(signals) == 1
    s = signals[0]
    assert s.pattern_type == PatternType.W_BOTTOM
    assert s.neckline_price == pytest.approx(100.5)
    assert s.point_a_price == pytest.approx(100.0)
    assert s.point_c_price == pytest.approx(100.05)
    assert (s.a_index, s.b_index, s.c_index) == (5, 8, 12)
    assert s.breakout_index == 16          # première clôture > neckline
    assert s.retest_index == 18            # premier retour <= neckline*(1+tol)
    assert s.retest_time == mk(W_PATH)[18].time


def test_m_pattern_mirror_signal():
    signals = detect_patterns(mk(M_PATH))
    assert len(signals) == 1
    s = signals[0]
    assert s.pattern_type == PatternType.M_TOP
    assert s.neckline_price == pytest.approx(200.5 - 100.5)   # 100.0
    assert (s.a_index, s.b_index, s.c_index) == (5, 8, 12)
    assert s.breakout_index == 16 and s.retest_index == 18


# ─────────────────────────────────────────────────────────────────
# 3) Cas de rejet — chacun ne doit produire AUCUN signal
# ─────────────────────────────────────────────────────────────────

def test_reject_asymmetric_w():
    # C = 100.35 → écart A/C de 0.35% > tolérance 0.15%
    path = list(W_PATH)
    path[12] = 100.35
    path[11] = 100.45   # garde C en pivot bas local strict
    path[13] = 100.35 + 0.05
    assert detect_patterns(mk(path)) == []


def test_reject_no_breakout():
    # Le prix ne clôture jamais au-dessus de la neckline après C.
    path = W_PATH[:13] + [100.2, 100.3, 100.4, 100.45, 100.4, 100.3, 100.2]
    assert detect_patterns(mk(path)) == []


def test_reject_breakout_without_retest():
    # Breakout puis fuite haussière : jamais de retour près de la neckline.
    path = W_PATH[:17] + [101.5, 102.0, 102.5, 103.0, 103.5]
    assert detect_patterns(mk(path)) == []


def test_reject_false_breakout_invalidation():
    # Breakout puis effondrement SOUS le point A*(1-0.15%) → invalidé,
    # même si le prix retouche la neckline ensuite.
    path = W_PATH[:17] + [99.80, 100.5, 100.6]   # 99.80 < 100*0.9985
    assert detect_patterns(mk(path)) == []


def test_reject_retest_outside_window():
    # Retest hors fenêtre : avec retest_window=3, le retour à la
    # neckline arrive à la 5e bougie post-breakout → aucun signal.
    path = W_PATH[:17] + [101.0, 101.2, 101.1, 101.0, 100.55]
    assert detect_patterns(mk(path), retest_window=3) == []
    # Contrôle : la même série avec la fenêtre par défaut (20) signale.
    assert len(detect_patterns(mk(path))) == 1


def test_too_few_candles():
    assert detect_patterns(mk(W_PATH[:8])) == []   # < depth*2+3


def test_flat_series_no_signal():
    assert detect_patterns(mk([100.0] * 60)) == []


# ─────────────────────────────────────────────────────────────────
# 4) Robustesse paramètres
# ─────────────────────────────────────────────────────────────────

def test_symmetry_tolerance_boundary():
    """
    Autour de la tolérance de symétrie (0.15%) : juste EN DESSOUS
    (0.14%) → accepté ; juste AU-DESSUS (0.16%) → rejeté.

    Note (constat de test) : la frontière EXACTE est indécidable en
    flottant — (100.15-100.0)/100.0 vaut 0.0015000000000000568, donc
    un écart "pile" à 0.15% est rejeté par artefact de représentation.
    Sans conséquence pratique (± 1 ULP), mais documenté ici.
    """
    def with_c(c_price: float) -> list[float]:
        path = list(W_PATH)
        path[12] = c_price
        path[11] = c_price + 0.10   # C reste un pivot bas local strict
        path[13] = c_price + 0.10
        return path

    inside = detect_patterns(mk(with_c(100.14)))    # 0.14% < tol
    assert len(inside) == 1
    assert inside[0].point_c_price == pytest.approx(100.14)

    outside = detect_patterns(mk(with_c(100.16)))   # 0.16% > tol
    assert outside == []


def test_signal_is_deterministic():
    # Deux appels identiques → résultats identiques (aucun état caché).
    a = detect_patterns(mk(W_PATH))
    b = detect_patterns(mk(W_PATH))
    assert a == b


# ─────────────────────────────────────────────────────────────────
# 5) Tendance (detect_trend) — règle fixée en discussion :
#    seule la transition la PLUS RÉCENTE de chaque côté (dernier
#    pivot vs précédent) détermine le verdict. Un accroc sur une
#    transition plus ancienne est toléré s'il est déjà rattrapé par
#    la plus récente ; si la plus récente casse elle-même, aucune
#    tolérance.
# ─────────────────────────────────────────────────────────────────

def zigzag(points: list[float], leg_len: int = 4) -> list[float]:
    """
    Rampe linéaire strictement monotone entre chaque point de la
    liste (un "leg_len" pas par segment) — permet de construire des
    séries de prix avec une structure de pivots connue à l'avance
    (depth=3 par défaut, donc leg_len=4 laisse toujours assez de
    bougies strictement monotones de chaque côté d'un pivot).

    points[0] sert uniquement d'ancre de pente pour amorcer la
    première rampe : à l'index 0 de la série résultante, il n'est
    jamais évalué comme pivot (find_pivots a besoin de `depth`
    bougies avant lui). Le premier VRAI pivot testé est points[1].
    """
    prices = [points[0]]
    for a, b in zip(points, points[1:]):
        step = (b - a) / leg_len
        for k in range(1, leg_len + 1):
            prices.append(round(a + step * k, 6))
    return prices


# Pivots réels attendus (chronologiques) : L, H, L, H, L, H — le dernier
# point de chaque liste `points` est un simple prolongement pour laisser
# de la place au dernier pivot (depth=3 bougies après lui).

# Hausse propre : hauts 105→108→111, bas 100→102→104 (les deux montent).
UP_TREND_POINTS = [103, 100, 105, 102, 108, 104, 111, 107]

# Baisse propre : miroir exact (200 - prix) → hauts 100→98→96, bas 95→92→89.
DOWN_TREND_POINTS = [round(200 - p, 6) for p in UP_TREND_POINTS]

# Accroc toléré côté hauts : hauts 110→104→108 (la transition D'AVANT
# casse : 110→104 ; la plus RÉCENTE tient : 104→108). Bas 101→103
# montent aussi → tendance globale doit rester UP malgré l'accroc.
HICCUP_TOLERATED_POINTS = [105, 100, 110, 101, 104, 103, 108, 105]

# Cassure sur la transition la PLUS RÉCENTE côté hauts : 103→108→105
# (108→105 casse). Bas propres 100→102→104 (montent). Aucune tendance
# ne doit être confirmée (ni UP : high_up faux : ni DOWN : low_down faux).
LATEST_BREAK_POINTS = [100, 100, 103, 102, 108, 104, 105, 101]

# Côtés contradictoires : hauts montent (100→103→108), bas descendent
# (110→105→101) → structure mixte, aucune tendance ne peut être retenue.
MIXED_SIDES_POINTS = [115, 110, 100, 105, 103, 101, 108, 104]


def test_trend_clean_uptrend():
    state = detect_trend(mk(zigzag(UP_TREND_POINTS)))
    assert state.trend == Trend.UP
    assert state.last_high.price == pytest.approx(111)
    assert state.prev_high.price == pytest.approx(108)
    assert state.last_low.price == pytest.approx(104)
    assert state.prev_low.price == pytest.approx(102)


def test_trend_clean_downtrend():
    state = detect_trend(mk(zigzag(DOWN_TREND_POINTS)))
    assert state.trend == Trend.DOWN
    assert state.last_high.price == pytest.approx(96)
    assert state.prev_high.price == pytest.approx(98)
    assert state.last_low.price == pytest.approx(89)
    assert state.prev_low.price == pytest.approx(92)


def test_trend_tolerates_older_hiccup_if_reconfirmed():
    # 110 → 104 casse la transition D'AVANT, mais 104 → 108 (la plus
    # récente) tient → accroc toléré, tendance globale UP.
    state = detect_trend(mk(zigzag(HICCUP_TOLERATED_POINTS)))
    assert state.trend == Trend.UP


def test_trend_range_when_latest_transition_breaks():
    # 108 → 105 : la transition la plus récente casse elle-même →
    # aucune tolérance, même si tout ce qui précède était haussier.
    state = detect_trend(mk(zigzag(LATEST_BREAK_POINTS)))
    assert state.trend == Trend.RANGE


def test_trend_range_on_mixed_sides():
    # Hauts haussiers, bas baissiers en même temps → structure mixte.
    state = detect_trend(mk(zigzag(MIXED_SIDES_POINTS)))
    assert state.trend == Trend.RANGE


def test_trend_range_when_not_enough_pivots():
    state = detect_trend(mk([100.0] * 30))   # série plate → 0 pivot
    assert state.trend == Trend.RANGE
    assert state.last_high is None
    assert state.prev_low is None


# ─────────────────────────────────────────────────────────────────
# 6) Zones de support/résistance (find_zones) — règle fixée en
#    discussion : cluster de pivots (H et L confondus) par proximité
#    de prix (tolérance 0.20% vs moyenne courante du cluster),
#    2 touches = WEAK, 3+ touches = STRONG, singletons exclus.
# ─────────────────────────────────────────────────────────────────

# 3 hauts proches (110.00, 110.10, 110.20 — écarts ~0.09%/0.14% < 0.20%,
# fusionnent en une seule zone STRONG) séparés par des bas isolés très
# éloignés (90, 80 — jamais assez proches l'un de l'autre ni du cluster
# des hauts pour former une zone : singletons exclus).
STRONG_ZONE_POINTS = [105, 110.00, 90.00, 110.10, 80.00, 110.20, 105]

# 2 hauts proches (95.00, 95.10 — écart ~0.105% < 0.20%, zone WEAK)
# séparés par un bas isolé (70.00, singleton exclu).
WEAK_ZONE_POINTS = [90, 95.00, 70.00, 95.10, 90]


def test_zones_strong_cluster_merges_and_excludes_singletons():
    zones = find_zones(mk(zigzag(STRONG_ZONE_POINTS)))
    assert len(zones) == 1
    z = zones[0]
    assert z.strength == ZoneStrength.STRONG
    assert z.touches == 3
    assert z.price_low == pytest.approx(110.00)
    assert z.price_high == pytest.approx(110.20)
    assert z.level == pytest.approx(110.10)
    assert z.pivot_indices == [4, 12, 20]   # ordre chronologique, pas par prix


def test_zones_weak_cluster_two_touches():
    zones = find_zones(mk(zigzag(WEAK_ZONE_POINTS)))
    assert len(zones) == 1
    z = zones[0]
    assert z.strength == ZoneStrength.WEAK
    assert z.touches == 2
    assert z.level == pytest.approx(95.05)


def test_zones_no_pivots_returns_empty():
    assert find_zones(mk([100.0] * 30)) == []   # série plate → 0 pivot


def test_zones_tolerance_boundary():
    # Deux hauts isolés à 0.15% d'écart (< tol 0.20%) → fusionnent.
    # À 0.30% d'écart (> tol) → restent 2 singletons, aucune zone.
    # (Frontière EXACTE à 0.20% non testée ici : indécidable en
    # flottant, cf. test_symmetry_tolerance_boundary plus haut.)
    def two_highs(gap_pct: float) -> list[float]:
        h2 = round(100.0 * (1 + gap_pct), 6)
        return [95, 100.0, 70.0, h2, 95]

    inside = find_zones(mk(zigzag(two_highs(0.0015))))
    assert len(inside) == 1
    assert inside[0].touches == 2

    outside = find_zones(mk(zigzag(two_highs(0.0030))))
    assert outside == []


def test_zones_are_deterministic():
    a = find_zones(mk(zigzag(STRONG_ZONE_POINTS)))
    b = find_zones(mk(zigzag(STRONG_ZONE_POINTS)))
    assert a == b


# ─────────────────────────────────────────────────────────────────
# 7) Confluence zone/tendance (evaluate_confluence) — règle fixée en
#    discussion : le rôle d'une zone dépend de sa position par
#    rapport au prix courant (dernière clôture) ET de la tendance.
#    UP → zone qualifiante la plus proche à/sous le prix (support).
#    DOWN → symétrique au-dessus (résistance). RANGE → pas de rôle.
#    WEAK et STRONG comptent toutes les deux ; en cas de plusieurs
#    zones qualifiantes, la plus PROCHE du prix gagne (pas la plus
#    forte).
# ─────────────────────────────────────────────────────────────────

# Tendance haussière avec une zone WEAK (114.90-115.00) formée par les
# 2 derniers pivots bas eux-mêmes (donc aussi ceux qui confirment la
# tendance) — les deux notions ne sont pas indépendantes en pratique.
UP_CONFLUENCE_POINTS = [80, 90.00, 120.00, 95.00, 125.00, 114.90, 130.00, 115.00, 118.00]
DOWN_CONFLUENCE_POINTS = [round(200 - p, 6) for p in UP_CONFLUENCE_POINTS]


def test_confluence_range_trend_has_no_relevant_zone():
    # Réutilise la série "côtés contradictoires" du bloc tendance :
    # RANGE confirmé → aucune notion de support/résistance n'a de sens.
    state = evaluate_confluence(mk(zigzag(MIXED_SIDES_POINTS)))
    assert state.trend == Trend.RANGE
    assert state.relevant_zone is None
    assert state.role is None
    assert state.in_confluence is False


def test_confluence_uptrend_support_not_at():
    # Prix courant (118) au-dessus de la zone (114.90-115.00) :
    # celle-ci reste la zone de support pertinente, mais pas encore
    # touchée → in_confluence False.
    state = evaluate_confluence(mk(zigzag(UP_CONFLUENCE_POINTS)))
    assert state.trend == Trend.UP
    assert state.role == ZoneRole.SUPPORT
    assert state.in_confluence is False
    assert state.relevant_zone.price_low == pytest.approx(114.90)
    assert state.relevant_zone.price_high == pytest.approx(115.00)


def test_confluence_uptrend_at_support():
    # Même structure, mais le prix revient EXACTEMENT dans la zone
    # (retest) → role AT, in_confluence True.
    base = zigzag(UP_CONFLUENCE_POINTS)
    # Tronqué juste après le pivot bas à 115.00, puis 3 bougies de
    # confirmation (nécessaires pour que ce pivot soit détecté : il
    # lui faut `depth` bougies suivantes strictement plus hautes),
    # puis retour dans la zone pour la clôture courante.
    prices = base[:29] + [115.01, 115.02, 115.03, 114.95]
    state = evaluate_confluence(mk(prices))
    assert state.trend == Trend.UP
    assert state.role == ZoneRole.AT
    assert state.in_confluence is True
    assert state.relevant_zone.price_low == pytest.approx(114.90)


def test_confluence_downtrend_resistance_not_at():
    # Miroir exact (200 - prix) du cas support : DOWN confirmé, zone
    # de résistance pertinente au-dessus, pas encore touchée.
    state = evaluate_confluence(mk(zigzag(DOWN_CONFLUENCE_POINTS)))
    assert state.trend == Trend.DOWN
    assert state.role == ZoneRole.RESISTANCE
    assert state.in_confluence is False


def test_confluence_downtrend_at_resistance():
    down_base = zigzag(DOWN_CONFLUENCE_POINTS)
    at_tail = [round(200 - x, 6) for x in [115.01, 115.02, 115.03, 114.95]]
    prices = down_base[:29] + at_tail
    state = evaluate_confluence(mk(prices))
    assert state.trend == Trend.DOWN
    assert state.role == ZoneRole.AT
    assert state.in_confluence is True


def test_confluence_no_qualifying_zone_returns_none():
    # Tendance haussière confirmée, une zone WEAK existe (~130.05)
    # mais entièrement AU-DESSUS du prix courant (120) → ne qualifie
    # pas comme support → aucune zone pertinente.
    points = [110, 90.00, 120.00, 95.00, 130.00, 100.00, 130.10, 120.00]
    state = evaluate_confluence(mk(zigzag(points)))
    assert state.trend == Trend.UP
    assert state.relevant_zone is None
    assert state.role is None
    assert state.in_confluence is False


def test_confluence_picks_nearest_zone_not_strongest():
    # Deux zones qualifient comme support : une STRONG loin (~100.10,
    # 3 touches) et une WEAK proche (~120.05, 2 touches). La plus
    # PROCHE du prix courant (135) doit être retenue, pas la plus forte.
    points = [
        110, 100.00, 200.00, 100.10, 205.00, 100.20, 210.00,
        120.00, 215.00, 120.10, 220.00, 135.00,
    ]
    state = evaluate_confluence(mk(zigzag(points)))
    assert state.trend == Trend.UP
    assert state.relevant_zone.strength == ZoneStrength.WEAK
    assert state.relevant_zone.level == pytest.approx(120.05)


# ─────────────────────────────────────────────────────────────────
# 8) ETE / ETEi (detect_head_and_shoulders) — règles fixées en
#    discussion : neckline INCLINÉE (droite creux1-creux2, pas un
#    niveau plat), même tolérance de symétrie que W/M pour les
#    épaules, tête strictement plus haute (ETE) / plus basse (ETEi)
#    que les 2 épaules.
# ─────────────────────────────────────────────────────────────────

# Épaule G=100.0 (idx4) - creux1=95.0 (idx8) - tête=105.0 (idx12) -
# creux2=95.1 (idx16, léger écart avec creux1 → neckline inclinée,
# pente 0.0125/bougie) - épaule D=100.05 (idx20, écart 0.05% < 0.15%
# avec épaule G → symétrique).
ETE_HEAD_POINTS = [90, 100.0, 95.0, 105.0, 95.1, 100.05]
# Queue manuelle : casse sous la neckline inclinée (breakout attendu
# idx23, cf. vérification numérique), puis retest confirmé idx27.
ETE_BREAKOUT_RETEST_TAIL = [98.0, 96.0, 94.5, 94.0, 94.5, 95.0, 95.3]

ETEI_HEAD_POINTS = [round(200 - p, 6) for p in ETE_HEAD_POINTS]
ETEI_BREAKOUT_RETEST_TAIL = [round(200 - p, 6) for p in ETE_BREAKOUT_RETEST_TAIL]


def test_ete_full_signal():
    candles = mk(zigzag(ETE_HEAD_POINTS) + ETE_BREAKOUT_RETEST_TAIL)
    signals = detect_head_and_shoulders(candles)
    assert len(signals) == 1
    s = signals[0]
    assert s.pattern_type == PatternType.HEAD_SHOULDERS
    assert s.shoulder1_price == pytest.approx(100.0)
    assert s.head_price == pytest.approx(105.0)
    assert s.shoulder2_price == pytest.approx(100.05)
    assert s.neckline_price_1 == pytest.approx(95.0)
    assert s.neckline_price_2 == pytest.approx(95.1)
    assert (s.shoulder1_index, s.neckline1_index, s.head_index,
            s.neckline2_index, s.shoulder2_index) == (4, 8, 12, 16, 20)
    assert s.breakout_index == 23
    assert s.retest_index == 27


def test_etei_mirror_signal():
    candles = mk(zigzag(ETEI_HEAD_POINTS) + ETEI_BREAKOUT_RETEST_TAIL)
    signals = detect_head_and_shoulders(candles)
    assert len(signals) == 1
    s = signals[0]
    assert s.pattern_type == PatternType.INV_HEAD_SHOULDERS
    assert s.shoulder1_price == pytest.approx(100.0)
    assert s.head_price == pytest.approx(95.0)
    assert s.shoulder2_price == pytest.approx(99.95)
    assert s.breakout_index == 23
    assert s.retest_index == 27


def test_ete_reject_asymmetric_shoulders():
    # Épaule D à 102.0 vs épaule G à 100.0 → écart 2% >> 0.15%.
    points = [90, 100.0, 95.0, 105.0, 95.1, 102.0]
    tail = [99.0, 97.0, 94.5, 94.0, 94.5, 95.0, 95.3]
    assert detect_head_and_shoulders(mk(zigzag(points) + tail)) == []


def test_ete_reject_head_not_highest():
    # Tête à 99.0, plus basse que l'épaule G (100.0) → pas une vraie tête.
    points = [90, 100.0, 95.0, 99.0, 95.1, 100.05]
    assert detect_head_and_shoulders(mk(zigzag(points) + ETE_BREAKOUT_RETEST_TAIL)) == []


def test_ete_reject_no_breakout():
    # Le prix ne casse jamais sous la neckline après l'épaule D.
    tail = [101.0, 102.0, 103.0, 104.0, 105.0, 106.0, 107.0]
    assert detect_head_and_shoulders(mk(zigzag(ETE_HEAD_POINTS) + tail)) == []


def test_ete_is_deterministic():
    candles = mk(zigzag(ETE_HEAD_POINTS) + ETE_BREAKOUT_RETEST_TAIL)
    a = detect_head_and_shoulders(candles)
    b = detect_head_and_shoulders(candles)
    assert a == b


# ─────────────────────────────────────────────────────────────────
# 9) Range (find_ranges) — règle fixée en discussion : fonction pure,
#    AGNOSTIQUE à la tendance, reporte le canal immédiat (zone la
#    plus proche en dessous / au-dessus du prix courant) dès que les
#    deux existent. Une zone où le prix est actuellement DEDANS ne
#    compte ni comme plancher ni comme plafond.
# ─────────────────────────────────────────────────────────────────

# Zone plancher STRONG (~100.10, 3 touches) et zone plafond WEAK
# (~130.05, 2 touches), séparées par des hauts isolés très éloignés.
# Clôture finale à 115 : entre les deux → range attendue.
RANGE_TWO_ZONES_POINTS = [105, 100.00, 140.00, 100.10, 130.00, 100.20, 130.10, 115.00]


def test_range_found_between_two_zones():
    ranges = find_ranges(mk(zigzag(RANGE_TWO_ZONES_POINTS)))
    assert len(ranges) == 1
    r = ranges[0]
    assert r.floor.strength == ZoneStrength.STRONG
    assert r.floor.level == pytest.approx(100.10, abs=1e-6)
    assert r.ceiling.strength == ZoneStrength.WEAK
    assert r.ceiling.level == pytest.approx(130.05)


def test_range_none_with_single_zone():
    # Une seule zone existe (cf. bloc find_zones) → pas de range possible.
    assert find_ranges(mk(zigzag(STRONG_ZONE_POINTS))) == []


def test_range_none_when_price_inside_a_zone():
    # Les 2 zones existent, mais le prix courant revient DANS la zone
    # plancher (straddling) plutôt qu'entre les deux → exclue des deux
    # côtés, aucun plancher disponible → pas de range.
    base = zigzag(RANGE_TWO_ZONES_POINTS)
    prices = base + [110.0, 105.0, 100.15]
    assert find_ranges(mk(prices)) == []


def test_range_none_with_no_zones():
    assert find_ranges(mk([100.0] * 30)) == []   # série plate → 0 pivot, 0 zone


def test_range_is_deterministic():
    candles = mk(zigzag(RANGE_TWO_ZONES_POINTS))
    a = find_ranges(candles)
    b = find_ranges(candles)
    assert a == b


# ─────────────────────────────────────────────────────────────────
# 10) Drapeaux (find_flags) — règles fixées en discussion : jambe
#     d'impulsion >= 2x la jambe précédente (mesure relative), les
#     2 pivots du drapeau restent du côté opposé au pole sans
#     retracer au-delà de 50% de l'impulsion, cassure de CONTINUATION
#     (même sens que le pole) + retest, comme W/M et ETE/ETEi.
# ─────────────────────────────────────────────────────────────────

# p0=100.0(H) - p1=98.0(L) - p2=110.0(H, pole haussier, jambe=12.0
# contre 2.0 pour p0->p1, ratio 6x) - p3=106.0(L, retrace 33% < 50%)
# - p4=108.0(H, reste sous le pole). Queue : casse au-dessus de 110,
# puis retest confirmé.
FLAG_POLE_POINTS = [95, 100.0, 98.0, 110.0, 106.0, 108.0]
FLAG_BREAKOUT_RETEST_TAIL = [107.0, 106.0, 105.5, 111.0, 112.0, 110.5, 110.05, 110.3]

BULL_FLAG_POLE_POINTS = [round(200 - p, 6) for p in FLAG_POLE_POINTS]
BULL_FLAG_BREAKOUT_RETEST_TAIL = [round(200 - p, 6) for p in FLAG_BREAKOUT_RETEST_TAIL]


def test_bear_flag_full_signal():
    candles = mk(zigzag(FLAG_POLE_POINTS) + FLAG_BREAKOUT_RETEST_TAIL)
    signals = find_flags(candles)
    assert len(signals) == 1
    s = signals[0]
    assert s.pattern_type == PatternType.BEAR_FLAG
    assert s.pole_start_price == pytest.approx(98.0)
    assert s.pole_end_price == pytest.approx(110.0)
    assert s.flag_price_1 == pytest.approx(106.0)
    assert s.flag_price_2 == pytest.approx(108.0)
    assert (s.pole_start_index, s.pole_end_index, s.flag1_index, s.flag2_index) == (8, 12, 16, 20)
    assert s.breakout_index == 24
    assert s.retest_index == 27


def test_bull_flag_mirror_signal():
    candles = mk(zigzag(BULL_FLAG_POLE_POINTS) + BULL_FLAG_BREAKOUT_RETEST_TAIL)
    signals = find_flags(candles)
    assert len(signals) == 1
    s = signals[0]
    assert s.pattern_type == PatternType.BULL_FLAG
    assert s.pole_start_price == pytest.approx(102.0)
    assert s.pole_end_price == pytest.approx(90.0)
    assert s.breakout_index == 24
    assert s.retest_index == 27


def test_flag_reject_impulse_too_small():
    # Impulsion 3.5 vs jambe précédente 2.0 → ratio 1.75x < 2x requis.
    points = [95, 100.0, 98.0, 101.5, 100.5, 101.2]
    tail = [100.8, 100.5, 100.3, 101.8, 102.0, 101.6, 101.51, 101.7]
    assert find_flags(mk(zigzag(points) + tail)) == []


def test_flag_reject_retracement_too_deep():
    # p3=103.0 → retrace (110-103)/12 = 58% > 50% toléré.
    points = [95, 100.0, 98.0, 110.0, 103.0, 108.0]
    assert find_flags(mk(zigzag(points) + FLAG_BREAKOUT_RETEST_TAIL)) == []


def test_flag_reject_no_continuation_breakout():
    # Le prix ne revient jamais casser au-dessus du pole (110).
    tail = [107.0, 106.0, 105.5, 105.0, 104.5, 104.0, 103.5, 103.0]
    assert find_flags(mk(zigzag(FLAG_POLE_POINTS) + tail)) == []


def test_flag_is_deterministic():
    candles = mk(zigzag(FLAG_POLE_POINTS) + FLAG_BREAKOUT_RETEST_TAIL)
    a = find_flags(candles)
    b = find_flags(candles)
    assert a == b


# ─────────────────────────────────────────────────────────────────
# 11) Setups (scan_setups) — règles fixées en discussion : catalogue
#     de figures conditionné par la tendance (M/ETE en UP, W/ETEi en
#     DOWN = alerte de retournement ; drapeau+range alignés avec la
#     tendance = confirmation de continuation ; RANGE = rien).
#     Confluence = TAG informatif (CONFIRME/SIMPLE), jamais un filtre.
#     Niveau clé : point C pour W/M (pas la neckline), tête pour
#     ETE/ETEi, fin de pole pour un drapeau.
# ─────────────────────────────────────────────────────────────────

# Contexte haussier initial (creux à 95, confirmé par la suite) puis
# figure M complète (A=100.5/idx13, neckline=100.0/idx16, C=100.45/
# idx20, breakout idx24, retest idx26 — repris tel quel du bloc W/M
# historique, cf. W_PATH/M_PATH), puis reprise haussière (nouveau bas
# à 104, nouveau haut à 112) : la tendance la plus RÉCENTE reste UP
# même si le M, localement, a cassé à la baisse.
_UP_M_PREPEND = zigzag([105, 95, 99.3])[:-1]
_UP_M_RESUME_TAIL = zigzag([99.98, 96.0, 108.0, 104.0, 112.0])[1:]
UP_TREND_WITH_M_PRICES = _UP_M_PREPEND + M_PATH + _UP_M_RESUME_TAIL

# Miroir exact (200 - prix) : tendance baissière avec un W (alerte de
# retournement haussier, comme prévu en DOWN).
DOWN_TREND_WITH_W_PRICES = [round(200 - p, 6) for p in UP_TREND_WITH_M_PRICES]

# Tendance haussière (impulsion 98→110, creux à 104/109 après le
# drapeau) avec un drapeau baissier confirmé (continuation haussière).
UP_TREND_WITH_BEAR_FLAG_PRICES = (
    zigzag(FLAG_POLE_POINTS)
    + [107.0, 106.0, 105.5, 111.0, 112.0, 110.5, 110.05, 110.3,
       109.5, 109.0, 109.5, 110.0, 110.5]
)


def test_scan_setups_range_trend_returns_nothing():
    # Réutilise la série "côtés contradictoires" du bloc tendance.
    assert scan_setups(mk(zigzag(MIXED_SIDES_POINTS))) == []


def test_scan_setups_up_trend_flags_m_as_reversal_warning():
    candles = mk(UP_TREND_WITH_M_PRICES)
    assert detect_trend(candles).trend == Trend.UP
    setups = scan_setups(candles)
    assert len(setups) == 1
    s = setups[0]
    assert s.kind == SetupKind.REVERSAL_WARNING
    assert s.trend == Trend.UP
    assert s.label == "M"
    assert s.key_price == pytest.approx(100.45)   # point C, pas la neckline (100.0)
    # Le M forme lui-même une zone (A≈C cluster) → confluence CONFIRME.
    assert s.confluence == ConfluenceTag.CONFIRME


def test_scan_setups_confluence_is_a_tag_not_a_filter():
    # Même série, mais zone_tol quasi nul → plus de cluster A/C → le
    # signal remonte quand même, juste taggué SIMPLE au lieu d'être
    # rejeté (décision explicite : confluence = tag, pas un filtre).
    candles = mk(UP_TREND_WITH_M_PRICES)
    setups = scan_setups(candles, zone_tol=0.00001)
    assert len(setups) == 1
    assert setups[0].confluence == ConfluenceTag.SIMPLE


def test_scan_setups_down_trend_flags_w_as_reversal_warning():
    candles = mk(DOWN_TREND_WITH_W_PRICES)
    assert detect_trend(candles).trend == Trend.DOWN
    setups = scan_setups(candles)
    assert len(setups) == 1
    s = setups[0]
    assert s.kind == SetupKind.REVERSAL_WARNING
    assert s.label == "W"
    assert s.confluence == ConfluenceTag.CONFIRME


def test_scan_setups_up_trend_confirms_bear_flag_continuation():
    candles = mk(UP_TREND_WITH_BEAR_FLAG_PRICES)
    assert detect_trend(candles).trend == Trend.UP
    setups = scan_setups(candles)
    assert len(setups) == 1
    s = setups[0]
    assert s.kind == SetupKind.CONTINUATION_CONFIRMATION
    assert s.label == "DRAPEAU_BAISSIER"
    assert s.key_price == pytest.approx(110.0)   # fin du pole


def test_scan_setups_is_deterministic():
    candles = mk(UP_TREND_WITH_M_PRICES)
    a = scan_setups(candles)
    b = scan_setups(candles)
    assert a == b
