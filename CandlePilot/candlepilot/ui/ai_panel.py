"""KI-Bereich: zeigt, was die Strategie gerade entscheidet, warum und was als
Nächstes passiert. Wird im Live Chart (kompakt) und in der KI-Ansicht (groß)
verwendet. Bei der Regelstrategie steht die berechnete Begründung darin, bei der
lokalen KI (LM Studio) die echte KI-Antwort: Aktion, Konfidenz, Begründung und
warum die App nicht handelt. Angezeigt wird nur, was wirklich vorliegt."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..strategy import StrategyInsight
from ..util import fmt_number
from .theme import COLORS
from .widgets import add_glow, cap_label, chip_label, repolish, set_state

STANCE_LABELS = {
    "buy": "KAUFSIGNAL",
    "sell": "VERKAUFSSIGNAL",
    "wait": "ABWARTEN",
    "insufficient": "WARTE",
    "error": "KEINE KI-ANTWORT",
}
STANCE_STATE = {"buy": "buy", "sell": "sell", "wait": "wait", "insufficient": "wait", "error": "sell"}


class AiPanel(QFrame):
    def __init__(self, max_reasons: int = 3, show_last: bool = True, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.max_reasons = max_reasons
        self.show_last = show_last

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(cap_label("KI-Strategie"))
        top.addStretch(1)
        self.mode_chip = chip_label("Testmodus")
        top.addWidget(self.mode_chip)
        lay.addLayout(top)

        self.badge = QLabel("ABWARTEN")
        self.badge.setObjectName("stanceBadge")
        self.badge.setProperty("state", "wait")
        self.badge.setSizePolicy(self.badge.sizePolicy().horizontalPolicy(), self.badge.sizePolicy().verticalPolicy())
        badge_row = QHBoxLayout()
        badge_row.addWidget(self.badge)
        badge_row.addStretch(1)
        lay.addLayout(badge_row)

        self.headline = QLabel("Warte auf Marktdaten …")
        self.headline.setObjectName("headline")
        self.headline.setWordWrap(True)
        lay.addWidget(self.headline)

        # Nur bei der KI-Strategie gefüllt: Aktion, Konfidenz und Status (z. B. "Abgelehnt: …").
        self.meta = QLabel("")
        self.meta.setObjectName("aiMeta")
        self.meta.setWordWrap(True)
        self.meta.setVisible(False)
        lay.addWidget(self.meta)

        self.status = QLabel("")
        self.status.setObjectName("aiStatus")
        self.status.setWordWrap(True)
        self.status.setVisible(False)
        lay.addWidget(self.status)

        self.reasons_box = QWidget()
        self.reasons_layout = QVBoxLayout(self.reasons_box)
        self.reasons_layout.setContentsMargins(0, 0, 0, 0)
        self.reasons_layout.setSpacing(4)
        lay.addWidget(self.reasons_box)

        lay.addWidget(cap_label("Nächster Schritt"))
        step_box = QFrame()
        step_box.setObjectName("insetBox")
        step_layout = QVBoxLayout(step_box)
        step_layout.setContentsMargins(10, 8, 10, 8)
        self.next_step = QLabel("–")
        self.next_step.setObjectName("nextStep")
        self.next_step.setWordWrap(True)
        step_layout.addWidget(self.next_step)
        lay.addWidget(step_box)

        self.last_signal = QLabel("")
        self.last_signal.setObjectName("hint")
        self.last_signal.setWordWrap(True)
        self.last_signal.setVisible(False)
        lay.addWidget(self.last_signal)

        self.footnote = QLabel("Strategie wird geladen …")
        self.footnote.setObjectName("hint")
        self.footnote.setWordWrap(True)
        lay.addWidget(self.footnote)
        lay.addStretch(1)

        add_glow(self.mode_chip, "#22d3ee", blur=18, alpha=70)

    def _set_reasons(self, reasons: tuple[str, ...]) -> None:
        while self.reasons_layout.count():
            item = self.reasons_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # Sofort ausblenden und lösen, damit alte Texte nicht über neuen liegen bleiben
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        shown = list(reasons[: self.max_reasons]) if self.max_reasons else list(reasons)
        if not shown:
            shown = ["Noch keine Auswertung – es liegen noch keine Kerzen vor."]
        for text in shown:
            label = QLabel(f"•  {text}")
            label.setObjectName("reason")
            label.setWordWrap(True)
            self.reasons_layout.addWidget(label)

    def update_insight(self, insight: StrategyInsight | None, last_signal_text: str = "") -> None:
        if insight is None:
            stance = "insufficient"
            headline = "Warte auf Marktdaten …"
            reasons: tuple[str, ...] = ("Die Strategie startet, sobald Kerzen geladen sind.",)
            next_step = "Mit der Börse verbinden und auf die ersten Kerzen warten."
        else:
            stance = insight.stance
            headline = insight.headline
            reasons = insight.reasons
            next_step = insight.next_step
        self.badge.setText(STANCE_LABELS.get(stance, "ABWARTEN"))
        set_state(self.badge, STANCE_STATE.get(stance, "wait"))
        self.headline.setText(headline)
        self._set_reasons(reasons)
        self.next_step.setText(next_step)

        # KI-Antwort: Aktion, Konfidenz und Status (nur anzeigen, wenn wirklich vorhanden)
        action = insight.action if insight is not None else ""
        confidence = insight.confidence if insight is not None else None
        status = insight.status if insight is not None else ""
        meta_parts: list[str] = []
        if action:
            meta_parts.append(f"Aktion: {action}")
        if confidence is not None:
            meta_parts.append(f"Konfidenz {fmt_number(confidence, 2)}")
        meta_text = " · ".join(meta_parts)
        self.meta.setText(meta_text)
        self.meta.setVisible(bool(meta_text))
        self.status.setText(status)
        self.status.setVisible(bool(status))
        if status:
            if status in ("Ausgeführt", "Position geschlossen"):
                color = COLORS["green"]
            elif status == "Kein Trade" or status == "Signal wird geprüft" or status == "Keine offene Position":
                color = COLORS["accent_soft"]
            else:
                color = COLORS["amber"]
            self.status.setStyleSheet(f"color: {color};")
        if self.show_last:
            self.last_signal.setVisible(bool(last_signal_text))
            self.last_signal.setText(last_signal_text)
