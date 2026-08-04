"""
ui/main_window.py

Orchestrateur de l'interface. Construit le connecteur MT5, les deux
threads de surveillance (PositionWatcher, PatternWatcher) et le garde-
fou de perte de session, assemble les panneaux de ui/panels/ (chacun
responsable de sa propre présentation et de ses propres widgets), et
câble leurs signaux vers la logique métier qui reste ici : contrôles
de risque avant ordre, armement/déclenchement du stop de session,
démarrage/arrêt des watchers, rafraîchissement périodique (QTimer 1 s
qui porte aussi le health-check MT5 et la reconnexion automatique),
persistance QSettings, journal fichier rotatif, pont vers l'EA MQL5.

Règle de sécurité à préserver dans tout ajout futur : les cases
"Activer" des automatismes (watcher, détecteur de figures, stop de
session) ne sont JAMAIS restaurées au démarrage — voir
_load_settings() et le load_settings() de chaque panneau concerné.
"""

import sys
import logging
import threading
import winsound
from logging.handlers import RotatingFileHandler
from pathlib import Path
from datetime import datetime

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QStatusBar, QMessageBox,
)
from PyQt6.QtCore import QTimer, QSettings

try:
    from winotify import Notification
    _WINOTIFY_AVAILABLE = True
except ImportError:
    _WINOTIFY_AVAILABLE = False

from core.mt5_connector import MT5Connector
from core.position_watcher import PositionWatcher
from core.pattern_watcher import PatternWatcher
from core.pattern_detector import SetupKind
from core.risk_manager import (
    compute_volume, SessionLossGuard, max_positions_reached,
)
from utils.mql5_bridge import share_pattern_with_mql5
from ui.panels.common import separator
from ui.panels.status_panel import StatusPanel
from ui.panels.positions_panel import PositionsPanel
from ui.panels.trade_panel import TradePanel
from ui.panels.sltp_panel import SltpPanel
from ui.panels.risk_panel import RiskPanel
from ui.panels.watcher_panel import WatcherPanel
from ui.panels.pattern_panel import PatternPanel, DEFAULT_PATTERN_SYMBOLS

REFRESH_INTERVAL_MS = 1000
WATCHER_POLL_MS = 250
PATTERN_SCAN_INTERVAL_S = 60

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
        self.pattern_watcher.setup_found.connect(self._on_setup_found)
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

        # ── Statut connexion + badge DÉMO/RÉEL + AutoTrading + compte ──
        self.status_panel = StatusPanel()
        self.status_panel.reconnect_clicked.connect(self.try_connect)
        root.addWidget(self.status_panel)

        root.addWidget(separator())

        # ── Panneau de trading ────────────────────────────────────────
        self.trade_panel = TradePanel()
        self.trade_panel.symbol_changed.connect(self._update_min_stop)
        self.trade_panel.symbol_changed.connect(self._reset_sl_tp_to_min)
        self.trade_panel.symbol_changed.connect(self._update_risk_preview)
        self.trade_panel.volume_changed.connect(self._update_min_stop)
        self.trade_panel.volume_changed.connect(self._reset_sl_tp_to_min)
        self.trade_panel.buy_clicked.connect(self.on_buy)
        self.trade_panel.sell_clicked.connect(self.on_sell)
        self.trade_panel.close_all_clicked.connect(self.on_close_all)
        root.addWidget(self.trade_panel)

        # ── Panneau SL/TP automatique ─────────────────────────────────
        self.sltp_panel = SltpPanel()
        self.sltp_panel.enabled_toggled.connect(self._on_sltp_toggle)
        self.sltp_panel.enabled_toggled.connect(self._update_risk_preview)
        self.sltp_panel.mode_changed.connect(self._update_min_stop)
        self.sltp_panel.mode_changed.connect(self._reset_sl_tp_to_min)
        self.sltp_panel.mode_changed.connect(self._update_risk_preview)
        self.sltp_panel.sl_changed.connect(self._update_risk_preview)
        root.addWidget(self.sltp_panel)

        # ── Panneau [P2-5] : gestion du risque ─────────────────────────
        self.risk_panel = RiskPanel()
        self.risk_panel.lot_auto_toggled.connect(self._on_risk_lot_toggle)
        self.risk_panel.risk_pct_changed.connect(self._update_risk_preview)
        self.risk_panel.guard_toggled.connect(self._on_risk_guard_toggle)
        root.addWidget(self.risk_panel)

        # L'aperçu du lot auto dépend du symbole, du SL, du mode et de
        # l'activation SL/TP → rafraîchi sur chacun de ces signaux
        # (symbol_changed câblé avec TradePanel, sl/mode/enabled avec SltpPanel,
        # risk_pct_changed câblé avec RiskPanel ci-dessus).

        # ── Panneau Étape 4 : fermeture auto par seuils ────────────────
        self.watcher_panel = WatcherPanel()
        self.watcher_panel.enabled_toggled.connect(self._on_watcher_toggle)
        self.watcher_panel.profit_threshold_changed.connect(self._on_watcher_threshold_changed)
        self.watcher_panel.loss_toggled.connect(self._apply_loss_threshold)
        self.watcher_panel.loss_threshold_changed.connect(self._apply_loss_threshold)
        # Applique le seuil par défaut au watcher dès la construction
        self.watcher.set_threshold(self.watcher_panel.profit_threshold())
        root.addWidget(self.watcher_panel)

        # ── Panneau Étape 5 : détecteur de figures chartistes W / M ────
        self.pattern_panel = PatternPanel()
        self.pattern_panel.enabled_toggled.connect(self._on_pattern_toggle)
        self.pattern_panel.timeframe_changed.connect(self._on_pattern_tf_changed)
        self.pattern_panel.symbols_changed.connect(self._on_pattern_symbols_changed)
        root.addWidget(self.pattern_panel)

        # ── Tableau des positions ([P1-6] : + colonne TP) ───────────────
        self.positions_panel = PositionsPanel()
        self.positions_panel.close_partial_requested.connect(self.on_close_partial)
        self.positions_panel.close_single_requested.connect(self.on_close_single)
        root.addWidget(self.positions_panel)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)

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
        self.trade_panel.load_settings(s)

        # Panneau SL/TP
        self.sltp_panel.load_settings(s)

        # Panneau watcher (valeurs uniquement, jamais l'activation)
        self.watcher_panel.load_settings(s)

        # [P2-5] Panneau risque : le lot auto est restaurable (il ne fait
        # qu'encadrer les ordres MANUELS), mais le stop de session ne se
        # ré-arme JAMAIS seul (déclenche un close_all → automatisme).
        self.risk_panel.load_settings(s)

        # Panneau détecteur (valeurs uniquement, jamais l'activation)
        self.pattern_panel.load_settings(s)

        self.log.info("Réglages restaurés (QSettings).")

    def _save_settings(self):
        s = QSettings(SETTINGS_ORG, SETTINGS_APP)
        s.setValue("window/geometry", self.saveGeometry())

        self.trade_panel.save_settings(s)

        self.sltp_panel.save_settings(s)

        self.watcher_panel.save_settings(s)

        self.risk_panel.save_settings(s)

        self.pattern_panel.save_settings(s)

        self.log.info("Réglages sauvegardés (QSettings).")

    # ------------------------------------------------------------------
    # Helpers SL/TP
    # ------------------------------------------------------------------
    def _on_sltp_toggle(self, enabled: bool):
        """Le grisage des sous-widgets est géré par SltpPanel lui-même ;
        ici on ne garde que la décision métier (recalage au minimum)."""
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

        symbol = self.trade_panel.current_symbol()
        mode   = self.sltp_panel.mode()

        if mode == "points":
            min_pts = self.connector.get_min_stop_points(symbol)
            if min_pts <= 0:
                return
            sl_val = round(min_pts * 1.2)
            tp_val = sl_val * 3

        else:  # mode devise
            volume  = self.trade_panel.current_volume()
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

        self.sltp_panel.set_sl_tp(sl_val, tp_val)

    # ------------------------------------------------------------------
    # Min stop — mise à jour dynamique
    # ------------------------------------------------------------------
    def _update_min_stop(self):
        if not self.connector.is_connected():
            self.sltp_panel.set_min_stop_text("—")
            return
        symbol = self.trade_panel.current_symbol()
        volume = self.trade_panel.current_volume()
        mode   = self.sltp_panel.mode()
        value  = self.connector.get_min_stop(symbol, volume, mode)
        self.sltp_panel.set_min_stop_text(value)

    # ------------------------------------------------------------------
    # [P2-5] Gestion du risque
    # ------------------------------------------------------------------
    def _on_risk_lot_toggle(self, enabled: bool):
        """Le grisage du spin % reste géré par RiskPanel ; ici seulement
        le message d'aide et le rafraîchissement de l'aperçu."""
        if enabled and not self.sltp_panel.is_enabled():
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

        if not self.sltp_panel.is_enabled():
            return LotResult(False, 0.0, 0.0,
                             "Lot auto : active le panneau SL/TP (mode points).")
        if self.sltp_panel.mode() != "points":
            return LotResult(False, 0.0, 0.0,
                             "Lot auto : disponible uniquement en mode SL/TP "
                             "'points' (en mode devise le calcul serait circulaire).")
        sl_points = self.sltp_panel.sl_value()
        if sl_points <= 0:
            return LotResult(False, 0.0, 0.0, "Lot auto : SL en points requis (> 0).")

        account = self.connector.get_account_info()
        if account is None:
            return LotResult(False, 0.0, 0.0, "Lot auto : compte illisible.")
        sti = self.connector.get_symbol_trade_info(symbol)
        if sti is None:
            return LotResult(False, 0.0, 0.0, f"Lot auto : symbole {symbol} inconnu.")

        return compute_volume(account.balance, self.risk_panel.risk_pct(),
                              sl_points, sti)

    def _update_risk_preview(self, *_):
        """Aperçu temps réel du lot qui serait envoyé (label du panneau)."""
        if not self.risk_panel.is_lot_auto_enabled():
            self.risk_panel.set_preview_text("Lot calculé : —")
            return
        if not self.connector.is_connected():
            self.risk_panel.set_preview_text("Lot calculé : (hors connexion)")
            return
        symbol = self.trade_panel.current_symbol()
        result = self._compute_auto_volume(symbol)
        if result.ok:
            self.risk_panel.set_preview_text(
                f"Lot calculé : {result.volume:g} (risque {result.risk_amount:.2f})"
            )
        else:
            self.risk_panel.set_preview_text("Lot calculé : impossible (voir statut)")
            self.status_bar.showMessage(result.message, 5000)

    def _on_risk_guard_toggle(self, enabled: bool):
        """Le grisage du spin limite reste géré par RiskPanel ; ici la
        décision d'armement/désarmement du garde-fou (core/risk_manager)."""
        if enabled:
            # Armement : référence = équité courante si lisible,
            # sinon armement différé au prochain refresh sain.
            account = self.connector.get_account_info() \
                if self.connector.is_connected() else None
            if account is not None:
                self._loss_guard.arm(account.equity)
                self.risk_panel.set_guard_armed("Session : armé (DD 0.00)", elevated=False)
                self.log.info("Stop session ARMÉ — référence équité %.2f, limite %.2f",
                              account.equity, self.risk_panel.guard_limit())
            else:
                self._loss_guard.disarm()
                self.risk_panel.set_guard_neutral("Session : armement au retour connexion")
        else:
            # Désarmement = décision humaine → on déverrouille aussi.
            self._loss_guard.disarm()
            self._risk_locked = False
            self.risk_panel.set_guard_neutral("Session : —")
            self.log.info("Stop session désarmé (verrou levé).")

    def _check_session_guard(self, equity: float):
        """
        Appelé à chaque refresh sain. Arme en différé si nécessaire,
        met à jour l'affichage du drawdown, déclenche CLOSE ALL +
        verrou au franchissement de la limite (une seule fois).
        """
        if not self.risk_panel.is_guard_enabled():
            return

        if not self._loss_guard.is_armed():
            self._loss_guard.arm(equity)
            self.log.info("Stop session ARMÉ (différé) — référence équité %.2f", equity)

        dd = self._loss_guard.drawdown(equity)
        limit = self.risk_panel.guard_limit()

        if self._risk_locked:
            self.risk_panel.set_guard_triggered("Session : LIMITE ATTEINTE — verrouillé")
            return

        self.risk_panel.set_guard_armed(
            f"Session : armé (DD {dd:+.2f} / {limit:.2f})", elevated=dd > limit * 0.7
        )

        if self._loss_guard.check(equity, limit):
            self._risk_locked = True
            ok, fail, msg = self.connector.close_all()
            self.risk_panel.set_guard_triggered("Session : LIMITE ATTEINTE — verrouillé")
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
    def _on_watcher_toggle(self, enabled: bool):
        if enabled:
            self.watcher.set_threshold(self.watcher_panel.profit_threshold())
            self._apply_loss_threshold()
            self.watcher.start_watching()
            self.watcher_panel.set_status("Watcher : actif ✔", active=True)
            self.log.info(
                "Watcher activé — gain=%.2f, perte=%s",
                self.watcher_panel.profit_threshold(),
                f"{self.watcher_panel.loss_threshold():.2f}"
                if self.watcher_panel.is_loss_enabled() else "désactivée",
            )
        else:
            self.watcher.stop_watching()
            self.watcher_panel.set_status("Watcher : inactif", active=False)
            self.log.info("Watcher désactivé.")

    def _on_watcher_threshold_changed(self, value: float):
        self.watcher.set_threshold(value)

    def _apply_loss_threshold(self, *_):
        """
        [P2-2] Transmet le seuil de perte au watcher : la valeur du spin
        si la case est cochée, 0.0 (= désactivé) sinon. Appelée sur les
        signaux loss_toggled ET loss_threshold_changed de WatcherPanel
        (d'où le *_ : les deux signaux ne portent pas le même type).

        hasattr() : compatibilité avec l'ancien position_watcher.py tant
        que sa mise à jour (set_loss_threshold) n'est pas déployée —
        l'UI fonctionne, seul le stop de perte reste inopérant.
        """
        if not hasattr(self.watcher, "set_loss_threshold"):
            if self.watcher_panel.is_loss_enabled():
                self.status_bar.showMessage(
                    "Seuil de perte indisponible : mettez à jour "
                    "core/position_watcher.py (Phase 2).", 8000
                )
            return
        value = self.watcher_panel.loss_threshold() if self.watcher_panel.is_loss_enabled() else 0.0
        self.watcher.set_loss_threshold(value)

    def _on_watcher_position_closed(self, identifier: int, symbol: str, profit: float):
        """Appelé (thread UI, via signal Qt) quand le watcher a fermé une position."""
        self._watcher_closed_count += 1
        self.watcher_panel.set_closed_count(self._watcher_closed_count)
        self.positions_panel.forget_partial_volume(identifier)
        kind = "profit atteint" if profit >= 0 else "perte max atteinte"
        self.status_bar.showMessage(
            f"Auto-close #{identifier} ({symbol}) — {kind} : {profit:+.2f}", 5000
        )
        self.log.info("AUTO-CLOSE #%d %s — %s : %+.2f", identifier, symbol, kind, profit)
        # Rafraîchit immédiatement le tableau plutôt que d'attendre le
        # prochain tick du QTimer (jusqu'à 1s de décalage sinon).
        self.refresh_data()

    def _on_watcher_close_failed(self, identifier: int, msg: str):
        if identifier:
            self.status_bar.showMessage(f"Auto-close #{identifier} échoué : {msg}", 6000)
            self.log.error("AUTO-CLOSE échoué #%d : %s", identifier, msg)
        else:
            self.status_bar.showMessage(f"Watcher : {msg}", 6000)
            self.log.error("Watcher : %s", msg)

    def _on_watcher_cycle_done(self, nb_positions: int):
        # Réservé pour un futur affichage détaillé (nb positions surveillées).
        pass

    # ------------------------------------------------------------------
    # Étape 5 : détecteur de figures chartistes W / M
    # ------------------------------------------------------------------
    def _on_pattern_toggle(self, enabled: bool):
        if enabled:
            self.pattern_watcher.set_symbols(self.pattern_panel.symbols())
            self.pattern_watcher.set_timeframe(self.pattern_panel.timeframe())
            self.pattern_watcher.start_watching()
            self.status_bar.showMessage("Détecteur de figures : actif.", 4000)
            self.log.info(
                "Détecteur activé — TF=%s, symboles=%s",
                self.pattern_panel.timeframe(),
                ", ".join(self.pattern_panel.symbols()),
            )
        else:
            self.pattern_watcher.stop_watching()
            self.status_bar.showMessage("Détecteur de figures : arrêté.", 4000)
            self.log.info("Détecteur désactivé.")

    def _on_pattern_tf_changed(self, tf: str):
        self.pattern_watcher.set_timeframe(tf)

    def _on_pattern_symbols_changed(self, symbols: list):
        # Ne prend effet que si le watcher est actif — évite de recharger
        # à chaque frappe pendant l'édition d'un nom de symbole.
        if self.pattern_panel.is_enabled():
            self.pattern_watcher.set_symbols(symbols)

    def _on_setup_found(self, symbol: str, setup):
        """
        Reçoit un Setup complet (scan_setups()) plutôt que des floats
        éclatés — cf. commentaire dans core/pattern_watcher.py sur le
        choix de pyqtSignal(str, object).
        """
        kind_label = "Retournement" if setup.kind == SetupKind.REVERSAL_WARNING else "Continuation"
        trend_label = setup.trend.value
        confluence_label = setup.confluence.value

        if setup.label == "RANGE":
            level_str = f"{setup.signal.floor.level:.5f} / {setup.signal.ceiling.level:.5f}"
        else:
            level_str = f"{setup.key_price:.5f}"

        # ── Log dans le tableau ──────────────────────────────────
        now_str = datetime.now().strftime("%H:%M:%S")
        self.pattern_panel.add_log_row(
            now_str, symbol, kind_label, setup.label, trend_label, confluence_label, level_str
        )

        self.status_bar.showMessage(
            f"{kind_label} {setup.label} sur {symbol} (tendance {trend_label}, "
            f"{confluence_label.lower()}) — {level_str}", 8000
        )
        self.log.info(
            "SETUP %s %s sur %s — tendance=%s confluence=%s niveau=%s",
            kind_label, setup.label, symbol, trend_label, confluence_label, level_str,
        )
        self._trigger_setup_alert(symbol, setup, kind_label, level_str)

        # Le pont MQL5 ne sait dessiner qu'une neckline plate pour
        # l'instant : on ne partage que W/M, comme avant. Étendre l'EA
        # pour ETE/drapeaux/range est un chantier à part (décidé avec
        # l'utilisateur, cf. discussion de branchement).
        if setup.label in ("W", "M"):
            self._share_pattern_with_mql5(symbol, setup.label, setup.signal.neckline_price)

    def _share_pattern_with_mql5(self, symbol: str, pattern_type: str, neckline: float):
        """
        [P1-4] Pont fichier vers l'EA TradeCalibrator_Drawer.mq5.
        Logique pure (écriture + purge) déplacée dans utils/mql5_bridge.py ;
        cette méthode ne garde que la gestion d'erreur côté UI.
        """
        try:
            share_pattern_with_mql5(symbol, pattern_type, neckline, SHARED_FILE_MAX_AGE_H)
        except Exception as e:
            self.status_bar.showMessage(f"Erreur écriture fichier partagé MQL5 : {e}", 5000)
            self.log.error("Pont MQL5 — écriture impossible : %s", e)

    def _on_pattern_scan_error(self, message: str):
        self.status_bar.showMessage(f"Détecteur de figures — erreur : {message}", 6000)
        self.log.error("Détecteur : %s", message)

    def _trigger_setup_alert(self, symbol: str, setup, kind_label: str, level_str: str):
        """
        Déclenche les 3 canaux d'alerte : son, popup dans l'app,
        notification Windows. Chaque canal est protégé individuellement
        pour qu'un échec (ex. winotify indisponible) n'empêche pas
        les autres canaux de fonctionner.
        """
        title = f"{setup.label} détecté — {symbol}"
        message = (
            f"{kind_label} : {setup.label} sur {symbol}\n"
            f"Tendance {setup.trend.value} — niveau {level_str}"
        )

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
            self.status_panel.set_connection_status(True)
            self.status_bar.showMessage(message, 4000)
            self.log.info("Connexion MT5 : %s", message)
            self._load_symbols()
            self.refresh_data()
        else:
            self.status_panel.set_connection_status(False)
            self.status_bar.showMessage(message, 8000)
            self.log.warning("Connexion MT5 échouée : %s", message)
        self._health_ok = success
        # [P2-1] Le timer n'est plus arrêté en cas d'échec : c'est lui
        # qui porte la reconnexion automatique via check_health().

    def _load_symbols(self):
        symbols = self.connector.get_all_symbols()
        self.trade_panel.set_symbols(symbols)
        self.status_bar.showMessage(
            f"{len(symbols)} symboles chargés depuis le compte.", 4000
        )
        self._update_min_stop()

        # Étape 5 : peuple aussi les combos symboles du détecteur de figures
        unknown = self.pattern_panel.set_symbol_options(symbols)
        for sym in unknown:
            self.status_bar.showMessage(
                f"Attention : symbole '{sym}' introuvable chez le broker — "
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
                self.status_panel.set_connection_status(False)
                self.status_bar.showMessage(health_msg, 6000)
                self.log.warning("Santé MT5 : %s", health_msg)
                self._health_ok = False
            return

        if not self._health_ok:
            # Transition perdu → rétabli (reconnexion auto réussie).
            self.status_panel.set_connection_status(True)
            self.status_bar.showMessage(health_msg, 5000)
            self.log.info("Santé MT5 : %s", health_msg)
            self._health_ok = True
            self._load_symbols()   # la liste peut avoir changé

        account = self.connector.get_account_info()
        if account is None:
            self.status_bar.showMessage(
                f"Erreur lecture compte : {self.connector.get_last_error()}", 5000)
            return

        self.status_panel.set_account_info(account)

        # [P2-5] Stop de perte de session (armement différé, DD, déclenchement)
        self._check_session_guard(account.equity)

        at_on = self.connector.is_autotrading_enabled()
        self.status_panel.set_autotrading(at_on)

        tooltip = "" if at_on else "Activez le bouton AutoTrading dans MT5"
        # [P2-5] Verrou de risque : BUY/SELL bloqués après déclenchement
        # du stop session. CLOSE ALL reste TOUJOURS disponible (on doit
        # pouvoir sortir du marché même verrouillé).
        open_allowed = at_on and not self._risk_locked
        open_tooltip = tooltip if at_on else tooltip
        if self._risk_locked:
            open_tooltip = "Stop session déclenché — ré-arme le guard pour trader"
        self.trade_panel.set_order_buttons_enabled(open_allowed, at_on, open_tooltip, tooltip)

        positions = self.connector.get_open_positions()
        self.positions_panel.set_positions(positions, at_on, tooltip)

    # ------------------------------------------------------------------
    # Helpers SL/TP
    # ------------------------------------------------------------------
    def _get_sl_tp_prices(self, symbol: str, direction: str,
                           entry_price: float, volume: float) -> tuple[float, float]:
        if not self.sltp_panel.is_enabled():
            return 0.0, 0.0

        mode     = self.sltp_panel.mode()
        sl_value = self.sltp_panel.sl_value()
        tp_value = self.sltp_panel.tp_value()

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
        max_pos = self.risk_panel.max_positions()
        if max_pos > 0:
            open_count = len(self.connector.get_open_positions())
            if max_positions_reached(open_count, max_pos):
                self.status_bar.showMessage(
                    f"Ordre refusé : {open_count} position(s) ouverte(s), "
                    f"plafond fixé à {max_pos}.", 6000)
                self.log.info("Ordre refusé (max positions %d atteint).", max_pos)
                return False

        # 3) Lot automatique par % de risque
        if self.risk_panel.is_lot_auto_enabled():
            result = self._compute_auto_volume(symbol)
            if not result.ok:
                self.status_bar.showMessage(f"Ordre refusé — {result.message}", 8000)
                self.log.info("Ordre refusé (lot auto) : %s", result.message)
                return False
            self.trade_panel.set_volume(result.volume)
            self.status_bar.showMessage(result.message, 4000)
            self.log.info("Lot auto %s : %s", symbol, result.message)

        return True

    def on_buy(self):
        symbol = self.trade_panel.current_symbol()
        if not self._risk_checks_before_order(symbol):     # [P2-5]
            return
        volume = self.trade_panel.current_volume()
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
        symbol = self.trade_panel.current_symbol()
        if not self._risk_checks_before_order(symbol):     # [P2-5]
            return
        volume = self.trade_panel.current_volume()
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

    def on_close_partial(self, identifier: int, volume: float):
        """Volume fourni par PositionsPanel (lu depuis le spinbox de la ligne)."""
        success, msg = self.connector.close_partial(identifier, volume)
        self.status_bar.showMessage(msg, 5000)
        if success:
            self.log.info("CLOSE PARTIEL #%d — %s", identifier, msg)
            # Réinitialiser le volume mémorisé après clôture partielle
            self.positions_panel.forget_partial_volume(identifier)
            self.refresh_data()
        else:
            self.log.error("CLOSE PARTIEL #%d ÉCHOUÉ — %s", identifier, msg)

    def on_close_single(self, identifier: int):
        success, msg = self.connector.close_position(identifier)
        self.status_bar.showMessage(msg, 5000)
        if success:
            self.log.info("CLOSE #%d — %s", identifier, msg)
            self.positions_panel.forget_partial_volume(identifier)
            self.refresh_data()
        else:
            self.log.error("CLOSE #%d ÉCHOUÉ — %s", identifier, msg)

    def on_close_all(self):
        ok, fail, msg = self.connector.close_all()
        self.status_bar.showMessage(msg, 6000)
        self.log.info("CLOSE ALL — %s", msg)
        self.positions_panel.clear_partial_volumes()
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
