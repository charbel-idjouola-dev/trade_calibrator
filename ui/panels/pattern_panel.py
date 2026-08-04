"""
ui/panels/pattern_panel.py

Bloc "Détecteur figures chartistes (W / M) + alerte" [Étape 5] :
activation, timeframe, 3 symboles éditables, journal des figures
détectées.

Panneau "dumb" : ne pilote pas le PatternWatcher lui-même (thread
possédé par MainWindow). Émet des signaux pour chaque changement ;
MainWindow décide (démarrage/arrêt du watcher, messages de statut).
"""

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QCheckBox, QComboBox,
    QTableWidget, QTableWidgetItem, QHeaderView, QGroupBox,
)
from PyQt6.QtCore import Qt, pyqtSignal

DEFAULT_PATTERN_SYMBOLS = ["Volatility 25 Index", "Volatility 100 Index", "XAUUSD"]
_LOG_MAX_ROWS = 50


class PatternPanel(QWidget):

    enabled_toggled = pyqtSignal(bool)
    timeframe_changed = pyqtSignal(str)
    symbols_changed = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        group = QGroupBox("Détecteur de setups (tendance + figures) + alerte")
        group_root = QVBoxLayout(group)
        top = QHBoxLayout()

        self.enabled_chk = QCheckBox("Activer")
        self.enabled_chk.setChecked(False)
        self.enabled_chk.stateChanged.connect(
            lambda: self.enabled_toggled.emit(self.enabled_chk.isChecked())
        )
        top.addWidget(self.enabled_chk)

        top.addSpacing(16)

        top.addWidget(QLabel("Timeframe :"))
        self.tf_combo = QComboBox()
        self.tf_combo.addItems(["M15", "H1"])
        self.tf_combo.setCurrentText("H1")
        self.tf_combo.currentTextChanged.connect(self.timeframe_changed.emit)
        top.addWidget(self.tf_combo)

        top.addSpacing(16)

        # 3 symboles éditables — pré-remplis, à corriger si le nom exact
        # diffère chez le broker (vérifiable via la liste chargée au
        # démarrage, comme le combo du panneau "Passer un ordre").
        top.addWidget(QLabel("Symboles :"))
        self.symbol_combos: list[QComboBox] = []
        for default_symbol in DEFAULT_PATTERN_SYMBOLS:
            combo = QComboBox()
            combo.setEditable(True)
            combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            combo.setMinimumWidth(150)
            combo.addItem(default_symbol)
            combo.setCurrentText(default_symbol)
            combo.currentTextChanged.connect(self._on_symbols_changed)
            top.addWidget(combo)
            self.symbol_combos.append(combo)

        top.addStretch()
        group_root.addLayout(top)

        # ── Journal des figures détectées ───────────────────────────
        self.log_table = QTableWidget(0, 7)
        self.log_table.setHorizontalHeaderLabels(
            ["Heure", "Symbole", "Type", "Figure", "Tendance", "Confluence", "Niveau"]
        )
        self.log_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.log_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.log_table.setMaximumHeight(140)
        self.log_table.verticalHeader().setDefaultSectionSize(28)
        group_root.addWidget(self.log_table)

        root.addWidget(group)

    # ------------------------------------------------------------------
    def _on_symbols_changed(self):
        # Ne prend effet que si le watcher est actif (décision de
        # MainWindow) — évite de recharger à chaque frappe pendant
        # l'édition d'un nom de symbole.
        self.symbols_changed.emit(self.symbols())

    # ------------------------------------------------------------------
    def is_enabled(self) -> bool:
        return self.enabled_chk.isChecked()

    def timeframe(self) -> str:
        return self.tf_combo.currentText()

    def symbols(self) -> list[str]:
        return [c.currentText().strip() for c in self.symbol_combos if c.currentText().strip()]

    def set_symbol_options(self, symbols: list[str]) -> list[str]:
        """
        Peuple les 3 combos avec la liste des symboles du broker (comme
        le combo du panneau "Passer un ordre"). Retourne la liste des
        symboles actuellement sélectionnés introuvables chez le broker
        (dans l'ordre des combos), pour que MainWindow affiche
        l'avertissement en barre de statut.
        """
        symbol_set = set(symbols)
        unknown: list[str] = []
        for combo in self.symbol_combos:
            current = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(symbols)
            if current in symbol_set:
                combo.setCurrentText(current)
            combo.blockSignals(False)
            if current not in symbol_set:
                unknown.append(current)
        return unknown

    def add_log_row(self, time_str: str, symbol: str, kind_label: str, figure_label: str,
                     trend_label: str, confluence_label: str, level_str: str):
        row = 0
        self.log_table.insertRow(row)
        values = [time_str, symbol, kind_label, figure_label, trend_label, confluence_label, level_str]
        for col, value in enumerate(values):
            item = QTableWidgetItem(value)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.log_table.setItem(row, col, item)
        while self.log_table.rowCount() > _LOG_MAX_ROWS:
            self.log_table.removeRow(self.log_table.rowCount() - 1)

    # ------------------------------------------------------------------
    # Persistance QSettings — clés pattern/*. enabled_chk (Activer)
    # N'EST JAMAIS restauré : sécurité, aucun automatisme ne redémarre
    # seul après un relancement.
    # ------------------------------------------------------------------
    def save_settings(self, s):
        s.setValue("pattern/timeframe", self.tf_combo.currentText())
        s.setValue("pattern/symbols", self.symbols())

    def load_settings(self, s):
        self.tf_combo.setCurrentText(s.value("pattern/timeframe", "H1", type=str))
        saved_symbols = s.value("pattern/symbols", DEFAULT_PATTERN_SYMBOLS)
        if isinstance(saved_symbols, str):     # QSettings peut aplatir une liste de 1
            saved_symbols = [saved_symbols]
        for combo, sym in zip(self.symbol_combos, saved_symbols or []):
            combo.setCurrentText(str(sym))
