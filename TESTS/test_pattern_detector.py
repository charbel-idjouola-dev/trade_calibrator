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
    Candle, Pivot, PivotType, PatternType,
    find_pivots, _clean_alternating, detect_patterns,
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
