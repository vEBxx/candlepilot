"""Farben und Stylesheet im Stil eines dunklen Trading-Terminals (Vorlage vie v)."""

from __future__ import annotations

from PySide6.QtGui import QColor, QPalette

COLORS = {
    "bg": "#0a1420",
    "bg_deep": "#070f19",
    "chart_bg": "#0b1725",
    "panel": "#101d2e",
    "panel_alt": "#14263a",
    "panel_hi": "#182d45",
    "inset": "#0c1929",
    "border": "#1c3048",
    "border_hi": "#27405e",
    "text": "#f1f6fc",
    "muted": "#7d93ad",
    "dim": "#5b7189",
    "accent": "#22d3ee",
    "accent_soft": "#a5f3fc",
    "accent_dark": "#0e7490",
    "green": "#16c784",
    "red": "#ea3943",
    "amber": "#f0b90b",
    "blue": "#3b9eff",
    "purple": "#a78bfa",
    "pink": "#f472b6",
}

# Farben der drei EMA-Linien im Chart (schnell, mittel, Trend)
EMA_COLORS = ["#f0b90b", "#3b9eff", "#a78bfa"]

COIN_COLORS = {
    "BTC": ("#f7931a", "#b35c00", "B"),
    "ETH": ("#8a9bff", "#4c5bd4", "E"),
    "SOL": ("#2ce6a8", "#0f9a6c", "S"),
    "BNB": ("#f3ba2f", "#b07c00", "B"),
    "XRP": ("#4fb3ff", "#1c7bd1", "X"),
}


def build_palette() -> QPalette:
    """Dunkle Grundpalette, damit auch ungestylte Bereiche (z. B. Scroll-Flächen) dunkel bleiben."""
    c = COLORS
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(c["bg"]))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Base, QColor(c["inset"]))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(c["panel"]))
    pal.setColor(QPalette.ColorRole.Text, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Button, QColor(c["panel_alt"]))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#1b3a55"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(c["panel_alt"]))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(c["text"]))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(c["muted"]))
    pal.setColor(QPalette.ColorRole.BrightText, QColor(c["red"]))
    return pal


def build_stylesheet() -> str:
    c = COLORS
    return f"""
    QWidget {{
        color: {c['text']};
        font-family: "Segoe UI", "Noto Sans", "DejaVu Sans", sans-serif;
        font-size: 13px;
    }}
    QMainWindow, QDialog, QMessageBox {{ background-color: {c['bg']}; }}
    QLabel {{ background: transparent; }}
    QToolTip {{
        background-color: {c['panel_alt']};
        color: {c['text']};
        border: 1px solid {c['border_hi']};
        padding: 5px 8px;
    }}

    /* Flächen */
    QFrame#header {{ background-color: {c['panel']}; border-bottom: 1px solid {c['border']}; }}
    QFrame#nav {{ background-color: {c['panel']}; border-right: 1px solid {c['border']}; }}
    QFrame#priceStrip {{ background-color: #0b1826; border-bottom: 1px solid {c['border']}; }}
    QFrame#card {{ background-color: {c['panel']}; border: 1px solid {c['border']}; border-radius: 12px; }}
    QFrame#tile {{ background-color: {c['panel']}; border: 1px solid {c['border']}; border-radius: 10px; }}
    QFrame#floatCard {{ background-color: #0e2236; border: 1px solid #2e6482; border-radius: 12px; }}
    QFrame#insetBox {{ background-color: {c['inset']}; border: 1px solid {c['border']}; border-radius: 8px; }}
    QFrame#vline {{ background-color: {c['border']}; max-width: 1px; min-width: 1px; }}

    /* Schrift */
    QLabel#appName {{ font-size: 19px; font-weight: 700; color: {c['text']}; }}
    QLabel#cap {{ color: {c['muted']}; font-size: 10px; font-weight: 700; }}
    QLabel#val {{ color: {c['text']}; font-size: 13px; font-weight: 700; }}
    QLabel#valBig {{ color: {c['text']}; font-size: 26px; font-weight: 700; }}
    QLabel#valMid {{ color: {c['text']}; font-size: 17px; font-weight: 700; }}
    QLabel#valTile {{ color: {c['text']}; font-size: 20px; font-weight: 700; }}
    QLabel#muted {{ color: {c['muted']}; font-size: 12px; }}
    QLabel#hint {{ color: {c['muted']}; font-size: 11px; }}
    QLabel#headline {{ color: {c['text']}; font-size: 15px; font-weight: 700; }}
    QLabel#reason {{ color: #b9c9db; font-size: 12px; }}
    QLabel#nextStep {{ color: {c['text']}; font-size: 12px; font-weight: 600; }}
    QLabel#aiMeta {{ color: #b9c9db; font-size: 12px; font-weight: 600; }}
    QLabel#aiStatus {{ font-size: 12px; font-weight: 700; }}
    QLabel#panelTitle {{ color: {c['text']}; font-size: 13px; font-weight: 700; }}

    QLabel#chipAccent {{
        background-color: rgba(34, 211, 238, 28); color: {c['accent_soft']};
        border: 1px solid {c['accent_dark']}; border-radius: 11px;
        padding: 4px 11px; font-size: 10px; font-weight: 700;
    }}
    QLabel#chipLive {{
        background-color: rgba(234, 57, 67, 70); color: #ffe1de;
        border: 1px solid #ff7b83; border-radius: 11px;
        padding: 4px 12px; font-size: 11px; font-weight: 800;
    }}
    QLabel#chipMuted {{
        background-color: {c['inset']}; color: {c['muted']};
        border: 1px solid {c['border']}; border-radius: 11px;
        padding: 4px 11px; font-size: 10px; font-weight: 700;
    }}
    QLabel#changePill {{ border-radius: 6px; padding: 3px 8px; font-size: 12px; font-weight: 700; }}
    QLabel#changePill[tone="up"] {{ background-color: rgba(22, 199, 132, 36); color: {c['green']}; }}
    QLabel#changePill[tone="down"] {{ background-color: rgba(234, 57, 67, 36); color: {c['red']}; }}
    QLabel#changePill[tone="flat"] {{ background-color: {c['panel_alt']}; color: {c['muted']}; }}

    QLabel#stanceBadge {{ border-radius: 6px; padding: 4px 10px; font-size: 11px; font-weight: 700; }}
    QLabel#stanceBadge[state="buy"] {{
        background-color: rgba(22, 199, 132, 34); color: {c['green']}; border: 1px solid rgba(22, 199, 132, 110);
    }}
    QLabel#stanceBadge[state="sell"] {{
        background-color: rgba(234, 57, 67, 34); color: {c['red']}; border: 1px solid rgba(234, 57, 67, 110);
    }}
    QLabel#stanceBadge[state="wait"] {{
        background-color: rgba(34, 211, 238, 22); color: {c['accent_soft']}; border: 1px solid {c['accent_dark']};
    }}

    /* Status */
    QLabel#banner {{ border-radius: 8px; padding: 10px 16px; font-weight: 600; }}
    QLabel#liveBanner {{
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 rgba(234, 57, 67, 70), stop:1 rgba(180, 35, 45, 45));
        color: #fff1ef; border: 1px solid #ff6b74; border-radius: 8px;
        padding: 11px 16px; font-size: 13px; font-weight: 800;
    }}
    QLabel#banner[state="halted"] {{
        background-color: rgba(234, 57, 67, 40); color: #ffb4ae; border: 1px solid #7a2b33;
    }}
    QLabel#banner[state="paused"] {{
        background-color: rgba(240, 185, 11, 30); color: #ffd98a; border: 1px solid #6d5518;
    }}
    QLabel#statusPill {{ padding: 5px 12px; border-radius: 12px; font-size: 12px; font-weight: 600; }}
    QLabel#statusPill[state="ok"] {{ background-color: rgba(22, 199, 132, 26); color: #6fe3b0; }}
    QLabel#statusPill[state="error"] {{ background-color: rgba(234, 57, 67, 34); color: #ff9d96; }}
    QLabel#statusPill[state="idle"] {{ background-color: {c['panel_alt']}; color: {c['muted']}; }}
    QLabel#riskStatus {{ padding: 8px 12px; border-radius: 8px; font-weight: 700; font-size: 12px; }}
    QLabel#riskStatus[state="active"] {{ background-color: rgba(22, 199, 132, 24); color: #6fe3b0; }}
    QLabel#riskStatus[state="paused"] {{ background-color: rgba(240, 185, 11, 26); color: #ffd98a; }}
    QLabel#riskStatus[state="halted"] {{ background-color: rgba(234, 57, 67, 36); color: #ffb4ae; }}

    /* Eingabefelder */
    QLineEdit {{
        background-color: {c['inset']}; border: 1px solid {c['border']}; border-radius: 6px;
        padding: 5px 9px; color: {c['text']}; min-height: 20px;
        selection-background-color: #1b3a55; selection-color: {c['text']};
    }}
    QLineEdit:hover {{ border-color: {c['border_hi']}; }}
    QLineEdit:focus {{ border-color: {c['accent']}; }}
    QDoubleSpinBox, QSpinBox {{
        background-color: {c['inset']}; border: 1px solid {c['border']}; border-radius: 6px;
        padding: 5px 9px; color: {c['text']}; min-height: 20px;
    }}
    QDoubleSpinBox:hover, QSpinBox:hover {{ border-color: {c['border_hi']}; }}
    QDoubleSpinBox:focus, QSpinBox:focus {{ border-color: {c['accent']}; }}
    QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ width: 16px; background: transparent; border: none; }}
    QComboBox {{
        background-color: {c['panel_alt']}; border: 1px solid {c['border']}; border-radius: 6px;
        padding: 5px 10px; color: {c['text']}; min-height: 20px;
    }}
    QComboBox:hover {{ border-color: {c['border_hi']}; }}
    QComboBox::drop-down {{ border: none; width: 22px; }}
    QComboBox QAbstractItemView {{
        background-color: {c['panel_alt']}; border: 1px solid {c['border_hi']};
        selection-background-color: #1b3a55; color: {c['text']}; outline: 0;
    }}
    QComboBox#symbolCombo {{
        background: transparent; border: 1px solid transparent; border-radius: 6px;
        padding: 0 22px 0 0; color: {c['text']}; font-size: 17px; font-weight: 700; min-height: 22px;
    }}
    QComboBox#symbolCombo:hover {{ border-color: {c['border_hi']}; }}
    QComboBox#symbolCombo QAbstractItemView {{
        background-color: {c['panel_alt']}; border: 1px solid {c['border_hi']};
        selection-background-color: #1b3a55; color: {c['text']}; font-size: 13px; outline: 0;
    }}

    /* Schaltflächen */
    QPushButton {{
        background-color: {c['panel_alt']}; border: 1px solid {c['border_hi']}; border-radius: 6px;
        padding: 6px 12px; color: {c['text']}; font-weight: 600;
    }}
    QPushButton:hover {{ border-color: {c['accent']}; }}
    QPushButton:pressed {{ background-color: {c['panel_hi']}; }}
    QPushButton:disabled {{ color: {c['dim']}; border-color: {c['border']}; background-color: {c['panel']}; }}
    QPushButton#tfBtn {{
        padding: 5px 12px; font-size: 12px; border-radius: 6px;
        background-color: transparent; border: 1px solid {c['border']}; color: {c['muted']};
    }}
    QPushButton#tfBtn:hover {{ color: {c['text']}; border-color: {c['border_hi']}; }}
    QPushButton#tfBtn:checked {{
        background-color: rgba(34, 211, 238, 30); border: 1px solid {c['accent']}; color: {c['accent_soft']};
    }}
    QPushButton#dangerBtn {{
        background-color: #e03844; border: 1px solid #ff6b74; color: #ffffff;
        font-weight: 700; padding: 8px 14px; border-radius: 7px;
    }}
    QPushButton#dangerBtn:hover {{ background-color: #ee4a55; }}
    QPushButton#dangerBtn:disabled {{
        background-color: {c['panel_alt']}; border-color: {c['border']}; color: {c['dim']};
    }}
    QPushButton#ghostBtn {{
        background: transparent; border: 1px solid {c['border']}; color: {c['muted']};
        font-weight: 600; padding: 7px 12px; border-radius: 7px;
    }}
    QPushButton#ghostBtn:hover {{ color: {c['text']}; border-color: {c['border_hi']}; }}
    QPushButton#ghostBtn:disabled {{ color: {c['dim']}; border-color: {c['border']}; }}
    QPushButton#primaryBtn {{
        background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #2dd9f0, stop:1 #0e9ab5);
        border: 1px solid #67e8f9; color: #04121d; font-weight: 800; padding: 8px 16px; border-radius: 8px;
    }}
    QPushButton#primaryBtn:hover {{ background-color: #4fe3f7; }}
    QPushButton#primaryBtn:pressed {{ background-color: #0e9ab5; }}
    QPushButton#primaryBtn:disabled {{
        background-color: {c['panel_alt']}; border-color: {c['border']}; color: {c['dim']};
    }}
    QPushButton#emergencyBtn {{
        background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #ef4b55, stop:1 #c42531);
        border: 1px solid #ff7b83; color: #ffffff; font-weight: 800; font-size: 15px;
        padding: 9px 24px; border-radius: 9px;
    }}
    QPushButton#emergencyBtn:hover {{
        background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #ff5d67, stop:1 #d42c38);
    }}
    QPushButton#emergencyBtn:pressed {{ background-color: #b01f2a; }}
    QPushButton#emergencyBtn[mode="halted"] {{
        background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #f5b83d, stop:1 #c98a0a);
        border: 1px solid #ffd166; color: #1a1204;
    }}

    /* Fortschritt und Hinweise */
    QProgressBar {{
        background-color: {c['inset']}; border: 1px solid {c['border']}; border-radius: 6px;
        min-height: 10px; max-height: 10px;
    }}
    QProgressBar::chunk {{
        border-radius: 5px;
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0891b2, stop:1 #22d3ee);
    }}
    QPushButton#liveBtn {{
        background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #ef4b55, stop:1 #c42531);
        border: 1px solid #ff7b83; color: #ffffff; font-weight: 800; padding: 8px 16px; border-radius: 8px;
    }}
    QPushButton#liveBtn:hover {{ background-color: #ff5d67; }}
    QPushButton#liveBtn:disabled {{
        background-color: {c['panel_alt']}; border-color: {c['border']}; color: {c['dim']};
    }}
    QCheckBox {{ color: {c['text']}; font-size: 12px; spacing: 8px; }}
    QCheckBox::indicator {{
        width: 15px; height: 15px; border: 1px solid {c['border_hi']}; border-radius: 3px;
        background-color: {c['inset']};
    }}
    QCheckBox::indicator:checked {{ background-color: {c['accent']}; border-color: {c['accent']}; }}
    QDialog {{ background-color: {c['panel']}; }}
    QLabel#warnBox {{
        background-color: rgba(240, 185, 11, 22); border: 1px solid #6d5518; border-radius: 8px;
        color: #ffd98a; padding: 10px 14px; font-size: 12px;
    }}

    /* Tabellen */
    QTableWidget {{
        background-color: transparent; alternate-background-color: #0d1a2a;
        border: none; gridline-color: transparent;
    }}
    QHeaderView {{ background-color: transparent; border: none; }}
    QHeaderView::section {{
        background-color: transparent; color: {c['muted']}; border: none;
        border-bottom: 1px solid {c['border']}; padding: 7px 8px;
        font-weight: 600; font-size: 11px;
    }}
    QTableWidget::item {{ padding: 4px 8px; border: none; }}
    QTableWidget::item:selected {{ background-color: #16324b; color: {c['text']}; }}
    QTableCornerButton::section {{ background-color: transparent; border: none; }}

    /* Scrollbalken */
    QScrollArea, QAbstractScrollArea {{ background: transparent; border: none; }}
    QScrollArea > QWidget > QWidget {{ background: transparent; }}
    QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: #263e59; border-radius: 4px; min-height: 24px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    QScrollBar:horizontal {{ height: 0; }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}

    QMessageBox QPushButton {{ min-width: 96px; }}
    """
