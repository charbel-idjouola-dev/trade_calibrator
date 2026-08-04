"""
ui/panels/status_panel.py

Bloc "état du compte" : statut de connexion, bouton reconnecter, badge
DÉMO/RÉEL, voyant AutoTrading, infos compte (login/solde/équité/marge
libre/profit).

Panneau "dumb" : aucun accès à MT5Connector, uniquement de la
présentation. Le seul signal émis est reconnect_clicked — c'est
MainWindow qui décide quoi faire (appeler connector.connect()).
"""

from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton
from PyQt6.QtCore import pyqtSignal

from core.mt5_connector import AccountInfo
from ui.panels.common import info_label

_BADGE_BASE_STYLE = (
    "font-weight:bold; padding:4px 10px;"
    "border:1px solid #555; border-radius:4px;"
)
_BADGE_REAL_STYLE = (
    "font-weight:bold; padding:4px 10px;"
    "border:1px solid #900; border-radius:4px;"
    "background:#c0392b; color:white;"
)


class StatusPanel(QWidget):

    reconnect_clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        # ── Barre statut connexion + badge DÉMO/RÉEL + voyant AutoTrading
        top_bar = QHBoxLayout()
        self.status_label = QLabel("Statut : non connecté")
        self.status_label.setStyleSheet("font-weight:bold;")

        # Badge DÉMO/RÉEL — en tout premier après le statut de connexion :
        # c'est l'info la plus critique avant de cliquer BUY/SELL.
        self.trade_mode_label = QLabel("—")
        self.trade_mode_label.setStyleSheet(_BADGE_BASE_STYLE)

        self.autotrading_label = QLabel("AutoTrading : -")
        self.autotrading_label.setStyleSheet(_BADGE_BASE_STYLE)

        self.reconnect_btn = QPushButton("Connecter / Reconnecter")
        self.reconnect_btn.clicked.connect(self.reconnect_clicked.emit)

        top_bar.addWidget(self.status_label)
        top_bar.addSpacing(16)
        top_bar.addWidget(self.trade_mode_label)
        top_bar.addStretch()
        top_bar.addWidget(self.autotrading_label)
        top_bar.addSpacing(16)
        top_bar.addWidget(self.reconnect_btn)
        root.addLayout(top_bar)

        # ── Infos compte ──────────────────────────────────────────────
        account_box = QHBoxLayout()
        self.lbl_login       = info_label("Login : -")
        self.lbl_balance     = info_label("Solde : -")
        self.lbl_equity      = info_label("Équité : -")
        self.lbl_margin_free = info_label("Marge libre : -")
        self.lbl_profit      = info_label("Profit flottant : -")
        for lbl in (self.lbl_login, self.lbl_balance, self.lbl_equity,
                    self.lbl_margin_free, self.lbl_profit):
            account_box.addWidget(lbl)
        root.addLayout(account_box)

    # ------------------------------------------------------------------
    def set_connection_status(self, connected: bool):
        if connected:
            self.status_label.setText("Statut : connecté ✔")
            self.status_label.setStyleSheet("font-weight:bold; color:green;")
        else:
            self.status_label.setText("Statut : non connecté ✘")
            self.status_label.setStyleSheet("font-weight:bold; color:red;")

    def set_autotrading(self, enabled: bool):
        if enabled:
            self.autotrading_label.setText("AutoTrading : ON ✔")
            self.autotrading_label.setStyleSheet(_BADGE_BASE_STYLE + "color:green;")
        else:
            self.autotrading_label.setText("AutoTrading : OFF ✘")
            self.autotrading_label.setStyleSheet(_BADGE_BASE_STYLE + "color:red;")

    def set_account_info(self, account: AccountInfo):
        self.lbl_login.setText(f"Login : {account.login}  ({account.server})")
        self.lbl_balance.setText(f"Solde : {account.balance:.2f} {account.currency}")
        self.lbl_equity.setText(f"Équité : {account.equity:.2f} {account.currency}")
        self.lbl_margin_free.setText(f"Marge libre : {account.margin_free:.2f} {account.currency}")
        self.lbl_profit.setText(f"Profit flottant : {account.profit:+.2f} {account.currency}")

        color = "green" if account.profit > 0 else ("red" if account.profit < 0 else "inherit")
        self.lbl_profit.setStyleSheet(
            f"padding:6px 10px; border:1px solid #555; border-radius:4px; color:{color};"
        )

        if account.is_real:
            self.trade_mode_label.setText("⚠ COMPTE RÉEL")
            self.trade_mode_label.setStyleSheet(_BADGE_REAL_STYLE)
        else:
            self.trade_mode_label.setText(f"COMPTE {account.trade_mode_label}")
            self.trade_mode_label.setStyleSheet(_BADGE_BASE_STYLE)
