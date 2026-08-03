"""
tests/test_risk_manager.py

Phase 3 — Tests unitaires de core/risk_manager.py (module pur).

Lancer depuis la racine du projet :
    python -m pytest tests/ -v
"""

import pytest

from core.risk_manager import (
    SymbolTradeInfo, compute_volume,
    value_per_point_per_lot, SessionLossGuard, max_positions_reached,
)


# Profil type EURUSD : 1 point (0.00001) vaut 1 $ pour 1 lot.
EURUSD = SymbolTradeInfo(point=0.00001, tick_size=0.00001, tick_value=1.0,
                         volume_min=0.01, volume_max=100.0,
                         volume_step=0.01, digits=5)

# Profil type indice synthétique 2 digits : 1 point (0.01) vaut 0.01 $/lot.
V100 = SymbolTradeInfo(point=0.01, tick_size=0.01, tick_value=0.01,
                       volume_min=0.5, volume_max=100.0,
                       volume_step=0.01, digits=2)


# ─────────────────────────────────────────────────────────────────
# compute_volume — lot automatique par % de risque
# ─────────────────────────────────────────────────────────────────

def test_nominal_eurusd():
    # 10 000 $, 1% = 100 $, SL 200 pts × 1 $/pt/lot → 0.5 lot exactement.
    r = compute_volume(10_000, 1.0, 200, EURUSD)
    assert r.ok
    assert r.volume == pytest.approx(0.5)
    assert r.risk_amount == pytest.approx(100.0)


def test_floor_rounding_never_exceeds_risk():
    # Brut = 100/219 = 0.45662... → plancher au step 0.01 = 0.45,
    # et le risque effectif reste <= au risque demandé.
    r = compute_volume(10_000, 1.0, 219, EURUSD)
    assert r.ok
    assert r.volume == pytest.approx(0.45)
    assert r.risk_amount <= 100.0


def test_refuse_below_min_lot():
    # 0.5 $ de risque demandé, mais le lot min (0.01) impose 2 $ → REFUS.
    r = compute_volume(100, 0.5, 200, EURUSD)
    assert not r.ok
    assert r.volume == 0.0
    assert "minimum" in r.message


def test_capped_at_volume_max():
    big = SymbolTradeInfo(0.00001, 0.00001, 1.0, 0.01, 1.0, 0.01, 5)
    r = compute_volume(1_000_000, 5.0, 100, big)   # brut = 500 lots
    assert r.ok
    assert r.volume == pytest.approx(1.0)
    assert "plafonné" in r.message


def test_v100_profile():
    # 1 000 $, 2% = 20 $, SL 2000 pts × 0.01 $/pt/lot → 1.0 lot.
    r = compute_volume(1_000, 2.0, 2000, V100)
    assert r.ok
    assert r.volume == pytest.approx(1.0)


@pytest.mark.parametrize("balance,pct,sl", [
    (0, 1.0, 200),        # solde nul
    (-50, 1.0, 200),      # solde négatif
    (10_000, 0.0, 200),   # risque nul
    (10_000, 1.0, 0),     # SL nul
    (10_000, 1.0, -5),    # SL négatif
])
def test_invalid_inputs_refused(balance, pct, sl):
    r = compute_volume(balance, pct, sl, EURUSD)
    assert not r.ok and r.volume == 0.0


def test_incomplete_symbol_info_refused():
    bad = SymbolTradeInfo(0.0, 0.0, 0.0, 0.01, 100.0, 0.01, 5)
    assert value_per_point_per_lot(bad) == 0.0
    r = compute_volume(10_000, 1.0, 200, bad)
    assert not r.ok


# ─────────────────────────────────────────────────────────────────
# SessionLossGuard — stop de perte de session
# ─────────────────────────────────────────────────────────────────

def test_guard_not_armed_never_triggers():
    g = SessionLossGuard()
    assert not g.is_armed()
    assert not g.check(0.0, 50)
    assert g.drawdown(0.0) == 0.0


def test_guard_triggers_once_at_limit():
    g = SessionLossGuard()
    g.arm(1000)
    assert not g.check(960, 50)          # DD 40 < 50
    assert g.drawdown(960) == pytest.approx(40)
    assert g.check(950, 50)              # DD 50 >= 50 → déclenche
    assert not g.check(900, 50)          # jamais deux fois
    assert g.triggered


def test_guard_rearm_resets():
    g = SessionLossGuard()
    g.arm(1000)
    assert g.check(940, 50)
    g.arm(900)                           # ré-armement humain
    assert not g.triggered
    assert g.check(849.9, 50)


def test_guard_disarm_and_zero_limit():
    g = SessionLossGuard()
    g.arm(1000)
    assert not g.check(0, 0)             # limite 0 = inactive
    g.disarm()
    assert not g.is_armed()
    assert not g.check(0, 50)


def test_guard_equity_gain_never_triggers():
    g = SessionLossGuard()
    g.arm(1000)
    assert not g.check(1500, 50)         # équité en hausse : DD négatif
    assert g.drawdown(1500) == pytest.approx(-500)


# ─────────────────────────────────────────────────────────────────
# max_positions_reached — plafond de positions
# ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("open_count,max_pos,expected", [
    (5, 0, False),    # 0 = illimité
    (2, 3, False),
    (3, 3, True),     # plafond atteint
    (4, 3, True),
    (0, 1, False),
])
def test_max_positions(open_count, max_pos, expected):
    assert max_positions_reached(open_count, max_pos) is expected
