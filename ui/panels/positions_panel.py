"""
ui/panels/positions_panel.py

Tableau des positions ouvertes (12 colonnes) : lecture seule sur les 9
premières, widgets interactifs sur les 3 dernières (volume à fermer,
close partiel, close total).

Panneau "dumb" : ne connaît ni MT5Connector ni la logique de clôture —
il émet des signaux, MainWindow décide et rafraîchit ensuite via
set_positions(). Conserve en interne _partial_volumes (mémorisation de
la saisie utilisateur entre deux rafraîchissements) : c'est un état
d'interaction UI pur, pas une décision métier.
"""

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QLabel, QTableWidget, QTableWidgetItem,
    QHeaderView, QDoubleSpinBox, QPushButton,
)
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor

from core.mt5_connector import PositionInfo

_COLUMNS = [
    "Ticket", "Symbole", "Type", "Volume",
    "Ouverture", "Prix actuel", "SL", "TP", "Profit",
    "Vol. à fermer", "Close partiel", "Close",
]
_PROFIT_COL = 8


class PositionsPanel(QWidget):

    # object, pas int : les tickets Deriv (~5,7 milliards) dépassent 2^32,
    # or pyqtSignal(int, ...) marshale sur un int C++ 32 bits et les
    # tronque (wrap silencieux) — c'était la vraie cause des "position
    # introuvable" sur des positions pourtant bien ouvertes.
    close_partial_requested = pyqtSignal(object, float)   # identifier, volume
    close_single_requested = pyqtSignal(object)            # identifier

    def __init__(self, parent=None):
        super().__init__(parent)

        # Mémorise le volume partiel saisi par identifiant de position
        # (stable — pas le ticket, qui peut changer côté serveur), pour
        # ne pas écraser la saisie utilisateur à chaque rafraîchissement.
        self._partial_volumes: dict[int, float] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        root.addWidget(QLabel("Positions ouvertes :"))
        self.table = QTableWidget(0, len(_COLUMNS))
        self.table.setHorizontalHeaderLabels(_COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(36)
        root.addWidget(self.table)

    # ------------------------------------------------------------------
    def forget_partial_volume(self, identifier: int):
        """À appeler après une clôture (partielle ou totale) réussie."""
        self._partial_volumes.pop(identifier, None)

    def clear_partial_volumes(self):
        """À appeler après un CLOSE ALL."""
        self._partial_volumes.clear()

    def set_positions(self, positions: list[PositionInfo],
                       controls_enabled: bool, tooltip: str):
        # Nettoyer les entrées disparues du dictionnaire de volumes partiels
        active_ids = {pos.identifier for pos in positions}
        self._partial_volumes = {
            i: v for i, v in self._partial_volumes.items()
            if i in active_ids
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
                if col == _PROFIT_COL:
                    item.setForeground(
                        QColor("green") if pos.profit > 0 else QColor("red")
                    )
                self.table.setItem(row, col, item)

            # ── Colonne 9 : Vol. à fermer (QDoubleSpinBox) ───────────
            # Toutes les actions ci-dessous référencent la position par
            # son identifiant stable, pas son ticket (cf. commentaire
            # sur _find_by_identifier dans MT5Connector).
            identifier = pos.identifier
            saved_vol = self._partial_volumes.get(identifier, pos.volume)
            # Si le volume de la position a diminué (clôture partielle),
            # on ajuste le maximum et on recadre la valeur si besoin.
            saved_vol = min(saved_vol, pos.volume)

            vol_spin = QDoubleSpinBox()
            vol_spin.setRange(0.01, pos.volume)
            vol_spin.setSingleStep(0.01)
            vol_spin.setDecimals(2)
            vol_spin.setValue(saved_vol)
            vol_spin.setEnabled(controls_enabled)
            vol_spin.setToolTip(f"Volume à fermer (max {pos.volume:.2f} lot(s))")
            # Mémoriser la valeur à chaque changement
            vol_spin.valueChanged.connect(
                lambda val, i=identifier: self._partial_volumes.__setitem__(i, val)
            )
            self.table.setCellWidget(row, 9, vol_spin)

            # ── Colonne 10 : bouton Close partiel ────────────────────
            partial_btn = QPushButton("½ Close")
            partial_btn.setEnabled(controls_enabled)
            partial_btn.setToolTip(tooltip if not controls_enabled else "Fermer le volume saisi")
            partial_btn.setStyleSheet(
                "background:#e67e22; color:white; border-radius:4px;"
                "padding:3px 8px; font-weight:bold;"
            )
            # Lit directement la valeur courante du spinbox de la ligne :
            # toujours à jour, pas de dépendance à l'ordre des signaux.
            partial_btn.clicked.connect(
                lambda _, i=identifier, sp=vol_spin: self.close_partial_requested.emit(i, sp.value())
            )
            self.table.setCellWidget(row, 10, partial_btn)

            # ── Colonne 11 : bouton Close total ──────────────────────
            close_btn = QPushButton("Close")
            close_btn.setEnabled(controls_enabled)
            close_btn.setToolTip(tooltip)
            close_btn.setStyleSheet(
                "background:#8e44ad; color:white; border-radius:4px; padding:3px 8px;"
            )
            close_btn.clicked.connect(
                lambda _, i=identifier: self.close_single_requested.emit(i)
            )
            self.table.setCellWidget(row, 11, close_btn)
