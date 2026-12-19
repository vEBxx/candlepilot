"""Bestätigungsdialog für die Update-Installation (nie ohne Rückfrage installieren)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from .theme import COLORS


class UpdateConfirmDialog(QDialog):
    """Dialog: „Update auf Version Y installieren?“ mit Ja/Nein."""

    def __init__(self, current_version: str, target_version: str, notes: str = "", size_bytes: int = 0, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Update installieren")
        self.setModal(True)
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 20)
        lay.setSpacing(10)

        title = QLabel(f"Update auf Version {target_version} installieren?")
        title.setWordWrap(True)
        title.setStyleSheet(f"color: {COLORS['text']}; font-size: 16px; font-weight: 800;")
        lay.addWidget(title)

        info = QLabel(f"Installiert ist Version {current_version}. Die neue Version wird in einen eigenen Ordner "
                      "neben der App entpackt und vor dem Umschalten geprüft (Health-Check).")
        info.setWordWrap(True)
        info.setStyleSheet(f"color: {COLORS['muted']}; font-size: 12px;")
        lay.addWidget(info)

        if size_bytes:
            size = QLabel(f"Paketgröße: {size_bytes / (1024 * 1024):.1f} MB · Prüfsumme (SHA-256) geprüft")
            size.setStyleSheet(f"color: {COLORS['muted']}; font-size: 11px;")
            lay.addWidget(size)

        if notes:
            caption = QLabel("Hinweise zur Release:")
            caption.setStyleSheet(f"color: {COLORS['muted']}; font-size: 10px; font-weight: 700; letter-spacing: 0.8px;")
            lay.addWidget(caption)
            notes_label = QLabel(notes)
            notes_label.setWordWrap(True)
            notes_label.setStyleSheet(
                f"color: {COLORS['text']}; font-size: 12px; background-color: {COLORS['bg']}; "
                f"border: 1px solid {COLORS['border']}; border-radius: 8px; padding: 10px;"
            )
            lay.addWidget(notes_label)

        hint = QLabel(
            "Deine Einstellungen, Schlüssel, Trades und das Audit-Protokoll bleiben im Datenordner erhalten. "
            "Die bisherige Version bleibt als Rückfall erhalten. Schlägt die Prüfung der neuen Version fehl, "
            "bleibt die alte Version aktiv."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {COLORS['muted']}; font-size: 11px;")
        lay.addWidget(hint)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        buttons.addStretch(1)
        cancel = QPushButton("Nein, nicht jetzt")
        cancel.setObjectName("ghostBtn")
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.btn_install = QPushButton(f"Jetzt auf {target_version} installieren")
        self.btn_install.setObjectName("primaryBtn")
        self.btn_install.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_install.clicked.connect(self.accept)
        buttons.addWidget(self.btn_install)
        lay.addLayout(buttons)
