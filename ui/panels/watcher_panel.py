"""
ui/panels/watcher_panel.py

Bloc "Fermeture automatique par seuils (gain / perte)" [Étape 4, P2-2].

Panneau "dumb" : ne pilote pas le PositionWatcher lui-même (ça reste
dans MainWindow, qui possède le thread). Gère juste le grisage du spin
de perte selon sa propre case, et émet des signaux pour chaque
changement utile à MainWindow.
"""

from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QLabel, QCheckBox, QDoubleSpinBox, QGroupBox,
)
from PyQt6.QtCore import pyqtSignal

_STATUS_BASE_STYLE = (
    "padding:4px 10px; border:1px solid #555; border-radius:4px; font-weight:bold;"
)


class WatcherPanel(QWidget):

    enabled_toggled = pyqtSignal(bool)
    profit_threshold_changed = pyqtSignal(float)
    loss_toggled = pyqtSignal(bool)
    loss_threshold_changed = pyqtSignal(float)

    def __init__(self, parent=None):
        super().__init__(parent)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        group = QGroupBox("Fermeture automatique par seuils (gain / perte)")
        layout = QHBoxLayout(group)

        self.enabled_chk = QCheckBox("Activer")
        self.enabled_chk.setChecked(False)
        self.enabled_chk.stateChanged.connect(
            lambda: self.enabled_toggled.emit(self.enabled_chk.isChecked())
        )
        layout.addWidget(self.enabled_chk)

        layout.addSpacing(16)

        layout.addWidget(QLabel("Gain ($) :"))
        self.threshold_spin = QDoubleSpinBox()
        self.threshold_spin.setRange(0.01, 100000.0)
        self.threshold_spin.setDecimals(2)
        self.threshold_spin.setSingleStep(0.10)
        self.threshold_spin.setValue(0.50)
        self.threshold_spin.setMinimumWidth(100)
        self.threshold_spin.setToolTip(
            "Chaque position ouverte du compte sera fermée automatiquement "
            "dès que son profit atteint ce seuil (en devise du compte)."
        )
        self.threshold_spin.valueChanged.connect(self.profit_threshold_changed.emit)
        layout.addWidget(self.threshold_spin)

        layout.addSpacing(16)

        # [P2-2] Seuil de PERTE symétrique (optionnel).
        self.loss_chk = QCheckBox("Perte max ($) :")
        self.loss_chk.setChecked(False)
        self.loss_chk.setToolTip(
            "Si coché : chaque position dont la perte atteint ce montant "
            "est fermée automatiquement (stop de sécurité en devise)."
        )
        self.loss_chk.stateChanged.connect(self._on_loss_toggle)
        layout.addWidget(self.loss_chk)

        self.loss_spin = QDoubleSpinBox()
        self.loss_spin.setRange(0.01, 100000.0)
        self.loss_spin.setDecimals(2)
        self.loss_spin.setSingleStep(0.10)
        self.loss_spin.setValue(1.00)
        self.loss_spin.setMinimumWidth(100)
        self.loss_spin.setEnabled(False)
        self.loss_spin.valueChanged.connect(self.loss_threshold_changed.emit)
        layout.addWidget(self.loss_spin)

        layout.addSpacing(20)

        self.status_label = QLabel("Watcher : inactif")
        self.status_label.setStyleSheet(_STATUS_BASE_STYLE)
        layout.addWidget(self.status_label)

        self.count_label = QLabel("Fermetures auto : 0")
        self.count_label.setStyleSheet(
            "padding:4px 10px; border:1px solid #555; border-radius:4px;"
        )
        layout.addWidget(self.count_label)

        layout.addStretch()
        root.addWidget(group)

    # ------------------------------------------------------------------
    def _on_loss_toggle(self):
        enabled = self.loss_chk.isChecked()
        self.loss_spin.setEnabled(enabled)
        self.loss_toggled.emit(enabled)

    # ------------------------------------------------------------------
    def is_enabled(self) -> bool:
        return self.enabled_chk.isChecked()

    def profit_threshold(self) -> float:
        return self.threshold_spin.value()

    def is_loss_enabled(self) -> bool:
        return self.loss_chk.isChecked()

    def loss_threshold(self) -> float:
        return self.loss_spin.value()

    def set_status(self, text: str, active: bool):
        self.status_label.setText(text)
        style = _STATUS_BASE_STYLE + (" color:green;" if active else "")
        self.status_label.setStyleSheet(style)

    def set_closed_count(self, n: int):
        self.count_label.setText(f"Fermetures auto : {n}")

    # ------------------------------------------------------------------
    # Persistance QSettings — clés watcher/*. enabled_chk (Activer)
    # N'EST JAMAIS restauré : sécurité, aucun automatisme ne redémarre
    # seul après un relancement.
    # ------------------------------------------------------------------
    def save_settings(self, s):
        s.setValue("watcher/profit_threshold", self.threshold_spin.value())
        s.setValue("watcher/loss_threshold", self.loss_spin.value())
        s.setValue("watcher/loss_enabled", self.loss_chk.isChecked())

    def load_settings(self, s):
        self.threshold_spin.setValue(s.value("watcher/profit_threshold", 0.50, type=float))
        self.loss_spin.setValue(s.value("watcher/loss_threshold", 1.00, type=float))
        self.loss_chk.setChecked(s.value("watcher/loss_enabled", False, type=bool))
