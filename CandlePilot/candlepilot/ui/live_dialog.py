"""Bestätigungsdialog für das Einschalten des Live-Modus (Echtgeld).

Zeigt eine Checkliste aller Bedingungen. Der Bestätigungsknopf wird erst aktiv, wenn alle
Bedingungen erfüllt sind und der Nutzer ausdrücklich „LIVE“ eingetippt hat.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from ..live import LiveGateResult
from .theme import COLORS


class LiveConfirmDialog(QDialog):
    """Dialog: „Live-Modus einschalten – echtes Geld“ mit Tippbestätigung „LIVE“."""

    def __init__(self, gate: LiveGateResult, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Live-Modus einschalten – echtes Geld")
        self.setModal(True)
        self.setMinimumWidth(600)
        self.gate = gate
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 20)
        lay.setSpacing(10)

        title = QLabel("⚠ Achtung: Im Live-Modus wird mit echtem Geld an der Börse gehandelt.")
        title.setWordWrap(True)
        title.setStyleSheet(f"color: {COLORS['red']}; font-size: 15px; font-weight: 800;")
        lay.addWidget(title)

        warn = QLabel(
            "Du riskierst echtes Geld. Die App sendet echte Spot-Market-Orders (Kauf und Verkauf) an die "
            "Börse, sobald die Strategie und die Risiko-Prüfung zustimmen. Verluste sind möglich, bis hin "
            "zum Einsatz. Es gibt keine Garantie und keine Rückerstattung. Stop-Loss und Take-Profit sind "
            "Schutzregeln, aber keine Garantie: Bei Kurslücken oder Börsenfehlern kann der Verlust größer "
            "werden, und eine Order kann fehlschlagen oder nur teilweise ausgeführt werden. Der Not-Aus "
            "stoppt sofort und verkauft die offene Position, er benötigt aber eine funktionierende "
            "Verbindung zur Börse."
        )
        warn.setWordWrap(True)
        warn.setStyleSheet(f"color: {COLORS['text']}; font-size: 12px;")
        lay.addWidget(warn)

        caption = QLabel("Was für den Live-Modus erfüllt sein muss:")
        caption.setStyleSheet(f"color: {COLORS['muted']}; font-size: 10px; font-weight: 700; letter-spacing: 0.8px;")
        lay.addWidget(caption)

        for item in gate.items:
            if item.key == "confirm":
                continue
            mark = "✓" if item.ok else "✗"
            color = COLORS["green"] if item.ok else COLORS["red"]
            row = QLabel(f"{mark}  {item.title}: {item.detail}")
            row.setWordWrap(True)
            row.setStyleSheet(f"color: {color}; font-size: 11px;")
            lay.addWidget(row)

        pre_ok = all(item.ok for item in gate.items if item.key != "confirm")
        self.edit: QLineEdit | None = None
        self.btn_confirm = QPushButton("Live-Modus einschalten")
        self.btn_confirm.setObjectName("liveBtn")
        self.btn_confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_confirm.setEnabled(False)
        self.btn_confirm.clicked.connect(self.accept)

        if pre_ok:
            prompt = QLabel("Zum Bestätigen tippe hier das Wort LIVE ein:")
            prompt.setStyleSheet(f"color: {COLORS['text']}; font-size: 12px; font-weight: 600;")
            lay.addWidget(prompt)
            self.edit = QLineEdit()
            self.edit.setPlaceholderText("LIVE")
            self.edit.setMaxLength(8)
            self.edit.textChanged.connect(self._update_confirm)
            lay.addWidget(self.edit)
        else:
            blocked = QLabel(
                "Live bleibt gesperrt. Bitte zuerst die rot markierten Punkte in den Einstellungen "
                "bzw. unter „Backtest“ erledigen."
            )
            blocked.setWordWrap(True)
            blocked.setStyleSheet(f"color: {COLORS['amber']}; font-size: 12px; font-weight: 600;")
            lay.addWidget(blocked)
            self.btn_confirm.setToolTip("Zuerst die fehlenden Punkte erledigen.")

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        buttons.addStretch(1)
        cancel = QPushButton("Abbrechen")
        cancel.setObjectName("ghostBtn")
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        buttons.addWidget(self.btn_confirm)
        lay.addLayout(buttons)

    def _update_confirm(self, *_args) -> None:
        if self.edit is not None:
            self.btn_confirm.setEnabled(self.edit.text().strip() == "LIVE")

    def typed_live(self) -> bool:
        return self.edit is not None and self.edit.text().strip() == "LIVE"
