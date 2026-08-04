"""
ui/panels/common.py

Petits helpers de présentation partagés entre les panneaux de
ui/panels/. Aucune logique métier ici — uniquement du style Qt répété
à l'identique dans l'ancien ui/main_window.py monolithique.
"""

from PyQt6.QtWidgets import QLabel, QFrame


def info_label(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet(
        "padding:6px 10px; border:1px solid #555; border-radius:4px;"
    )
    return lbl


def separator() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFrameShadow(QFrame.Shadow.Sunken)
    return line
