"""
ui/panels/sltp_panel.py

Bloc "SL / TP automatique à l'entrée" : activation, mode (points ou
devise), valeurs SL/TP, affichage du minimum accepté par le broker.

Panneau "dumb" : ne calcule rien lui-même. Gère uniquement le grisage
de ses propres sous-widgets quand "Activer" est décoché (présentation
pure) ; le recalage SL/TP au minimum broker reste une décision de
MainWindow (dépend de MT5Connector), déclenchée via enabled_toggled.
"""

from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QLabel, QCheckBox, QComboBox,
    QDoubleSpinBox, QGroupBox,
)
from PyQt6.QtCore import pyqtSignal


class SltpPanel(QWidget):

    enabled_toggled = pyqtSignal(bool)
    mode_changed = pyqtSignal(str)
    sl_changed = pyqtSignal(float)
    tp_changed = pyqtSignal(float)

    def __init__(self, parent=None):
        super().__init__(parent)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        group = QGroupBox("SL / TP automatique à l'entrée")
        layout = QHBoxLayout(group)

        self.enabled_chk = QCheckBox("Activer")
        self.enabled_chk.setChecked(False)
        self.enabled_chk.stateChanged.connect(self._on_toggle)
        layout.addWidget(self.enabled_chk)

        layout.addSpacing(16)

        layout.addWidget(QLabel("Mode :"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["points", "devise"])
        self.mode_combo.setMinimumWidth(90)
        self.mode_combo.currentTextChanged.connect(self.mode_changed.emit)
        layout.addWidget(self.mode_combo)

        layout.addSpacing(16)

        layout.addWidget(QLabel("SL :"))
        self.sl_spin = QDoubleSpinBox()
        self.sl_spin.setRange(0.0, 100000.0)
        self.sl_spin.setDecimals(2)
        self.sl_spin.setValue(50.0)
        self.sl_spin.setMinimumWidth(100)
        self.sl_spin.setToolTip("Stop Loss — en points ou en devise selon le mode")
        self.sl_spin.valueChanged.connect(self.sl_changed.emit)
        layout.addWidget(self.sl_spin)

        layout.addWidget(QLabel("TP :"))
        self.tp_spin = QDoubleSpinBox()
        self.tp_spin.setRange(0.0, 100000.0)
        self.tp_spin.setDecimals(2)
        self.tp_spin.setValue(100.0)
        self.tp_spin.setMinimumWidth(100)
        self.tp_spin.setToolTip("Take Profit — en points ou en devise selon le mode")
        self.tp_spin.valueChanged.connect(self.tp_changed.emit)
        layout.addWidget(self.tp_spin)

        layout.addSpacing(20)

        layout.addWidget(QLabel("min :"))
        self.min_stop_label = QLabel("—")
        self.min_stop_label.setStyleSheet(
            "padding:4px 8px; border:1px solid #555; border-radius:4px;"
            "font-weight:bold; min-width:80px;"
        )
        self.min_stop_label.setToolTip(
            "Distance minimale SL/TP acceptée par le broker pour ce symbole"
        )
        layout.addWidget(self.min_stop_label)

        layout.addStretch()
        self._set_controls_enabled(False)
        root.addWidget(group)

    # ------------------------------------------------------------------
    def _set_controls_enabled(self, enabled: bool):
        for w in (self.mode_combo, self.sl_spin, self.tp_spin):
            w.setEnabled(enabled)

    def _on_toggle(self):
        enabled = self.enabled_chk.isChecked()
        self._set_controls_enabled(enabled)
        self.enabled_toggled.emit(enabled)

    # ------------------------------------------------------------------
    def is_enabled(self) -> bool:
        return self.enabled_chk.isChecked()

    def mode(self) -> str:
        return self.mode_combo.currentText()

    def sl_value(self) -> float:
        return self.sl_spin.value()

    def tp_value(self) -> float:
        return self.tp_spin.value()

    def set_sl_tp(self, sl: float, tp: float):
        self.sl_spin.setValue(float(sl))
        self.tp_spin.setValue(float(tp))

    def set_min_stop_text(self, text: str):
        self.min_stop_label.setText(text)

    # ------------------------------------------------------------------
    # Persistance QSettings — clés sltp/* (sltp/enabled EST restauré :
    # n'affecte que les futurs ordres manuels, pas un automatisme).
    # ------------------------------------------------------------------
    def save_settings(self, s):
        s.setValue("sltp/mode", self.mode_combo.currentText())
        s.setValue("sltp/sl", self.sl_spin.value())
        s.setValue("sltp/tp", self.tp_spin.value())
        s.setValue("sltp/enabled", self.enabled_chk.isChecked())

    def load_settings(self, s):
        self.mode_combo.setCurrentText(s.value("sltp/mode", "points", type=str))
        self.sl_spin.setValue(s.value("sltp/sl", 50.0, type=float))
        self.tp_spin.setValue(s.value("sltp/tp", 100.0, type=float))
        self.enabled_chk.setChecked(s.value("sltp/enabled", False, type=bool))
