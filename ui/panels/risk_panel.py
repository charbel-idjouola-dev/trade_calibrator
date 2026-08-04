"""
ui/panels/risk_panel.py

Bloc "Gestion du risque" [P2-5] : lot automatique par % de risque,
stop de perte de session, plafond de positions simultanées.

Panneau "dumb" : les décisions (calcul du lot, armement du guard,
verrouillage) restent dans MainWindow (core/risk_manager.py). Le
panneau gère juste le grisage de ses propres sous-widgets et l'état
visuel du label "Session" à travers trois méthodes explicites qui
correspondent aux trois états réels du stop de session : neutre, armé
(avec ou sans zone de danger), déclenché/verrouillé.
"""

from PyQt6.QtWidgets import (
    QWidget, QHBoxLayout, QLabel, QCheckBox, QDoubleSpinBox, QGroupBox,
)
from PyQt6.QtCore import pyqtSignal

_GUARD_NEUTRAL_STYLE = (
    "padding:4px 8px; border:1px solid #555; border-radius:4px; font-weight:bold;"
)
_GUARD_ARMED_STYLE_TMPL = (
    "padding:4px 8px; border:1px solid #555; border-radius:4px;"
    "font-weight:bold; color:{color};"
)
_GUARD_TRIGGERED_STYLE = (
    "padding:4px 8px; border:1px solid #900; border-radius:4px;"
    "font-weight:bold; color:red;"
)


class RiskPanel(QWidget):

    lot_auto_toggled = pyqtSignal(bool)
    risk_pct_changed = pyqtSignal(float)
    guard_toggled = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        group = QGroupBox("Gestion du risque")
        layout = QHBoxLayout(group)

        # 1) Lot automatique par % de risque
        self.lot_chk = QCheckBox("Lot auto — risque (%) :")
        self.lot_chk.setChecked(False)
        self.lot_chk.setToolTip(
            "Calcule le volume pour que le SL touché coûte exactement "
            "ce % du solde. Requiert le panneau SL/TP activé en mode "
            "'points' avec un SL > 0. Le champ Volume est alors rempli "
            "automatiquement à chaque ordre."
        )
        self.lot_chk.stateChanged.connect(self._on_lot_toggle)
        layout.addWidget(self.lot_chk)

        self.pct_spin = QDoubleSpinBox()
        self.pct_spin.setRange(0.1, 10.0)
        self.pct_spin.setDecimals(1)
        self.pct_spin.setSingleStep(0.1)
        self.pct_spin.setValue(1.0)
        self.pct_spin.setMinimumWidth(80)
        self.pct_spin.setEnabled(False)
        self.pct_spin.valueChanged.connect(self.risk_pct_changed.emit)
        layout.addWidget(self.pct_spin)

        self.preview_label = QLabel("Lot calculé : —")
        self.preview_label.setStyleSheet(
            "padding:4px 8px; border:1px solid #555; border-radius:4px;"
        )
        self.preview_label.setToolTip(
            "Aperçu du volume qui serait envoyé avec le SL actuel."
        )
        layout.addWidget(self.preview_label)

        layout.addSpacing(20)

        # 2) Stop de perte de session (équité)
        self.guard_chk = QCheckBox("Stop session ($) :")
        self.guard_chk.setChecked(False)
        self.guard_chk.setToolTip(
            "Fige l'équité au moment de l'armement. Si la perte de "
            "session (équité de référence − équité courante) atteint "
            "cette limite : fermeture de TOUTES les positions et "
            "verrouillage des boutons BUY/SELL jusqu'au ré-armement "
            "(décocher puis recocher)."
        )
        self.guard_chk.stateChanged.connect(self._on_guard_toggle)
        layout.addWidget(self.guard_chk)

        self.guard_spin = QDoubleSpinBox()
        self.guard_spin.setRange(0.01, 1000000.0)
        self.guard_spin.setDecimals(2)
        self.guard_spin.setSingleStep(1.0)
        self.guard_spin.setValue(10.0)
        self.guard_spin.setMinimumWidth(100)
        self.guard_spin.setEnabled(False)
        layout.addWidget(self.guard_spin)

        self.guard_label = QLabel("Session : —")
        self.guard_label.setStyleSheet(_GUARD_NEUTRAL_STYLE)
        layout.addWidget(self.guard_label)

        layout.addSpacing(20)

        # 3) Plafond de positions simultanées
        layout.addWidget(QLabel("Max positions :"))
        self.maxpos_spin = QDoubleSpinBox()
        self.maxpos_spin.setRange(0, 50)
        self.maxpos_spin.setDecimals(0)
        self.maxpos_spin.setSingleStep(1)
        self.maxpos_spin.setValue(0)
        self.maxpos_spin.setMinimumWidth(70)
        self.maxpos_spin.setToolTip(
            "Refuse tout nouvel ordre si ce nombre de positions "
            "ouvertes est atteint. 0 = illimité."
        )
        layout.addWidget(self.maxpos_spin)

        layout.addStretch()
        root.addWidget(group)

    # ------------------------------------------------------------------
    def _on_lot_toggle(self):
        enabled = self.lot_chk.isChecked()
        self.pct_spin.setEnabled(enabled)
        self.lot_auto_toggled.emit(enabled)

    def _on_guard_toggle(self):
        enabled = self.guard_chk.isChecked()
        self.guard_spin.setEnabled(enabled)
        self.guard_toggled.emit(enabled)

    # ------------------------------------------------------------------
    def is_lot_auto_enabled(self) -> bool:
        return self.lot_chk.isChecked()

    def risk_pct(self) -> float:
        return self.pct_spin.value()

    def is_guard_enabled(self) -> bool:
        return self.guard_chk.isChecked()

    def guard_limit(self) -> float:
        return self.guard_spin.value()

    def max_positions(self) -> int:
        return int(self.maxpos_spin.value())

    def set_preview_text(self, text: str):
        self.preview_label.setText(text)

    def set_guard_neutral(self, text: str):
        """Désarmé, ou armement différé faute de connexion."""
        self.guard_label.setText(text)
        self.guard_label.setStyleSheet(_GUARD_NEUTRAL_STYLE)

    def set_guard_armed(self, text: str, elevated: bool):
        """Armé et sous la limite ; elevated=True passe le texte en rouge
        (zone de danger, dd > 70% de la limite) sans changer la bordure."""
        color = "red" if elevated else "inherit"
        self.guard_label.setText(text)
        self.guard_label.setStyleSheet(_GUARD_ARMED_STYLE_TMPL.format(color=color))

    def set_guard_triggered(self, text: str):
        """Limite atteinte / verrouillé."""
        self.guard_label.setText(text)
        self.guard_label.setStyleSheet(_GUARD_TRIGGERED_STYLE)

    # ------------------------------------------------------------------
    # Persistance QSettings — clés risk/*. guard_chk (Stop session) N'EST
    # JAMAIS restauré : un ré-armement automatique déclencherait un
    # automatisme (close_all potentiel) sans decision humaine.
    # ------------------------------------------------------------------
    def save_settings(self, s):
        s.setValue("risk/pct", self.pct_spin.value())
        s.setValue("risk/lot_enabled", self.lot_chk.isChecked())
        s.setValue("risk/guard_limit", self.guard_spin.value())
        s.setValue("risk/max_positions", int(self.maxpos_spin.value()))

    def load_settings(self, s):
        self.pct_spin.setValue(s.value("risk/pct", 1.0, type=float))
        self.lot_chk.setChecked(s.value("risk/lot_enabled", False, type=bool))
        self.guard_spin.setValue(s.value("risk/guard_limit", 10.0, type=float))
        self.maxpos_spin.setValue(s.value("risk/max_positions", 0, type=int))
