<p align="center">
  <img src="utils/asset/logo.png" alt="Trade Calibrator logo" width="96">
</p>

# Trade Calibrator — v0.6

**Real-time desktop trading assistant for MetaTrader 5 — Python / PyQt6**

Trade Calibrator connects to a running MetaTrader 5 terminal and gives the trader a single window to place orders with automatic stop-loss / take-profit, enforce risk rules, close positions on thresholds, and get alerts when a chart pattern forms in the right market context.

> **Not an autonomous trading bot.** Every order starts from a human click (BUY / SELL). The automations (position watcher, pattern detector, session loss stop) are optional safeguards, **switched off at every launch**. Test on a **demo account** first — this software is not financial advice.

---

## ✨ Features

- **Live connection & health check** — connects to MT5 at startup, monitors the link continuously and reconnects on its own if the terminal closes or crashes
- **DEMO / LIVE badge** — shows at a glance which kind of account is connected
- **Manual orders** — BUY, SELL, CLOSE ALL, and full or partial close per position
- **Automatic SL/TP on entry** — in points or in account currency, with the broker's minimum distance shown in real time
- **Risk management**
  - automatic lot size from a % of the balance (the order is refused rather than sent with a default lot if the calculation fails)
  - session loss stop: closes everything and locks BUY / SELL once the loss limit is reached
  - cap on the number of simultaneous positions
- **Threshold auto-close** — a background watcher closes each position that reaches a profit target or a maximum loss
- **Setup detector** — finds the trend (swing structure) and the support / resistance zones, then only reports the patterns that make sense in that context:
  - reversal: double top / head & shoulders in an uptrend, double bottom / inverse H&S in a downtrend
  - continuation: flags and ranges aligned with the trend
  - each signal is tagged **CONFIRMED** or **SIMPLE** depending on whether it sits in a zone
  - alerts by sound, Windows notification and pop-up, plus a detailed log
- **MQL5 bridge** — an Expert Advisor draws the detected necklines directly on the MT5 chart
- **Persistent settings** — symbol, volume, SL/TP, thresholds and window layout are restored at launch (automations are never re-enabled automatically)
- **Rotating log file** — every order, close, signal and connection event is recorded

---

## 🏗️ Architecture

The code is split so that the business logic can be tested **without MT5, Qt or Windows**:

```
trade_calibrator/
├── main.py                     # entry point
├── core/                       # business logic — no Qt imports
│   ├── mt5_connector.py        # thread-safe MT5 communication
│   ├── risk_manager.py         # lot sizing, session stop, position cap (pure)
│   ├── pattern_detector.py     # trend, zones and pattern detection on OHLC candles (pure)
│   ├── position_watcher.py     # background thread: threshold auto-close
│   └── pattern_watcher.py      # background thread: periodic setup scan
├── ui/
│   ├── main_window.py          # wires connector, watchers and safeguards together
│   └── panels/                 # one widget per functional block (status, trade, SL/TP, risk…)
├── utils/
│   ├── mql5_bridge.py          # file bridge to the MQL5 Expert Advisor (pure)
│   └── TradeCalibrator_Drawer.mq5
└── TESTS/                      # unit tests, backtester, manual test checklist
```

- `core/` depends neither on Qt nor on the UI
- `ui/panels/` emit signals and expose getters / setters but take no decisions
- `ui/main_window.py` is the only place where the two meet

---

## 🧰 Tech stack

| | |
|---|---|
| **Desktop app** | Python 3.10+ · PyQt6 · background worker threads · QSettings |
| **Trading platform** | MetaTrader 5 (`MetaTrader5` Python package) · MQL5 Expert Advisor |
| **System** | Windows notifications (`winotify`) · rotating logs |
| **Quality** | pytest · CLI backtester · manual test checklist on a demo account |

---

## ✅ Tests

| Module | Unit tests |
|---|---|
| `core/pattern_detector.py` | 55 |
| `core/risk_manager.py` | 13 |

```bash
pip install pytest
pytest TESTS/test_risk_manager.py TESTS/test_pattern_detector.py -v
```

These tests run on any OS, without MT5. The rest of the application (connection, orders, watchers, persistence) is validated with the step-by-step protocol in [`TESTS/CHECKLIST_TEST_MT5.md`](TESTS/CHECKLIST_TEST_MT5.md), on a demo account.

**Backtester** — replays the setup detector on historical data before trusting its signals:

```bash
python -m TESTS.backtester --demo                 # checks the whole chain
python -m TESTS.backtester --mt5 XAUUSD --tf H1   # on real MT5 data
```

---

## 🚀 Getting started

**Prerequisites**
1. Windows with **MetaTrader 5** installed, open and logged in (demo account recommended)
2. In MT5: `Tools > Options > Expert Advisors` → enable **Allow algorithmic trading**
3. **Python 3.10+**, same architecture as MT5 (64-bit with 64-bit MT5)

```bash
pip install -r requirements.txt
python main.py
```

The app connects to MT5 and shows the account, open positions and the **DEMO / LIVE** badge — check it before any BUY / SELL.

---

## ⚠️ Known limitations

- The MQL5 bridge only draws **flat necklines** (double top / double bottom). Head & shoulders, flags and ranges appear in the app's log but not yet on the MT5 chart.
- Software safeguards (watcher, session stop) only work while the PC is on, the app is running and the connection is alive. They do not replace a real SL placed on the order at the broker, which stays active even when the app is closed.
- Windows only (the `MetaTrader5` Python package requires Windows).

---

<details>
<summary>🇫🇷 <b>Version française</b></summary>

<br>

**Trade Calibrator** est une application de bureau en Python / PyQt6 qui se connecte en temps réel à MetaTrader 5. Elle regroupe dans une seule fenêtre :

- le passage d'ordres manuels (BUY, SELL, CLOSE ALL, fermeture partielle) avec SL/TP automatique à l'entrée ;
- des garde-fous de gestion du risque : lot calculé selon un % du solde, stop de perte de session, plafond de positions ;
- la fermeture automatique des positions selon des seuils de gain ou de perte ;
- un détecteur de setups qui identifie la tendance et les zones de support / résistance, puis signale uniquement les figures pertinentes dans ce contexte (retournement ou continuation), avec alertes et journal ;
- un Expert Advisor MQL5 qui dessine les figures détectées sur le graphique MT5.

**Ce n'est pas un robot de trading autonome** : chaque ordre part d'un clic humain, et les automatismes sont désactivés à chaque lancement. À tester d'abord sur un compte démo ; ce logiciel ne constitue pas un conseil financier.

**Qualité** : logique métier séparée de l'interface, 68 tests unitaires (pytest), un backtester en ligne de commande et une checklist de test manuel sur compte démo.

</details>

---

**Author:** [Charbel Idjouola](https://github.com/charbel-idjouola-dev) · charbel.idjouola.dev@proton.me
