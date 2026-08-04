"""
ui/panels/trade_panel.py

Bloc "Passer un ordre" : choix du symbole, volume, BUY/SELL/CLOSE ALL.

Panneau "dumb" : aucun accès à MT5Connector. Émet des signaux pour
chaque action utilisateur ; MainWindow lit current_symbol()/
current_volume() et pilote l'activation des boutons via
set_order_buttons_enabled().
"""

from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QLabel, QComboBox, QDoubleSpinBox,
    QPushButton, QGroupBox,
)
from PyQt6.QtCore import pyqtSignal


class TradePanel(QWidget):

    symbol_changed = pyqtSignal(str)
    volume_changed = pyqtSignal(float)
    buy_clicked = pyqtSignal()
    sell_clicked = pyqtSignal()
    close_all_clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        group = QGroupBox("Passer un ordre")
        layout = QHBoxLayout(group)

        layout.addWidget(QLabel("Symbole :"))
        self.symbol_combo = QComboBox()
        self.symbol_combo.setEditable(True)
        self.symbol_combo.setMinimumWidth(140)
        self.symbol_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.symbol_combo.currentTextChanged.connect(self.symbol_changed.emit)
        layout.addWidget(self.symbol_combo)

        layout.addWidget(QLabel("Volume (lot) :"))
        self.volume_spin = QDoubleSpinBox()
        self.volume_spin.setRange(0.01, 100.0)
        self.volume_spin.setSingleStep(0.01)
        self.volume_spin.setDecimals(2)
        self.volume_spin.setValue(0.01)
        self.volume_spin.setMinimumWidth(90)
        self.volume_spin.valueChanged.connect(self.volume_changed.emit)
        layout.addWidget(self.volume_spin)

        layout.addSpacing(20)

        self.buy_btn = QPushButton("▲  BUY")
        self.buy_btn.setMinimumSize(110, 42)
        self.buy_btn.setStyleSheet("""
            QPushButton { background:#1a9e5c; color:white; font-weight:bold;
                          font-size:14px; border-radius:6px; }
            QPushButton:hover   { background:#22c76e; }
            QPushButton:pressed { background:#137a46; }
            QPushButton:disabled { background:#444; color:#777; }
        """)
        self.buy_btn.clicked.connect(self.buy_clicked.emit)
        layout.addWidget(self.buy_btn)

        self.sell_btn = QPushButton("▼  SELL")
        self.sell_btn.setMinimumSize(110, 42)
        self.sell_btn.setStyleSheet("""
            QPushButton { background:#c0392b; color:white; font-weight:bold;
                          font-size:14px; border-radius:6px; }
            QPushButton:hover   { background:#e74c3c; }
            QPushButton:pressed { background:#922b21; }
            QPushButton:disabled { background:#444; color:#777; }
        """)
        self.sell_btn.clicked.connect(self.sell_clicked.emit)
        layout.addWidget(self.sell_btn)

        layout.addSpacing(30)

        self.close_all_btn = QPushButton("✕  CLOSE ALL")
        self.close_all_btn.setMinimumSize(120, 42)
        self.close_all_btn.setStyleSheet("""
            QPushButton { background:#555; color:white; font-weight:bold;
                          font-size:13px; border-radius:6px; }
            QPushButton:hover   { background:#777; }
            QPushButton:pressed { background:#333; }
            QPushButton:disabled { background:#333; color:#666; }
        """)
        self.close_all_btn.clicked.connect(self.close_all_clicked.emit)
        layout.addWidget(self.close_all_btn)

        layout.addStretch()
        root.addWidget(group)

    # ------------------------------------------------------------------
    def current_symbol(self) -> str:
        return self.symbol_combo.currentText().strip()

    def current_volume(self) -> float:
        return self.volume_spin.value()

    def set_volume(self, volume: float):
        self.volume_spin.setValue(volume)

    def set_symbols(self, symbols: list[str]):
        """
        Reproduit exactement l'ancienne _load_symbols() côté combo ordre :
        préserve la sélection courante si elle existe encore chez le
        broker, sinon repli sur EURUSD.
        """
        current = self.symbol_combo.currentText()
        self.symbol_combo.blockSignals(True)
        self.symbol_combo.clear()
        self.symbol_combo.addItems(symbols)
        if current in symbols:
            self.symbol_combo.setCurrentText(current)
        elif "EURUSD" in symbols:
            self.symbol_combo.setCurrentText("EURUSD")
        self.symbol_combo.blockSignals(False)

    def set_order_buttons_enabled(self, buy_sell_enabled: bool, close_all_enabled: bool,
                                   buy_sell_tooltip: str, close_all_tooltip: str):
        for btn in (self.buy_btn, self.sell_btn):
            btn.setEnabled(buy_sell_enabled)
            btn.setToolTip(buy_sell_tooltip)
        self.close_all_btn.setEnabled(close_all_enabled)
        self.close_all_btn.setToolTip(close_all_tooltip)

    # ------------------------------------------------------------------
    # Persistance QSettings — clés order/*
    # ------------------------------------------------------------------
    def save_settings(self, s):
        s.setValue("order/symbol", self.current_symbol())
        s.setValue("order/volume", self.current_volume())

    def load_settings(self, s):
        symbol = s.value("order/symbol", "", type=str)
        if symbol:
            self.symbol_combo.setCurrentText(symbol)
        self.volume_spin.setValue(s.value("order/volume", 0.01, type=float))
