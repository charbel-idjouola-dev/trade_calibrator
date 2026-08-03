"""
backtest/backtester.py

Phase 3 — Rejoue le détecteur de figures W/M (core/pattern_detector.py)
sur un historique de bougies et mesure si les signaux ont une valeur :

  - nombre de signaux trouvés ;
  - pour chaque signal, simulation d'un trade au retest :
        W : achat à la clôture du retest, SL sous le point C,
        M : vente à la clôture du retest, SL au-dessus du point C,
        cibles à 1R, 2R et 3R (R = distance entrée→SL) ;
  - win rate et expectancy (en R) par cible, MFE/MAE moyens ;
  - règle intrabar PESSIMISTE : si SL et TP sont touchés dans la même
    bougie, le trade est compté PERDANT (pas d'illusion d'optimisme) ;
  - option --grid : balayage de symmetry_tol × retest_tol ×
    retest_window pour comparer les réglages.

SOURCES DE DONNÉES
  1. CSV : export MT5 ou tout fichier avec colonnes time/date, open,
     high, low, close (séparateur , ; ou tabulation, en-têtes style
     MT5 <DATE> <TIME> <OPEN>... acceptés).
     Export depuis MT5 : ouvrir le graphique du symbole au bon
     timeframe, afficher suffisamment d'historique, puis
     Fichier > Enregistrer sous (CSV).
  2. --mt5 SYMBOLE : lecture directe via MetaTrader5 (sur ta machine
     Windows uniquement), ex. :
         python -m backtest.backtester --mt5 "Volatility 25 Index" --tf H1 --count 5000
  3. --demo : série synthétique avec figures injectées, pour vérifier
     que la chaîne complète fonctionne (aucune donnée requise).

USAGE (depuis la racine du projet)
    python -m backtest.backtester data_V25_H1.csv
    python -m backtest.backtester data.csv --grid
    python -m backtest.backtester --mt5 XAUUSD --tf H1 --count 5000
    python -m backtest.backtester --demo

Un CSV des trades simulés est écrit à côté (suffixe _trades.csv).

AVERTISSEMENT honnête : ce backtest évalue la figure APRÈS confirmation
(breakout + retest sur bougies closes), comme le fait le watcher en
production — pas de lookahead à l'échelle de la bougie. Il ignore en
revanche spread, slippage et swap : les résultats sont donc un PLAFOND
optimiste. Un win rate médiocre ici condamne la stratégie ; un bon
win rate ici reste à confirmer en démo.
"""

import argparse
import csv
import math
import random
import sys
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path

# Import du détecteur (module pur) — exécuter depuis la racine du projet.
try:
    from core.pattern_detector import (
        Candle, PatternType, detect_patterns,
        DEFAULT_SYMMETRY_TOL, DEFAULT_RETEST_TOL, DEFAULT_RETEST_WINDOW,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from core.pattern_detector import (
        Candle, PatternType, detect_patterns,
        DEFAULT_SYMMETRY_TOL, DEFAULT_RETEST_TOL, DEFAULT_RETEST_WINDOW,
    )


# ─────────────────────────────────────────────────────────────────
# Chargement des données
# ─────────────────────────────────────────────────────────────────

def _parse_time(date_s: str, time_s: str = "") -> int:
    """Epoch depuis les formats usuels des exports MT5."""
    raw = (date_s + " " + time_s).strip()
    for fmt in ("%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d %H:%M", "%Y.%m.%d", "%Y-%m-%d"):
        try:
            return int(datetime.strptime(raw, fmt).timestamp())
        except ValueError:
            continue
    try:
        return int(float(raw))          # déjà un epoch
    except ValueError:
        return 0


def load_csv(path: str) -> list[Candle]:
    """
    Charge un CSV de bougies. Colonnes reconnues (insensible à la casse,
    chevrons MT5 <OPEN> acceptés) : time|date(+time), open, high, low,
    close. Séparateur détecté automatiquement (',', ';', tab).
    """
    with open(path, "r", encoding="utf-8-sig") as f:
        sample = f.read(4096)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.reader(f, dialect)
        rows = [r for r in reader if r and any(x.strip() for x in r)]

    if not rows:
        return []

    header = [h.strip().lower().strip("<>") for h in rows[0]]

    def col(*names):
        for n in names:
            if n in header:
                return header.index(n)
        return None

    # DATE et TIME peuvent être deux colonnes séparées (export MT5)
    # ou une seule colonne time/date/datetime.
    c_date, c_time = col("date"), col("time")
    if c_date is not None and c_time is not None and c_date != c_time:
        i_date, i_time = c_date, c_time          # format MT5 : <DATE> <TIME>
    else:
        i_date = col("time", "date", "datetime") # colonne unique
        i_time = None
    i_open  = col("open", "o")
    i_high  = col("high", "h")
    i_low   = col("low", "l")
    i_close = col("close", "c")

    if None in (i_date, i_open, i_high, i_low, i_close):
        raise ValueError(
            f"Colonnes introuvables dans {path}. En-têtes lus : {header}. "
            "Attendu au minimum : time/date, open, high, low, close."
        )

    candles: list[Candle] = []
    for r in rows[1:]:
        try:
            t = _parse_time(r[i_date], r[i_time] if i_time is not None else "")
            candles.append(Candle(
                time=t,
                open=float(r[i_open].replace(",", ".")),
                high=float(r[i_high].replace(",", ".")),
                low=float(r[i_low].replace(",", ".")),
                close=float(r[i_close].replace(",", ".")),
            ))
        except (ValueError, IndexError):
            continue    # ligne corrompue → ignorée
    return candles


def load_mt5(symbol: str, timeframe: str, count: int) -> list[Candle]:
    """Lecture directe MT5 (Windows + terminal ouvert uniquement)."""
    import MetaTrader5 as mt5
    tf_map = {"M15": mt5.TIMEFRAME_M15, "H1": mt5.TIMEFRAME_H1}
    if timeframe not in tf_map:
        raise ValueError("Timeframe supporté : M15 ou H1.")
    if not mt5.initialize():
        raise RuntimeError(f"MT5 initialize a échoué : {mt5.last_error()}")
    try:
        mt5.symbol_select(symbol, True)
        rates = mt5.copy_rates_from_pos(symbol, tf_map[timeframe], 1, count)
        if rates is None or len(rates) == 0:
            raise RuntimeError(f"Aucune bougie pour {symbol} {timeframe}.")
        return [Candle(int(r["time"]), float(r["open"]), float(r["high"]),
                       float(r["low"]), float(r["close"])) for r in rates]
    finally:
        mt5.shutdown()


def make_demo_data(n: int = 3000, seed: int = 42) -> list[Candle]:
    """
    Série synthétique : marche aléatoire + quelques figures W/M
    injectées, pour valider la chaîne complète sans données réelles.
    """
    rng = random.Random(seed)
    price = 100.0
    prices: list[float] = []
    i = 0
    while i < n:
        # ~ tous les 250 pas, injecter un W ou un M propre
        if i > 0 and i % 250 == 0 and n - i > 60:
            base = price
            amp = base * 0.004
            shape = [0, -.6, -1, -.6, -.15, -.6, -.95, -.55, -.1, .15, .3, .05, .02, .25, .5]
            pattern = [base + s * amp for s in shape]
            if rng.random() < 0.5:                       # M : miroir
                pattern = [2 * base - p for p in pattern]
            for p in pattern:
                prices.append(p + rng.gauss(0, amp * 0.02))
            price = prices[-1]
            i += len(pattern)
        else:
            price *= 1 + rng.gauss(0, 0.0008)
            prices.append(price)
            i += 1

    candles = []
    for k, p in enumerate(prices):
        spread = abs(rng.gauss(0, p * 0.0004))
        o = p * (1 + rng.gauss(0, 0.0002))
        c = p
        candles.append(Candle(
            time=1_700_000_000 + k * 3600,
            open=o, close=c,
            high=max(o, c) + spread, low=min(o, c) - spread,
        ))
    return candles


# ─────────────────────────────────────────────────────────────────
# Simulation des trades
# ─────────────────────────────────────────────────────────────────

@dataclass
class TradeResult:
    pattern: str          # "W" ou "M"
    entry_time: int
    entry: float
    sl: float
    risk: float           # distance entrée→SL (en prix)
    outcome_1r: str       # "WIN" / "LOSS" / "TIMEOUT"
    outcome_2r: str
    outcome_3r: str
    mfe_r: float          # excursion favorable max (en R) sur l'horizon
    mae_r: float          # excursion adverse max (en R)
    candles_held: int


def simulate_signal(candles: list[Candle], sig, sl_buffer_pct: float,
                    horizon: int) -> TradeResult | None:
    """
    Simule le trade issu d'un signal, à partir de la bougie SUIVANT le
    retest (aucun lookahead : en production, le signal est connu à la
    clôture du retest ; on agit donc au plus tôt sur la bougie d'après).

    Règle intrabar pessimiste : SL et TP touchés dans la même bougie
    → compté PERDANT.
    """
    i0 = sig.retest_index
    if i0 + 1 >= len(candles):
        return None

    entry = candles[i0].close
    bullish = sig.pattern_type == PatternType.W_BOTTOM

    if bullish:
        sl = sig.point_c_price * (1 - sl_buffer_pct)
        risk = entry - sl
    else:
        sl = sig.point_c_price * (1 + sl_buffer_pct)
        risk = sl - entry
    if risk <= 0:
        return None                     # géométrie dégénérée → inexploitable

    targets = {1: entry + risk if bullish else entry - risk,
               2: entry + 2 * risk if bullish else entry - 2 * risk,
               3: entry + 3 * risk if bullish else entry - 3 * risk}
    outcome = {1: "TIMEOUT", 2: "TIMEOUT", 3: "TIMEOUT"}
    resolved = {1: False, 2: False, 3: False}

    mfe = 0.0   # meilleure excursion favorable (prix)
    mae = 0.0   # pire excursion adverse (prix)
    held = 0

    limit = min(len(candles), i0 + 1 + horizon)
    for j in range(i0 + 1, limit):
        c = candles[j]
        held = j - i0

        if bullish:
            mfe = max(mfe, c.high - entry)
            mae = max(mae, entry - c.low)
            sl_hit = c.low <= sl
        else:
            mfe = max(mfe, entry - c.low)
            mae = max(mae, c.high - entry)
            sl_hit = c.high >= sl

        for r in (1, 2, 3):
            if resolved[r]:
                continue
            tp_hit = (c.high >= targets[r]) if bullish else (c.low <= targets[r])
            if sl_hit:                          # pessimiste : SL prioritaire
                outcome[r] = "LOSS"
                resolved[r] = True
            elif tp_hit:
                outcome[r] = "WIN"
                resolved[r] = True

        if all(resolved.values()):
            break

    return TradeResult(
        pattern=sig.pattern_type.value,
        entry_time=candles[i0].time, entry=entry, sl=sl, risk=risk,
        outcome_1r=outcome[1], outcome_2r=outcome[2], outcome_3r=outcome[3],
        mfe_r=round(mfe / risk, 3), mae_r=round(mae / risk, 3),
        candles_held=held,
    )


def run_backtest(candles: list[Candle], symmetry_tol: float,
                 retest_tol: float, retest_window: int,
                 sl_buffer_pct: float = 0.001,
                 horizon: int = 200) -> list[TradeResult]:
    signals = detect_patterns(
        candles, symmetry_tol=symmetry_tol,
        retest_tol=retest_tol, retest_window=retest_window,
    )
    trades = []
    for sig in signals:
        t = simulate_signal(candles, sig, sl_buffer_pct, horizon)
        if t is not None:
            trades.append(t)
    return trades


# ─────────────────────────────────────────────────────────────────
# Statistiques
# ─────────────────────────────────────────────────────────────────

def stats_line(trades: list[TradeResult], r: int) -> str:
    attr = f"outcome_{r}r"
    decided = [t for t in trades if getattr(t, attr) != "TIMEOUT"]
    wins = sum(1 for t in decided if getattr(t, attr) == "WIN")
    n = len(decided)
    if n == 0:
        return f"  {r}R : aucun trade décidé"
    wr = wins / n
    expectancy = wr * r - (1 - wr) * 1        # en R, hors frais
    return (f"  {r}R : {wins}/{n} gagnants ({wr*100:.1f}%) — "
            f"expectancy {expectancy:+.2f} R/trade "
            f"({len(trades)-n} timeout)")


def print_report(trades: list[TradeResult], label: str):
    print(f"\n═══ {label} ═══")
    if not trades:
        print("  Aucun signal exploitable.")
        return
    n_w = sum(1 for t in trades if t.pattern == "W")
    n_m = len(trades) - n_w
    print(f"  Signaux exploitables : {len(trades)} (W: {n_w}, M: {n_m})")
    for r in (1, 2, 3):
        print(stats_line(trades, r))
    avg_mfe = sum(t.mfe_r for t in trades) / len(trades)
    avg_mae = sum(t.mae_r for t in trades) / len(trades)
    avg_held = sum(t.candles_held for t in trades) / len(trades)
    print(f"  MFE moyen {avg_mfe:.2f} R | MAE moyen {avg_mae:.2f} R | "
          f"durée moyenne {avg_held:.0f} bougies")
    print("  (spread/slippage/swap ignorés → plafond optimiste)")


def save_trades_csv(trades: list[TradeResult], out_path: Path):
    if not trades:
        return
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(asdict(trades[0]).keys()))
        writer.writeheader()
        for t in trades:
            row = asdict(t)
            row["entry_time"] = datetime.fromtimestamp(t.entry_time, tz=timezone.utc)\
                .strftime("%Y-%m-%d %H:%M")
            writer.writerow(row)
    print(f"  Détail des trades → {out_path}")


# ─────────────────────────────────────────────────────────────────
# Grid search
# ─────────────────────────────────────────────────────────────────

def grid_search(candles: list[Candle]):
    sym_grid = [0.0010, 0.0015, 0.0025, 0.0040]
    tol_grid = [0.0005, 0.0010, 0.0020]
    win_grid = [10, 20, 40]

    print("\n═══ GRID SEARCH (expectancy à 2R, hors frais) ═══")
    print(f"{'sym_tol':>8} {'ret_tol':>8} {'window':>7} {'signaux':>8} "
          f"{'WR 2R':>7} {'exp 2R':>8}")
    results = []
    for sym in sym_grid:
        for tol in tol_grid:
            for win in win_grid:
                trades = run_backtest(candles, sym, tol, win)
                decided = [t for t in trades if t.outcome_2r != "TIMEOUT"]
                if decided:
                    wr = sum(1 for t in decided if t.outcome_2r == "WIN") / len(decided)
                    exp = wr * 2 - (1 - wr)
                else:
                    wr, exp = float("nan"), float("nan")
                results.append((sym, tol, win, len(trades), wr, exp))
                wr_s = f"{wr*100:.0f}%" if not math.isnan(wr) else "—"
                exp_s = f"{exp:+.2f}" if not math.isnan(exp) else "—"
                print(f"{sym:>8.4f} {tol:>8.4f} {win:>7d} {len(trades):>8d} "
                      f"{wr_s:>7} {exp_s:>8}")

    valid = [r for r in results if not math.isnan(r[5]) and r[3] >= 10]
    if valid:
        best = max(valid, key=lambda r: r[5])
        print(f"\n  Meilleur réglage (≥10 signaux) : sym_tol={best[0]}, "
              f"retest_tol={best[1]}, window={best[2]} → "
              f"{best[3]} signaux, expectancy 2R {best[5]:+.2f}")
        print("  Attention : optimiser sur un seul historique = risque de "
              "sur-ajustement. À valider sur une période NON utilisée ici.")


# ─────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(description="Backtest du détecteur W/M.")
    ap.add_argument("csv", nargs="?", help="Fichier CSV de bougies")
    ap.add_argument("--mt5", metavar="SYMBOLE",
                    help="Lire l'historique directement depuis MT5 (Windows)")
    ap.add_argument("--tf", default="H1", choices=["M15", "H1"],
                    help="Timeframe pour --mt5 (défaut H1)")
    ap.add_argument("--count", type=int, default=5000,
                    help="Nb de bougies pour --mt5 (défaut 5000)")
    ap.add_argument("--demo", action="store_true",
                    help="Données synthétiques (validation de la chaîne)")
    ap.add_argument("--grid", action="store_true",
                    help="Balayage des paramètres du détecteur")
    ap.add_argument("--horizon", type=int, default=200,
                    help="Bougies max par trade simulé (défaut 200)")
    ap.add_argument("--sl-buffer", type=float, default=0.001,
                    help="Marge du SL sous/sur le point C (défaut 0.1%%)")
    args = ap.parse_args()

    if args.demo:
        candles, label = make_demo_data(), "DONNÉES DÉMO (synthétiques)"
    elif args.mt5:
        candles, label = load_mt5(args.mt5, args.tf, args.count), \
            f"{args.mt5} {args.tf} ({args.count} bougies MT5)"
    elif args.csv:
        candles, label = load_csv(args.csv), Path(args.csv).name
    else:
        ap.error("Fournis un CSV, --mt5 SYMBOLE, ou --demo.")

    print(f"Bougies chargées : {len(candles)}")
    if len(candles) < 100:
        print("Trop peu de bougies pour un backtest significatif.")
        return

    if args.grid:
        grid_search(candles)
        return

    trades = run_backtest(
        candles,
        symmetry_tol=DEFAULT_SYMMETRY_TOL,
        retest_tol=DEFAULT_RETEST_TOL,
        retest_window=DEFAULT_RETEST_WINDOW,
        sl_buffer_pct=args.sl_buffer,
        horizon=args.horizon,
    )
    print_report(trades, f"{label} — paramètres par défaut")

    out = Path(args.csv or "demo").with_suffix("") if (args.csv or args.demo) \
        else Path(args.mt5.replace(" ", "_"))
    save_trades_csv(trades, Path(str(out) + "_trades.csv"))


if __name__ == "__main__":
    main()
