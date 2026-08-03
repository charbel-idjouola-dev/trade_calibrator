"""
ui/main_window.py

Interface principale — Etapes 0 + 1 + 2 + 3 + 4 + 5 :
- Connexion MT5 + infos compte en temps réel
- Symboles chargés dynamiquement depuis le compte (tous marchés)
- Voyant AutoTrading avec blocage automatique des boutons si OFF
- BUY / SELL / CLOSE ALL / Close individuel
- SL/TP automatique à l'entrée (mode points ou mode devise)
- Affichage du minimum SL/TP accepté par le broker (temps réel)
- Fermeture partielle par volume libre (spinbox par ligne)
- Fermeture automatique par seuil de profit global (thread indépendant)
- Détecteur de figures W/M + alertes + pont fichier vers l'EA MQL5

─────────────────────────────────────────────────────────────────────────
MISE À JOUR Phase 1 + 2 :

[P1-2] Plus AUCUN appel direct mt5.* dans l'UI : on_buy()/on_sell()
       passent par connector.get_tick(). L'import MetaTrader5 est
       supprimé — toute la communication MT5 est sérialisée par le
       verrou du connecteur, sans exception.

[P1-4] Pont MQL5 : écriture du fichier partagé refactorée dans
       _share_pattern_with_mql5(). Le fichier est PURGÉ à chaque
       écriture (lignes plus vieilles que SHARED_FILE_MAX_AGE_H
       supprimées) → plus de croissance infinie. Timestamp écrit en
       epoch UTC explicite ; côté EA, la comparaison devra utiliser
       TimeGMT() et non TimeCurrent() (correctif prévu dans
       TradeCalibrator_Drawer.mq5).

[P1-5] Son d'alerte joué dans un thread daemon : les deux Beep
       (~600 ms) ne gèlent plus le thread UI.

[P1-6] Colonne TP ajoutée au tableau des positions (12 colonnes).

[P2-1] Surveillance de connexion : le QTimer 1 s tourne EN PERMANENCE
       et appelle connector.check_health(auto_reconnect=True) à chaque
       tick. Si le terminal MT5 est fermé/planté : statut passé au
       rouge, watchers mis en pause automatiquement (flag du
       connecteur), reconnexion tentée à chaque cycle. Au
       rétablissement : rechargement des symboles + message.

[P2-2] Panneau watcher : ajout d'un seuil de PERTE optionnel
       (fermeture auto des positions dont le profit <= -seuil).
       Nécessite position_watcher.py mis à jour (set_loss_threshold) ;
       les appels sont protégés par hasattr() pour rester compatible
       avec l'ancienne version du watcher en attendant.

[P2-3] Persistance QSettings : symbole/volume, SL/TP (mode, valeurs,
       activation), seuils du watcher, timeframe et symboles du
       détecteur, géométrie de la fenêtre. Sauvegarde à la fermeture,
       restauration au lancement. Par SÉCURITÉ, les cases "Activer"
       des watchers (fermeture auto, détecteur) ne sont PAS
       restaurées : toute surveillance automatique repart désactivée
       à chaque lancement.

[P2-5] PANNEAU GESTION DU RISQUE (core/risk_manager.py) :
       - Lot automatique par % de risque : le volume est calculé pour
         que le SL touché coûte exactement X % du solde. Exige le mode
         SL/TP "points" activé avec un SL > 0 ; l'ordre est REFUSÉ si
         le calcul est impossible (jamais de volume par défaut
         silencieux). Aperçu du lot calculé en temps réel.
       - Stop de perte de session : équité de référence figée à
         l'armement ; si le drawdown de session atteint la limite →
         CLOSE ALL + verrouillage des boutons BUY/SELL jusqu'au
         ré-armement manuel (décocher/recocher).
       - Plafond de positions simultanées (0 = illimité), contrôlé
         avant chaque ordre.
       Persistance : valeurs restaurées, mais le stop de session ne
       se ré-arme JAMAIS seul au lancement (même politique de sécurité
       que les watchers).

[P2-4] Journal fichier rotatif (logs/trade_calibrator.log, 5 fichiers
       de 1 Mo) : ordres, fermetures (manuelles, partielles, auto),
       signaux de figures, erreurs, événements de connexion. La barre
       de statut reste l'affichage temps réel ; le log est la trace
       persistante pour diagnostic a posteriori.

Divers : suppression du hack sys.path.append("..") — l'application
doit être lancée depuis la racine du projet via `python main.py`
(ce que fait déjà le README).
─────────────────────────────────────────────────────────────────────────
"""

import os
import sys
import logging
import threading
import winsound
from logging.handlers import RotatingFileHandler
from pathlib import Path
from datetime import datetime, timezone

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QTableWidget, QTableWidgetItem,
    QHeaderView, QStatusBar, QDoubleSpinBox, QComboBox,
    QGroupBox, QFrame, QCheckBox, QMessageBox
)
from PyQt6.QtCore import QTimer, Qt, QSettings
from PyQt6.QtGui import QColor

try:
    from winotify import Notification
    _WINOTIFY_AVAILABLE = True
except ImportError:
    _WINOTIFY_AVAILABLE = False

from core.mt5_connector import MT5Connector
from core.position_watcher import PositionWatcher
from core.pattern_watcher import PatternWatcher
from core.risk_manager import (
    compute_volume, SessionLossGuard, max_positions_reached,
)

REFRESH_INTERVAL_MS = 1000
WATCHER_POLL_MS = 250
PATTERN_SCAN_INTERVAL_S = 60
DEFAULT_PATTERN_SYMBOLS = ["Volatility 25 Index", "Volatility 100 Index", "XAUUSD"]

# [P1-4] Durée de rétention des signaux dans le fichier partagé MQL5.
# Doit rester cohérente avec l'input KeepAlertsHours de l'EA.
SHARED_FILE_MAX_AGE_H = 24

# [P2-3] Identifiants QSettings (registre Windows / fichier .ini selon l'OS)
SETTINGS_ORG = "TradeCalibrator"
SETTINGS_APP = "TradeCalibrator"


# ─────────────────────────────────────────────────────────────────────
# [P2-4] Journal fichier rotatif
# ─────────────────────────────────────────────────────────────────────

def _setup_logger() -> logging.Logger:
    """
    Journal persistant du projet : logs/trade_calibrator.log à la racine
    du projet, rotation à 1 Mo, 5 fichiers conservés.
    (À extraire vers utils/app_logger.py si d'autres modules doivent
    logger directement — pour l'instant tout transite par l'UI.)
    """
    logger = logging.getLogger("trade_calibrator")
    if logger.handlers:            # déjà configuré (relance de run())
        return logger

    logger.setLevel(logging.INFO)

    log_dir = Path(__file__).resolve().parent.parent / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            log_dir / "trade_calibrator.log",
            maxBytes=1_000_000,
            backupCount=5,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter(
            "%(asctime)s | %(levelname)-7s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        ))
        logger.addHandler(handler)
    except Exception:
        # Impossible d'écrire le log (droits, disque...) : l'app doit
        # fonctionner quand même — on loggue au moins sur la console.
        logger.addHandler(logging.StreamHandler())

    return logger


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Trade Calibrator — v0.6")
        self.resize(1400, 800)

        self.log = _setup_logger()
        self.log.info("=" * 60)
        self.log.info("Démarrage de Trade Calibrator v0.6")

        self.connector = MT5Connector()
        self.watcher = PositionWatcher(self.connector, poll_interval_ms=WATCHER_POLL_MS)
        self.watcher.position_closed.connect(self._on_watcher_position_closed)
        self.watcher.close_failed.connect(self._on_watcher_close_failed)
        self.watcher.cycle_done.connect(self._on_watcher_cycle_done)

        self.pattern_watcher = PatternWatcher(
            self.connector, DEFAULT_PATTERN_SYMBOLS,
            timeframe="H1", scan_interval_s=PATTERN_SCAN_INTERVAL_S,
        )
        self.pattern_watcher.pattern_found.connect(self._on_pattern_found)
        self.pattern_watcher.scan_error.connect(self._on_pattern_scan_error)

        # Compteur de fermetures automatiques réalisées depuis le lancement
        self._watcher_closed_count = 0

        # [P2-5] Stop de perte de session + verrou de trading associé.
        # _risk_locked=True → BUY/SELL désactivés jusqu'au ré-armement
        # manuel du guard (décocher/recocher la case).
        self._loss_guard = SessionLossGuard()
        self._risk_locked = False

        # [P2-1] Suivi de l'état de santé pour détecter les TRANSITIONS
        # (connecté → perdu, perdu → rétabli) sans spammer la barre de
        # statut à chaque tick du timer.
        self._health_ok = False

        # Mémorise le volume partiel saisi par ticket
        # Clé : ticket (int), Valeur : volume à fermer (float)
        # Permet de ne pas écraser la saisie utilisateur à chaque refresh
        self._partial_volumes: dict[int, float] = {}

        self._build_ui()

        # [P2-3] Restauration des réglages AVANT la première connexion :
        # _load_symbols() préservera le symbole restauré s'il existe
        # chez le broker.
        self._load_settings()

        # [P2-1] Le timer tourne en permanence, connecté ou non :
        # c'est lui qui porte le health-check et la reconnexion auto.
        self.timer = QTimer()
        self.timer.timeout.connect(self.refresh_data)
        self.timer.start(REFRESH_INTERVAL_MS)

        self.try_connect()

        # Les threads watcher tournent toujours en tâche de fond ; seule la
        # surveillance active (self.watcher._active) est togglée par l'UI.
        self.watcher.start()
        self.pattern_watcher.start()

    # ------------------------------------------------------------------
    # Construction UI
    # ------------------------------------------------------------------
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setSpacing(8)

        # ── Barre statut connexion + voyant AutoTrading ────────────────
        top_bar = QHBoxLayout()
        self.status_label = QLabel("Statut : non connecté")
        self.status_label.setStyleSheet("font-weight:bold;")
        self.reconnect_btn = QPushButton("Connecter / Reconnecter")
        self.reconnect_btn.clicked.connect(self.try_connect)
        self.autotrading_label = QLabel("AutoTrading : -")
        self.autotrading_label.setStyleSheet(
            "font-weight:bold; padding:4px 10px;"
            "border:1px solid #555; border-radius:4px;"
        )
        top_bar.addWidget(self.status_label)
        top_bar.addStretch()
        top_bar.addWidget(self.autotrading_label)
        top_bar.addSpacing(16)
        top_bar.addWidget(self.reconnect_btn)
        root.addLayout(top_bar)

        # ── Infos compte ──────────────────────────────────────────────
        account_box = QHBoxLayout()
        self.lbl_login       = self._info_label("Login : -")
        self.lbl_balance     = self._info_label("Solde : -")
        self.lbl_equity      = self._info_label("Équité : -")
        self.lbl_margin_free = self._info_label("Marge libre : -")
        self.lbl_profit      = self._info_label("Profit flottant : -")
        for lbl in (self.lbl_login, self.lbl_balance, self.lbl_equity,
                    self.lbl_margin_free, self.lbl_profit):
            account_box.addWidget(lbl)
        root.addLayout(account_box)

        root.addWidget(self._separator())

        # ── Panneau de trading ────────────────────────────────────────
        trade_group = QGroupBox("Passer un ordre")
        trade_layout = QHBoxLayout(trade_group)

        trade_layout.addWidget(QLabel("Symbole :"))
        self.symbol_combo = QComboBox()
        self.symbol_combo.setEditable(True)
        self.symbol_combo.setMinimumWidth(140)
        self.symbol_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.symbol_combo.currentTextChanged.connect(self._update_min_stop)
        self.symbol_combo.currentTextChanged.connect(self._reset_sl_tp_to_min)
        trade_layout.addWidget(self.symbol_combo)

        trade_layout.addWidget(QLabel("Volume (lot) :"))
        self.volume_spin = QDoubleSpinBox()
        self.volume_spin.setRange(0.01, 100.0)
        self.volume_spin.setSingleStep(0.01)
        self.volume_spin.setDecimals(2)
        self.volume_spin.setValue(0.01)
        self.volume_spin.setMinimumWidth(90)
        self.volume_spin.valueChanged.connect(self._update_min_stop)
        self.volume_spin.valueChanged.connect(self._reset_sl_tp_to_min)
        trade_layout.addWidget(self.volume_spin)

        trade_layout.addSpacing(20)

        self.buy_btn = QPushButton("▲  BUY")
        self.buy_btn.setMinimumSize(110, 42)
        self.buy_btn.setStyleSheet("""
            QPushButton { background:#1a9e5c; color:white; font-weight:bold;
                          font-size:14px; border-radius:6px; }
            QPushButton:hover   { background:#22c76e; }
            QPushButton:pressed { background:#137a46; }
            QPushButton:disabled { background:#444; color:#777; }
        """)
        self.buy_btn.clicked.connect(self.on_buy)
        trade_layout.addWidget(self.buy_btn)

        self.sell_btn = QPushButton("▼  SELL")
        self.sell_btn.setMinimumSize(110, 42)
        self.sell_btn.setStyleSheet("""
            QPushButton { background:#c0392b; color:white; font-weight:bold;
                          font-size:14px; border-radius:6px; }
            QPushButton:hover   { background:#e74c3c; }
            QPushButton:pressed { background:#922b21; }
            QPushButton:disabled { background:#444; color:#777; }
        """)
        self.sell_btn.clicked.connect(self.on_sell)
        trade_layout.addWidget(self.sell_btn)

        trade_layout.addSpacing(30)

        self.close_all_btn = QPushButton("✕  CLOSE ALL")
        self.close_all_btn.setMinimumSize(120, 42)
        self.close_all_btn.setStyleSheet("""
            QPushButton { background:#555; color:white; font-weight:bold;
                          font-size:13px; border-radius:6px; }
            QPushButton:hover   { background:#777; }
            QPushButton:pressed { background:#333; }
            QPushButton:disabled { background:#333; color:#666; }
        """)
        self.close_all_btn.clicked.connect(self.on_close_all)
        trade_layout.addWidget(self.close_all_btn)

        trade_layout.addStretch()
        root.addWidget(trade_group)

        # ── Panneau SL/TP automatique ─────────────────────────────────
        sltp_group = QGroupBox("SL / TP automatique à l'entrée")
        sltp_layout = QHBoxLayout(sltp_group)

        self.sltp_enabled_chk = QCheckBox("Activer")
        self.sltp_enabled_chk.setChecked(False)
        self.sltp_enabled_chk.stateChanged.connect(self._on_sltp_toggle)
        sltp_layout.addWidget(self.sltp_enabled_chk)

        sltp_layout.addSpacing(16)

        sltp_layout.addWidget(QLabel("Mode :"))
        self.sltp_mode_combo = QComboBox()
        self.sltp_mode_combo.addItems(["points", "devise"])
        self.sltp_mode_combo.setMinimumWidth(90)
        self.sltp_mode_combo.currentTextChanged.connect(self._update_min_stop)
        self.sltp_mode_combo.currentTextChanged.connect(self._reset_sl_tp_to_min)
        sltp_layout.addWidget(self.sltp_mode_combo)

        sltp_layout.addSpacing(16)

        sltp_layout.addWidget(QLabel("SL :"))
        self.sl_spin = QDoubleSpinBox()
        self.sl_spin.setRange(0.0, 100000.0)
        self.sl_spin.setDecimals(2)
        self.sl_spin.setValue(50.0)
        self.sl_spin.setMinimumWidth(100)
        self.sl_spin.setToolTip("Stop Loss — en points ou en devise selon le mode")
        sltp_layout.addWidget(self.sl_spin)

        sltp_layout.addWidget(QLabel("TP :"))
        self.tp_spin = QDoubleSpinBox()
        self.tp_spin.setRange(0.0, 100000.0)
        self.tp_spin.setDecimals(2)
        self.tp_spin.setValue(100.0)
        self.tp_spin.setMinimumWidth(100)
        self.tp_spin.setToolTip("Take Profit — en points ou en devise selon le mode")
        sltp_layout.addWidget(self.tp_spin)

        sltp_layout.addSpacing(20)

        sltp_layout.addWidget(QLabel("min :"))
        self.min_stop_label = QLabel("—")
        self.min_stop_label.setStyleSheet(
            "padding:4px 8px; border:1px solid #555; border-radius:4px;"
            "font-weight:bold; min-width:80px;"
        )
        self.min_stop_label.setToolTip(
            "Distance minimale SL/TP acceptée par le broker pour ce symbole"
        )
        sltp_layout.addWidget(self.min_stop_label)

        sltp_layout.addStretch()
        self._set_sltp_controls_enabled(False)
        root.addWidget(sltp_group)

        # ── Panneau [P2-5] : gestion du risque ─────────────────────────
        risk_group = QGroupBox("Gestion du risque")
        risk_layout = QHBoxLayout(risk_group)

        # 1) Lot automatique par % de risque
        self.risk_lot_chk = QCheckBox("Lot auto — risque (%) :")
        self.risk_lot_chk.setChecked(False)
        self.risk_lot_chk.setToolTip(
            "Calcule le volume pour que le SL touché coûte exactement "
            "ce % du solde. Requiert le panneau SL/TP activé en mode "
            "'points' avec un SL > 0. Le champ Volume est alors rempli "
            "automatiquement à chaque ordre."
        )
        self.risk_lot_chk.stateChanged.connect(self._on_risk_lot_toggle)
        risk_layout.addWidget(self.risk_lot_chk)

        self.risk_pct_spin = QDoubleSpinBox()
        self.risk_pct_spin.setRange(0.1, 10.0)
        self.risk_pct_spin.setDecimals(1)
        self.risk_pct_spin.setSingleStep(0.1)
        self.risk_pct_spin.setValue(1.0)
        self.risk_pct_spin.setMinimumWidth(80)
        self.risk_pct_spin.setEnabled(False)
        self.risk_pct_spin.valueChanged.connect(self._update_risk_preview)
        risk_layout.addWidget(self.risk_pct_spin)

        self.risk_preview_label = QLabel("Lot calculé : —")
        self.risk_preview_label.setStyleSheet(
            "padding:4px 8px; border:1px solid #555; border-radius:4px;"
        )
        self.risk_preview_label.setToolTip(
            "Aperçu du volume qui serait envoyé avec le SL actuel."
        )
        risk_layout.addWidget(self.risk_preview_label)

        risk_layout.addSpacing(20)

        # 2) Stop de perte de session (équité)
        self.risk_guard_chk = QCheckBox("Stop session ($) :")
        self.risk_guard_chk.setChecked(False)
        self.risk_guard_chk.setToolTip(
            "Fige l'équité au moment de l'armement. Si la perte de "
            "session (équité de référence − équité courante) atteint "
            "cette limite : fermeture de TOUTES les positions et "
            "verrouillage des boutons BUY/SELL jusqu'au ré-armement "
            "(décocher puis recocher)."
        )
        self.risk_guard_chk.stateChanged.connect(self._on_risk_guard_toggle)
        risk_layout.addWidget(self.risk_guard_chk)

        self.risk_guard_spin = QDoubleSpinBox()
        self.risk_guard_spin.setRange(0.01, 1000000.0)
        self.risk_guard_spin.setDecimals(2)
        self.risk_guard_spin.setSingleStep(1.0)
        self.risk_guard_spin.setValue(10.0)
        self.risk_guard_spin.setMinimumWidth(100)
        self.risk_guard_spin.setEnabled(False)
        risk_layout.addWidget(self.risk_guard_spin)

        self.risk_guard_label = QLabel("Session : —")
        self.risk_guard_label.setStyleSheet(
            "padding:4px 8px; border:1px solid #555; border-radius:4px;"
            "font-weight:bold;"
        )
        risk_layout.addWidget(self.risk_guard_label)

        risk_layout.addSpacing(20)

        # 3) Plafond de positions simultanées
        risk_layout.addWidget(QLabel("Max positions :"))
        self.risk_maxpos_spin = QDoubleSpinBox()
        self.risk_maxpos_spin.setRange(0, 50)
        self.risk_maxpos_spin.setDecimals(0)
        self.risk_maxpos_spin.setSingleStep(1)
        self.risk_maxpos_spin.setValue(0)
        self.risk_maxpos_spin.setMinimumWidth(70)
        self.risk_maxpos_spin.setToolTip(
            "Refuse tout nouvel ordre si ce nombre de positions "
            "ouvertes est atteint. 0 = illimité."
        )
        risk_layout.addWidget(self.risk_maxpos_spin)

        risk_layout.addStretch()
        root.addWidget(risk_group)

        # L'aperçu du lot auto dépend du symbole, du SL, du mode et de
        # l'activation SL/TP → on le rafraîchit sur chacun de ces signaux.
        self.symbol_combo.currentTextChanged.connect(self._update_risk_preview)
        self.sl_spin.valueChanged.connect(self._update_risk_preview)
        self.sltp_mode_combo.currentTextChanged.connect(self._update_risk_preview)
        self.sltp_enabled_chk.stateChanged.connect(self._update_risk_preview)

        # ── Panneau Étape 4 : fermeture auto par seuils ────────────────
        watcher_group = QGroupBox(
            "Fermeture automatique par seuils (gain / perte)"
        )
        watcher_layout = QHBoxLayout(watcher_group)

        self.watcher_enabled_chk = QCheckBox("Activer")
        self.watcher_enabled_chk.setChecked(False)
        self.watcher_enabled_chk.stateChanged.connect(self._on_watcher_toggle)
        watcher_layout.addWidget(self.watcher_enabled_chk)

        watcher_layout.addSpacing(16)

        watcher_layout.addWidget(QLabel("Gain ($) :"))
        self.watcher_threshold_spin = QDoubleSpinBox()
        self.watcher_threshold_spin.setRange(0.01, 100000.0)
        self.watcher_threshold_spin.setDecimals(2)
        self.watcher_threshold_spin.setSingleStep(0.10)
        self.watcher_threshold_spin.setValue(0.50)
        self.watcher_threshold_spin.setMinimumWidth(100)
        self.watcher_threshold_spin.setToolTip(
            "Chaque position ouverte du compte sera fermée automatiquement "
            "dès que son profit atteint ce seuil (en devise du compte)."
        )
        self.watcher_threshold_spin.valueChanged.connect(self._on_watcher_threshold_changed)
        watcher_layout.addWidget(self.watcher_threshold_spin)

        watcher_layout.addSpacing(16)

        # [P2-2] Seuil de PERTE symétrique (optionnel). Ferme la position
        # dès que son profit passe SOUS -seuil. C'est le garde-fou qui
        # manquait : l'ancien watcher coupait les gains mais laissait
        # courir les pertes indéfiniment.
        self.watcher_loss_chk = QCheckBox("Perte max ($) :")
        self.watcher_loss_chk.setChecked(False)
        self.watcher_loss_chk.setToolTip(
            "Si coché : chaque position dont la perte atteint ce montant "
            "est fermée automatiquement (stop de sécurité en devise)."
        )
        self.watcher_loss_chk.stateChanged.connect(self._on_watcher_loss_changed)
        watcher_layout.addWidget(self.watcher_loss_chk)

        self.watcher_loss_spin = QDoubleSpinBox()
        self.watcher_loss_spin.setRange(0.01, 100000.0)
        self.watcher_loss_spin.setDecimals(2)
        self.watcher_loss_spin.setSingleStep(0.10)
        self.watcher_loss_spin.setValue(1.00)
        self.watcher_loss_spin.setMinimumWidth(100)
        self.watcher_loss_spin.setEnabled(False)
        self.watcher_loss_spin.valueChanged.connect(self._on_watcher_loss_changed)
        watcher_layout.addWidget(self.watcher_loss_spin)

        watcher_layout.addSpacing(20)

        self.watcher_status_label = QLabel("Watcher : inactif")
        self.watcher_status_label.setStyleSheet(
            "padding:4px 10px; border:1px solid #555; border-radius:4px;"
            "font-weight:bold;"
        )
        watcher_layout.addWidget(self.watcher_status_label)

        self.watcher_count_label = QLabel("Fermetures auto : 0")
        self.watcher_count_label.setStyleSheet(
            "padding:4px 10px; border:1px solid #555; border-radius:4px;"
        )
        watcher_layout.addWidget(self.watcher_count_label)

        watcher_layout.addStretch()
        # Applique le seuil par défaut au watcher dès la construction
        self.watcher.set_threshold(self.watcher_threshold_spin.value())
        root.addWidget(watcher_group)

        # ── Panneau Étape 5 : détecteur de figures chartistes W / M ────
        pattern_group = QGroupBox("Détecteur figures chartistes (W / M) + alerte")
        pattern_root = QVBoxLayout(pattern_group)
        pattern_top = QHBoxLayout()

        self.pattern_enabled_chk = QCheckBox("Activer")
        self.pattern_enabled_chk.setChecked(False)
        self.pattern_enabled_chk.stateChanged.connect(self._on_pattern_toggle)
        pattern_top.addWidget(self.pattern_enabled_chk)

        pattern_top.addSpacing(16)

        pattern_top.addWidget(QLabel("Timeframe :"))
        self.pattern_tf_combo = QComboBox()
        self.pattern_tf_combo.addItems(["M15", "H1"])
        self.pattern_tf_combo.setCurrentText("H1")
        self.pattern_tf_combo.currentTextChanged.connect(self._on_pattern_tf_changed)
        pattern_top.addWidget(self.pattern_tf_combo)

        pattern_top.addSpacing(16)

        # 3 symboles éditables — pré-remplis, à corriger si le nom exact
        # diffère chez le broker (vérifiable via la liste chargée au
        # démarrage, comme le combo du panneau "Passer un ordre").
        pattern_top.addWidget(QLabel("Symboles :"))
        self.pattern_symbol_combos: list[QComboBox] = []
        for default_symbol in DEFAULT_PATTERN_SYMBOLS:
            combo = QComboBox()
            combo.setEditable(True)
            combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            combo.setMinimumWidth(150)
            combo.addItem(default_symbol)
            combo.setCurrentText(default_symbol)
            combo.currentTextChanged.connect(self._on_pattern_symbols_changed)
            pattern_top.addWidget(combo)
            self.pattern_symbol_combos.append(combo)

        pattern_top.addStretch()
        pattern_root.addLayout(pattern_top)

        # ── Journal des figures détectées ───────────────────────────
        self.pattern_log = QTableWidget(0, 4)
        self.pattern_log.setHorizontalHeaderLabels(["Heure", "Symbole", "Figure", "Neckline"])
        self.pattern_log.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.pattern_log.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.pattern_log.setMaximumHeight(140)
        self.pattern_log.verticalHeader().setDefaultSectionSize(28)
        pattern_root.addWidget(self.pattern_log)

        root.addWidget(pattern_group)

        # ── Tableau des positions — 12 colonnes ([P1-6] : + TP) ────────
        root.addWidget(QLabel("Positions ouvertes :"))
        self.table = QTableWidget(0, 12)
        self.table.setHorizontalHeaderLabels([
            "Ticket", "Symbole", "Type", "Volume",
            "Ouverture", "Prix actuel", "SL", "TP", "Profit",
            "Vol. à fermer", "Close partiel", "Close"
        ])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(36)
        root.addWidget(self.table)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)

    def _info_label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(
            "padding:6px 10px; border:1px solid #555; border-radius:4px;"
        )
        return lbl

    def _separator(self) -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        return line

    # ------------------------------------------------------------------
    # [P2-3] Persistance des réglages (QSettings)
    # ------------------------------------------------------------------
    def _load_settings(self):
        """
        Restaure les réglages de la session précédente.
        Les cases "Activer" des surveillances automatiques ne sont
        volontairement PAS restaurées (sécurité : aucun automatisme
        ne redémarre seul après un relancement).
        """
        s = QSettings(SETTINGS_ORG, SETTINGS_APP)

        geometry = s.value("window/geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)

        # Panneau ordre — le symbole sera confirmé par _load_symbols()
        # après connexion (préservé s'il existe chez le broker).
        symbol = s.value("order/symbol", "", type=str)
        if symbol:
            self.symbol_combo.setCurrentText(symbol)
        self.volume_spin.setValue(s.value("order/volume", 0.01, type=float))

        # Panneau SL/TP
        self.sltp_mode_combo.setCurrentText(s.value("sltp/mode", "points", type=str))
        self.sl_spin.setValue(s.value("sltp/sl", 50.0, type=float))
        self.tp_spin.setValue(s.value("sltp/tp", 100.0, type=float))
        self.sltp_enabled_chk.setChecked(s.value("sltp/enabled", False, type=bool))

        # Panneau watcher (valeurs uniquement, jamais l'activation)
        self.watcher_threshold_spin.setValue(
            s.value("watcher/profit_threshold", 0.50, type=float))
        self.watcher_loss_spin.setValue(
            s.value("watcher/loss_threshold", 1.00, type=float))
        self.watcher_loss_chk.setChecked(
            s.value("watcher/loss_enabled", False, type=bool))

        # [P2-5] Panneau risque : le lot auto est restaurable (il ne fait
        # qu'encadrer les ordres MANUELS), mais le stop de session ne se
        # ré-arme JAMAIS seul (déclenche un close_all → automatisme).
        self.risk_pct_spin.setValue(s.value("risk/pct", 1.0, type=float))
        self.risk_lot_chk.setChecked(s.value("risk/lot_enabled", False, type=bool))
        self.risk_guard_spin.setValue(s.value("risk/guard_limit", 10.0, type=float))
        self.risk_maxpos_spin.setValue(s.value("risk/max_positions", 0, type=int))

        # Panneau détecteur (valeurs uniquement, jamais l'activation)
        self.pattern_tf_combo.setCurrentText(s.value("pattern/timeframe", "H1", type=str))
        saved_symbols = s.value("pattern/symbols", DEFAULT_PATTERN_SYMBOLS)
        if isinstance(saved_symbols, str):     # QSettings peut aplatir une liste de 1
            saved_symbols = [saved_symbols]
        for combo, sym in zip(self.pattern_symbol_combos, saved_symbols or []):
            combo.setCurrentText(str(sym))

        self.log.info("Réglages restaurés (QSettings).")

    def _save_settings(self):
        s = QSettings(SETTINGS_ORG, SETTINGS_APP)
        s.setValue("window/geometry", self.saveGeometry())

        s.setValue("order/symbol", self.symbol_combo.currentText().strip())
        s.setValue("order/volume", self.volume_spin.value())

        s.setValue("sltp/mode", self.sltp_mode_combo.currentText())
        s.setValue("sltp/sl", self.sl_spin.value())
        s.setValue("sltp/tp", self.tp_spin.value())
        s.setValue("sltp/enabled", self.sltp_enabled_chk.isChecked())

        s.setValue("watcher/profit_threshold", self.watcher_threshold_spin.value())
        s.setValue("watcher/loss_threshold", self.watcher_loss_spin.value())
        s.setValue("watcher/loss_enabled", self.watcher_loss_chk.isChecked())

        s.setValue("risk/pct", self.risk_pct_spin.value())
        s.setValue("risk/lot_enabled", self.risk_lot_chk.isChecked())
        s.setValue("risk/guard_limit", self.risk_guard_spin.value())
        s.setValue("risk/max_positions", int(self.risk_maxpos_spin.value()))

        s.setValue("pattern/timeframe", self.pattern_tf_combo.currentText())
        s.setValue("pattern/symbols", self._current_pattern_symbols())

        self.log.info("Réglages sauvegardés (QSettings).")

    # ------------------------------------------------------------------
    # Helpers SL/TP
    # ------------------------------------------------------------------
    def _set_sltp_controls_enabled(self, enabled: bool):
        for w in (self.sltp_mode_combo, self.sl_spin, self.tp_spin):
            w.setEnabled(enabled)

    def _on_sltp_toggle(self):
        enabled = self.sltp_enabled_chk.isChecked()
        self._set_sltp_controls_enabled(enabled)
        if enabled:
            self._reset_sl_tp_to_min()   # ← recalage au min quand on coche

    def _reset_sl_tp_to_min(self):
        """
        Cale SL et TP au minimum du symbole + 20% de marge de sécurité.

        Mode points : SL = min_pts × 1.2  (volume ignoré, distance fixe)
        Mode devise  : SL = min_$ × 1.2   (volume pris en compte car
                    la valeur monétaire d'un point dépend du lot)

        Déclenché au changement de symbole, de volume, et à l'activation
        du mode SL/TP.
        """
        if not self.connector.is_connected():
            return

        symbol = self.symbol_combo.currentText().strip()
        mode   = self.sltp_mode_combo.currentText()

        if mode == "points":
            min_pts = self.connector.get_min_stop_points(symbol)
            if min_pts <= 0:
                return
            sl_val = round(min_pts * 1.2)
            tp_val = sl_val * 3

        else:  # mode devise
            volume  = self.volume_spin.value()
            min_str = self.connector.get_min_stop(symbol, volume, "devise")

            # Parser la valeur numérique depuis la string ex. "0.08 USD"
            try:
                min_val = float(min_str.split()[0])
            except (ValueError, IndexError):
                return

            if min_val <= 0:
                return

            sl_val = round(min_val * 1.2, 2)
            tp_val = round(sl_val * 3, 2)

        self.sl_spin.setValue(float(sl_val))
        self.tp_spin.setValue(float(tp_val))

    # ------------------------------------------------------------------
    # Min stop — mise à jour dynamique
    # ------------------------------------------------------------------
    def _update_min_stop(self):
        if not self.connector.is_connected():
            self.min_stop_label.setText("—")
            return
        symbol = self.symbol_combo.currentText().strip()
        volume = self.volume_spin.value()
        mode   = self.sltp_mode_combo.currentText()
        value  = self.connector.get_min_stop(symbol, volume, mode)
        self.min_stop_label.setText(value)

    # ------------------------------------------------------------------
    # [P2-5] Gestion du risque
    # ------------------------------------------------------------------
    def _on_risk_lot_toggle(self):
        enabled = self.risk_lot_chk.isChecked()
        self.risk_pct_spin.setEnabled(enabled)
        if enabled and not self.sltp_enabled_chk.isChecked():
            self.status_bar.showMessage(
                "Lot auto : active aussi le panneau SL/TP en mode 'points' "
                "— le calcul a besoin d'un SL.", 6000
            )
        self._update_risk_preview()

    def _compute_auto_volume(self, symbol: str):
        """
        Calcule le volume par % de risque pour `symbol`.
        Retourne un LotResult (ok=False → l'ordre doit être refusé,
        message explicatif inclus).
        """
        from core.risk_manager import LotResult  # import local : usage ponctuel

        if not self.sltp_enabled_chk.isChecked():
            return LotResult(False, 0.0, 0.0,
                             "Lot auto : active le panneau SL/TP (mode points).")
        if self.sltp_mode_combo.currentText() != "points":
            return LotResult(False, 0.0, 0.0,
                             "Lot auto : disponible uniquement en mode SL/TP "
                             "'points' (en mode devise le calcul serait circulaire).")
        sl_points = self.sl_spin.value()
        if sl_points <= 0:
            return LotResult(False, 0.0, 0.0, "Lot auto : SL en points requis (> 0).")

        account = self.connector.get_account_info()
        if account is None:
            return LotResult(False, 0.0, 0.0, "Lot auto : compte illisible.")
        sti = self.connector.get_symbol_trade_info(symbol)
        if sti is None:
            return LotResult(False, 0.0, 0.0, f"Lot auto : symbole {symbol} inconnu.")

        return compute_volume(account.balance, self.risk_pct_spin.value(),
                              sl_points, sti)

    def _update_risk_preview(self, *_):
        """Aperçu temps réel du lot qui serait envoyé (label du panneau)."""
        if not self.risk_lot_chk.isChecked():
            self.risk_preview_label.setText("Lot calculé : —")
            return
        if not self.connector.is_connected():
            self.risk_preview_label.setText("Lot calculé : (hors connexion)")
            return
        symbol = self.symbol_combo.currentText().strip()
        result = self._compute_auto_volume(symbol)
        if result.ok:
            self.risk_preview_label.setText(
                f"Lot calculé : {result.volume:g} (risque {result.risk_amount:.2f})"
            )
        else:
            self.risk_preview_label.setText("Lot calculé : impossible (voir statut)")
            self.status_bar.showMessage(result.message, 5000)

    def _on_risk_guard_toggle(self):
        enabled = self.risk_guard_chk.isChecked()
        self.risk_guard_spin.setEnabled(enabled)
        if enabled:
            # Armement : référence = équité courante si lisible,
            # sinon armement différé au prochain refresh sain.
            account = self.connector.get_account_info() \
                if self.connector.is_connected() else None
            if account is not None:
                self._loss_guard.arm(account.equity)
                self.risk_guard_label.setText("Session : armé (DD 0.00)")
                self.log.info("Stop session ARMÉ — référence équité %.2f, limite %.2f",
                              account.equity, self.risk_guard_spin.value())
            else:
                self._loss_guard.disarm()
                self.risk_guard_label.setText("Session : armement au retour connexion")
        else:
            # Désarmement = décision humaine → on déverrouille aussi.
            self._loss_guard.disarm()
            self._risk_locked = False
            self.risk_guard_label.setText("Session : —")
            self.log.info("Stop session désarmé (verrou levé).")

    def _check_session_guard(self, equity: float):
        """
        Appelé à chaque refresh sain. Arme en différé si nécessaire,
        met à jour l'affichage du drawdown, déclenche CLOSE ALL +
        verrou au franchissement de la limite (une seule fois).
        """
        if not self.risk_guard_chk.isChecked():
            return

        if not self._loss_guard.is_armed():
            self._loss_guard.arm(equity)
            self.log.info("Stop session ARMÉ (différé) — référence équité %.2f", equity)

        dd = self._loss_guard.drawdown(equity)
        limit = self.risk_guard_spin.value()

        if self._risk_locked:
            self.risk_guard_label.setText("Session : LIMITE ATTEINTE — verrouillé")
            return

        self.risk_guard_label.setText(f"Session : armé (DD {dd:+.2f} / {limit:.2f})")
        self.risk_guard_label.setStyleSheet(
            "padding:4px 8px; border:1px solid #555; border-radius:4px;"
            f"font-weight:bold; color:{'red' if dd > limit * 0.7 else 'inherit'};"
        )

        if self._loss_guard.check(equity, limit):
            self._risk_locked = True
            ok, fail, msg = self.connector.close_all()
            self.risk_guard_label.setText("Session : LIMITE ATTEINTE — verrouillé")
            self.risk_guard_label.setStyleSheet(
                "padding:4px 8px; border:1px solid #900; border-radius:4px;"
                "font-weight:bold; color:red;"
            )
            alert = (f"STOP SESSION : perte de {dd:.2f} ≥ limite {limit:.2f}. "
                     f"Close all : {msg} Trading verrouillé — décoche/recoche "
                     f"'Stop session' pour ré-armer.")
            self.status_bar.showMessage(alert, 15000)
            self.log.warning("STOP SESSION DÉCLENCHÉ — DD %.2f, limite %.2f. %s",
                             dd, limit, msg)
            box = QMessageBox(self)
            box.setWindowTitle("Stop de perte de session")
            box.setText(alert)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setModal(False)
            box.show()

    # ------------------------------------------------------------------
    # Étape 4 : watcher — fermeture auto par seuils gain / perte
    # ------------------------------------------------------------------
    def _on_watcher_toggle(self):
        enabled = self.watcher_enabled_chk.isChecked()
        if enabled:
            self.watcher.set_threshold(self.watcher_threshold_spin.value())
            self._apply_loss_threshold()
            self.watcher.start_watching()
            self.watcher_status_label.setText("Watcher : actif ✔")
            self.watcher_status_label.setStyleSheet(
                "padding:4px 10px; border:1px solid #555; border-radius:4px;"
                "font-weight:bold; color:green;"
            )
            self.log.info(
                "Watcher activé — gain=%.2f, perte=%s",
                self.watcher_threshold_spin.value(),
                f"{self.watcher_loss_spin.value():.2f}"
                if self.watcher_loss_chk.isChecked() else "désactivée",
            )
        else:
            self.watcher.stop_watching()
            self.watcher_status_label.setText("Watcher : inactif")
            self.watcher_status_label.setStyleSheet(
                "padding:4px 10px; border:1px solid #555; border-radius:4px;"
                "font-weight:bold;"
            )
            self.log.info("Watcher désactivé.")

    def _on_watcher_threshold_changed(self, value: float):
        self.watcher.set_threshold(value)

    def _on_watcher_loss_changed(self, *_):
        # Le spin n'est éditable que si la case est cochée.
        self.watcher_loss_spin.setEnabled(self.watcher_loss_chk.isChecked())
        self._apply_loss_threshold()

    def _apply_loss_threshold(self):
        """
        [P2-2] Transmet le seuil de perte au watcher : la valeur du spin
        si la case est cochée, 0.0 (= désactivé) sinon.

        hasattr() : compatibilité avec l'ancien position_watcher.py tant
        que sa mise à jour (set_loss_threshold) n'est pas déployée —
        l'UI fonctionne, seul le stop de perte reste inopérant.
        """
        if not hasattr(self.watcher, "set_loss_threshold"):
            if self.watcher_loss_chk.isChecked():
                self.status_bar.showMessage(
                    "Seuil de perte indisponible : mettez à jour "
                    "core/position_watcher.py (Phase 2).", 8000
                )
            return
        value = self.watcher_loss_spin.value() if self.watcher_loss_chk.isChecked() else 0.0
        self.watcher.set_loss_threshold(value)

    def _on_watcher_position_closed(self, ticket: int, symbol: str, profit: float):
        """Appelé (thread UI, via signal Qt) quand le watcher a fermé une position."""
        self._watcher_closed_count += 1
        self.watcher_count_label.setText(f"Fermetures auto : {self._watcher_closed_count}")
        self._partial_volumes.pop(ticket, None)
        kind = "profit atteint" if profit >= 0 else "perte max atteinte"
        self.status_bar.showMessage(
            f"Auto-close #{ticket} ({symbol}) — {kind} : {profit:+.2f}", 5000
        )
        self.log.info("AUTO-CLOSE #%d %s — %s : %+.2f", ticket, symbol, kind, profit)
        # Rafraîchit immédiatement le tableau plutôt que d'attendre le
        # prochain tick du QTimer (jusqu'à 1s de décalage sinon).
        self.refresh_data()

    def _on_watcher_close_failed(self, ticket: int, msg: str):
        if ticket:
            self.status_bar.showMessage(f"Auto-close #{ticket} échoué : {msg}", 6000)
            self.log.error("AUTO-CLOSE échoué #%d : %s", ticket, msg)
        else:
            self.status_bar.showMessage(f"Watcher : {msg}", 6000)
            self.log.error("Watcher : %s", msg)

    def _on_watcher_cycle_done(self, nb_positions: int):
        # Réservé pour un futur affichage détaillé (nb positions surveillées).
        pass

    # ------------------------------------------------------------------
    # Étape 5 : détecteur de figures chartistes W / M
    # ------------------------------------------------------------------
    def _current_pattern_symbols(self) -> list[str]:
        return [c.currentText().strip() for c in self.pattern_symbol_combos if c.currentText().strip()]

    def _on_pattern_toggle(self):
        enabled = self.pattern_enabled_chk.isChecked()
        if enabled:
            self.pattern_watcher.set_symbols(self._current_pattern_symbols())
            self.pattern_watcher.set_timeframe(self.pattern_tf_combo.currentText())
            self.pattern_watcher.start_watching()
            self.status_bar.showMessage("Détecteur de figures : actif.", 4000)
            self.log.info(
                "Détecteur activé — TF=%s, symboles=%s",
                self.pattern_tf_combo.currentText(),
                ", ".join(self._current_pattern_symbols()),
            )
        else:
            self.pattern_watcher.stop_watching()
            self.status_bar.showMessage("Détecteur de figures : arrêté.", 4000)
            self.log.info("Détecteur désactivé.")

    def _on_pattern_tf_changed(self, tf: str):
        self.pattern_watcher.set_timeframe(tf)

    def _on_pattern_symbols_changed(self):
        # Ne prend effet que si le watcher est actif — évite de recharger
        # à chaque frappe pendant l'édition d'un nom de symbole.
        if self.pattern_enabled_chk.isChecked():
            self.pattern_watcher.set_symbols(self._current_pattern_symbols())

    def _on_pattern_found(self, symbol: str, pattern_type: str,
                           neckline: float, point_a: float, point_c: float):
        # ── Log dans le tableau ──────────────────────────────────
        row = 0
        self.pattern_log.insertRow(row)
        now_str = datetime.now().strftime("%H:%M:%S")
        figure_label = "W (support)" if pattern_type == "W" else "M (résistance)"
        for col, value in enumerate([now_str, symbol, figure_label, f"{neckline:.5f}"]):
            item = QTableWidgetItem(value)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.pattern_log.setItem(row, col, item)
        # Limite le journal à 50 lignes
        while self.pattern_log.rowCount() > 50:
            self.pattern_log.removeRow(self.pattern_log.rowCount() - 1)

        self.status_bar.showMessage(
            f"Figure {figure_label} détectée sur {symbol} — neckline {neckline:.5f}", 8000
        )
        self.log.info(
            "SIGNAL %s sur %s — neckline=%.5f (A=%.5f, C=%.5f)",
            pattern_type, symbol, neckline, point_a, point_c,
        )
        self._trigger_pattern_alert(symbol, pattern_type, neckline)
        self._share_pattern_with_mql5(symbol, pattern_type, neckline)

    def _share_pattern_with_mql5(self, symbol: str, pattern_type: str, neckline: float):
        """
        [P1-4] Pont fichier vers l'EA TradeCalibrator_Drawer.mq5.

        Format d'une ligne : epoch_utc,symbole,type,neckline
        - Timestamp : epoch UTC (int). L'EA doit comparer avec TimeGMT()
          (et non TimeCurrent(), qui est en heure serveur du broker).
        - PURGE : à chaque écriture, les lignes plus vieilles que
          SHARED_FILE_MAX_AGE_H heures ou illisibles sont supprimées.
          Le fichier reste donc borné (au lieu de grossir indéfiniment
          en append pur), et l'EA n'a jamais à parser des signaux morts.
        """
        try:
            common_dir = os.path.join(
                os.environ["APPDATA"], "MetaQuotes", "Terminal", "Common", "Files"
            )
            os.makedirs(common_dir, exist_ok=True)
            shared_file = os.path.join(common_dir, "pattern_detections.txt")

            now_ts = int(datetime.now(timezone.utc).timestamp())
            max_age_s = SHARED_FILE_MAX_AGE_H * 3600

            # Relire les lignes encore valides
            kept: list[str] = []
            if os.path.exists(shared_file):
                with open(shared_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        parts = line.split(",")
                        if len(parts) != 4:
                            continue           # ligne corrompue → purgée
                        try:
                            ts = int(parts[0])
                        except ValueError:
                            continue           # timestamp illisible → purgée
                        if now_ts - ts <= max_age_s:
                            kept.append(line)

            kept.append(f"{now_ts},{symbol},{pattern_type},{neckline:.5f}")

            with open(shared_file, "w", encoding="utf-8") as f:
                f.write("\n".join(kept) + "\n")

        except Exception as e:
            self.status_bar.showMessage(f"Erreur écriture fichier partagé MQL5 : {e}", 5000)
            self.log.error("Pont MQL5 — écriture impossible : %s", e)

    def _on_pattern_scan_error(self, message: str):
        self.status_bar.showMessage(f"Détecteur de figures — erreur : {message}", 6000)
        self.log.error("Détecteur : %s", message)

    def _trigger_pattern_alert(self, symbol: str, pattern_type: str, neckline: float):
        """
        Déclenche les 3 canaux d'alerte : son, popup dans l'app,
        notification Windows. Chaque canal est protégé individuellement
        pour qu'un échec (ex. winotify indisponible) n'empêche pas
        les autres canaux de fonctionner.
        """
        figure_label = "W (double creux)" if pattern_type == "W" else "M (double sommet)"
        title = f"Figure {pattern_type} détectée — {symbol}"
        message = f"{figure_label} confirmée sur {symbol}\nRetest validé au niveau {neckline:.5f}"

        # 1) Son — [P1-5] joué dans un thread daemon : winsound.Beep est
        # BLOQUANT (~600 ms pour les deux tonalités) et gelait l'UI.
        def _beeps():
            try:
                winsound.Beep(1000, 300)
                winsound.Beep(1400, 300)
            except Exception:
                pass
        threading.Thread(target=_beeps, daemon=True).start()

        # 2) Notification Windows (toast)
        if _WINOTIFY_AVAILABLE:
            try:
                toast = Notification(
                    app_id="Trade Calibrator",
                    title=title,
                    msg=message,
                    duration="short",
                )
                toast.show()
            except Exception as e:
                self.status_bar.showMessage(f"Notification Windows indisponible : {e}", 5000)

        # 3) Popup non-modale dans l'app (ne bloque pas l'UI)
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(message)
        box.setIcon(QMessageBox.Icon.Information)
        box.setModal(False)
        box.show()

    # ------------------------------------------------------------------
    # Connexion
    # ------------------------------------------------------------------
    def try_connect(self):
        success, message = self.connector.connect()
        if success:
            self._set_connected_ui(True)
            self.status_bar.showMessage(message, 4000)
            self.log.info("Connexion MT5 : %s", message)
            self._load_symbols()
            self.refresh_data()
        else:
            self._set_connected_ui(False)
            self.status_bar.showMessage(message, 8000)
            self.log.warning("Connexion MT5 échouée : %s", message)
        self._health_ok = success
        # [P2-1] Le timer n'est plus arrêté en cas d'échec : c'est lui
        # qui porte la reconnexion automatique via check_health().

    def _set_connected_ui(self, connected: bool):
        if connected:
            self.status_label.setText("Statut : connecté ✔")
            self.status_label.setStyleSheet("font-weight:bold; color:green;")
        else:
            self.status_label.setText("Statut : non connecté ✘")
            self.status_label.setStyleSheet("font-weight:bold; color:red;")

    def _load_symbols(self):
        symbols = self.connector.get_all_symbols()
        current = self.symbol_combo.currentText()
        self.symbol_combo.blockSignals(True)
        self.symbol_combo.clear()
        self.symbol_combo.addItems(symbols)
        if current in symbols:
            self.symbol_combo.setCurrentText(current)
        elif "EURUSD" in symbols:
            self.symbol_combo.setCurrentText("EURUSD")
        self.symbol_combo.blockSignals(False)
        self.status_bar.showMessage(
            f"{len(symbols)} symboles chargés depuis le compte.", 4000
        )
        self._update_min_stop()

        # Étape 5 : peuple aussi les combos symboles du détecteur de figures
        symbol_set = set(symbols)
        for combo in self.pattern_symbol_combos:
            current = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(symbols)
            if current in symbol_set:
                combo.setCurrentText(current)
            combo.blockSignals(False)
            if current not in symbol_set:
                self.status_bar.showMessage(
                    f"Attention : symbole '{current}' introuvable chez le broker — "
                    f"corrige-le dans le panneau détecteur.", 8000
                )

    # ------------------------------------------------------------------
    # Rafraîchissement (QTimer 1 s — porte aussi le health-check [P2-1])
    # ------------------------------------------------------------------
    def refresh_data(self):
        # [P2-1] Contrôle réel de la connexion + reconnexion automatique.
        healthy, health_msg = self.connector.check_health(auto_reconnect=True)

        if not healthy:
            if self._health_ok:
                # Transition connecté → perdu : une seule notification.
                self._set_connected_ui(False)
                self.status_bar.showMessage(health_msg, 6000)
                self.log.warning("Santé MT5 : %s", health_msg)
                self._health_ok = False
            return

        if not self._health_ok:
            # Transition perdu → rétabli (reconnexion auto réussie).
            self._set_connected_ui(True)
            self.status_bar.showMessage(health_msg, 5000)
            self.log.info("Santé MT5 : %s", health_msg)
            self._health_ok = True
            self._load_symbols()   # la liste peut avoir changé

        account = self.connector.get_account_info()
        if account is None:
            self.status_bar.showMessage(
                f"Erreur lecture compte : {self.connector.get_last_error()}", 5000)
            return

        self.lbl_login.setText(f"Login : {account.login}  ({account.server})")
        self.lbl_balance.setText(f"Solde : {account.balance:.2f} {account.currency}")
        self.lbl_equity.setText(f"Équité : {account.equity:.2f} {account.currency}")
        self.lbl_margin_free.setText(f"Marge libre : {account.margin_free:.2f} {account.currency}")
        self.lbl_profit.setText(f"Profit flottant : {account.profit:+.2f} {account.currency}")

        color = "green" if account.profit > 0 else ("red" if account.profit < 0 else "inherit")
        self.lbl_profit.setStyleSheet(
            f"padding:6px 10px; border:1px solid #555; border-radius:4px; color:{color};"
        )

        # [P2-5] Stop de perte de session (armement différé, DD, déclenchement)
        self._check_session_guard(account.equity)

        at_on = self.connector.is_autotrading_enabled()
        if at_on:
            self.autotrading_label.setText("AutoTrading : ON ✔")
            self.autotrading_label.setStyleSheet(
                "font-weight:bold; padding:4px 10px;"
                "border:1px solid #555; border-radius:4px; color:green;"
            )
        else:
            self.autotrading_label.setText("AutoTrading : OFF ✘")
            self.autotrading_label.setStyleSheet(
                "font-weight:bold; padding:4px 10px;"
                "border:1px solid #555; border-radius:4px; color:red;"
            )

        tooltip = "" if at_on else "Activez le bouton AutoTrading dans MT5"
        # [P2-5] Verrou de risque : BUY/SELL bloqués après déclenchement
        # du stop session. CLOSE ALL reste TOUJOURS disponible (on doit
        # pouvoir sortir du marché même verrouillé).
        open_allowed = at_on and not self._risk_locked
        open_tooltip = tooltip if at_on else tooltip
        if self._risk_locked:
            open_tooltip = "Stop session déclenché — ré-arme le guard pour trader"
        for btn in (self.buy_btn, self.sell_btn):
            btn.setEnabled(open_allowed)
            btn.setToolTip(open_tooltip)
        self.close_all_btn.setEnabled(at_on)
        self.close_all_btn.setToolTip(tooltip)

        positions = self.connector.get_open_positions()

        # Nettoyer les tickets disparus du dictionnaire de volumes partiels
        active_tickets = {pos.ticket for pos in positions}
        self._partial_volumes = {
            t: v for t, v in self._partial_volumes.items()
            if t in active_tickets
        }

        self.table.setRowCount(len(positions))

        for row, pos in enumerate(positions):
            # ── Colonnes texte (0-8) — [P1-6] TP en colonne 7 ─────────
            values = [
                str(pos.ticket), pos.symbol, pos.type,
                f"{pos.volume:.2f}", f"{pos.price_open:.5f}",
                f"{pos.price_current:.5f}",
                f"{pos.sl:.5f}" if pos.sl else "-",
                f"{pos.tp:.5f}" if pos.tp else "-",
                f"{pos.profit:+.2f}",
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if col == 8:   # colonne Profit ([P1-6] : décalée de 7 → 8)
                    item.setForeground(
                        QColor("green") if pos.profit > 0 else QColor("red")
                    )
                self.table.setItem(row, col, item)

            # ── Colonne 9 : Vol. à fermer (QDoubleSpinBox) ───────────
            # On mémorise la valeur saisie par l'utilisateur entre deux
            # rafraîchissements pour ne pas écraser sa saisie en cours.
            ticket = pos.ticket
            saved_vol = self._partial_volumes.get(ticket, pos.volume)
            # Si le volume de la position a diminué (clôture partielle),
            # on ajuste le maximum et on recadre la valeur si besoin.
            saved_vol = min(saved_vol, pos.volume)

            vol_spin = QDoubleSpinBox()
            vol_spin.setRange(0.01, pos.volume)
            vol_spin.setSingleStep(0.01)
            vol_spin.setDecimals(2)
            vol_spin.setValue(saved_vol)
            vol_spin.setEnabled(at_on)
            vol_spin.setToolTip(
                f"Volume à fermer (max {pos.volume:.2f} lot(s))"
            )
            # Mémoriser la valeur à chaque changement
            vol_spin.valueChanged.connect(
                lambda val, t=ticket: self._partial_volumes.__setitem__(t, val)
            )
            self.table.setCellWidget(row, 9, vol_spin)

            # ── Colonne 10 : bouton Close partiel ────────────────────
            partial_btn = QPushButton("½ Close")
            partial_btn.setEnabled(at_on)
            partial_btn.setToolTip(tooltip if not at_on else "Fermer le volume saisi")
            partial_btn.setStyleSheet(
                "background:#e67e22; color:white; border-radius:4px;"
                "padding:3px 8px; font-weight:bold;"
            )
            partial_btn.clicked.connect(
                lambda _, t=ticket: self.on_close_partial(t)
            )
            self.table.setCellWidget(row, 10, partial_btn)

            # ── Colonne 11 : bouton Close total ──────────────────────
            close_btn = QPushButton("Close")
            close_btn.setEnabled(at_on)
            close_btn.setToolTip(tooltip)
            close_btn.setStyleSheet(
                "background:#8e44ad; color:white; border-radius:4px; padding:3px 8px;"
            )
            close_btn.clicked.connect(
                lambda _, t=ticket: self.on_close_single(t)
            )
            self.table.setCellWidget(row, 11, close_btn)

    # ------------------------------------------------------------------
    # Helpers SL/TP
    # ------------------------------------------------------------------
    def _get_sl_tp_prices(self, symbol: str, direction: str,
                           entry_price: float, volume: float) -> tuple[float, float]:
        if not self.sltp_enabled_chk.isChecked():
            return 0.0, 0.0

        mode     = self.sltp_mode_combo.currentText()
        sl_value = self.sl_spin.value()
        tp_value = self.tp_spin.value()

        sl_price, tp_price = self.connector.compute_sl_tp(
            symbol=symbol,
            direction=direction,
            entry_price=entry_price,
            sl_value=sl_value,
            tp_value=tp_value,
            volume=volume,
            mode=mode,
        )

        if sl_price == 0.0 and tp_price == 0.0:
            self.status_bar.showMessage(
                "Avertissement : calcul SL/TP impossible pour ce symbole.", 5000
            )

        return sl_price, tp_price

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _risk_checks_before_order(self, symbol: str) -> bool:
        """
        [P2-5] Contrôles de risque avant toute ouverture d'ordre.
        Retourne False (avec message) si l'ordre doit être refusé.
        Dans l'ordre : verrou session → plafond de positions → lot auto
        (qui écrit le volume calculé dans le spinbox Volume).
        """
        # 1) Verrou après stop de session (défense en profondeur : les
        # boutons sont déjà désactivés, mais un signal peut arriver
        # avant le refresh).
        if self._risk_locked:
            self.status_bar.showMessage(
                "Trading verrouillé (stop session déclenché). "
                "Ré-arme le guard pour reprendre.", 6000)
            return False

        # 2) Plafond de positions simultanées
        max_pos = int(self.risk_maxpos_spin.value())
        if max_pos > 0:
            open_count = len(self.connector.get_open_positions())
            if max_positions_reached(open_count, max_pos):
                self.status_bar.showMessage(
                    f"Ordre refusé : {open_count} position(s) ouverte(s), "
                    f"plafond fixé à {max_pos}.", 6000)
                self.log.info("Ordre refusé (max positions %d atteint).", max_pos)
                return False

        # 3) Lot automatique par % de risque
        if self.risk_lot_chk.isChecked():
            result = self._compute_auto_volume(symbol)
            if not result.ok:
                self.status_bar.showMessage(f"Ordre refusé — {result.message}", 8000)
                self.log.info("Ordre refusé (lot auto) : %s", result.message)
                return False
            self.volume_spin.setValue(result.volume)
            self.status_bar.showMessage(result.message, 4000)
            self.log.info("Lot auto %s : %s", symbol, result.message)

        return True

    def on_buy(self):
        symbol = self.symbol_combo.currentText().strip()
        if not self._risk_checks_before_order(symbol):     # [P2-5]
            return
        volume = self.volume_spin.value()
        # [P1-2] Tick via le connecteur (sérialisé) — plus d'appel mt5.* direct.
        tick   = self.connector.get_tick(symbol)
        entry  = tick.ask if tick else 0.0
        sl, tp = self._get_sl_tp_prices(symbol, "BUY", entry, volume)
        success, msg = self.connector.buy(symbol, volume, sl=sl, tp=tp)
        self.status_bar.showMessage(msg, 5000)
        if success:
            self.log.info("ORDRE BUY %s %.2f lot — %s", symbol, volume, msg)
            self.refresh_data()
        else:
            self.log.error("ORDRE BUY %s %.2f lot ÉCHOUÉ — %s", symbol, volume, msg)

    def on_sell(self):
        symbol = self.symbol_combo.currentText().strip()
        if not self._risk_checks_before_order(symbol):     # [P2-5]
            return
        volume = self.volume_spin.value()
        # [P1-2] Tick via le connecteur (sérialisé) — plus d'appel mt5.* direct.
        tick   = self.connector.get_tick(symbol)
        entry  = tick.bid if tick else 0.0
        sl, tp = self._get_sl_tp_prices(symbol, "SELL", entry, volume)
        success, msg = self.connector.sell(symbol, volume, sl=sl, tp=tp)
        self.status_bar.showMessage(msg, 5000)
        if success:
            self.log.info("ORDRE SELL %s %.2f lot — %s", symbol, volume, msg)
            self.refresh_data()
        else:
            self.log.error("ORDRE SELL %s %.2f lot ÉCHOUÉ — %s", symbol, volume, msg)

    def on_close_partial(self, ticket: int):
        """
        Lit le volume dans le spinbox mémorisé pour ce ticket
        et envoie une clôture partielle.
        """
        # Récupère le widget spinbox de la ligne correspondante
        vol = self._partial_volumes.get(ticket)
        if vol is None:
            self.status_bar.showMessage(
                f"Impossible de lire le volume pour #{ticket}.", 4000
            )
            return
        success, msg = self.connector.close_partial(ticket, vol)
        self.status_bar.showMessage(msg, 5000)
        if success:
            self.log.info("CLOSE PARTIEL #%d — %s", ticket, msg)
            # Réinitialiser le volume mémorisé après clôture partielle
            self._partial_volumes.pop(ticket, None)
            self.refresh_data()
        else:
            self.log.error("CLOSE PARTIEL #%d ÉCHOUÉ — %s", ticket, msg)

    def on_close_single(self, ticket: int):
        success, msg = self.connector.close_position(ticket)
        self.status_bar.showMessage(msg, 5000)
        if success:
            self.log.info("CLOSE #%d — %s", ticket, msg)
            self._partial_volumes.pop(ticket, None)
            self.refresh_data()
        else:
            self.log.error("CLOSE #%d ÉCHOUÉ — %s", ticket, msg)

    def on_close_all(self):
        ok, fail, msg = self.connector.close_all()
        self.status_bar.showMessage(msg, 6000)
        self.log.info("CLOSE ALL — %s", msg)
        self._partial_volumes.clear()
        self.refresh_data()

    def closeEvent(self, event):
        self._save_settings()                       # [P2-3]
        self.watcher.request_stop()
        self.watcher.wait(2000)  # attend jusqu'à 2s l'arrêt propre du thread
        self.pattern_watcher.request_stop()
        self.pattern_watcher.wait(2000)
        self.connector.disconnect()
        self.log.info("Fermeture de l'application.")
        event.accept()


def run():
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    run()
