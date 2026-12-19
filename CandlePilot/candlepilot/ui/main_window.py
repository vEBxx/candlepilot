"""Hauptfenster von CandlePilot im Terminal-Stil (Vorlage vie v).

Aufbau: Kopfzeile (Logo, Status, Papier-Guthaben, Testmodus, Uhrzeit, Not-Aus),
Preiszeile (Coin-Badge, Paar, Kurs, Veränderung, Sparkline, 24h-Werte), linke
Icon-Leiste mit sechs echten Ansichten und der Hauptbereich. Die App ist in
erster Linie zum Beobachten da: Es gibt keinen manuellen Kauf- oder
Verkaufsknopf, gehandelt wird ausschließlich automatisch mit Spielgeld.
"""

from __future__ import annotations

import sys
import time
from dataclasses import replace
from datetime import date
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..audit import AuditLog, event_label
from ..backtest import (
    AI_CHECKS_MAX,
    DEFAULT_AI_CHECKS,
    DEFAULT_FOLDS,
    backtest_signature,
    evaluate_backtest_pass,
    profit_factor_text,
)
from ..config import SYMBOLS, TIMEFRAMES, AppConfig
from ..engine import EXIT_REASON_LABELS, TradingEngine
from ..indicators import ema, macd, rsi
from ..live import (
    MIN_NOTIONAL_BY_EXCHANGE,
    activate_live,
    deactivate_live,
    evaluate_live_gate,
    restore_live_on_startup,
)
from ..costs import cost_info, cost_summary_lines
from ..learning import Journal, ai_caution, compute_lessons, prompt_summary
from ..lmstudio import LmVeto
from ..model_auto import veto_banner_needed
from ..pretrain import load_state as load_pretrain_state, stats_summary as pretrain_stats_summary
from ..market import (
    Sentiment,
    fmt_compact,
    market_sentiment,
    market_snapshot,
    window_label,
)
from ..market_data import TIMEFRAME_SECONDS, MarketDataClient
from ..models import Candle
from ..secrets import EXCHANGE_LABELS, EncryptedFileStore, default_store
from ..stats import daily_stats, overall_stats
from ..storage import Storage
from ..strategy import StrategyInsight, create_strategy
from ..util import (
    fmt_clock,
    fmt_datetime,
    fmt_daytime,
    fmt_eur,
    fmt_fee,
    fmt_number,
    fmt_pct,
    fmt_price,
    fmt_qty,
    fmt_short,
    fmt_time,
    lm_url_problem,
)
from ..updater import (
    UpdateCheckResult,
    UpdateError,
    app_root_from_file,
    inspect_update_package,
    load_pending_update,
    must_defer_install,
    normalize_update_source,
    stage_pending_update,
    update_source_problem,
    updates_dir,
    verify_package_file,
)
from .ai_panel import AiPanel
from .chart import ChartWidget
from .feed import (
    BacktestWorker,
    FeedWorker,
    LmTestWorker,
    ModelSetupWorker,
    ModelStatusWorker,
    PretrainWorker,
    UpdateCheckWorker,
    UpdateDownloadWorker,
    UpdateInstallWorker,
)
from .live_dialog import LiveConfirmDialog
from .update_dialog import UpdateConfirmDialog
from .theme import COLORS, EMA_COLORS
from .widgets import (
    CoinBadge,
    EquityCurveWidget,
    GaugeWidget,
    LogoWidget,
    NavButton,
    SparklineWidget,
    StatTile,
    add_glow,
    cap_label,
    chip_label,
    repolish,
    set_state,
    set_tone,
    value_color,
)

TRADE_COLUMNS = [
    "Nr.", "Eröffnet", "Geschlossen", "Symbol", "Einsatz", "Einstieg",
    "Ausstieg", "Menge", "Gebühren", "Ergebnis", "Grund",
]
NAV_ITEMS = [
    ("dashboard", "Dashboard", "dashboard"),
    ("chart", "Live Chart", "chart"),
    ("positions", "Positionen", "positions"),
    ("ai", "KI", "ai"),
    ("journal", "Journal", "history"),
    ("backtest", "Backtest", "backtest"),
    ("history", "Historie", "history"),
    ("settings", "Einstellungen", "settings"),
]
TIMEFRAME_NAMES = {"1m": "1 Minute", "5m": "5 Minuten", "1h": "1 Stunde", "4h": "4 Stunden"}
# Zeiträume für den Backtest in Tagen (1m bleibt kurz, damit es schnell bleibt und die Börse genug Historie hat)
BACKTEST_RANGES = {
    "1m": [1, 2, 3, 5, 7],
    "5m": [1, 3, 7, 14, 30],
    "1h": [7, 14, 30, 60, 90],
    "4h": [30, 60, 90, 180, 365],
}
BACKTEST_DEFAULT_DAYS = {"1m": 3, "5m": 7, "1h": 14, "4h": 90}
BACKTEST_SEGMENT_ROWS = [
    ("Trades", "trades"),
    ("Gewinn / Verlust", "net"),
    ("Win-Rate", "winrate"),
    ("Profitfaktor", "pf"),
    ("Erwartungswert / Trade", "exp"),
    ("Max. Drawdown", "dd"),
    ("Beste Gewinnserie", "best"),
    ("Längste Verlustserie", "worst"),
    ("Gebühren gesamt", "fees"),
    ("Endkapital", "end"),
    ("Buy and Hold", "bh"),
]
NO_SENTIMENT = Sentiment(False, 0.0, "Zu wenig Daten", None, "seitwärts", None)


def _label(text: str, object_name: str = "") -> QLabel:
    label = QLabel(text)
    if object_name:
        label.setObjectName(object_name)
    return label


def _last_value(series: list[float | None]) -> float | None:
    for value in reversed(series):
        if value is not None:
            return value
    return None


class MainWindow(QMainWindow):
    def __init__(
        self,
        config: AppConfig,
        storage: Storage,
        engine: TradingEngine,
        client: MarketDataClient,
    ) -> None:
        super().__init__()
        self.config = config
        self.storage = storage
        self.engine = engine
        self.client = client
        self.current_symbol = config.symbol
        self.current_timeframe = config.timeframe
        self.candles: list[Candle] = []
        self.provider_label = ""
        self.last_data_ts: float | None = None
        self.last_error: str | None = None
        self.snapshot = None
        self.insight: StrategyInsight | None = None
        self.sentiment: Sentiment = NO_SENTIMENT
        self._loading_settings = False
        self._worker_started = False
        self._signatures: dict[str, tuple] = {}
        self._risk_cards: list[dict[str, QLabel]] = []
        self._gauges: list[GaugeWidget] = []
        self._lm_test_worker: LmTestWorker | None = None
        self._bt_worker: BacktestWorker | None = None
        self._pretrain_worker: PretrainWorker | None = None
        self._model_status_worker: ModelStatusWorker | None = None
        self._model_setup_worker: ModelSetupWorker | None = None
        self._model_status: dict | None = None
        self._model_status_sig = None
        self._model_setup_running = False
        self._journal_signature = None
        self._lessons_cache: list[str] = []
        self._caution_cache: tuple[bool, str] = (False, "")
        self._bt_report = None
        self._live_dialog: LiveConfirmDialog | None = None
        self._live_startup_note = ""
        self._config_save_error = ""
        self._install_root = app_root_from_file(__file__)
        self._update_check_worker: UpdateCheckWorker | None = None
        self._update_download_worker: UpdateDownloadWorker | None = None
        self._update_install_worker: UpdateInstallWorker | None = None
        self._update_result: UpdateCheckResult | None = None
        self._update_startup_result: dict | None = None
        self._update_downloaded = ""
        self._update_logged_versions: set[str] = set()

        # Audit-Protokoll und sicherer Schlüsselspeicher (Schlüssel nie im Klartext)
        self.audit = AuditLog(storage.audit_path)
        self.engine.audit = self.audit
        try:
            self.secrets = default_store(storage.data_dir)
        except Exception:
            self.secrets = EncryptedFileStore(storage.data_dir)

        self._build_ui()
        self._load_settings_into_ui()
        self._restore_live_mode()
        self._apply_mode_ui()

        self.worker = FeedWorker(self.client, config.poll_seconds, self)
        self.worker.candlesReady.connect(self._on_candles_ready)
        self.worker.failed.connect(self._on_feed_failed)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_timer)
        self._timer.start()

        self.refresh_all()
        QTimer.singleShot(1500, self._auto_update_check)
        self._model_timer = QTimer(self)
        self._model_timer.setInterval(180_000)
        self._model_timer.timeout.connect(self._refresh_model_status)
        self._model_timer.start()
        QTimer.singleShot(900, self._refresh_model_status)

    # ================================================================== Aufbau
    def _build_ui(self) -> None:
        self.setWindowTitle(f"CandlePilot – Paper-Trading (Testmodus) · v{__version__}")
        self.resize(1480, 920)
        self.setMinimumSize(1200, 780)

        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_header())
        outer.addWidget(self._build_price_strip())

        body = QWidget()
        body_lay = QHBoxLayout(body)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(0)
        outer.addWidget(body, 1)
        body_lay.addWidget(self._build_nav())

        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(0)
        body_lay.addLayout(content, 1)

        self.live_banner = QLabel("")
        self.live_banner.setObjectName("liveBanner")
        self.live_banner.setWordWrap(True)
        self.live_banner.setVisible(False)
        self.banner = QLabel("")
        self.banner.setObjectName("banner")
        self.banner.setWordWrap(True)
        self.banner.setVisible(False)
        banner_wrap = QWidget()
        banner_lay = QVBoxLayout(banner_wrap)
        banner_lay.setContentsMargins(14, 10, 14, 0)
        banner_lay.setSpacing(6)
        banner_lay.addWidget(self.live_banner)
        banner_lay.addWidget(self.banner)
        self.ai_banner_row = QWidget()
        ai_row = QHBoxLayout(self.ai_banner_row)
        ai_row.setContentsMargins(0, 0, 0, 0)
        ai_row.setSpacing(10)
        self.ai_banner = QLabel("")
        self.ai_banner.setObjectName("banner")
        self.ai_banner.setWordWrap(True)
        ai_row.addWidget(self.ai_banner, 1)
        self.btn_ai_banner_setup = QPushButton("Automatisch einrichten")
        self.btn_ai_banner_setup.setObjectName("ghostBtn")
        self.btn_ai_banner_setup.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ai_banner_setup.clicked.connect(self._on_model_auto_setup)
        ai_row.addWidget(self.btn_ai_banner_setup, 0, Qt.AlignmentFlag.AlignVCenter)
        self.ai_banner_row.setVisible(False)
        banner_lay.addWidget(self.ai_banner_row)
        content.addWidget(banner_wrap)

        self.stack = QStackedWidget()
        content.addWidget(self.stack, 1)
        self.pages = {
            "dashboard": self._build_dashboard_view(),
            "chart": self._build_chart_view(),
            "positions": self._build_positions_view(),
            "ai": self._build_ai_view(),
            "journal": self._build_journal_view(),
            "backtest": self._build_backtest_view(),
            "history": self._build_history_view(),
            "settings": self._build_settings_view(),
        }
        for key, _label_text, _icon in NAV_ITEMS:
            self.stack.addWidget(self.pages[key])
        self.current_page = "chart"
        self._set_page("chart")

    # ------------------------------------------------------------------ Kopfzeile
    def _build_header(self) -> QFrame:
        header = QFrame()
        header.setObjectName("header")
        lay = QHBoxLayout(header)
        lay.setContentsMargins(18, 10, 18, 10)
        lay.setSpacing(12)

        logo = LogoWidget(34)
        add_glow(logo, COLORS["accent"], blur=22, alpha=150)
        lay.addWidget(logo)
        name = QLabel(f'Candle<span style="color: {COLORS["accent"]};">Pilot</span>')
        name.setObjectName("appName")
        lay.addWidget(name)
        lay.addSpacing(8)

        self.status_pill = QLabel("● Verbinde …")
        self.status_pill.setObjectName("statusPill")
        self.status_pill.setProperty("state", "idle")
        lay.addWidget(self.status_pill)
        lay.addStretch(1)

        balance_box = QVBoxLayout()
        balance_box.setSpacing(0)
        self.hdr_balance_cap = cap_label("Papier-Guthaben")
        balance_box.addWidget(self.hdr_balance_cap)
        self.hdr_balance = QLabel("–")
        self.hdr_balance.setObjectName("valMid")
        balance_box.addWidget(self.hdr_balance)
        lay.addLayout(balance_box)
        lay.addSpacing(12)

        self.mode_chip = chip_label("TESTMODUS · SPIELGELD")
        self.mode_chip.setToolTip(
            "Testmodus: Live-Kurse und echte Strategie-Entscheidungen, aber nur Spielgeld. Kein echtes Geld."
        )
        add_glow(self.mode_chip, COLORS["accent"], blur=18, alpha=90)
        lay.addWidget(self.mode_chip)
        lay.addSpacing(12)

        clock_box = QVBoxLayout()
        clock_box.setSpacing(0)
        clock_box.addWidget(cap_label("Uhrzeit"))
        self.hdr_clock = QLabel("--:--:--")
        self.hdr_clock.setObjectName("valMid")
        clock_box.addWidget(self.hdr_clock)
        lay.addLayout(clock_box)
        lay.addSpacing(12)

        self.emergency_btn = QPushButton("NOT-AUS")
        self.emergency_btn.setObjectName("emergencyBtn")
        self.emergency_btn.setProperty("mode", "normal")
        self.emergency_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.emergency_btn.setToolTip(
            "Stoppt sofort den Handel, schließt eine offene Position und sperrt den Handel, "
            "bis der Not-Aus ausdrücklich bestätigt aufgehoben wird."
        )
        self.emergency_btn.clicked.connect(self._on_emergency_clicked)
        add_glow(self.emergency_btn, COLORS["red"], blur=28, alpha=160)
        lay.addWidget(self.emergency_btn)
        return header

    # ------------------------------------------------------------------ Preiszeile
    def _build_price_strip(self) -> QFrame:
        strip = QFrame()
        strip.setObjectName("priceStrip")
        lay = QHBoxLayout(strip)
        lay.setContentsMargins(18, 10, 18, 10)
        lay.setSpacing(14)

        self.coin_badge = CoinBadge(44)
        self.coin_badge.set_symbol(self.current_symbol)
        lay.addWidget(self.coin_badge)

        pair_box = QVBoxLayout()
        pair_box.setSpacing(0)
        self.symbol_combo = QComboBox()
        self.symbol_combo.setObjectName("symbolCombo")
        self.symbol_combo.setFixedWidth(150)
        self.symbol_combo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.symbol_combo.setToolTip("Symbol wählen")
        for symbol in SYMBOLS:
            self.symbol_combo.addItem(symbol.replace("/", " / "), symbol)
        self.symbol_combo.setCurrentIndex(self.symbol_combo.findData(self.current_symbol))
        self.symbol_combo.currentIndexChanged.connect(self._on_symbol_changed)
        arrow = QLabel("▾", self.symbol_combo)
        arrow.setStyleSheet(f"color: {COLORS['muted']}; font-size: 12px; background: transparent;")
        arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        arrow.move(133, 6)
        pair_box.addWidget(self.symbol_combo)
        self.pair_sub = cap_label("Spot · 1 Minute")
        pair_box.addWidget(self.pair_sub)
        lay.addLayout(pair_box)
        lay.addSpacing(4)

        self.big_price = QLabel("–")
        self.big_price.setObjectName("valBig")
        lay.addWidget(self.big_price)

        change_box = QVBoxLayout()
        change_box.setSpacing(3)
        change_box.addStretch(1)
        self.change_pill = QLabel("–")
        self.change_pill.setObjectName("changePill")
        self.change_pill.setProperty("tone", "flat")
        self.change_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        change_box.addWidget(self.change_pill)
        self.change_cap = cap_label("Änderung 24h")
        change_box.addWidget(self.change_cap)
        change_box.addStretch(1)
        lay.addLayout(change_box)

        self.tf_buttons: dict[str, QPushButton] = {}
        tf_box = QHBoxLayout()
        tf_box.setSpacing(6)
        for timeframe in TIMEFRAMES:
            btn = QPushButton(timeframe)
            btn.setObjectName("tfBtn")
            btn.setCheckable(True)
            btn.setChecked(timeframe == self.current_timeframe)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda checked=False, tf=timeframe: self._on_timeframe_clicked(tf))
            self.tf_buttons[timeframe] = btn
            tf_box.addWidget(btn)
        lay.addLayout(tf_box)
        lay.addSpacing(4)

        self.sparkline = SparklineWidget()
        lay.addWidget(self.sparkline)
        lay.addStretch(1)

        self.stat_high_cap = cap_label("24h Hoch")
        self.stat_low_cap = cap_label("24h Tief")
        self.stat_vol_cap = cap_label("Volumen 24h")
        for cap_widget, attr in (
            (self.stat_high_cap, "stat_high"),
            (self.stat_low_cap, "stat_low"),
            (self.stat_vol_cap, "stat_vol"),
        ):
            box = QVBoxLayout()
            box.setSpacing(2)
            box.addWidget(cap_widget)
            value = QLabel("–")
            value.setObjectName("valMid")
            box.addWidget(value)
            setattr(self, attr, value)
            lay.addLayout(box)
            lay.addSpacing(8)
        return strip

    # ------------------------------------------------------------------ Icon-Leiste
    def _build_nav(self) -> QFrame:
        nav = QFrame()
        nav.setObjectName("nav")
        nav.setFixedWidth(90)
        lay = QVBoxLayout(nav)
        lay.setContentsMargins(2, 10, 2, 10)
        lay.setSpacing(6)
        self.nav_buttons: dict[str, NavButton] = {}
        for key, text, icon in NAV_ITEMS:
            btn = NavButton(key, text, icon)
            btn.clicked.connect(self._set_page)
            self.nav_buttons[key] = btn
            lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addStretch(1)
        return nav

    def _set_page(self, key: str) -> None:
        if key not in self.pages:
            return
        self.current_page = key
        self.stack.setCurrentWidget(self.pages[key])
        for k, btn in self.nav_buttons.items():
            btn.set_active(k == key)

    # ------------------------------------------------------------------ Bausteine
    def _page(self, margins=(18, 16, 18, 16)) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(*margins)
        lay.setSpacing(12)
        return page, lay

    def _scroll_page(self, content: QWidget) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(content)
        return area

    def _card(self, title: str | None = None) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 16)
        lay.setSpacing(8)
        if title:
            lay.addWidget(cap_label(title))
        return card, lay

    def _grid_row(self, grid: QGridLayout, row: int, text: str, attr: str | None = None) -> QLabel:
        grid.addWidget(_label(text, "muted"), row, 0)
        value = _label("–", "val")
        value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(value, row, 1)
        if attr:
            setattr(self, attr, value)
        return value

    def _make_table(self, headers: list[str]) -> QTableWidget:
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(28)
        table.horizontalHeader().setHighlightSections(False)
        table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        return table

    def _set_table_rows(
        self,
        key: str,
        signature: tuple,
        table: QTableWidget,
        rows: list[list],
        numeric_cols: set[int] = frozenset(),
        center_cols: set[int] = frozenset(),
        bold_cols: set[int] = frozenset(),
    ) -> None:
        if self._signatures.get(key) == signature:
            return
        self._signatures[key] = signature
        table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, cell in enumerate(row):
                if isinstance(cell, tuple):
                    text, color = cell
                else:
                    text, color = cell, None
                item = QTableWidgetItem(str(text))
                if c in numeric_cols:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                elif c in center_cols:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if color:
                    item.setForeground(QColor(color))
                    if c in bold_cols:
                        font = item.font()
                        font.setBold(True)
                        item.setFont(font)
                table.setItem(r, c, item)

    # ------------------------------------------------------------------ Dashboard
    def _build_dashboard_view(self) -> QWidget:
        content, lay = self._page()
        tiles = QHBoxLayout()
        tiles.setSpacing(12)
        self.tile_equity = StatTile("Kontostand")
        self.tile_realized = StatTile("Realisiert gesamt")
        self.tile_today = StatTile("Heute realisiert")
        self.tile_trades = StatTile("Trades heute")
        self.tile_winrate = StatTile("Trefferquote")
        for tile in (self.tile_equity, self.tile_realized, self.tile_today, self.tile_trades, self.tile_winrate):
            tiles.addWidget(tile, 1)
        lay.addLayout(tiles)

        middle = QHBoxLayout()
        middle.setSpacing(12)
        self.ai_panel_dashboard = AiPanel(max_reasons=3, show_last=True)
        middle.addWidget(self.ai_panel_dashboard, 1)

        mood_card, mood_lay = self._card("Marktstimmung")
        mood_card.setFixedWidth(360)
        gauge = GaugeWidget()
        self._gauges.append(gauge)
        mood_lay.addWidget(gauge)
        mood_grid = QGridLayout()
        mood_grid.setHorizontalSpacing(14)
        mood_grid.setVerticalSpacing(6)
        mood_grid.setColumnStretch(1, 1)
        self._grid_row(mood_grid, 0, "RSI 14", "dash_sent_rsi")
        self._grid_row(mood_grid, 1, "Trend (EMA 9 / 21)", "dash_sent_trend")
        self._grid_row(mood_grid, 2, "EMA-Abstand", "dash_sent_gap")
        mood_lay.addLayout(mood_grid)
        mood_hint = _label("Berechnet aus EMA-Abstand und RSI – eine Einordnung, keine Vorhersage.", "hint")
        mood_hint.setWordWrap(True)
        mood_lay.addWidget(mood_hint)
        mood_lay.addStretch(1)
        middle.addWidget(mood_card)
        lay.addLayout(middle, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(12)
        trades_card, trades_lay = self._card("Letzte Trades")
        self.dash_trades_table = self._make_table(["Zeit", "Symbol", "Ergebnis", "Grund"])
        self.dash_trades_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.dash_trades_table.setMinimumHeight(120)
        trades_lay.addWidget(self.dash_trades_table)
        bottom.addWidget(trades_card, 1)

        signals_card, signals_lay = self._card("Letzte Signale der Strategie")
        self.dash_signals_table = self._make_table(["Zeit", "Signal", "Begründung", "Status"])
        self.dash_signals_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.dash_signals_table.setMinimumHeight(120)
        signals_lay.addWidget(self.dash_signals_table)
        bottom.addWidget(signals_card, 1)
        lay.addLayout(bottom, 1)
        content.setMinimumHeight(650)
        return self._scroll_page(content)

    # ------------------------------------------------------------------ Live Chart
    def _build_chart_view(self) -> QWidget:
        page, lay = self._page(margins=(14, 12, 14, 12))
        row = QHBoxLayout()
        row.setSpacing(12)
        lay.addLayout(row, 1)

        chart_card = QFrame()
        chart_card.setObjectName("card")
        cl = QVBoxLayout(chart_card)
        cl.setContentsMargins(10, 8, 10, 8)
        cl.setSpacing(4)

        legend_row = QHBoxLayout()
        legend_row.setContentsMargins(8, 2, 8, 0)
        legend_row.setSpacing(10)
        cf = self.config
        legend_bits = [
            (EMA_COLORS[0], f"EMA {cf.ema_fast}"),
            (EMA_COLORS[1], f"EMA {cf.ema_slow}"),
            (EMA_COLORS[2], f"EMA {cf.ema_trend}"),
            (COLORS["green"], "Kaufsignal"),
            (COLORS["red"], "Verkaufssignal"),
            (COLORS["amber"], "Trade-Einstieg"),
        ]
        legend_html = "&nbsp;&nbsp;&nbsp;".join(
            f'<span style="color:{color};">●</span> {text}' for color, text in legend_bits
        )
        legend_label = QLabel(legend_html)
        legend_label.setObjectName("muted")
        legend_label.setTextFormat(Qt.TextFormat.RichText)
        legend_row.addWidget(legend_label)
        legend_row.addStretch(1)
        self.chart_info = _label("", "hint")
        legend_row.addWidget(self.chart_info)
        cl.addLayout(legend_row)

        self.chart_wrap = QWidget()
        self.chart_wrap.setMinimumHeight(300)
        wrap_lay = QVBoxLayout(self.chart_wrap)
        wrap_lay.setContentsMargins(0, 0, 0, 0)
        wrap_lay.setSpacing(0)
        self.chart = ChartWidget(
            ema_fast=cf.ema_fast,
            ema_slow=cf.ema_slow,
            ema_trend=cf.ema_trend,
            rsi_period=cf.rsi_period,
        )
        wrap_lay.addWidget(self.chart)
        cl.addWidget(self.chart_wrap, 1)
        row.addWidget(chart_card, 1)

        # Schwebende Karte für die offene Papier-Position (über dem Chart)
        self.float_card = self._build_float_card()
        self.float_card.setParent(self.chart_wrap)
        self.float_card.setVisible(False)
        self.chart_wrap.installEventFilter(self)

        # Rechte Spalte: KI-Bereich, Risiko, Marktstimmung
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFixedWidth(374)
        right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        right_lay = QVBoxLayout(inner)
        right_lay.setContentsMargins(0, 0, 8, 4)
        right_lay.setSpacing(12)
        self.ai_panel_compact = AiPanel(max_reasons=3, show_last=True)
        right_lay.addWidget(self.ai_panel_compact)
        right_lay.addWidget(self._build_risk_card())
        right_lay.addStretch(1)
        gauge_card, gauge_lay = self._card("Marktstimmung")
        gauge = GaugeWidget()
        self._gauges.append(gauge)
        gauge_lay.addWidget(gauge)
        gauge_hint = _label("Berechnet aus EMA-Abstand und RSI – keine Vorhersage.", "hint")
        gauge_hint.setWordWrap(True)
        gauge_lay.addWidget(gauge_hint)
        right_lay.addWidget(gauge_card)
        right_scroll.setWidget(inner)
        row.addWidget(right_scroll)
        return page

    def _build_float_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("floatCard")
        card.setFixedWidth(264)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(cap_label("Papier-Position"))
        top.addStretch(1)
        self.fc_symbol = _label("", "muted")
        top.addWidget(self.fc_symbol)
        lay.addLayout(top)

        pnl_row = QHBoxLayout()
        pnl_row.setSpacing(8)
        self.fc_pnl = QLabel("–")
        self.fc_pnl.setStyleSheet("font-size: 21px; font-weight: 700;")
        pnl_row.addWidget(self.fc_pnl)
        self.fc_pct = _label("", "muted")
        pnl_row.addWidget(self.fc_pct)
        pnl_row.addStretch(1)
        lay.addLayout(pnl_row)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(5)
        grid.setColumnStretch(1, 1)
        self._grid_row(grid, 0, "Einsatz", "fc_stake")
        self._grid_row(grid, 1, "Einstieg", "fc_entry")
        self._grid_row(grid, 2, "Take Profit", "fc_tp")
        self._grid_row(grid, 3, "Stop Loss", "fc_sl")
        self.fc_tp.setStyleSheet(f"color: {COLORS['green']};")
        self.fc_sl.setStyleSheet(f"color: {COLORS['red']};")
        lay.addLayout(grid)

        self.fc_close = QPushButton("Position schliessen")
        self.fc_close.setObjectName("dangerBtn")
        self.fc_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fc_close.clicked.connect(self._on_close_position)
        lay.addWidget(self.fc_close)
        return card

    def _build_risk_card(self) -> QFrame:
        card, lay = self._card("Risiko-Status")
        status = _label("Handel aktiv", "riskStatus")
        status.setProperty("state", "active")
        status.setWordWrap(True)
        lay.addWidget(status)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        day = self._grid_row(grid, 0, "Trades heute")
        hour = self._grid_row(grid, 1, "Trades letzte Stunde")
        pnl = self._grid_row(grid, 2, "Ergebnis heute")
        limit = self._grid_row(grid, 3, "Tagesverlust-Grenze")
        lay.addLayout(grid)
        self._risk_cards.append({"status": status, "day": day, "hour": hour, "pnl": pnl, "limit": limit})
        return card

    def eventFilter(self, obj, event) -> bool:
        if obj is self.chart_wrap and event.type() == QEvent.Type.Resize:
            self.float_card.move(76, 10)
            self.float_card.raise_()
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------ Positionen
    def _build_positions_view(self) -> QWidget:
        content, lay = self._page()
        row = QHBoxLayout()
        row.setSpacing(12)
        lay.addLayout(row, 1)

        pos_card, pos_lay = self._card("Offene Papier-Position")
        self.pos_empty = _label("Keine offene Papier-Position.", "muted")
        pos_lay.addWidget(self.pos_empty)
        self.pos_box = QWidget()
        grid = QGridLayout(self.pos_box)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        self._grid_row(grid, 0, "Symbol", "pos_symbol")
        self._grid_row(grid, 1, "Richtung", "pos_side")
        self._grid_row(grid, 2, "Einsatz", "pos_stake")
        self._grid_row(grid, 3, "Menge", "pos_qty")
        self._grid_row(grid, 4, "Einstieg", "pos_entry")
        self._grid_row(grid, 5, "Aktueller Kurs", "pos_price")
        self._grid_row(grid, 6, "Stop-Loss", "pos_sl")
        self._grid_row(grid, 7, "Take-Profit", "pos_tp")
        self._grid_row(grid, 8, "Buchgewinn", "pos_pnl")
        self._grid_row(grid, 9, "Eröffnet", "pos_time")
        self.pos_box.setVisible(False)
        pos_lay.addWidget(self.pos_box)
        self.btn_close_pos = QPushButton("Position schliessen")
        self.btn_close_pos.setObjectName("dangerBtn")
        self.btn_close_pos.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close_pos.clicked.connect(self._on_close_position)
        self.btn_close_pos.setEnabled(False)
        btn_row = QHBoxLayout()
        btn_row.addWidget(self.btn_close_pos)
        btn_row.addStretch(1)
        pos_lay.addLayout(btn_row)
        note = _label(
            "Automatisches Paper-Trading: nur Long, eine Position, kein Nachkaufen bei Verlust. "
            "Stop-Loss und Take-Profit werden laufend aus dem Live-Kurs geprüft.",
            "hint",
        )
        note.setWordWrap(True)
        pos_lay.addWidget(note)
        pos_lay.addStretch(1)
        row.addWidget(pos_card, 1)

        side = QVBoxLayout()
        side.setSpacing(12)
        side.addWidget(self._build_risk_card())
        rules_card, rules_lay = self._card("Aktive Risiko-Regeln")
        rules_grid = QGridLayout()
        rules_grid.setHorizontalSpacing(14)
        rules_grid.setVerticalSpacing(7)
        rules_grid.setColumnStretch(1, 1)
        self.rule_labels: dict[str, QLabel] = {}
        for i, (text, key) in enumerate(
            (
                ("Einsatz pro Trade", "stake"),
                ("Stop-Loss", "sl"),
                ("Take-Profit", "tp"),
                ("Tagesverlust-Grenze", "loss"),
                ("Trades pro Stunde (max.)", "hour"),
                ("Trades pro Tag (max.)", "day"),
            )
        ):
            self.rule_labels[key] = self._grid_row(rules_grid, i, text)
        rules_lay.addLayout(rules_grid)
        side.addWidget(rules_card)
        side.addStretch(1)
        holder = QWidget()
        holder.setLayout(side)
        holder.setFixedWidth(380)
        row.addWidget(holder)
        return self._scroll_page(content)

    # ------------------------------------------------------------------ KI-Ansicht
    def _build_ai_view(self) -> QWidget:
        content, lay = self._page()
        row = QHBoxLayout()
        row.setSpacing(12)
        lay.addLayout(row, 1)

        self.ai_panel_full = AiPanel(max_reasons=0, show_last=True)
        row.addWidget(self.ai_panel_full, 1)

        side = QVBoxLayout()
        side.setSpacing(12)

        ind_card, ind_lay = self._card("Indikator-Werte")
        ind_grid = QGridLayout()
        ind_grid.setHorizontalSpacing(14)
        ind_grid.setVerticalSpacing(7)
        ind_grid.setColumnStretch(1, 1)
        self.ind_labels: dict[str, QLabel] = {}
        for i, (text, key) in enumerate(
            (
                ("EMA 9 (schnell)", "ema_fast"),
                ("EMA 21 (mittel)", "ema_slow"),
                ("EMA 50 (Trend)", "ema_trend"),
                ("RSI 14", "rsi"),
                ("MACD-Linie (12, 26)", "macd"),
                ("MACD-Signal (9)", "macd_signal"),
                ("Histogramm", "hist"),
                ("Abstand EMA 9 – 21", "gap"),
                ("Marktstimmung", "sentiment"),
            )
        ):
            self.ind_labels[key] = self._grid_row(ind_grid, i, text)
        ind_lay.addLayout(ind_grid)
        side.addWidget(ind_card)

        rules_card, rules_lay = self._card("So arbeitet die Strategie")
        self.ai_rules_label = _label("", "muted")
        self.ai_rules_label.setWordWrap(True)
        rules_lay.addWidget(self.ai_rules_label)
        side.addWidget(rules_card)

        model_card, model_lay = self._card("KI-Modell")
        self.model_status_label = _label("Prüfe LM Studio …", "muted")
        self.model_status_label.setWordWrap(True)
        model_lay.addWidget(self.model_status_label)
        self.model_status_detail = _label("", "hint")
        self.model_status_detail.setWordWrap(True)
        model_lay.addWidget(self.model_status_detail)
        self.model_auto_check = QCheckBox("KI-Modell automatisch wählen")
        self.model_auto_check.setChecked(bool(getattr(self.config, "lm_auto_model", True)))
        self.model_auto_check.setToolTip(
            "True: Geeignetes Instruct-Modell wird bevorzugt (geladen zuerst), passend zu RAM/VRAM; "
            "fehlt eins, wird über die lms-CLI ein empfohlenes Modell geladen oder heruntergeladen."
        )
        self.model_auto_check.toggled.connect(self._on_model_auto_toggle)
        model_lay.addWidget(self.model_auto_check)
        mrow1 = QHBoxLayout()
        mrow1.setSpacing(8)
        self.btn_model_auto = QPushButton("Automatisch einrichten")
        self.btn_model_auto.setObjectName("primaryBtn")
        self.btn_model_auto.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_model_auto.clicked.connect(self._on_model_auto_setup)
        self.btn_model_server = QPushButton("Server starten")
        self.btn_model_server.setObjectName("ghostBtn")
        self.btn_model_server.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_model_server.clicked.connect(self._on_model_server_start)
        self.btn_model_cancel = QPushButton("Abbrechen")
        self.btn_model_cancel.setObjectName("ghostBtn")
        self.btn_model_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_model_cancel.setEnabled(False)
        self.btn_model_cancel.clicked.connect(self._on_model_setup_cancel)
        mrow1.addWidget(self.btn_model_auto)
        mrow1.addWidget(self.btn_model_server)
        mrow1.addWidget(self.btn_model_cancel)
        mrow1.addStretch(1)
        model_lay.addLayout(mrow1)
        mrow2 = QHBoxLayout()
        mrow2.setSpacing(8)
        self.model_combo = QComboBox()
        self.model_combo.setToolTip("Geeignete und geladene Modelle aus LM Studio")
        self.btn_model_choose = QPushButton("Anderes Modell wählen")
        self.btn_model_choose.setObjectName("ghostBtn")
        self.btn_model_choose.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_model_choose.clicked.connect(self._on_model_choose)
        self.btn_model_load = QPushButton("Modell laden")
        self.btn_model_load.setObjectName("ghostBtn")
        self.btn_model_load.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_model_load.clicked.connect(self._on_model_load)
        mrow2.addWidget(self.model_combo, 1)
        model_lay.addLayout(mrow2)
        mrow3 = QHBoxLayout()
        mrow3.setSpacing(8)
        mrow3.addWidget(self.btn_model_choose)
        mrow3.addWidget(self.btn_model_load)
        mrow3.addStretch(1)
        model_lay.addLayout(mrow3)
        self.model_progress = QProgressBar()
        self.model_progress.setRange(0, 100)
        self.model_progress.setValue(0)
        self.model_progress.setTextVisible(False)
        model_lay.addWidget(self.model_progress)
        self.model_step_label = _label("", "hint")
        self.model_step_label.setWordWrap(True)
        model_lay.addWidget(self.model_step_label)
        self.model_hint_label = _label("", "hint")
        self.model_hint_label.setWordWrap(True)
        model_lay.addWidget(self.model_hint_label)
        side.addWidget(model_card)

        knowledge_card, knowledge_lay = self._card("Was die KI weiß und gelernt hat")
        self.ai_knowledge_label = _label("", "muted")
        self.ai_knowledge_label.setWordWrap(True)
        knowledge_lay.addWidget(self.ai_knowledge_label)
        side.addWidget(knowledge_card)
        side.addStretch(1)
        holder = QWidget()
        holder.setLayout(side)
        holder.setFixedWidth(390)
        row.addWidget(holder)
        return self._scroll_page(content)

    # ------------------------------------------------------------------ KI-Modell
    def _on_model_auto_toggle(self, checked: bool) -> None:
        self.config.lm_auto_model = bool(checked)
        self._save_config()

    def _refresh_model_status(self, *_args) -> None:
        """Prüft LM Studio im Hintergrund (Start, alle 3 Minuten, nach Aktionen)."""
        if self._model_status_worker is not None and self._model_status_worker.isRunning():
            return
        worker = ModelStatusWorker(self.config, self)
        worker.done.connect(self._apply_model_status)
        self._model_status_worker = worker
        worker.start()

    def _apply_model_status(self, status: dict) -> None:
        self._model_status = status
        if not hasattr(self, "model_status_label"):
            return
        loaded = list(status.get("loaded") or [])
        suitable = list(status.get("suitable") or [])
        chosen = status.get("chosen")
        cli_path = str(status.get("cli_path") or "")
        sig = (
            bool(status.get("reachable")), tuple(m.id for m in suitable), tuple(m.id for m in loaded),
            getattr(chosen, "id", None), cli_path, str(status.get("message") or ""),
            str(status.get("reason") or ""),
        )
        need_banner, banner_text = veto_banner_needed(self.config, status)
        self.ai_banner.setText(banner_text)
        self.ai_banner_row.setVisible(bool(need_banner))
        if sig == self._model_status_sig:
            return
        self._model_status_sig = sig
        if status.get("reachable"):
            source = "API /api/v0/models" if status.get("source") == "api_v0" else "API /v1/models"
            if chosen is not None:
                first = f"LM Studio: erreichbar · Server läuft ({source}) · Modell: {chosen.label()}"
            else:
                first = f"LM Studio: erreichbar · Server läuft ({source}) · kein geeignetes Modell"
            detail_lines = [str(status.get("reason") or status.get("message") or "")]
            if chosen is not None and chosen.reasoning:
                detail_lines.append("Reasoning-Modell: Antworten können Denktext enthalten – nur mit Vorsicht.")
            detail_lines.append(
                f"RAM/GPU werden beim Einrichten geprüft · lms-CLI: {cli_path}" if cli_path
                else "lms-CLI nicht gefunden (automatisches Laden/Herunterladen nicht möglich)."
            )
            self.model_status_detail.setText("\n".join(l for l in detail_lines if l))
        else:
            self.model_status_label.setText("LM Studio: nicht erreichbar · Server läuft nicht")
            msg = str(status.get("message") or "LM Studio ist nicht erreichbar.")
            extra = f"lms-CLI: {cli_path}" if cli_path else (
                "lms-CLI nicht gefunden – LM Studio starten und das Modell in LM Studio laden."
            )
            self.model_status_detail.setText(msg + "\n" + extra)
        if status.get("reachable"):
            self.model_status_label.setText(first)
        if not (status.get("reachable") and (loaded or chosen)):
            self.model_hint_label.setText(
                "Hinweis: „Automatisch einrichten“ startet den Server (wenn die lms-CLI da ist), wählt das beste "
                "passende Instruct-Modell, lädt es bei Bedarf und prüft es mit einem echten Veto-Testaufruf."
            )
        # Kombobox aktualisieren (geladene zuerst, dann geeignete)
        options: list = []
        for m in loaded + suitable:
            if m.id not in [x.id for x in options]:
                options.append(m)
        current = self.config.lm_model or (chosen.id if chosen is not None else "")
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        for m in options:
            label = m.label() + (" · Embedding (ungeeignet)" if m.embedding else "")
            self.model_combo.addItem(label, m.id)
        idx = self.model_combo.findData(current)
        if idx < 0 and options:
            idx = 0
        if idx >= 0:
            self.model_combo.setCurrentIndex(idx)
        self.model_combo.blockSignals(False)

    def _model_begin_setup(self, action: str, text: str, model_id: str = "") -> None:
        if self._model_setup_running:
            return
        self._model_setup_running = True
        self.btn_model_auto.setEnabled(False)
        self.btn_model_server.setEnabled(False)
        self.btn_model_load.setEnabled(False)
        self.btn_model_cancel.setEnabled(True)
        self.model_progress.setValue(0)
        self.model_step_label.setText(text)
        worker = ModelSetupWorker(self.config, action, model_id, self)
        worker.progress.connect(self._on_model_setup_progress)
        worker.done.connect(self._on_model_setup_done)
        self._model_setup_worker = worker
        worker.start()

    def _on_model_auto_setup(self) -> None:
        self._model_begin_setup("auto", "Richte KI-Modell automatisch ein …")

    def _on_model_server_start(self) -> None:
        self._model_begin_setup("server", "Starte LM Studio Server …")

    def _on_model_load(self) -> None:
        model_id = self.model_combo.currentData() or self.config.lm_model
        if not model_id:
            self.model_step_label.setText("Kein Modell ausgewählt – zuerst „Automatisch einrichten“.")
            return
        self._model_begin_setup("load", f"Lade Modell {model_id} …", str(model_id))

    def _on_model_choose(self) -> None:
        model_id = str(self.model_combo.currentData() or "")
        if not model_id:
            return
        self._adopt_model(model_id)
        self.model_step_label.setText(f"Gewählt: {model_id}. Regel: Modellwechsel setzt die bisherige KI-Freigabe zurück.")
        self._refresh_model_status(True)

    def _adopt_model(self, model_id: str) -> None:
        self.config.lm_model = model_id
        self._save_config()
        veto = getattr(self.engine, "veto", None)
        if veto is not None and hasattr(veto, "baseline_model"):
            veto.baseline_model = model_id
        if getattr(self.engine, "strategy", None) is not None and hasattr(self.engine.strategy, "client"):
            try:
                self.engine.strategy.client.model = model_id
            except Exception:
                pass

    def _on_model_setup_progress(self, pct: int, text: str) -> None:
        self.model_progress.setValue(max(0, min(100, int(pct))))
        self.model_step_label.setText(text)

    def _on_model_setup_done(self, outcome) -> None:
        self._model_setup_running = False
        self.btn_model_auto.setEnabled(True)
        self.btn_model_server.setEnabled(True)
        self.btn_model_load.setEnabled(True)
        self.btn_model_cancel.setEnabled(False)
        status = str(getattr(outcome, "status", "error"))
        message = str(getattr(outcome, "message", "") or "")
        colors = {"ready": COLORS["green"], "cancelled": COLORS["amber"]}
        if status == "ready":
            self.model_progress.setValue(100)
        self.model_step_label.setText(message)
        self.model_step_label.setStyleSheet(f"color: {colors.get(status, COLORS['red'])}; font-size: 11px;")
        if status == "ready" and getattr(outcome, "model", ""):
            self._adopt_model(outcome.model)
        if status in ("ready", "test_failed"):
            self.model_hint_label.setText("Letzter Test: " + (message or status))
        self._refresh_model_status(True)

    def _on_model_setup_cancel(self) -> None:
        if self._model_setup_worker is not None and self._model_setup_worker.isRunning():
            self.btn_model_cancel.setEnabled(False)
            self.model_step_label.setText("Breche ab …")
            self._model_setup_worker.cancel()

    # ------------------------------------------------------------------ Journal
    def _build_journal_view(self) -> QWidget:
        content, lay = self._page()
        top = QHBoxLayout()
        top.setSpacing(12)
        lay.addLayout(top)

        lessons_card, lessons_lay = self._card("Aktuelle Lektionen (aus Journal & KI-Vortraining)")
        self.journal_lessons_label = _label("", "muted")
        self.journal_lessons_label.setWordWrap(True)
        lessons_lay.addWidget(self.journal_lessons_label)
        lessons_hint = _label(
            "Lektionen werden automatisch aus dem Journal berechnet (Trades, Ablehnungen, Veto-Auswertung, "
            "Vortraining) und der KI bei jedem Aufruf mitgegeben. Sie sind ehrliche Beobachtungen, keine Gewinnzusage.",
            "hint",
        )
        lessons_hint.setWordWrap(True)
        lessons_lay.addWidget(lessons_hint)
        top.addWidget(lessons_card, 1)

        pre_card, pre_lay = self._card("KI-Vortraining (alte Kerzen, nur Testmodus)")
        pre_info = _label(
            "Die KI sieht alte Kerzen bis Zeitpunkt T (ohne Zukunft) und sagt die nächste Bewegung voraus "
            "(hoch / runter / seitwärts mit Konfidenz und Begründung). Danach wird mit dem tatsächlichen Verlauf "
            "verglichen. Fehler werden zu Lektionen. Fortschritt wird gespeichert: Abbrechen verliert nichts, "
            "ein Neustart macht an der letzten Stelle weiter. Die Trefferquote wird ehrlich gegen Zufall "
            "(33,3 % bei drei Richtungen) und die Mehrheitsrichtung gestellt – LM Studio muss laufen.",
            "hint",
        )
        pre_info.setWordWrap(True)
        pre_lay.addWidget(pre_info)
        pre_btns = QHBoxLayout()
        pre_btns.setSpacing(8)
        self.btn_pretrain_start = QPushButton("KI-Vortraining starten / fortsetzen")
        self.btn_pretrain_start.setObjectName("primaryBtn")
        self.btn_pretrain_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pretrain_start.clicked.connect(self._on_pretrain_start)
        self.btn_pretrain_cancel = QPushButton("Abbrechen")
        self.btn_pretrain_cancel.setObjectName("ghostBtn")
        self.btn_pretrain_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pretrain_cancel.setEnabled(False)
        self.btn_pretrain_cancel.clicked.connect(self._on_pretrain_cancel)
        pre_btns.addWidget(self.btn_pretrain_start)
        pre_btns.addWidget(self.btn_pretrain_cancel)
        pre_btns.addStretch(1)
        pre_lay.addLayout(pre_btns)
        self.pretrain_progress = QProgressBar()
        self.pretrain_progress.setRange(0, 100)
        self.pretrain_progress.setValue(0)
        self.pretrain_progress.setTextVisible(False)
        pre_lay.addWidget(self.pretrain_progress)
        self.pretrain_status = _label("Noch kein Vortraining gestartet.", "hint")
        self.pretrain_status.setWordWrap(True)
        pre_lay.addWidget(self.pretrain_status)
        self.pretrain_stats = _label("", "hint")
        self.pretrain_stats.setWordWrap(True)
        pre_lay.addWidget(self.pretrain_stats)
        self.pretrain_lessons = _label("", "hint")
        self.pretrain_lessons.setWordWrap(True)
        pre_lay.addWidget(self.pretrain_lessons)
        top.addWidget(pre_card, 1)

        table_card, table_lay = self._card("Trade-Journal (neueste Einträge zuerst)")
        filters = QHBoxLayout()
        filters.setSpacing(8)
        filters.addWidget(_label("Strategie:", "muted"))
        self.journal_strategy_combo = QComboBox()
        self.journal_strategy_combo.addItem("Alle", "")
        for name in (
            "Trend/DCA (EMA-200-Filter)", "4h-Donchian-Breakout", "Regelstrategie (EMA + RSI)",
            "Lokale KI (LM Studio)", "KI-Vortraining",
        ):
            self.journal_strategy_combo.addItem(name, name)
        self.journal_strategy_combo.currentIndexChanged.connect(self._refresh_journal_table)
        filters.addWidget(self.journal_strategy_combo)
        filters.addSpacing(8)
        filters.addWidget(_label("Ergebnis:", "muted"))
        self.journal_outcome_combo = QComboBox()
        for text, value in (
            ("Alle", ""), ("Gewinn", "win"), ("Verlust", "loss"), ("blockiert", "blocked"),
            ("Veto richtig", "right"), ("Veto falsch", "wrong"), ("Prognose richtig", "correct"),
            ("Prognose falsch", "wrong_pred"), ("ungültig", "invalid"),
        ):
            self.journal_outcome_combo.addItem(text, value)
        self.journal_outcome_combo.currentIndexChanged.connect(self._refresh_journal_table)
        filters.addWidget(self.journal_outcome_combo)
        filters.addStretch(1)
        table_lay.addLayout(filters)
        self.journal_table = self._make_table(["Zeit", "Modus", "Art", "Strategie", "Symbol", "Aktion", "Ergebnis", "Grund"])
        header = self.journal_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        self.journal_table.setMinimumHeight(260)
        table_lay.addWidget(self.journal_table)
        lay.addWidget(table_card, 1)
        return self._scroll_page(content)

    def _journal(self) -> Journal:
        return Journal(self.storage.journal_path)

    def _apply_learning_to_engine(self) -> list[str]:
        """Aktualisiert Lektionen und Vorsichtsmode aus dem Journal für Strategie und Veto."""
        entries = self._journal().read()
        lessons = compute_lessons(entries)
        caution = ai_caution(entries)
        strategy = self.engine.strategy
        if hasattr(strategy, "lessons"):
            strategy.lessons = lessons
        veto = getattr(self.engine, "veto", None)
        if veto is not None:
            if hasattr(veto, "set_lessons"):
                veto.set_lessons(lessons)
            if hasattr(veto, "set_caution"):
                veto.set_caution(*caution)
        self._lessons_cache = lessons
        self._caution_cache = caution
        return lessons

    def _refresh_learning(self) -> None:
        if not hasattr(self, "journal_table"):
            return
        lessons = self._apply_learning_to_engine()
        caution_active, caution_reason = self._caution_cache
        lines = ["• " + item for item in lessons] if lessons else [
            "Noch keine Lektionen – es gibt noch zu wenige Trades oder Prognosen."
        ]
        if caution_active:
            lines.append("")
            lines.append("VORSICHT AKTIV: " + caution_reason)
        self.journal_lessons_label.setText("\n".join(lines))
        self.journal_lessons_label.setStyleSheet(
            f"color: {COLORS['amber'] if caution_active else COLORS['muted']}; font-size: 11px;"
        )
        self._refresh_journal_table()
        self._refresh_pretrain_area()

    def _refresh_journal_table(self, *_args) -> None:
        if not hasattr(self, "journal_table"):
            return
        strategy = self.journal_strategy_combo.currentData() or ""
        outcome = self.journal_outcome_combo.currentData() or ""
        size = self._journal().size()
        signature = (size, strategy, outcome)
        if self._journal_signature == signature:
            return
        self._journal_signature = signature
        kind_labels = {
            "trade": "Trade", "reject": "Ablehnung", "veto": "Veto", "veto_result": "Veto-Auswertung",
            "ai_decision": "KI-Entscheidung", "prediction": "Prognose", "pretrain_lesson": "Lektion",
        }
        outcome_labels = {
            "win": "Gewinn", "loss": "Verlust", "neutral": "neutral", "blocked": "blockiert",
            "right": "richtig", "wrong": "falsch", "correct": "Prognose richtig", "invalid": "ungültig",
            "info": "Info", "open": "offen",
        }
        entries = list(reversed(self._journal().read()))
        rows: list[list] = []
        for item in entries:
            if strategy and str(item.get("strategy", "")) != strategy:
                continue
            item_outcome = str(item.get("outcome", ""))
            if outcome:
                if outcome == "wrong_pred":
                    if not (item_outcome == "wrong" and item.get("kind") == "prediction"):
                        continue
                elif item_outcome != outcome:
                    continue
            kind = str(item.get("kind", ""))
            result = outcome_labels.get(item_outcome, item_outcome)
            if item.get("result_eur") is not None:
                result += f" ({float(item['result_eur']):+.4f} €)"
            elif item.get("result_pct") is not None:
                result += f" ({float(item['result_pct']):+.2f} %)"
            reason = str(item.get("note") or item.get("reason") or "")
            rows.append([
                fmt_short(int(item.get("time_ms") or 0)),
                "LIVE" if item.get("mode") == "live" else "Test",
                kind_labels.get(kind, kind),
                str(item.get("strategy", "")),
                str(item.get("symbol", "")),
                str(item.get("action", "")),
                result,
                reason,
            ])
            if len(rows) >= 300:
                break
        table = self.journal_table
        table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                item = QTableWidgetItem(str(text))
                if c == 1 and row[1] == "LIVE":
                    item.setForeground(QColor(COLORS["red"]))
                table.setItem(r, c, item)

    def _refresh_pretrain_area(self) -> None:
        if not hasattr(self, "pretrain_stats"):
            return
        state = load_pretrain_state(self.storage.pretrain_path)
        if not state:
            self.pretrain_stats.setText("Noch keine Vortraining-Daten gespeichert.")
            self.pretrain_lessons.setText("")
            return
        s = pretrain_stats_summary(state)
        self.pretrain_stats.setText(
            f"Prognosen: {s['predictions']} · Trefferquote: {s['hit_rate_pct']:.1f} % "
            f"(Zufall bei 3 Richtungen: 33,3 % · Mehrheitsrichtung im Zeitraum: {s['majority_pct']:.0f} % · "
            f"Buy&Hold war in {s['buy_hold_up_pct']:.0f} % der Fälle „hoch“) · ungültige Antworten: {s['invalid']} · "
            f"Fortschritt: {s['done']}/{s['total']}" + (" · abgeschlossen" if s["completed"] else "")
        )
        lessons = list(s.get("lessons") or [])
        self.pretrain_lessons.setText(
            "Lektionen aus dem Vortraining:\n" + "\n".join("• " + x for x in lessons) if lessons else ""
        )

    def _set_pretrain_status(self, text: str, tone: str = "hint") -> None:
        colors = {"ok": COLORS["green"], "error": COLORS["red"], "warn": COLORS["amber"], "hint": COLORS["muted"]}
        self.pretrain_status.setText(text)
        self.pretrain_status.setStyleSheet(f"color: {colors.get(tone, COLORS['muted'])}; font-size: 11px;")

    def _pretrain_finish_ui(self) -> None:
        self.btn_pretrain_start.setEnabled(True)
        self.btn_pretrain_cancel.setEnabled(False)

    def _on_pretrain_start(self) -> None:
        if self.engine.mode == "live":
            self._set_pretrain_status("KI-Vortraining ist nur im Testmodus erlaubt – Live ist aktiv.", "error")
            return
        if self._pretrain_worker is not None and self._pretrain_worker.isRunning():
            return
        symbol = self.current_symbol
        timeframe = self.current_timeframe
        days = {"1m": 7, "5m": 30, "1h": 180, "4h": 365}.get(timeframe, 90)
        end_ms = int(time.time() * 1000)
        start_ms = end_ms - days * 86_400_000
        self.btn_pretrain_start.setEnabled(False)
        self.btn_pretrain_cancel.setEnabled(True)
        self.pretrain_progress.setValue(0)
        self._set_pretrain_status(
            f"Lade historische Kerzen für {symbol} ({timeframe}, {days} Tage) und starte Vortraining …", "hint"
        )
        worker = PretrainWorker(
            self.client, self.config, symbol, timeframe, start_ms, end_ms,
            self.storage.pretrain_path, self.storage.journal_path, self,
        )
        worker.progress.connect(self._on_pretrain_progress)
        worker.done.connect(self._on_pretrain_done)
        worker.failed.connect(self._on_pretrain_failed)
        worker.cancelled.connect(self._on_pretrain_cancelled)
        self._pretrain_worker = worker
        worker.start()

    def _on_pretrain_progress(self, done: int, total: int, stats: dict) -> None:
        pct = int(done / total * 100) if total else 0
        self.pretrain_progress.setValue(max(0, min(100, pct)))
        self._set_pretrain_status(
            f"Prognose {done} von {total} · Trefferquote {stats.get('hit_rate_pct', 0.0):.1f} % "
            f"(Zufall 33,3 %) · ungültig {stats.get('invalid', 0)}",
            "hint",
        )

    def _on_pretrain_done(self, stats: dict) -> None:
        self._pretrain_finish_ui()
        self.pretrain_progress.setValue(100)
        self._set_pretrain_status(
            f"Vortraining abgeschlossen: {stats.get('predictions', 0)} Prognosen, Trefferquote "
            f"{stats.get('hit_rate_pct', 0.0):.1f} % (Zufall 33,3 %, Mehrheitsrichtung {stats.get('majority_pct', 0.0):.0f} %). "
            "Die Lektionen stehen jetzt im Prompt der KI.",
            "ok",
        )
        self._journal_signature = None
        self._refresh_learning()

    def _on_pretrain_failed(self, message: str) -> None:
        self._pretrain_finish_ui()
        self._set_pretrain_status("Vortraining fehlgeschlagen: " + message, "error")

    def _on_pretrain_cancelled(self) -> None:
        self._pretrain_finish_ui()
        self._set_pretrain_status(
            "Vortraining abgebrochen – Fortschritt ist gespeichert und wird beim nächsten Start fortgesetzt.", "warn"
        )
        self._journal_signature = None
        self._refresh_learning()

    def _on_pretrain_cancel(self) -> None:
        if self._pretrain_worker is not None and self._pretrain_worker.isRunning():
            self.btn_pretrain_cancel.setEnabled(False)
            self._set_pretrain_status("Breche ab …", "hint")
            self._pretrain_worker.cancel()

    # ------------------------------------------------------------------ Backtest
    def _build_backtest_view(self) -> QWidget:
        content, lay = self._page()
        row = QHBoxLayout()
        row.setSpacing(12)
        lay.addLayout(row, 1)

        # ---------------- linke Spalte: Einstellungen + Rechenweg
        left_wrap = QWidget()
        left = QVBoxLayout(left_wrap)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(12)

        set_card, set_lay = self._card("Backtest-Einstellungen")
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(9)
        grid.setColumnStretch(0, 1)

        def combo() -> QComboBox:
            box = QComboBox()
            box.setMinimumWidth(170)
            return box

        self.bt_strategy_combo = combo()
        self.bt_strategy_combo.addItem("Trend/DCA (EMA-200-Filter)", "trend_dca")
        self.bt_strategy_combo.addItem("4h-Donchian-Breakout", "donchian")
        self.bt_strategy_combo.addItem("Regelstrategie (EMA + RSI)", "rules")
        self.bt_strategy_combo.addItem("Lokale KI (LM Studio)", "lmstudio")
        self.bt_symbol_combo = combo()
        for sym in SYMBOLS:
            self.bt_symbol_combo.addItem(sym, sym)
        self.bt_tf_combo = combo()
        for tf in TIMEFRAMES:
            self.bt_tf_combo.addItem(f"{TIMEFRAME_NAMES[tf]} ({tf})", tf)
        self.bt_days_combo = combo()

        self.bt_slippage_spin = QDoubleSpinBox()
        self.bt_slippage_spin.setRange(0.0, 2.0)
        self.bt_slippage_spin.setDecimals(2)
        self.bt_slippage_spin.setSingleStep(0.05)
        self.bt_slippage_spin.setSuffix(" %")
        self.bt_slippage_spin.setValue(0.10)
        self.bt_slippage_spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.bt_slippage_spin.setFixedWidth(136)

        self.bt_ai_limit_spin = QSpinBox()
        self.bt_ai_limit_spin.setRange(1, AI_CHECKS_MAX)
        self.bt_ai_limit_spin.setValue(DEFAULT_AI_CHECKS)
        self.bt_ai_limit_spin.setSuffix(" Aufrufe")
        self.bt_ai_limit_spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.bt_ai_limit_spin.setFixedWidth(136)

        for i, (text, widget) in enumerate(
            (
                ("Strategie", self.bt_strategy_combo),
                ("Symbol", self.bt_symbol_combo),
                ("Zeitrahmen", self.bt_tf_combo),
                ("Zeitraum", self.bt_days_combo),
                ("Slippage je Seite", self.bt_slippage_spin),
                ("KI-Prüfungen (max.)", self.bt_ai_limit_spin),
            )
        ):
            grid.addWidget(_label(text, "muted"), i, 0)
            grid.addWidget(widget, i, 1, Qt.AlignmentFlag.AlignRight)
        set_lay.addLayout(grid)

        hint = _label(
            "Ehrliche Ausführung: Einstieg zum Ask, Ausstieg zum Bid, Gebühr je Seite und Spread wie in den "
            "Einstellungen, Slippage oben. Signale werden erst zur nächsten Kerze zum Eröffnungskurs ausgeführt. "
            "Es wird nur Spielgeld verwendet.",
            "hint",
        )
        hint.setWordWrap(True)
        set_lay.addWidget(hint)

        self.bt_ai_warning = QLabel(
            "Lokale KI (LM Studio): Jede Prüfung ist ein Modellaufruf und dauert einige Sekunden. "
            "Die KI wird höchstens so oft gefragt, wie oben eingestellt (gleichmäßig über den Zeitraum "
            "verteilt) – das kann trotzdem lange dauern. LM Studio muss laufen und der Server eingeschaltet sein."
        )
        self.bt_ai_warning.setObjectName("warnBox")
        self.bt_ai_warning.setWordWrap(True)
        self.bt_ai_warning.setVisible(False)
        set_lay.addWidget(self.bt_ai_warning)

        btns = QHBoxLayout()
        btns.setSpacing(10)
        self.btn_bt_start = QPushButton("Backtest starten")
        self.btn_bt_start.setObjectName("primaryBtn")
        self.btn_bt_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_bt_start.clicked.connect(self._on_backtest_start)
        self.btn_bt_cancel = QPushButton("Abbrechen")
        self.btn_bt_cancel.setObjectName("ghostBtn")
        self.btn_bt_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_bt_cancel.setEnabled(False)
        self.btn_bt_cancel.clicked.connect(self._on_backtest_cancel)
        btns.addWidget(self.btn_bt_start)
        btns.addWidget(self.btn_bt_cancel)
        btns.addStretch(1)
        set_lay.addLayout(btns)

        self.bt_progress = QProgressBar()
        self.bt_progress.setRange(0, 100)
        self.bt_progress.setValue(0)
        self.bt_progress.setTextVisible(False)
        set_lay.addWidget(self.bt_progress)

        self.bt_status = _label("Noch kein Backtest gestartet.", "hint")
        self.bt_status.setWordWrap(True)
        self.bt_status.setMinimumHeight(34)
        set_lay.addWidget(self.bt_status)
        left.addWidget(set_card)

        info_card, info_lay = self._card("So wird gerechnet")
        info = _label(
            "• Die Strategie sieht nur abgeschlossene Kerzen davor. Ein Signal wird erst zur nächsten Kerze "
            "zum Eröffnungskurs ausgeführt – nie zum Schlusskurs der Signalkerze.\n"
            "• Kauf zum Ask, Verkauf zum Bid, Gebühr je Seite und Spread wie in den Einstellungen, dazu Slippage.\n"
            "• Stop-Loss und Take-Profit werden mit Hoch/Tief geprüft. Treffen beide in einer Kerze, gilt der "
            "Stop-Loss. Ein Kurssprung über den Stop wird zum Eröffnungskurs gefüllt.\n"
            "• Training = erste 70 %, Test = letzte 30 %. Jeder Abschnitt startet mit frischem Papierkonto, "
            "damit die Ergebnisse vergleichbar sind.\n"
            "• Walk-Forward: mehrere Abschnitte nacheinander, jeder auf neuem Konto.\n"
            "• Keine Parametersuche: 1 Variante (deine aktuellen Einstellungen). Ein gutes Backtest-Ergebnis "
            "ist keine Garantie für die Zukunft.",
            "hint",
        )
        info.setWordWrap(True)
        info_lay.addWidget(info)
        left.addWidget(info_card)
        left.addStretch(1)
        left_wrap.setFixedWidth(390)
        row.addWidget(left_wrap)

        # ---------------- rechte Spalte: Bericht, Kurve, Walk-Forward
        right_wrap = QWidget()
        right = QVBoxLayout(right_wrap)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(12)
        right_wrap.setMinimumWidth(540)

        self.bt_warnings = QLabel("")
        self.bt_warnings.setObjectName("warnBox")
        self.bt_warnings.setWordWrap(True)
        self.bt_warnings.setVisible(False)
        right.addWidget(self.bt_warnings)

        report_card, report_lay = self._card("Ergebnisbericht")
        self.bt_meta = _label("Noch kein Backtest – links Einstellungen wählen und „Backtest starten“ drücken.", "muted")
        self.bt_meta.setWordWrap(True)
        report_lay.addWidget(self.bt_meta)
        self.bt_summary = _label("", "hint")
        self.bt_summary.setWordWrap(True)
        report_lay.addWidget(self.bt_summary)
        self.bt_gate_note = _label("", "hint")
        self.bt_gate_note.setWordWrap(True)
        self.bt_gate_note.setVisible(False)
        report_lay.addWidget(self.bt_gate_note)
        right.addWidget(report_card)

        segs = QHBoxLayout()
        segs.setSpacing(12)
        self.bt_labels: dict[str, dict[str, QLabel]] = {"train": {}, "test": {}}
        for key, title, row_index in (("train", "Training", 0), ("test", "Test", 1)):
            card, cl = self._card(f"{title} ({70 if key == 'train' else 30} %)")
            period = _label("–", "hint")
            period.setWordWrap(True)
            cl.addWidget(period)
            sgrid = QGridLayout()
            sgrid.setHorizontalSpacing(10)
            sgrid.setVerticalSpacing(6)
            sgrid.setColumnStretch(0, 1)
            for r, (text, name) in enumerate(BACKTEST_SEGMENT_ROWS):
                self.bt_labels[key][name] = self._grid_row(sgrid, r, text)
            cl.addLayout(sgrid)
            self.bt_labels[key]["_period"] = period
            segs.addWidget(card, 1)
        right.addLayout(segs)

        chart_card, chart_lay = self._card("Kapitalkurve")
        legend_row = QHBoxLayout()
        legend_row.setSpacing(12)
        for text, color in (
            ("Training", COLORS["accent"]),
            ("Test", COLORS["green"]),
            ("Einfach halten", COLORS["muted"]),
            ("Startguthaben", COLORS["amber"]),
        ):
            legend = QLabel(f"■ {text}")
            legend.setStyleSheet(f"color: {color}; font-size: 11px;")
            legend_row.addWidget(legend)
        legend_row.addStretch(1)
        chart_lay.addLayout(legend_row)
        self.bt_chart = EquityCurveWidget()
        chart_lay.addWidget(self.bt_chart)
        right.addWidget(chart_card)

        wf_card, wf_lay = self._card("Walk-Forward-Prüfung (nur Testabschnitte)")
        self.bt_wf_table = self._make_table(
            ["Abschnitt", "Zeitraum", "Kerzen", "Trades", "Ergebnis", "Win-Rate", "Max. Drawdown", "Buy and Hold"]
        )
        self.bt_wf_table.setMinimumHeight(120)
        self.bt_wf_table.setMaximumHeight(190)
        header = self.bt_wf_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        for col in range(2, 8):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        wf_lay.addWidget(self.bt_wf_table)
        wf_hint = _label(
            "Jeder Abschnitt läuft auf einem frischen Papierkonto mit denselben Risiko-Regeln; die Strategie "
            "kennt nur die Kerzen davor. Idealerweise sind die Ergebnisse über die Abschnitte ähnlich.",
            "hint",
        )
        wf_hint.setWordWrap(True)
        wf_lay.addWidget(wf_hint)
        right.addWidget(wf_card)
        right.addStretch(1)
        row.addWidget(right_wrap, 1)
        return self._scroll_page(content)

    # ------------------------------------------------------------------ Historie
    def _build_history_view(self) -> QWidget:
        page, lay = self._page()
        tiles = QHBoxLayout()
        tiles.setSpacing(10)
        self.tile_count = StatTile("Trades gesamt")
        self.tile_wl = StatTile("Gewinne / Verluste")
        self.tile_winrate_h = StatTile("Trefferquote")
        self.tile_gross_profit = StatTile("Gewinn brutto")
        self.tile_gross_loss = StatTile("Verlust brutto")
        self.tile_fees = StatTile("Gebühren gesamt")
        self.tile_net = StatTile("Netto-Ergebnis")
        for tile in (
            self.tile_count, self.tile_wl, self.tile_winrate_h, self.tile_gross_profit,
            self.tile_gross_loss, self.tile_fees, self.tile_net,
        ):
            tiles.addWidget(tile, 1)
        lay.addLayout(tiles)

        # Handelsprotokoll über die volle Breite, damit bei 1200 px Fensterbreite alle Spalten passen.
        trades_card, trades_lay = self._card("Handelsprotokoll")
        self.trades_table = self._make_table(TRADE_COLUMNS)
        self.trades_table.horizontalHeader().setSectionResizeMode(
            len(TRADE_COLUMNS) - 1, QHeaderView.ResizeMode.Stretch
        )
        self.trades_table.setMinimumHeight(150)
        trades_lay.addWidget(self.trades_table)
        lay.addWidget(trades_card, 1)

        row = QHBoxLayout()
        row.setSpacing(12)
        lay.addLayout(row)
        daily_card, daily_lay = self._card("Ergebnis pro Tag")
        daily_card.setFixedWidth(380)
        self.daily_table = self._make_table(["Tag", "Trades", "Gebühren", "Ergebnis"])
        self.daily_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.daily_table.setMinimumHeight(140)
        daily_lay.addWidget(self.daily_table)
        row.addWidget(daily_card)

        audit_card, audit_lay = self._card("Audit-Protokoll (neueste Einträge zuerst)")
        self.audit_table = self._make_table(["Zeit", "Modus", "Ereignis", "Ergebnis", "Begründung"])
        audit_header = self.audit_table.horizontalHeader()
        audit_header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        audit_header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.audit_table.setMinimumHeight(120)
        self.audit_table.setMaximumHeight(170)
        audit_lay.addWidget(self.audit_table)
        audit_hint = _label(
            "Jede KI-Entscheidung, jede Risiko-Ablehnung, jede Order und jeder Moduswechsel werden mit Zeit, "
            "Modus, Ergebnis und Begründung als JSON-Zeile in audit.jsonl gespeichert. Schlüssel stehen nie im Protokoll.",
            "hint",
        )
        audit_hint.setWordWrap(True)
        audit_lay.addWidget(audit_hint)
        row.addWidget(audit_card, 1)
        return self._scroll_page(page)

    # ------------------------------------------------------------------ Einstellungen
    def _build_settings_view(self) -> QWidget:
        content, lay = self._page()
        row = QHBoxLayout()
        row.setSpacing(12)
        lay.addLayout(row, 1)

        set_card, set_lay = self._card("Risiko-Einstellungen")
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(9)
        grid.setColumnStretch(0, 1)

        def dspin(low: float, high: float, step: float, suffix: str) -> QDoubleSpinBox:
            box = QDoubleSpinBox()
            box.setRange(low, high)
            box.setDecimals(2)
            box.setSingleStep(step)
            box.setSuffix(suffix)
            box.setAlignment(Qt.AlignmentFlag.AlignRight)
            box.setFixedWidth(136)
            box.valueChanged.connect(self._on_settings_changed)
            return box

        def ispin(low: int, high: int, suffix: str) -> QSpinBox:
            box = QSpinBox()
            box.setRange(low, high)
            box.setSuffix(suffix)
            box.setAlignment(Qt.AlignmentFlag.AlignRight)
            box.setFixedWidth(136)
            box.valueChanged.connect(self._on_settings_changed)
            return box

        self.spin_stake = dspin(0.10, 50.0, 0.10, " €")
        self.spin_sl = dspin(0.05, 20.0, 0.05, " %")
        self.spin_tp = dspin(0.05, 50.0, 0.05, " %")
        self.spin_daily_loss = dspin(0.10, 1000.0, 0.10, " €")
        self.spin_per_hour = ispin(1, 60, " Trades")
        self.spin_per_day = ispin(1, 200, " Trades")
        for i, (text, widget) in enumerate(
            (
                ("Einsatz pro Trade", self.spin_stake),
                ("Stop-Loss", self.spin_sl),
                ("Take-Profit", self.spin_tp),
                ("Tagesverlust-Grenze", self.spin_daily_loss),
                ("Max. Trades pro Stunde", self.spin_per_hour),
                ("Max. Trades pro Tag", self.spin_per_day),
            )
        ):
            grid.addWidget(_label(text, "muted"), i, 0)
            grid.addWidget(widget, i, 1, Qt.AlignmentFlag.AlignRight)
        set_lay.addLayout(grid)
        hint = _label(
            "Änderungen gelten sofort und werden gespeichert. Trade-Limits und Tagesverlust-Grenze "
            "setzen den Handel automatisch aus, wenn sie erreicht sind.",
            "hint",
        )
        hint.setWordWrap(True)
        set_lay.addWidget(hint)
        left = QVBoxLayout()
        left.setSpacing(12)
        left.addWidget(set_card)
        left.addWidget(self._build_ai_settings_card())
        left.addWidget(self._build_live_mode_card())
        left.addStretch(1)
        row.addLayout(left, 1)

        side = QVBoxLayout()
        side.setSpacing(12)
        konto_card, konto_lay = self._card("Konto & Kosten")
        konto_grid = QGridLayout()
        konto_grid.setHorizontalSpacing(14)
        konto_grid.setVerticalSpacing(7)
        konto_grid.setColumnStretch(1, 1)
        cfg = self.config
        self.settings_balance = self._grid_row(konto_grid, 0, "Kontostand (Buchwert)")
        self._grid_row(konto_grid, 1, "Startguthaben").setText(fmt_eur(cfg.starting_balance))
        self._grid_row(konto_grid, 2, "Gebühr je Seite").setText(fmt_pct(cfg.fee_rate_pct))
        self._grid_row(konto_grid, 3, "Spread gesamt").setText(fmt_pct(cfg.spread_pct))
        self.settings_mode = self._grid_row(konto_grid, 4, "Handelsmodus")
        self.settings_mode.setText("Testmodus (Spielgeld)")
        konto_lay.addLayout(konto_grid)
        self.btn_reset = QPushButton("Papierkonto zurücksetzen")
        self.btn_reset.setObjectName("ghostBtn")
        self.btn_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset.setToolTip("Löscht Protokoll und Signale und setzt das virtuelle Guthaben zurück.")
        self.btn_reset.clicked.connect(self._on_reset_account)
        konto_lay.addWidget(self.btn_reset)
        side.addWidget(konto_card)
        side.addWidget(self._build_keys_card())
        side.addWidget(self._build_update_card())

        notaus_card, notaus_lay = self._card("Not-Aus")
        info = _label(
            "Der rote NOT-AUS-Knopf oben rechts ist immer sichtbar. Er stoppt sofort alles, "
            "schließt eine offene Position und sperrt den Handel. Im Live-Modus verkauft er die "
            "offene Position sofort an der Börse; klappt das nicht, bleibt er aktiv und der Fehler "
            "steht sichtbar da. Freigeben kannst du ihn nur durch erneutes Drücken und "
            "ausdrückliche Bestätigung. Er wirkt unabhängig von der KI und den Risiko-Regeln.",
            "muted",
        )
        info.setWordWrap(True)
        notaus_lay.addWidget(info)
        side.addWidget(notaus_card)
        side.addStretch(1)
        holder = QWidget()
        holder.setLayout(side)
        holder.setFixedWidth(390)
        row.addWidget(holder)
        return self._scroll_page(content)

    def _build_ai_settings_card(self) -> QFrame:
        card, lay = self._card("Strategie & lokale KI (LM Studio)")
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(9)
        grid.setColumnStretch(0, 1)

        self.strategy_combo = QComboBox()
        self.strategy_combo.addItem("Trend/DCA (EMA-200-Filter)", "trend_dca")
        self.strategy_combo.addItem("4h-Donchian-Breakout", "donchian")
        self.strategy_combo.addItem("Regelstrategie (EMA + RSI)", "rules")
        self.strategy_combo.addItem("Lokale KI (LM Studio)", "lmstudio")
        self.strategy_combo.setMinimumWidth(240)
        self.strategy_combo.currentIndexChanged.connect(self._on_strategy_changed)

        self.lm_url_edit = QLineEdit()
        self.lm_url_edit.setPlaceholderText("http://127.0.0.1:1234/v1")
        self.lm_url_edit.setMinimumWidth(280)
        self.lm_url_edit.editingFinished.connect(self._on_lm_settings_changed)

        self.lm_model_edit = QLineEdit()
        self.lm_model_edit.setPlaceholderText("leer = erstes geladenes Modell")
        self.lm_model_edit.setMinimumWidth(280)
        self.lm_model_edit.editingFinished.connect(self._on_lm_settings_changed)

        self.lm_timeout_spin = QDoubleSpinBox()
        self.lm_timeout_spin.setRange(1.0, 120.0)
        self.lm_timeout_spin.setDecimals(0)
        self.lm_timeout_spin.setSingleStep(1.0)
        self.lm_timeout_spin.setSuffix(" s")
        self.lm_timeout_spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.lm_timeout_spin.setFixedWidth(136)
        self.lm_timeout_spin.valueChanged.connect(self._on_lm_settings_changed)

        self.lm_conf_spin = QDoubleSpinBox()
        self.lm_conf_spin.setRange(0.0, 0.99)
        self.lm_conf_spin.setDecimals(2)
        self.lm_conf_spin.setSingleStep(0.05)
        self.lm_conf_spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.lm_conf_spin.setFixedWidth(136)
        self.lm_conf_spin.valueChanged.connect(self._on_lm_settings_changed)

        for i, (text, widget) in enumerate(
            (
                ("Aktive Strategie", self.strategy_combo),
                ("LM Studio Adresse", self.lm_url_edit),
                ("Modellname", self.lm_model_edit),
                ("Zeitlimit pro Anfrage", self.lm_timeout_spin),
                ("Mindest-Konfidenz", self.lm_conf_spin),
            )
        ):
            grid.addWidget(_label(text, "muted"), i, 0)
            grid.addWidget(widget, i, 1, Qt.AlignmentFlag.AlignRight)
        lay.addLayout(grid)

        self.chk_ai_veto = QCheckBox("KI als Veto (Standard an) – Käufe nur mit Zustimmung der lokalen KI")
        self.chk_ai_veto.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_ai_veto.setToolTip(
            "Geplante Käufe der Regelstrategien werden von der lokalen KI (LM Studio) geprüft. "
            "Lehnt sie ab, ist nicht erreichbar oder antwortet sie ungültig, wird nicht gekauft („Kein Trade“)."
        )
        self.chk_ai_veto.toggled.connect(self._on_protection_changed)
        lay.addWidget(self.chk_ai_veto)
        self.chk_trade_filters = QCheckBox("Schutzfilter aktiv (Standard an) – dünne Stunden, Spread, Verlustserie, Chop")
        self.chk_trade_filters.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_trade_filters.setToolTip(
            "Nicht kaufen in dünnen Stunden (2–5 Uhr UTC), bei zu hohem Spread, nach Verlusten in Folge, "
            "bei Chop/zu niedriger ATR oder unter der EMA 200."
        )
        self.chk_trade_filters.toggled.connect(self._on_protection_changed)
        lay.addWidget(self.chk_trade_filters)
        protection_hint = _label(
            "KI-Veto: Die KI gibt keine Signale mehr (außer bei „Lokale KI“ als Strategie), sie darf geplante Käufe "
            "nur verhindern und begründen. Ist sie nicht erreichbar oder antwortet ungültig, bleibt der Kauf aus. "
            "Ohne KI-Veto handeln Trend/DCA, Donchian und Regelstrategie allein nach Regeln und Schutzfiltern.",
            "hint",
        )
        protection_hint.setWordWrap(True)
        lay.addWidget(protection_hint)
        self.cost_hint = QLabel("")
        self.cost_hint.setObjectName("hint")
        self.cost_hint.setWordWrap(True)
        lay.addWidget(self.cost_hint)

        test_row = QHBoxLayout()
        test_row.setSpacing(10)
        self.btn_lm_test = QPushButton("Verbindung testen")
        self.btn_lm_test.setObjectName("ghostBtn")
        self.btn_lm_test.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_lm_test.clicked.connect(self._on_test_lm)
        test_row.addWidget(self.btn_lm_test)
        test_row.addStretch(1)
        lay.addLayout(test_row)

        self.lm_status = _label(
            "Noch nicht getestet. LM Studio öffnen, ein Modell laden, den lokalen Server einschalten "
            "(Reiter „Developer“ → „Start Server“, Port 1234) und dann „Verbindung testen“ drücken.",
            "hint",
        )
        self.lm_status.setWordWrap(True)
        lay.addWidget(self.lm_status)

        hint = _label(
            "Die KI bekommt nur abgeschlossene Kerzen, EMA/RSI/MACD, die offene Position und die Risiko-Lage. "
            "Ihre Antwort ist nur ein Signal: BUY, SELL oder HOLD mit Konfidenz und Begründung in einfachem Deutsch. "
            "Ungültiges JSON, Zeitüberschreitung, Verbindungsfehler oder Konfidenz unter der Schwelle bedeuten HOLD. "
            "Stop-Loss, Take-Profit, Tageslimit, Trade-Limits und Not-Aus prüft die App selbst.",
            "hint",
        )
        hint.setWordWrap(True)
        lay.addWidget(hint)
        return card

    def _build_live_mode_card(self) -> QFrame:
        card, lay = self._card("Live-Modus (Echtgeld)")
        self.live_mode_label = _label("Aktueller Modus: Testmodus (Spielgeld)", "val")
        lay.addWidget(self.live_mode_label)
        self.live_gate_caption = _label("Was für den Live-Modus noch fehlt (✗) und was schon erfüllt ist (✓):", "hint")
        self.live_gate_caption.setWordWrap(True)
        lay.addWidget(self.live_gate_caption)
        self.live_gate_labels: dict[str, QLabel] = {}
        for key in ("keys", "backtest", "limits", "size", "position", "confirm"):
            lbl = QLabel("")
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lay.addWidget(lbl)
            self.live_gate_labels[key] = lbl
        self.chk_risk_confirmed = QCheckBox(
            "Risiko-Limits geprüft und gesetzt (Einsatz, Stop-Loss, Take-Profit, Tagesverlust, Stunden-/Tageslimit)"
        )
        self.chk_risk_confirmed.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_risk_confirmed.toggled.connect(self._on_risk_confirmed_toggled)
        lay.addWidget(self.chk_risk_confirmed)
        self.btn_live_switch = QPushButton("Live-Modus einschalten …")
        self.btn_live_switch.setObjectName("liveBtn")
        self.btn_live_switch.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_live_switch.setToolTip(
            "Öffnet die Checkliste. Live wird nur eingeschaltet, wenn alle Punkte erfüllt sind und „LIVE“ eingetippt wird."
        )
        self.btn_live_switch.clicked.connect(self._on_live_switch_clicked)
        btn_row = QHBoxLayout()
        btn_row.addWidget(self.btn_live_switch)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)
        hint = _label(
            "Live ist ab Werk aus und nur möglich, wenn alle Punkte erfüllt sind, ein ehrlicher Backtest mit den "
            "aktuellen Einstellungen bestanden ist und du im Dialog ausdrücklich „LIVE“ eintippst. Im Live-Modus "
            "sendet die App echte Spot-Market-Orders (Kauf und Verkauf) an die Börse, sobald Strategie und "
            "Risiko-Prüfung zustimmen. Der Not-Aus bleibt immer sichtbar und wirkt auch im Live-Modus.",
            "hint",
        )
        hint.setWordWrap(True)
        lay.addWidget(hint)
        return card

    def _build_keys_card(self) -> QFrame:
        card, lay = self._card("Börsenschlüssel (nur für Live)")
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(0, 1)
        self.exchange_combo = QComboBox()
        self.exchange_combo.addItem("Binance Spot", "binance")
        self.exchange_combo.addItem("OKX Spot", "okx")
        self.exchange_combo.currentIndexChanged.connect(self._on_exchange_changed)
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("API Key")
        self.api_key_edit.setMinimumWidth(210)
        self.api_key_edit.setMaxLength(512)
        self.api_secret_edit = QLineEdit()
        self.api_secret_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_secret_edit.setPlaceholderText("API Secret")
        self.api_secret_edit.setMaxLength(512)
        self.okx_pass_edit = QLineEdit()
        self.okx_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.okx_pass_edit.setPlaceholderText("nur OKX: API-Passphrase")
        self.okx_pass_edit.setMaxLength(512)
        for i, (text, widget) in enumerate(
            (
                ("Börse", self.exchange_combo),
                ("API Key", self.api_key_edit),
                ("API Secret", self.api_secret_edit),
                ("Passphrase", self.okx_pass_edit),
            )
        ):
            grid.addWidget(_label(text, "muted"), i, 0)
            grid.addWidget(widget, i, 1)
        lay.addLayout(grid)
        key_btns = QHBoxLayout()
        key_btns.setSpacing(8)
        self.btn_keys_save = QPushButton("Schlüssel sicher speichern")
        self.btn_keys_save.setObjectName("primaryBtn")
        self.btn_keys_save.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_keys_save.clicked.connect(self._on_keys_save)
        self.btn_keys_delete = QPushButton("Löschen")
        self.btn_keys_delete.setObjectName("ghostBtn")
        self.btn_keys_delete.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_keys_delete.clicked.connect(self._on_keys_delete)
        key_btns.addWidget(self.btn_keys_save)
        key_btns.addWidget(self.btn_keys_delete)
        key_btns.addStretch(1)
        lay.addLayout(key_btns)
        self.keys_status = _label("Keine Schlüssel gespeichert.", "hint")
        self.keys_status.setWordWrap(True)
        lay.addWidget(self.keys_status)
        hint = _label(
            "Wichtig: Lege bei der Börse einen API-Schlüssel nur mit Handelsrechten an – Auszahlungsrechte "
            "(Withdrawals) NICHT erlauben. Der Schlüssel wird unter Windows mit Windows DPAPI verschlüsselt "
            "gespeichert (sonst verschlüsselte Datei), erscheint hier nur maskiert (letzte 4 Zeichen) und "
            "steht nie im Klartext in Dateien, Logs oder im Audit-Protokoll. Die Eingabefelder werden nach "
            "dem Speichern geleert.",
            "hint",
        )
        hint.setWordWrap(True)
        lay.addWidget(hint)
        return card

    # ================================================================== Updates
    def _build_update_card(self) -> QFrame:
        card, lay = self._card("Updates")
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(7)
        grid.setColumnStretch(0, 1)
        self.update_version_label = self._grid_row(grid, 0, "Version")
        self.update_version_label.setText(__version__)
        self.update_last_check_label = self._grid_row(grid, 1, "Letzte Prüfung")
        self.update_last_check_label.setText("–")
        lay.addLayout(grid)

        lay.addWidget(_label("Update-Quelle (Standard: dieses GitHub-Repo)", "muted"))
        self.update_source_edit = QLineEdit()
        self.update_source_edit.setMaxLength(300)
        self.update_source_edit.setPlaceholderText("https://github.com/vEBxx/candlepilot")
        self.update_source_edit.setToolTip(
            "Nur veröffentlichte Releases dieser Quelle werden geladen. Für Tests ist auch ein lokaler "
            "Server auf 127.0.0.1/localhost erlaubt."
        )
        self.update_source_edit.editingFinished.connect(self._on_update_source_changed)
        lay.addWidget(self.update_source_edit)

        self.btn_update_check = QPushButton("Nach Updates suchen")
        self.btn_update_check.setObjectName("ghostBtn")
        self.btn_update_check.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_update_check.clicked.connect(self._start_update_check)
        check_row = QHBoxLayout()
        check_row.setSpacing(8)
        check_row.addWidget(self.btn_update_check)
        check_row.addStretch(1)
        lay.addLayout(check_row)

        self.btn_update_action = QPushButton("Update herunterladen & installieren …")
        self.btn_update_action.setObjectName("primaryBtn")
        self.btn_update_action.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_update_action.clicked.connect(self._on_update_action)
        self.btn_update_action.setVisible(False)
        lay.addWidget(self.btn_update_action)

        self.btn_update_cancel = QPushButton("Download abbrechen")
        self.btn_update_cancel.setObjectName("ghostBtn")
        self.btn_update_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_update_cancel.clicked.connect(self._on_update_cancel)
        self.btn_update_cancel.setVisible(False)
        lay.addWidget(self.btn_update_cancel)

        self.update_progress = QProgressBar()
        self.update_progress.setRange(0, 100)
        self.update_progress.setValue(0)
        self.update_progress.setTextVisible(False)
        self.update_progress.setVisible(False)
        lay.addWidget(self.update_progress)

        self.update_status = _label(
            "Noch nicht geprüft. Die App sucht beim Start höchstens einmal täglich automatisch nach Updates.", "hint"
        )
        self.update_status.setWordWrap(True)
        lay.addWidget(self.update_status)
        self.update_notes = _label("", "hint")
        self.update_notes.setWordWrap(True)
        self.update_notes.setVisible(False)
        lay.addWidget(self.update_notes)
        self.update_pending_label = _label("", "hint")
        self.update_pending_label.setWordWrap(True)
        self.update_pending_label.setVisible(False)
        lay.addWidget(self.update_pending_label)

        hint = _label(
            "Updates kommen nur von freigegebenen Releases der Quelle oben (Entwürfe und Vorabversionen werden "
            "ignoriert). Vor der Installation werden Version, SHA-256-Prüfsumme und Paketstruktur geprüft, danach "
            "fragt die App ausdrücklich. Bei aktivem Live-Handel oder offener Position wird das Update nur vorgemerkt "
            "und beim nächsten Start installiert. Einstellungen, Schlüssel und Audit bleiben erhalten; die alte "
            "Version bleibt als Rückfall liegen.",
            "hint",
        )
        hint.setWordWrap(True)
        lay.addWidget(hint)
        return card

    def _set_update_status(self, text: str, tone: str = "info") -> None:
        self.update_status.setText(text)
        color = {"ok": COLORS["green"], "error": COLORS["red"], "warn": COLORS["amber"]}.get(tone, COLORS["muted"])
        self.update_status.setStyleSheet(f"color: {color}; font-size: 11px;")

    def set_update_startup_result(self, result: dict | None) -> None:
        """Ergebnis eines beim Start installierten vorgemerkten Updates anzeigen (aus app.main)."""
        self._update_startup_result = result or None
        if isinstance(result, dict) and result.get("status") == "installed":
            self.audit.log("update", self.engine.mode, "ok", str(result.get("message") or "Vorgemerktes Update installiert"))
        elif isinstance(result, dict) and result.get("status") == "error":
            self.audit.log("update", self.engine.mode, "error", str(result.get("message") or "Vorgemerktes Update fehlgeschlagen"))
        self._refresh_update_area()

    def _refresh_update_area(self) -> None:
        cfg = self.config
        if hasattr(self, "update_source_edit") and not self.update_source_edit.hasFocus():
            self.update_source_edit.setText(cfg.update_source)
        if cfg.update_last_check:
            self.update_last_check_label.setText(fmt_datetime(cfg.update_last_check))
        else:
            self.update_last_check_label.setText("–")
        pending = load_pending_update(self.storage.data_dir)
        if pending:
            self.update_pending_label.setText(
                f"Vorgemerkt: Update auf Version {pending.get('version')} – wird beim nächsten Start installiert."
            )
            self.update_pending_label.setStyleSheet(f"color: {COLORS['amber']}; font-size: 11px; font-weight: 600;")
            self.update_pending_label.setVisible(True)
        else:
            self.update_pending_label.setVisible(False)
        startup = self._update_startup_result
        if isinstance(startup, dict) and startup.get("message"):
            if startup.get("status") == "installed":
                self._set_update_status(str(startup["message"]), "ok")
            elif startup.get("status") == "error":
                self._set_update_status(str(startup["message"]), "error")
            self._update_startup_result = None

    def _on_update_source_changed(self, *_args) -> None:
        raw = self.update_source_edit.text()
        problem = update_source_problem(raw)
        if problem:
            self.update_source_edit.setText(self.config.update_source)
            self._set_update_status(f"Quelle nicht übernommen: {problem}", "error")
            return
        source = normalize_update_source(raw)
        self.update_source_edit.setText(source)
        if source != self.config.update_source:
            self.config.update_source = source
            self._save_config()
            self._set_update_status("Update-Quelle gespeichert. Bitte erneut nach Updates suchen.", "info")

    def _auto_update_check(self) -> None:
        if self._any_update_worker_running():
            return
        age_ms = int(time.time() * 1000) - int(self.config.update_last_check or 0)
        if age_ms < 24 * 60 * 60 * 1000:
            return
        self._start_update_check()

    def _any_update_worker_running(self) -> bool:
        return any(
            w is not None and w.isRunning()
            for w in (self._update_check_worker, self._update_download_worker, self._update_install_worker)
        )

    def _start_update_check(self, *_args) -> None:
        if self._any_update_worker_running():
            self._set_update_status("Es läuft bereits eine Update-Aktion. Bitte abwarten.", "info")
            return
        source = normalize_update_source(self.config.update_source)
        problem = update_source_problem(source)
        if problem:
            self._set_update_status(problem, "error")
            return
        self.btn_update_check.setEnabled(False)
        self._set_update_status("Suche nach Updates …", "info")
        worker = UpdateCheckWorker(source, __version__, 15.0, self)
        worker.done.connect(self._on_update_checked)
        worker.finished.connect(self._on_update_check_finished)
        self._update_check_worker = worker
        worker.start()

    def _on_update_check_finished(self) -> None:
        self.btn_update_check.setEnabled(True)

    def _on_update_checked(self, result: UpdateCheckResult) -> None:
        self._update_result = result
        now_ms = int(time.time() * 1000)
        self.config.update_last_check = now_ms
        self._save_config()
        self.update_last_check_label.setText(fmt_datetime(now_ms))
        if result.status == "available":
            self._set_update_status(f"Update verfügbar: {result.current_version} → {result.version}", "warn")
            self.update_notes.setText(f"Hinweise zur Release: {result.notes}" if result.notes else "")
            self.update_notes.setVisible(bool(result.notes))
            self.btn_update_action.setVisible(True)
            self.btn_update_action.setEnabled(True)
            if result.version not in self._update_logged_versions:
                self._update_logged_versions.add(result.version)
                self.audit.log(
                    "update", self.engine.mode, "ok",
                    f"Update verfügbar: {result.current_version} → {result.version} (nur Hinweis, nichts installiert)",
                )
        elif result.status == "up_to_date":
            self._set_update_status(f"Alles aktuell (Version {result.current_version}).", "ok")
            self.update_notes.setVisible(False)
            self.btn_update_action.setVisible(False)
        elif result.status == "none":
            self._set_update_status(result.message, "info")
            self.update_notes.setVisible(False)
            self.btn_update_action.setVisible(False)
        else:
            self._set_update_status(result.message, "error")
            self.update_notes.setVisible(False)
            self.btn_update_action.setVisible(False)

    def _remove_download_file(self) -> None:
        path = Path(self._update_downloaded) if self._update_downloaded else None
        if path is None:
            return
        for candidate in (path, path.with_name(path.name + ".part")):
            try:
                if candidate.exists():
                    candidate.unlink()
            except OSError:
                pass

    def _on_update_action(self, *_args) -> None:
        result = self._update_result
        if result is None or not result.available or result.manifest is None:
            self._set_update_status("Kein Update verfügbar. Bitte zuerst nach Updates suchen.", "info")
            return
        if self._any_update_worker_running():
            return
        version = result.version
        dest = updates_dir(self.storage.data_dir) / f"download-{version}.zip"
        self._update_downloaded = str(dest)
        self.btn_update_action.setEnabled(False)
        self.btn_update_check.setEnabled(False)
        self.btn_update_cancel.setVisible(True)
        self.update_progress.setRange(0, 100)
        self.update_progress.setValue(0)
        self.update_progress.setVisible(True)
        self._set_update_status(f"Lade Update {version} …", "info")
        worker = UpdateDownloadWorker(result.manifest, result.manifest_url, self.config.update_source, dest, 15.0, self)
        worker.progress.connect(self._on_update_download_progress)
        worker.done.connect(self._on_update_download_done)
        worker.failed.connect(self._on_update_download_failed)
        worker.cancelled.connect(self._on_update_download_cancelled)
        worker.finished.connect(self._on_update_download_finished)
        self._update_download_worker = worker
        worker.start()

    def _on_update_download_progress(self, pct: int) -> None:
        self.update_progress.setValue(int(pct))
        self._set_update_status(f"Lade Update … {int(pct)} %", "info")

    def _on_update_cancel(self, *_args) -> None:
        if self._update_download_worker is not None and self._update_download_worker.isRunning():
            self._update_download_worker.cancel()
            self._set_update_status("Download wird abgebrochen …", "info")

    def _on_update_download_finished(self) -> None:
        self.btn_update_check.setEnabled(True)
        self.btn_update_cancel.setVisible(False)
        if self.btn_update_action.isVisible() and self._update_result is not None and self._update_result.available:
            self.btn_update_action.setEnabled(True)

    def _on_update_download_cancelled(self) -> None:
        self.update_progress.setVisible(False)
        self._remove_download_file()
        self._set_update_status("Download abgebrochen – es wurde nichts installiert.", "info")

    def _on_update_download_failed(self, message: str) -> None:
        self.update_progress.setVisible(False)
        self._remove_download_file()
        self._set_update_status(message, "error")
        self.audit.log("update", self.engine.mode, "error", f"Update-Download fehlgeschlagen: {message}")

    def _on_update_download_done(self, path: str) -> None:
        self.update_progress.setVisible(False)
        result = self._update_result
        if result is None or result.manifest is None:
            self._remove_download_file()
            self._set_update_status("Kein Update verfügbar.", "error")
            return
        zip_path = Path(path or self._update_downloaded)
        version = result.version
        try:
            verify_package_file(zip_path, result.manifest)
            inspect_update_package(zip_path, result.manifest, __version__)
        except UpdateError as exc:
            self._remove_download_file()
            self._set_update_status(f"Sicherheitsprüfung fehlgeschlagen: {exc.message}", "error")
            self.audit.log("update", self.engine.mode, "error", f"Sicherheitsprüfung fehlgeschlagen: {exc.message}")
            return
        except Exception as exc:  # noqa: BLE001
            self._remove_download_file()
            self._set_update_status(f"Sicherheitsprüfung fehlgeschlagen: {exc}", "error")
            self.audit.log("update", self.engine.mode, "error", f"Sicherheitsprüfung fehlgeschlagen: {exc}")
            return

        reason = must_defer_install(self.engine.mode, self.engine.open_trade is not None)
        if reason:
            try:
                stage_pending_update(self.storage.data_dir, zip_path, result.manifest, self.config.update_source)
            except UpdateError as exc:
                self._remove_download_file()
                self._set_update_status(exc.message, "error")
                return
            self._remove_download_file()
            self.audit.log(
                "update", self.engine.mode, "ok",
                f"Update auf {version} vorgemerkt ({reason}) – wird beim nächsten Start installiert",
            )
            self.btn_update_action.setVisible(False)
            self._set_update_status(
                f"Update auf Version {version} vorgemerkt – wird beim nächsten Start installiert ({reason}).", "warn"
            )
            self._refresh_update_area()
            QMessageBox.information(
                self,
                "Update vorgemerkt",
                f"Das Update auf Version {version} kann jetzt nicht installiert werden: {reason}.\n\n"
                "Es wurde vorgemerkt und wird beim nächsten Start installiert. Laufende Orders und offene "
                "Positionen bleiben unberührt.",
            )
            return

        dialog = UpdateConfirmDialog(
            __version__, version, result.notes, int(result.manifest.get("size") or 0), self
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self._remove_download_file()
            self._set_update_status("Installation abgebrochen – es wurde nichts geändert.", "info")
            self.audit.log("update", self.engine.mode, "ok", f"Update auf {version} vom Nutzer abgelehnt – keine Änderung")
            return
        self._start_update_install(version)

    def _start_update_install(self, version: str) -> None:
        self.btn_update_action.setEnabled(False)
        self.btn_update_check.setEnabled(False)
        self.update_progress.setRange(0, 0)  # unbestimmter Fortschritt (Entpacken + Health-Check)
        self.update_progress.setVisible(True)
        self._set_update_status(f"Installiere Version {version} … (entpacken und prüfen)", "info")
        worker = UpdateInstallWorker(self._update_downloaded, version, self._install_root, sys.executable, self)
        worker.done.connect(self._on_update_install_done)
        worker.failed.connect(self._on_update_install_failed)
        worker.finished.connect(self._on_update_install_finished)
        self._update_install_worker = worker
        worker.start()

    def _on_update_install_finished(self) -> None:
        self.update_progress.setRange(0, 100)
        self.update_progress.setVisible(False)
        self.btn_update_check.setEnabled(True)
        if self.btn_update_action.isVisible() and self._update_result is not None and self._update_result.available:
            self.btn_update_action.setEnabled(True)

    def _on_update_install_done(self, result: dict) -> None:
        version = str(result.get("version") or "")
        previous = str(result.get("previous_version") or "")
        self._remove_download_file()
        self.btn_update_action.setVisible(False)
        message = (
            f"Update auf Version {version} installiert. Beim nächsten Start läuft die neue Version "
            f"(vorherige Version {previous or __version__} bleibt als Rückfall erhalten). "
            "Einstellungen, Schlüssel und Audit bleiben erhalten – bitte die App jetzt schließen und neu starten."
        )
        self._set_update_status(message, "ok")
        self.audit.log("update", self.engine.mode, "ok", f"Update auf Version {version} installiert – wirksam beim nächsten Start")
        QMessageBox.information(self, "Update installiert", message)

    def _on_update_install_failed(self, message: str) -> None:
        self._remove_download_file()
        self._set_update_status(message, "error")
        self.audit.log("update", self.engine.mode, "error", f"Update-Installation fehlgeschlagen: {message}")
        QMessageBox.warning(
            self,
            "Update nicht installiert",
            f"{message}\n\nDie alte Version bleibt aktiv und läuft unverändert weiter.",
        )

    # ================================================================== Einstellungen
    def _load_settings_into_ui(self) -> None:
        cfg = self.config
        self._loading_settings = True
        self.spin_stake.setValue(cfg.stake_eur)
        self.spin_sl.setValue(cfg.stop_loss_pct)
        self.spin_tp.setValue(cfg.take_profit_pct)
        self.spin_daily_loss.setValue(cfg.max_daily_loss_eur)
        self.spin_per_hour.setValue(cfg.max_trades_per_hour)
        self.spin_per_day.setValue(cfg.max_trades_per_day)
        idx = self.strategy_combo.findData(cfg.strategy_mode)
        self.strategy_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.lm_url_edit.setText(cfg.lm_base_url)
        self.lm_model_edit.setText(cfg.lm_model)
        self.lm_timeout_spin.setValue(cfg.lm_timeout)
        self.lm_conf_spin.setValue(cfg.lm_min_confidence)
        self.chk_ai_veto.setChecked(bool(cfg.ai_veto))
        self.chk_trade_filters.setChecked(bool(cfg.trade_filters))
        self.update_source_edit.setText(cfg.update_source)
        # Backtest-Ansicht: Startwerte aus den Einstellungen übernehmen
        idx = self.bt_strategy_combo.findData(cfg.strategy_mode)
        self.bt_strategy_combo.setCurrentIndex(idx if idx >= 0 else 0)
        idx = self.bt_symbol_combo.findData(cfg.symbol)
        self.bt_symbol_combo.setCurrentIndex(idx if idx >= 0 else 0)
        idx = self.bt_tf_combo.findData(cfg.timeframe)
        self.bt_tf_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._populate_bt_days(cfg.timeframe, keep=False)
        self._on_bt_strategy_changed()
        self.chk_risk_confirmed.blockSignals(True)
        self.chk_risk_confirmed.setChecked(bool(cfg.risk_limits_confirmed))
        self.chk_risk_confirmed.blockSignals(False)
        self.exchange_combo.blockSignals(True)
        ex_idx = self.exchange_combo.findData(cfg.live_exchange or "binance")
        self.exchange_combo.setCurrentIndex(ex_idx if ex_idx >= 0 else 0)
        self.exchange_combo.blockSignals(False)
        self.okx_pass_edit.setEnabled(self.exchange_combo.currentData() == "okx")
        self._loading_settings = False
        self._refresh_cost_hint()
        self._refresh_live_gate()
        self._refresh_update_area()

    def _save_config(self) -> None:
        """Einstellungen speichern; ein Schreibfehler (z. B. Platte voll) stürzt nicht ab."""
        try:
            self.storage.save_config(self.config)
            self._config_save_error = ""
        except Exception as exc:
            self._config_save_error = str(exc)
            self.audit.log(
                "mode_change", self.engine.mode, "error",
                f"Einstellungen konnten nicht gespeichert werden: {exc}",
            )

    def _on_settings_changed(self, *_args) -> None:
        if self._loading_settings:
            return
        cfg = self.config
        cfg.stake_eur = round(self.spin_stake.value(), 2)
        cfg.stop_loss_pct = round(self.spin_sl.value(), 2)
        cfg.take_profit_pct = round(self.spin_tp.value(), 2)
        cfg.max_daily_loss_eur = round(self.spin_daily_loss.value(), 2)
        cfg.max_trades_per_hour = int(self.spin_per_hour.value())
        cfg.max_trades_per_day = int(self.spin_per_day.value())
        self._save_config()
        self._refresh_cost_hint()
        self._refresh_risk()
        self._refresh_rules()
        self._refresh_dashboard()
        self._refresh_history()
        # Risiko-Limits sind Teil der Backtest-Signatur: Gate sofort neu prüfen
        self._refresh_live_gate()

    def _refresh_cost_hint(self) -> None:
        """Kostenquote und ehrliche Warnung in den Einstellungen anzeigen."""
        if not hasattr(self, "cost_hint"):
            return
        cfg = self.config
        info = cost_info(cfg)
        lines = cost_summary_lines(cfg)
        if info.warnings:
            lines.append("")
            lines.append("Warnung – diese Einstellungen sind wahrscheinlich ein Verlustgeschäft:")
            lines.extend("• " + w for w in info.warnings)
            self.cost_hint.setStyleSheet(f"color: {COLORS['red']}; font-size: 11px; font-weight: 600;")
        else:
            lines.append("")
            lines.append(
                "Keine Kosten-Warnung für diese Einstellungen. Das ist keine Gewinngarantie – "
                "Backtest-Ergebnisse sagen nichts über die Zukunft."
            )
            self.cost_hint.setStyleSheet(f"color: {COLORS['muted']}; font-size: 11px;")
        self.cost_hint.setText("\n".join(lines))

    def _on_protection_changed(self, *_args) -> None:
        if self._loading_settings:
            return
        cfg = self.config
        cfg.ai_veto = bool(self.chk_ai_veto.isChecked())
        cfg.trade_filters = bool(self.chk_trade_filters.isChecked())
        self._save_config()
        self._apply_strategy_switch()
        self._refresh_live_gate()

    def _on_strategy_changed(self, *_args) -> None:
        if self._loading_settings:
            return
        mode = self.strategy_combo.currentData()
        if mode not in ("trend_dca", "donchian", "rules", "lmstudio") or mode == self.config.strategy_mode:
            return
        self.config.strategy_mode = mode
        self._save_config()
        self._apply_strategy_switch()
        names = {
            "trend_dca": "Trend/DCA (EMA-200-Filter)",
            "donchian": "4h-Donchian-Breakout",
            "rules": "Regelstrategie (EMA-Kreuzung mit RSI-Filter)",
            "lmstudio": "Lokale KI (LM Studio)",
        }
        if mode == "lmstudio":
            self._set_lm_status(
                "Aktive Strategie: Lokale KI (LM Studio). Mit „Verbindung testen“ prüfen, "
                "ob LM Studio erreichbar ist und ein Modell antwortet.",
                "hint",
            )
        elif mode == "donchian":
            self._set_lm_status(
                "Aktive Strategie: 4h-Donchian-Breakout. Gedacht für 4h-Kerzen – auf 1m/5m blockieren die "
                "Schutzfilter (Chop/ATR) fast alle Einstiege. KI ist nur Veto, kein Signalgeber.",
                "hint",
            )
        elif mode == "trend_dca":
            self._set_lm_status(
                "Aktive Strategie: Trend/DCA (EMA-200-Filter). Kauft nur über der EMA 200, höchstens einmal pro Tag; "
                "unter der EMA 200 wird verkauft (aus dem Markt). Braucht mindestens 201 Kerzen.",
                "hint",
            )
        else:
            self._set_lm_status("Aktive Strategie: " + names[mode] + ".", "hint")

    def _on_lm_settings_changed(self, *_args) -> None:
        if self._loading_settings:
            return
        cfg = self.config
        raw_url = self.lm_url_edit.text().strip()
        if raw_url:
            problem = lm_url_problem(raw_url)
            if problem:
                self.lm_url_edit.setText(cfg.lm_base_url)
                self._set_lm_status(f"Adresse nicht übernommen: {problem}", "error")
                return
            cfg.lm_base_url = raw_url
        else:
            cfg.lm_base_url = "http://127.0.0.1:1234/v1"
        cfg.lm_model = self.lm_model_edit.text().strip()[:200]
        cfg.lm_timeout = float(self.lm_timeout_spin.value())
        cfg.lm_min_confidence = round(float(self.lm_conf_spin.value()), 2)
        self._save_config()
        self._apply_strategy_switch()

    def _apply_strategy_switch(self) -> None:
        """Baut die Strategie neu (Regelstrategie oder lokale KI) und aktualisiert die Anzeige."""
        self.engine.strategy = create_strategy(self.config)
        self.engine.veto = LmVeto(self.config) if getattr(self.engine.strategy, "ai_veto", False) else None
        self._apply_learning_to_engine()
        self.engine.last_block_reason = ""
        self.insight = None
        self._signatures.clear()
        self.refresh_all()

    def _set_lm_status(self, text: str, tone: str = "hint") -> None:
        colors = {
            "ok": COLORS["green"],
            "error": COLORS["red"],
            "warn": COLORS["amber"],
            "hint": COLORS["muted"],
        }
        # Feste Mindesthöhe: der Text ist mehrzeilig und wurde sonst einzeilig abgeschnitten
        self.lm_status.setMinimumHeight(48)
        self.lm_status.setText(text)
        self.lm_status.setStyleSheet(f"color: {colors.get(tone, COLORS['muted'])}; font-size: 11px;")

    def _on_test_lm(self, *_args) -> None:
        if self._lm_test_worker is not None and self._lm_test_worker.isRunning():
            return
        url = self.lm_url_edit.text().strip() or self.config.lm_base_url
        problem = lm_url_problem(url)
        if problem:
            self._set_lm_status(f"Adresse ungültig: {problem}", "error")
            return
        model = self.lm_model_edit.text().strip()
        timeout = max(1.0, float(self.lm_timeout_spin.value()))
        self.btn_lm_test.setEnabled(False)
        self._set_lm_status(f"Teste Verbindung zu {url} …", "hint")
        worker = LmTestWorker(url, model, min(timeout, 10.0), self)
        worker.done.connect(self._on_test_lm_done)
        worker.finished.connect(self._on_test_lm_finished)
        self._lm_test_worker = worker
        worker.start()

    def _on_test_lm_done(self, ok: bool, message: str, model: str) -> None:
        self._set_lm_status(message, "ok" if ok else "error")

    def _on_test_lm_finished(self) -> None:
        self.btn_lm_test.setEnabled(True)

    # ================================================================== Live-Modus & Schlüssel
    def _set_keys_status(self, text: str, tone: str = "hint") -> None:
        colors = {
            "ok": COLORS["green"],
            "error": COLORS["red"],
            "warn": COLORS["amber"],
            "hint": COLORS["muted"],
        }
        self.keys_status.setMinimumHeight(32)
        self.keys_status.setText(text)
        self.keys_status.setStyleSheet(f"color: {colors.get(tone, COLORS['muted'])}; font-size: 11px;")

    def _on_risk_confirmed_toggled(self, checked: bool) -> None:
        if self._loading_settings:
            return
        self.config.risk_limits_confirmed = bool(checked)
        self._save_config()
        self.audit.log(
            "mode_change", self.engine.mode, "ok",
            "Risiko-Limits bestätigt (gesetzt und geprüft)" if checked else "Bestätigung der Risiko-Limits entfernt",
        )
        self._refresh_live_gate()

    def _on_exchange_changed(self, *_args) -> None:
        if self._loading_settings:
            return
        exchange = self.exchange_combo.currentData() or "binance"
        self.config.live_exchange = exchange
        self._save_config()
        self.okx_pass_edit.setEnabled(exchange == "okx")
        self._refresh_live_gate()

    def _on_keys_save(self, *_args) -> None:
        exchange = self.exchange_combo.currentData() or "binance"
        key = self.api_key_edit.text().strip()
        secret = self.api_secret_edit.text().strip()
        phrase = self.okx_pass_edit.text().strip()
        label = EXCHANGE_LABELS.get(exchange, exchange)
        if not key or not secret:
            self._set_keys_status(f"{label}: Bitte API Key und Secret eintragen.", "error")
            return
        if exchange == "okx" and not phrase:
            self._set_keys_status("OKX braucht zusätzlich die API-Passphrase.", "error")
            return
        try:
            self.secrets.set_keys(exchange, key, secret, phrase)
        except Exception as exc:
            self._set_keys_status(f"Schlüssel konnten nicht gespeichert werden: {exc}", "error")
            return
        self.config.live_exchange = exchange
        self._save_config()
        self.api_key_edit.clear()
        self.api_secret_edit.clear()
        self.okx_pass_edit.clear()
        try:
            info = self.secrets.describe(exchange)
        except Exception:
            info = None
        masked = info.key_masked if info is not None else ""
        self.audit.log("keys", self.engine.mode, "ok", f"Börsenschlüssel für {label} sicher gespeichert (Key {masked})")
        self._set_keys_status(
            f"{label}: Schlüssel sicher gespeichert (Key {masked}). Die Eingabefelder wurden geleert – "
            "gespeicherte Schlüssel werden nie vollständig angezeigt.",
            "ok",
        )
        self._refresh_live_gate()

    def _on_keys_delete(self, *_args) -> None:
        exchange = self.exchange_combo.currentData() or "binance"
        label = EXCHANGE_LABELS.get(exchange, exchange)
        try:
            info = self.secrets.describe(exchange)
        except Exception:
            info = None
        if info is None or (not info.configured and not info.key_masked):
            self._set_keys_status(f"{label}: Es sind keine Schlüssel gespeichert.", "hint")
            return
        answer = QMessageBox.question(
            self,
            "Schlüssel löschen",
            f"Börsenschlüssel für {label} wirklich löschen?\n\nOhne Schlüssel bleibt der Live-Modus gesperrt.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.secrets.delete_keys(exchange)
        except Exception as exc:
            self._set_keys_status(f"Schlüssel konnten nicht gelöscht werden: {exc}", "error")
            return
        self.audit.log("keys", self.engine.mode, "ok", f"Börsenschlüssel für {label} gelöscht")
        self._refresh_live_gate()

    def _refresh_keys_status(self) -> None:
        exchange = self.exchange_combo.currentData() or "binance"
        label = EXCHANGE_LABELS.get(exchange, exchange)
        try:
            info = self.secrets.describe(exchange)
        except Exception:
            info = None
        if info is not None and info.configured:
            parts = f"Key {info.key_masked} · Secret {info.secret_masked}"
            if exchange == "okx" and info.passphrase_masked:
                parts += f" · Passphrase {info.passphrase_masked}"
            self._set_keys_status(f"Gespeichert ({label}): {parts}", "ok")
        elif info is not None and info.key_masked:
            self._set_keys_status(f"{label}: unvollständig gespeichert – bitte Schlüssel neu eintragen.", "warn")
        else:
            self._set_keys_status(f"Keine Schlüssel für {label} gespeichert.", "hint")

    def _refresh_live_gate(self) -> None:
        if not hasattr(self, "live_gate_labels") or not hasattr(self, "settings_mode"):
            return
        cfg = self.config
        is_live = self.engine.mode == "live"
        self.settings_mode.setText("LIVE – Echtgeld" if is_live else "Testmodus (Spielgeld)")
        self.settings_mode.setStyleSheet(f"color: {COLORS['red'] if is_live else COLORS['green']};")
        if is_live:
            self.live_mode_label.setText("Aktueller Modus: LIVE – Echtgeld an der Börse")
            self.live_mode_label.setStyleSheet(f"color: {COLORS['red']}; font-size: 13px; font-weight: 800;")
            caption = "LIVE IST AKTIV – es wird mit echtem Geld gehandelt."
            if self._live_startup_note:
                caption += " " + self._live_startup_note
            self.live_gate_caption.setText(caption)
            for lbl in self.live_gate_labels.values():
                lbl.setVisible(False)
            self.chk_risk_confirmed.setVisible(False)
            self.btn_live_switch.setText("Zurück in den Testmodus")
            self._refresh_keys_status()
            return
        self.live_mode_label.setText("Aktueller Modus: Testmodus (Spielgeld)")
        self.live_mode_label.setStyleSheet(f"color: {COLORS['green']}; font-size: 13px; font-weight: 800;")
        open_paper = self.engine.open_trade is not None
        exchange_key = str(cfg.live_exchange or "").lower()
        gate = evaluate_live_gate(
            cfg, self.secrets, confirmed=False, open_paper_position=open_paper,
            exchange_info={"min_notional": MIN_NOTIONAL_BY_EXCHANGE.get(exchange_key, 5.0)},
        )
        caption = "Was für den Live-Modus noch fehlt (✗) und was schon erfüllt ist (✓):"
        if self._live_startup_note:
            caption = self._live_startup_note + "\n" + caption
        self.live_gate_caption.setText(caption)
        for item in gate.items:
            lbl = self.live_gate_labels.get(item.key)
            if lbl is None:
                continue
            mark = "✓" if item.ok else "✗"
            lbl.setText(f"{mark}  {item.title}: {item.detail}")
            lbl.setStyleSheet(f"color: {COLORS['green'] if item.ok else COLORS['red']}; font-size: 11px;")
            lbl.setVisible(True)
        self.chk_risk_confirmed.setVisible(True)
        self.btn_live_switch.setText("Live-Modus einschalten …")
        self._refresh_keys_status()

    def _apply_mode_ui(self) -> None:
        is_live = self.engine.mode == "live"
        if is_live:
            self.mode_chip.setText("LIVE · ECHTGELD")
            self.mode_chip.setObjectName("chipLive")
            self.mode_chip.setToolTip(
                "LIVE-MODUS: Es wird mit echtem Geld an der Börse gehandelt. Orders sind echte Spot-Market-Orders."
            )
            self.hdr_balance_cap.setText("Buchwert (Live)")
            self.live_banner.setText(
                "⚠ LIVE-MODUS: Es wird mit echtem Geld an der Börse gehandelt (Spot-Market-Orders). "
                "Der Not-Aus stoppt sofort und verkauft die offene Position. Jede Order steht im Audit-Protokoll."
            )
            self.live_banner.setVisible(True)
        else:
            self.mode_chip.setText("TESTMODUS · SPIELGELD")
            self.mode_chip.setObjectName("chipAccent")
            self.mode_chip.setToolTip(
                "Testmodus: Live-Kurse und echte Strategie-Entscheidungen, aber nur Spielgeld. Kein echtes Geld."
            )
            self.hdr_balance_cap.setText("Papier-Guthaben")
            self.live_banner.setVisible(False)
        repolish(self.mode_chip)
        add_glow(
            self.mode_chip, COLORS["red"] if is_live else COLORS["accent"],
            blur=22 if is_live else 18, alpha=160 if is_live else 90,
        )
        self.setWindowTitle(
            ("CandlePilot – LIVE (Echtgeld)" if is_live else "CandlePilot – Paper-Trading (Testmodus)") + f" · v{__version__}"
        )
        # Modus-Chips in den KI-Panels mitziehen (dort stand fest „Testmodus“)
        for panel in (self.ai_panel_compact, self.ai_panel_dashboard, self.ai_panel_full):
            chip = getattr(panel, "mode_chip", None)
            if chip is None:
                continue
            if is_live:
                chip.setText("LIVE · ECHTGELD")
                chip.setObjectName("chipLive")
            else:
                chip.setText("Testmodus")
                chip.setObjectName("chipAccent")
            repolish(chip)

    def _on_live_switch_clicked(self) -> None:
        if self.engine.mode == "live":
            if self.engine.open_trade is not None:
                QMessageBox.information(
                    self,
                    "Live-Position offen",
                    "Es ist noch eine Live-Position offen. Bitte zuerst „Position schliessen“ drücken oder den "
                    "Not-Aus nutzen – dann zurück in den Testmodus.",
                )
                return
            answer = QMessageBox.question(
                self,
                "Zurück in den Testmodus",
                "Live-Modus beenden und in den Testmodus (Spielgeld) zurückkehren?\n\n"
                "Es wird danach nur noch Spielgeld verwendet. Offene Positionen gibt es nicht.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self.audit.log("mode_change", "live", "denied", "Wechsel in den Testmodus abgebrochen")
                return
            self._leave_live()
            return
        exchange_key = str(self.config.live_exchange or "").lower()
        gate = evaluate_live_gate(
            self.config, self.secrets, confirmed=False, open_paper_position=self.engine.open_trade is not None,
            exchange_info={"min_notional": MIN_NOTIONAL_BY_EXCHANGE.get(exchange_key, 5.0)},
        )
        dialog = LiveConfirmDialog(gate, self)
        self._live_dialog = dialog
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        self._live_dialog = None
        if not accepted:
            self.audit.log("mode_change", "test", "denied", "Live-Modus nicht eingeschaltet – Dialog abgebrochen")
            return
        if not dialog.typed_live():
            return
        self._enter_live()

    def _enter_live(self) -> None:
        now_ms = int(time.time() * 1000)
        ok, msg = activate_live(self.config, self.secrets, self.engine, self.audit, confirmed=True, now_ms=now_ms)
        if not ok:
            QMessageBox.warning(self, "Live-Modus nicht aktiviert", msg)
            self._refresh_live_gate()
            self.refresh_all()
            return
        self._save_config()
        self._live_startup_note = ""
        self._apply_mode_ui()
        self._refresh_live_gate()
        self.refresh_all()
        QMessageBox.information(
            self,
            "Live-Modus aktiv",
            "Der Live-Modus ist eingeschaltet – es wird mit echtem Geld an der Börse gehandelt.\n\n"
            f"Abgleich: {msg}\n\nDer Not-Aus stoppt sofort und verkauft die offene Position. Bleib vorsichtig.",
        )

    def _leave_live(self) -> None:
        ok, msg = deactivate_live(self.config, self.engine, self.audit, now_ms=int(time.time() * 1000))
        if not ok:
            QMessageBox.information(self, "Live-Position offen", msg)
            return
        self._save_config()
        self._live_startup_note = ""
        self._apply_mode_ui()
        self._refresh_live_gate()
        self.refresh_all()
        QMessageBox.information(self, "Testmodus aktiv", msg)

    def _restore_live_mode(self) -> None:
        """Stellt einen zuvor aktivierten Live-Modus beim Start wieder her (mit erneutem Gate-Check)."""
        now_ms = int(time.time() * 1000)
        try:
            ok, msg = restore_live_on_startup(self.config, self.secrets, self.engine, self.audit, now_ms=now_ms)
        except Exception as exc:
            ok, msg = False, f"Live-Modus beim Start nicht möglich: {exc}"
        if not ok:
            self.config.trading_mode = "test"
            self.engine.mode = "test"
            self.engine.exchange = None
            self.engine.live_needs_reconcile = False
        self._live_startup_note = msg if (msg and not ok) else ""
        try:
            self._save_config()
        except Exception:
            pass

    # ================================================================== Backtest
    def _populate_bt_days(self, timeframe: str, keep: bool = True) -> None:
        current = self.bt_days_combo.currentData() if keep else None
        self.bt_days_combo.blockSignals(True)
        self.bt_days_combo.clear()
        for days in BACKTEST_RANGES.get(timeframe, [1, 3, 7]):
            self.bt_days_combo.addItem(f"{days} Tag{'e' if days != 1 else ''}", days)
        idx = self.bt_days_combo.findData(current) if current is not None else -1
        if idx < 0:
            idx = self.bt_days_combo.findData(BACKTEST_DEFAULT_DAYS.get(timeframe, 3))
        if idx < 0:
            idx = 0
        self.bt_days_combo.setCurrentIndex(idx)
        self.bt_days_combo.blockSignals(False)

    def _on_bt_tf_changed(self, *_args) -> None:
        if self._loading_settings:
            return
        self._populate_bt_days(self.bt_tf_combo.currentData() or "1m", keep=False)

    def _on_bt_strategy_changed(self, *_args) -> None:
        is_lm = self.bt_strategy_combo.currentData() == "lmstudio"
        self.bt_ai_limit_spin.setEnabled(is_lm)
        self.bt_ai_warning.setVisible(is_lm)

    def _bt_set_status(self, text: str, tone: str = "hint") -> None:
        colors = {
            "ok": COLORS["green"],
            "error": COLORS["red"],
            "warn": COLORS["amber"],
            "hint": COLORS["muted"],
        }
        self.bt_status.setMinimumHeight(34)
        self.bt_status.setText(text)
        self.bt_status.setStyleSheet(f"color: {colors.get(tone, COLORS['muted'])}; font-size: 11px;")

    def _bt_finish_ui(self) -> None:
        self.btn_bt_start.setEnabled(True)
        self.btn_bt_cancel.setEnabled(False)

    def _on_backtest_start(self) -> None:
        if self._bt_worker is not None and self._bt_worker.isRunning():
            return
        symbol = self.bt_symbol_combo.currentData() or self.config.symbol
        timeframe = self.bt_tf_combo.currentData() or self.config.timeframe
        days = int(self.bt_days_combo.currentData() or 3)
        slippage = round(float(self.bt_slippage_spin.value()), 2)
        ai_limit = int(self.bt_ai_limit_spin.value())
        mode = self.bt_strategy_combo.currentData() or "rules"
        # Momentanwerte der Einstellungen übernehmen und als Kopie an den Hintergrund-Thread geben
        # Hinweis: KI als Veto ist Teil der Backtest-Signatur und gilt für Regelstrategien.
        cfg = replace(self.config, providers=list(self.config.providers), strategy_mode=mode)
        end_ms = int(time.time() * 1000)
        start_ms = end_ms - days * 86_400_000
        self.btn_bt_start.setEnabled(False)
        self.btn_bt_cancel.setEnabled(True)
        self.bt_progress.setValue(0)
        self._bt_set_status(f"Lade historische Kerzen für {symbol} ({timeframe}, {days} Tage) …", "hint")
        worker = BacktestWorker(
            self.client, cfg, symbol, timeframe, start_ms, end_ms, slippage, DEFAULT_FOLDS, ai_limit, self
        )
        worker.progress.connect(self._on_backtest_progress)
        worker.done.connect(self._on_backtest_done)
        worker.failed.connect(self._on_backtest_failed)
        worker.cancelled.connect(self._on_backtest_cancelled)
        self._bt_worker = worker
        worker.start()

    def _on_backtest_progress(self, pct: int, text: str) -> None:
        self.bt_progress.setValue(max(0, min(100, int(pct))))
        self._bt_set_status(text or "Backtest läuft …", "hint")

    def _on_backtest_done(self, report) -> None:
        self._bt_finish_ui()
        self.bt_progress.setValue(100)
        self._render_backtest_report(report)
        self._update_backtest_gate(report)
        self._bt_set_status(
            f"Fertig – {report.candle_count} Kerzen in {report.duration_seconds:.1f} s getestet.",
            "ok",
        )

    def _update_backtest_gate(self, report) -> None:
        """Prüft das Backtest-Ergebnis für das Live-Gate und speichert einen bestandenen Lauf."""
        check = evaluate_backtest_pass(report)
        cfg = self.config
        matches = (
            report.symbol == cfg.symbol
            and report.timeframe == cfg.timeframe
            and report.strategy_mode == cfg.strategy_mode
        )
        tone = "hint"
        if not matches:
            text = (
                "Live-Gate: Dieses Ergebnis gilt nicht für die aktuellen Einstellungen "
                f"(Backtest: {report.strategy_mode} · {report.symbol} · {report.timeframe}; Einstellungen: "
                f"{cfg.strategy_mode} · {cfg.symbol} · {cfg.timeframe}). Für das Gate den Backtest mit den "
                "aktuellen Einstellungen starten."
            )
            tone = "warn"
        elif check.passed:
            m = report.test.metrics
            cfg.backtest_pass_signature = backtest_signature(cfg)
            cfg.backtest_pass_time = int(time.time() * 1000)
            cfg.backtest_pass_summary = (
                f"Test {fmt_number(m.net_pct, 2, signed=True)} % gegen Buy and Hold "
                f"{fmt_number(m.buy_hold_pct, 2, signed=True)} %"
            )
            self._save_config()
            self.audit.log("backtest", cfg.trading_mode, "ok", f"Backtest bestanden: {cfg.backtest_pass_summary}")
            text = (
                "Live-Gate: bestanden – der Testabschnitt ist nach Kosten positiv und nicht schlechter als "
                "Buy and Hold, keine Warnung. Der Backtest gilt für die aktuellen Einstellungen. Für Live "
                "fehlen ggf. noch Schlüssel, Risiko-Haken und Bestätigung (siehe Einstellungen)."
            )
            tone = "ok"
        else:
            if cfg.backtest_pass_signature:
                cfg.backtest_pass_signature = ""
                cfg.backtest_pass_time = 0
                cfg.backtest_pass_summary = ""
                self._save_config()
            self.audit.log("backtest", cfg.trading_mode, "error", "Backtest nicht bestanden: " + " ".join(check.reasons))
            text = "Live-Gate: nicht bestanden – " + " ".join(check.reasons)
            tone = "error"
        colors = {"ok": COLORS["green"], "error": COLORS["red"], "warn": COLORS["amber"], "hint": COLORS["muted"]}
        self.bt_gate_note.setText(text)
        self.bt_gate_note.setStyleSheet(f"color: {colors[tone]}; font-size: 11px;")
        self.bt_gate_note.setVisible(True)
        self._refresh_live_gate()

    def _on_backtest_failed(self, message: str) -> None:
        self._bt_finish_ui()
        self.bt_progress.setValue(0)
        self._bt_set_status(message, "error")

    def _on_backtest_cancelled(self) -> None:
        self._bt_finish_ui()
        self._bt_set_status("Backtest abgebrochen. Das letzte Ergebnis bleibt stehen.", "hint")

    def _on_backtest_cancel(self) -> None:
        if self._bt_worker is not None and self._bt_worker.isRunning():
            self.btn_bt_cancel.setEnabled(False)
            self._bt_set_status("Breche ab …", "hint")
            self._bt_worker.cancel()

    def _render_backtest_report(self, report) -> None:
        self._bt_report = report
        meta = (
            f"{report.symbol} · {report.timeframe} · {report.strategy_name} · "
            f"{fmt_short(report.start_ms)} – {fmt_short(report.end_ms)} · {report.candle_count} Kerzen · "
            f"Quelle: {report.provider or 'unbekannt'} · Slippage {fmt_number(report.slippage_pct, 2)} % · "
            f"Einsatz {fmt_eur(report.stake_eur)} je Trade"
        )
        self.bt_meta.setText(meta)
        ai_text = ""
        if report.ai_check_limit is not None:
            ai_text = f" · KI-Prüfungen: {report.ai_checks_total} von höchstens {report.ai_check_limit}"
        self.bt_summary.setText(
            f"Getestete Varianten: {report.variants_tested} (aktuelle Einstellungen, keine Parametersuche) · "
            f"Abschnitte: {report.segments_tested} · Dauer: {report.duration_seconds:.1f} s{ai_text}"
        )
        warn_lines = ["• " + w for w in report.warnings]
        cost_lines = []
        if getattr(report, "cost_roundtrip_pct", 0.0) or getattr(report, "cost_share_stop_pct", 0.0):
            cost_lines.append(
                f"Kosten je Hin-und-Rück-Trade: {fmt_pct(report.cost_roundtrip_pct)} · "
                f"Anteil am Stop-Loss-Risiko: {fmt_number(report.cost_share_stop_pct, 0)} %"
            )
            if report.breakeven_win_rate_pct is not None:
                cost_lines.append(
                    f"Nötige Trefferquote (Gewinnschwelle): {fmt_number(report.breakeven_win_rate_pct, 1)} %"
                )
        warn_lines.extend("• " + w for w in getattr(report, "cost_warnings", ()))
        self.bt_summary.setText(self.bt_summary.text() + ("\n" + "\n".join(cost_lines) if cost_lines else ""))
        self.bt_warnings.setText("\n".join(warn_lines))
        self.bt_warnings.setVisible(bool(warn_lines))
        self._fill_segment_labels("train", report.train)
        self._fill_segment_labels("test", report.test)
        rows: list[list] = []
        for seg in report.walk_forward:
            m = seg.metrics
            start_day = time.strftime("%d.%m.", time.gmtime(seg.start_ms / 1000.0))
            end_day = time.strftime("%d.%m.", time.gmtime(seg.end_ms / 1000.0))
            rows.append([
                seg.label.replace("Walk-Forward", "WF"),
                f"{start_day}–{end_day}",
                str(seg.candle_count),
                str(m.trades),
                (fmt_eur(m.net_eur, signed=True), value_color(m.net_eur)),
                f"{fmt_number(m.win_rate, 1)} %",
                f"{fmt_number(m.max_drawdown_eur, 2)} € ({fmt_number(m.max_drawdown_pct, 1)} %)",
                (f"{fmt_number(m.buy_hold_pct, 2, signed=True)} %", value_color(m.buy_hold_eur)),
            ])
        self.bt_wf_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, cell in enumerate(row):
                text, color = cell if isinstance(cell, tuple) else (cell, None)
                item = QTableWidgetItem(str(text))
                if c >= 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if color:
                    item.setForeground(QColor(color))
                self.bt_wf_table.setItem(r, c, item)
        if not rows:
            self.bt_wf_table.setRowCount(1)
            self.bt_wf_table.setItem(0, 0, QTableWidgetItem("Keine Walk-Forward-Abschnitte (zu wenig Kerzen)"))
        self.bt_chart.set_data(
            report.train.equity, report.test.equity, report.test.buy_hold, baseline=report.train.starting_balance
        )

    def _fill_segment_labels(self, key: str, seg) -> None:
        m = seg.metrics
        labels = self.bt_labels[key]
        labels["_period"].setText(f"{fmt_short(seg.start_ms)} – {fmt_short(seg.end_ms)} · {seg.candle_count} Kerzen")
        labels["trades"].setText(str(m.trades))
        labels["net"].setText(f"{fmt_eur(m.net_eur, signed=True)} ({fmt_number(m.net_pct, 2, signed=True)} %)")
        labels["net"].setStyleSheet(f"color: {value_color(m.net_eur)};")
        labels["winrate"].setText(f"{fmt_number(m.win_rate, 1)} %")
        labels["pf"].setText(profit_factor_text(m.profit_factor))
        labels["exp"].setText(fmt_eur(m.expectancy_eur, signed=True))
        labels["exp"].setStyleSheet(f"color: {value_color(m.expectancy_eur)};")
        labels["dd"].setText(f"{fmt_number(m.max_drawdown_eur, 2)} € ({fmt_number(m.max_drawdown_pct, 1)} %)")
        labels["best"].setText(f"{m.best_streak} Gewinne in Folge")
        labels["worst"].setText(f"{m.worst_streak} Verluste in Folge")
        labels["fees"].setText(fmt_fee(m.fees_eur))
        labels["end"].setText(fmt_eur(m.end_balance))
        labels["bh"].setText(f"{fmt_eur(m.buy_hold_eur, signed=True)} ({fmt_number(m.buy_hold_pct, 2, signed=True)} %)")
        labels["bh"].setStyleSheet(f"color: {value_color(m.buy_hold_eur)};")

    # ================================================================== Ereignisse
    def showEvent(self, event) -> None:
        super().showEvent(event)
        # Signale der Backtest-Einstellungen einmal verbinden (Widgets stehen nach _build_ui fest)
        if not getattr(self, "_bt_signals_connected", False):
            self._bt_signals_connected = True
            self.bt_tf_combo.currentIndexChanged.connect(self._on_bt_tf_changed)
            self.bt_strategy_combo.currentIndexChanged.connect(self._on_bt_strategy_changed)
        if not self._worker_started:
            self._worker_started = True
            self.worker.start()
            self.worker.request(self.current_symbol, self.current_timeframe)

    def _ask_close_with_live_position(self) -> str:
        """Fragt beim Beenden mit offener Live-Position. Liefert "sell", "anyway" oder "cancel"."""
        trade = self.engine.open_trade
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Live-Position offen")
        box.setText(
            "Im Live-Modus ist noch eine Position offen. Beim Beenden überwacht die App "
            "Stop-Loss und Take-Profit nicht mehr."
        )
        box.setInformativeText(
            f"Offene Position: {trade.symbol} · {fmt_qty(trade.quantity)}\n"
            "Position jetzt verkaufen und beenden, trotzdem beenden (Position bleibt bei der Börse) "
            "oder abbrechen und die App weiterlaufen lassen?"
        )
        sell_btn = box.addButton("Position verkaufen und beenden", QMessageBox.ButtonRole.AcceptRole)
        anyway_btn = box.addButton("Trotzdem beenden", QMessageBox.ButtonRole.DestructiveRole)
        cancel_btn = box.addButton("Abbrechen", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is sell_btn:
            return "sell"
        if clicked is anyway_btn:
            return "anyway"
        return "cancel"

    @staticmethod
    def _stop_thread(thread, wait_ms: int) -> None:
        """Thread sauber beenden; blockiert er zu lange (Netzwerk), als letzter Ausweg terminate."""
        if thread is None or not thread.isRunning():
            return
        if not thread.wait(wait_ms):
            thread.terminate()
            thread.wait(1000)

    def closeEvent(self, event) -> None:
        if self.engine.mode == "live" and self.engine.open_trade is not None:
            choice = self._ask_close_with_live_position()
            if choice == "sell":
                self.engine.force_close_position(reason="manual")
                if self.engine.open_trade is not None:
                    QMessageBox.warning(
                        self,
                        "Verkauf fehlgeschlagen",
                        "Die Position konnte nicht verkauft werden:\n\n"
                        f"{self.engine.last_live_error or 'Unbekannter Börsenfehler'}\n\n"
                        "Das Fenster bleibt offen, damit die Position weiter überwacht wird. "
                        "Bitte bei der Börse prüfen.",
                    )
                    event.ignore()
                    return
                self._save_config()
            elif choice == "anyway":
                self.audit.log(
                    "mode_change", "live", "ok",
                    "App mit offener Live-Position beendet – die Position bleibt bei der Börse und wird nicht mehr überwacht",
                )
            else:
                event.ignore()
                return
        self._timer.stop()
        self.worker.stop()
        self._stop_thread(self.worker, 10000)
        self._stop_thread(self._lm_test_worker, 12000)
        if self._update_download_worker is not None and self._update_download_worker.isRunning():
            self._update_download_worker.cancel()
        self._stop_thread(self._update_download_worker, 6000)
        if self._update_check_worker is not None and self._update_check_worker.isRunning():
            self._stop_thread(self._update_check_worker, 6000)
        if self._update_install_worker is not None and self._update_install_worker.isRunning():
            self._stop_thread(self._update_install_worker, 15000)
        if self._bt_worker is not None and self._bt_worker.isRunning():
            self._bt_worker.cancel()
            if not self._bt_worker.wait(4000):
                self._bt_worker.terminate()
                self._bt_worker.wait(1000)
        super().closeEvent(event)

    def _on_timer(self) -> None:
        self.hdr_clock.setText(time.strftime("%H:%M:%S"))
        # Antwort der KI-Strategie abholen: Signale durchlaufen dieselbe Risiko-Prüfung wie zuvor.
        events = self.engine.poll_strategy()
        changed = self.engine.strategy.take_updated()
        if events or changed:
            self.refresh_all()
        self._refresh_status()
        self._refresh_risk()
        self._refresh_float_card()
        self._refresh_positions()
        self._refresh_dashboard_top()
        self._refresh_audit()

    def _on_candles_ready(self, symbol: str, timeframe: str, candles, provider: str) -> None:
        if symbol != self.current_symbol or timeframe != self.current_timeframe:
            return  # veraltete Antwort nach Umschalten
        self.candles = list(candles)
        self.provider_label = provider
        self.last_data_ts = time.time()
        self.last_error = None
        self.engine.on_candles(symbol, timeframe, self.candles)
        self.refresh_all()

    def _on_feed_failed(self, symbol: str, timeframe: str, message: str) -> None:
        if symbol != self.current_symbol or timeframe != self.current_timeframe:
            return
        self.last_error = message or "unbekannter Fehler"
        self._refresh_status()

    def _on_symbol_changed(self, index: int) -> None:
        symbol = self.symbol_combo.itemData(index)
        if not symbol or symbol == self.current_symbol:
            return
        open_trade = self.engine.open_trade
        if open_trade is not None and open_trade.symbol != symbol:
            answer = QMessageBox.question(
                self,
                "Position offen",
                f"Es ist noch eine Position in {open_trade.symbol} offen.\n"
                "Beim Symbolwechsel wird sie zum letzten Kurs geschlossen.\n\nFortfahren?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self.symbol_combo.blockSignals(True)
                self.symbol_combo.setCurrentIndex(self.symbol_combo.findData(self.current_symbol))
                self.symbol_combo.blockSignals(False)
                return
            self.engine.force_close_position(reason="symbol_change")
            if self.engine.open_trade is not None:
                # Schließen fehlgeschlagen (z. B. Börsenfehler im Live-Modus): Symbol nicht wechseln,
                # damit die offene Position weiter überwacht wird.
                detail = self.engine.last_live_error or "Unbekannter Börsenfehler"
                QMessageBox.warning(
                    self,
                    "Position konnte nicht geschlossen werden",
                    "Die offene Position konnte nicht geschlossen werden:\n\n"
                    f"{detail}\n\nDas Symbol bleibt unverändert, damit die Position weiter überwacht wird.",
                )
                self.symbol_combo.blockSignals(True)
                self.symbol_combo.setCurrentIndex(self.symbol_combo.findData(self.current_symbol))
                self.symbol_combo.blockSignals(False)
                self.refresh_all()
                return
        self.current_symbol = symbol
        self.config.symbol = symbol
        self._save_config()
        self._enter_selection_change()

    def _on_timeframe_clicked(self, timeframe: str) -> None:
        if timeframe == self.current_timeframe:
            self._refresh_tf_buttons()
            return
        self.current_timeframe = timeframe
        self.config.timeframe = timeframe
        self._save_config()
        self._refresh_tf_buttons()
        self._enter_selection_change()

    def _refresh_tf_buttons(self) -> None:
        for tf, btn in self.tf_buttons.items():
            btn.setChecked(tf == self.current_timeframe)

    def _enter_selection_change(self) -> None:
        self.candles = []
        self.provider_label = ""
        self.last_data_ts = None
        self.last_error = None
        self._signatures.clear()
        self.chart.set_timeframe(TIMEFRAME_SECONDS[self.current_timeframe])
        self.chart.reset_view()
        self.chart.set_candles([])
        self.worker.request(self.current_symbol, self.current_timeframe)
        self.refresh_all()

    def _on_emergency_clicked(self) -> None:
        if self.engine.halted:
            answer = QMessageBox.question(
                self,
                "Not-Aus aufheben",
                "Den Handel wieder freigeben?\nDanach gelten wieder die Risiko-Regeln.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            self.engine.reset_emergency()
        else:
            # Kein Dialog: der Not-Aus muss sofort wirken.
            self.engine.emergency_stop()
            if self.engine.open_trade is not None:
                QMessageBox.warning(
                    self,
                    "Not-Aus: Verkauf fehlgeschlagen",
                    "Der Handel ist gestoppt (NOT-AUS aktiv), aber die Verkaufsorder an die Börse ist "
                    "fehlgeschlagen:\n\n"
                    f"{self.engine.last_live_error or 'Unbekannter Börsenfehler'}\n\n"
                    "Die Position bleibt offen. Bitte bei der Börse prüfen. Erneutes Drücken von „Not-Aus“ "
                    "oder „Position schliessen“ versucht den Verkauf noch einmal.",
                )
        self.refresh_all()

    def _on_close_position(self) -> None:
        if self.engine.open_trade is None:
            return
        self.engine.force_close_position(reason="manual")
        if self.engine.open_trade is not None:
            QMessageBox.warning(
                self,
                "Verkauf fehlgeschlagen",
                "Die Position konnte nicht geschlossen werden:\n\n"
                f"{self.engine.last_live_error or 'Unbekannter Börsenfehler'}\n\n"
                "Die Position bleibt offen und wird weiter überwacht. Bitte bei der Börse prüfen.",
            )
        self.refresh_all()

    def _on_reset_account(self) -> None:
        if self.engine.open_trade is not None or self.engine.mode == "live":
            return
        answer = QMessageBox.question(
            self,
            "Papierkonto zurücksetzen",
            f"Protokoll und Signale löschen und das virtuelle Guthaben auf "
            f"{fmt_eur(self.config.starting_balance)} zurücksetzen?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.engine.reset_account()
        self._signatures.clear()
        self.refresh_all()

    # ================================================================== Aktualisierung
    def _compute_workspace(self) -> None:
        candles = self.candles
        self.snapshot = market_snapshot(candles) if candles else None
        closed = candles[:-1] if len(candles) > 1 else candles
        self.insight = self.engine.strategy.explain(closed) if closed else None
        block = str(getattr(self.engine, "last_block_reason", "") or "")
        if self.insight is not None and block and self.insight.stance in ("buy", "wait"):
            self.insight = replace(
                self.insight,
                stance="wait",
                headline=block,
                reasons=(block, *self.insight.reasons),
            )
        cfg = self.config
        if candles:
            self.sentiment = market_sentiment(candles, cfg.ema_fast, cfg.ema_slow, cfg.rsi_period)
        else:
            self.sentiment = NO_SENTIMENT

    def _last_signal_text(self) -> str:
        signal = None
        for item in reversed(self.engine.signals):
            if item.symbol == self.current_symbol and item.timeframe == self.current_timeframe:
                signal = item
                break
        block = str(getattr(self.engine, "last_block_reason", "") or "")
        if signal is None:
            base = "Noch kein Signal für dieses Symbol und diesen Zeitrahmen."
            return base + (f" · {block}" if block else "")
        action = "Kaufsignal" if signal.action == "buy" else "Verkaufssignal"
        status = signal.note or "markiert"
        text = f"Zuletzt: {action} ({fmt_time(signal.time)}) – {status}"
        return text + (f" · {block}" if block and block not in status else "")

    def refresh_all(self) -> None:
        self._compute_workspace()
        self._refresh_header()
        self._refresh_price_strip()
        self._refresh_chart_view()
        self._refresh_dashboard()
        self._refresh_positions()
        self._refresh_ai_view()
        self._refresh_learning()
        self._refresh_history()
        self._refresh_risk()
        self._refresh_rules()
        self._refresh_status()
        self._refresh_audit()
        self._refresh_live_gate()

    def _refresh_audit(self) -> None:
        """Zeigt die neuesten Einträge des Audit-Protokolls (nur neu zeichnen, wenn sich die Datei ändert)."""
        if not hasattr(self, "audit_table"):
            return
        marker = self.audit.size()
        if self._signatures.get("audit") == marker:
            return
        self._signatures["audit"] = marker
        entries = self.audit.read(80)
        table = self.audit_table
        table.setRowCount(len(entries))
        for r, entry in enumerate(entries):
            mode = str(entry.get("mode", "test"))
            result = str(entry.get("result", ""))
            if result == "ok":
                result_color = COLORS["green"]
            elif result in ("error", "denied", "blocked"):
                result_color = COLORS["red"]
            elif result == "signal":
                result_color = COLORS["accent_soft"]
            else:
                result_color = COLORS["amber"]
            cells = [
                str(entry.get("time", "")),
                (("LIVE" if mode == "live" else "Test"), COLORS["red"] if mode == "live" else COLORS["muted"]),
                event_label(str(entry.get("event", ""))),
                (result, result_color),
                str(entry.get("reason", "")),
            ]
            for c, cell in enumerate(cells):
                text, color = cell if isinstance(cell, tuple) else (cell, None)
                item = QTableWidgetItem(str(text))
                if color:
                    item.setForeground(QColor(color))
                if c == 3:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                table.setItem(r, c, item)

    def _refresh_header(self) -> None:
        self.hdr_balance.setText(fmt_eur(self.engine.equity()))
        self.hdr_clock.setText(time.strftime("%H:%M:%S"))

    def _refresh_price_strip(self) -> None:
        self.coin_badge.set_symbol(self.current_symbol)
        self.pair_sub.setText(f"Spot · {TIMEFRAME_NAMES[self.current_timeframe]}")
        snap = self.snapshot
        if snap is None:
            label = "24h"
            self.big_price.setText("–")
            self.change_pill.setText("–")
            set_tone(self.change_pill, "flat")
            self.change_cap.setText(f"Änderung {label}")
            self.stat_high_cap.setText(f"{label.upper()} Hoch")
            self.stat_low_cap.setText(f"{label.upper()} Tief")
            self.stat_vol_cap.setText(f"Volumen {label.upper()}")
            for attr in ("stat_high", "stat_low", "stat_vol"):
                getattr(self, attr).setText("–")
            self.sparkline.set_values([])
            return
        label = window_label(snap.window_ms, snap.covers_24h)
        tag = label.upper()
        self.big_price.setText(fmt_price(snap.last_price))
        pct = snap.change_pct
        if pct > 0.005:
            arrow, tone = "▲", "up"
        elif pct < -0.005:
            arrow, tone = "▼", "down"
        else:
            arrow, tone = "■", "flat"
        self.change_pill.setText(f"{arrow} {fmt_number(pct, 2, signed=True)} %")
        set_tone(self.change_pill, tone)
        self.change_cap.setText(f"Änderung {label}")
        self.stat_high_cap.setText(f"{tag} Hoch")
        self.stat_low_cap.setText(f"{tag} Tief")
        self.stat_vol_cap.setText(f"Volumen {tag}")
        self.stat_high.setText(fmt_price(snap.high))
        self.stat_low.setText(fmt_price(snap.low))
        self.stat_vol.setText(f"{fmt_compact(snap.volume_quote)} USDT")
        self.sparkline.set_values(snap.sparkline)

    def _refresh_chart_view(self) -> None:
        self.chart.set_timeframe(TIMEFRAME_SECONDS[self.current_timeframe])
        self.chart.set_candles(self.candles)
        self.chart.set_signals(self.engine.signals, self.current_symbol, self.current_timeframe)
        self.chart.set_trades(self.engine.trades, self.current_symbol)
        trade = self.engine.open_trade
        self.chart.set_position(trade if trade is not None and trade.symbol == self.current_symbol else None)
        self.chart_info.setText(f"{len(self.candles)} Kerzen" if self.candles else "")
        last_text = self._last_signal_text()
        self.ai_panel_compact.update_insight(self.insight, last_text)
        self.ai_panel_compact.footnote.setText(self._ai_footnote())
        for gauge in self._gauges:
            gauge.set_sentiment(self.sentiment)
        self._refresh_float_card()

    def _refresh_float_card(self) -> None:
        trade = self.engine.open_trade
        if trade is None or trade.symbol != self.current_symbol:
            self.float_card.setVisible(False)
            return
        self.float_card.setVisible(True)
        self.float_card.adjustSize()
        self.float_card.move(76, 10)
        self.float_card.raise_()
        self.fc_symbol.setText(f"{trade.timeframe} · Long")
        self.fc_stake.setText(fmt_eur(trade.stake_eur))
        self.fc_entry.setText(fmt_price(trade.entry_price))
        self.fc_tp.setText(fmt_price(trade.take_price) if trade.take_price > 0 else "– (Trailing/Strategie)")
        self.fc_sl.setText(fmt_price(trade.stop_price))
        price = self.engine.last_price
        if price is not None:
            unreal = self.engine.account.unrealized_pnl(trade, price)
            pct = unreal / trade.stake_eur * 100.0 if trade.stake_eur else 0.0
            color = value_color(unreal)
            self.fc_pnl.setText(fmt_eur(unreal, signed=True))
            self.fc_pnl.setStyleSheet(f"font-size: 21px; font-weight: 700; color: {color};")
            self.fc_pct.setText(fmt_pct(pct, signed=True))
            self.fc_pct.setStyleSheet(f"color: {color};")
        else:
            self.fc_pnl.setText("–")
            self.fc_pct.setText("")
        self.fc_close.setEnabled(not self.engine.halted and price is not None)

    def _refresh_dashboard_top(self) -> None:
        now = int(time.time() * 1000)
        cfg = self.config
        stats = overall_stats(self.engine.trades)
        today = self.engine.risk.realized_pnl_today(self.engine.trades, now)
        equity_sub = "Live-Buchwert (nach echten Fills)" if self.engine.mode == "live" else "Papierkonto · Testgeld"
        self.tile_equity.set_value(fmt_eur(self.engine.equity()), sub=equity_sub)
        self.tile_realized.set_value(fmt_eur(stats.net, signed=True), color=value_color(stats.net), sub="nach Gebühren")
        self.tile_today.set_value(fmt_eur(today, signed=True), color=value_color(today), sub="abgeschlossene Trades")
        trades_today = self.engine.risk.trades_today(self.engine.trades, now)
        per_hour = self.engine.risk.trades_last_hour(self.engine.trades, now)
        self.tile_trades.set_value(
            f"{trades_today} / {cfg.max_trades_per_day}",
            sub=f"letzte Stunde: {per_hour} / {cfg.max_trades_per_hour}",
        )
        self.tile_winrate.set_value(fmt_pct(stats.win_rate), sub=f"{stats.wins} Gewinne · {stats.losses} Verluste")

    def _refresh_dashboard(self) -> None:
        self._refresh_dashboard_top()
        now = int(time.time() * 1000)
        last_text = self._last_signal_text()
        self.ai_panel_dashboard.update_insight(self.insight, last_text)
        self.ai_panel_dashboard.footnote.setText(self._ai_footnote())

        s = self.sentiment
        if s.available:
            self.dash_sent_rsi.setText(f"{fmt_number(s.rsi_value, 1)}")
            self.dash_sent_trend.setText(s.trend)
            self.dash_sent_gap.setText(fmt_pct(s.ema_gap_pct, signed=True))
        else:
            for attr in ("dash_sent_rsi", "dash_sent_trend", "dash_sent_gap"):
                getattr(self, attr).setText("–")
        closed = list(reversed(self.engine.closed_trades))[:6]
        closed_sig = tuple((t.id, t.exit_time) for t in closed)
        rows = []
        for t in closed:
            pnl = t.pnl if t.pnl is not None else 0.0
            rows.append([
                fmt_short(t.exit_time),
                t.symbol,
                (fmt_eur(pnl, signed=True), value_color(pnl)),
                EXIT_REASON_LABELS.get(t.exit_reason or "", t.exit_reason or ""),
            ])
        self._set_table_rows(
            "dash_trades", closed_sig, self.dash_trades_table, rows, numeric_cols={2}, bold_cols={2}
        )

        signals = [
            sig for sig in reversed(self.engine.signals)
            if sig.symbol == self.current_symbol and sig.timeframe == self.current_timeframe
        ][:6]
        sig_sig = tuple((sig.time, sig.action, sig.note) for sig in signals)
        sig_rows = []
        for sig in signals:
            if sig.action == "buy":
                action = ("Kauf", COLORS["green"])
            else:
                action = ("Verkauf", COLORS["red"])
            sig_rows.append([
                fmt_time(sig.time),
                action,
                sig.reason,
                sig.note or "markiert",
            ])
        self._set_table_rows(
            "dash_signals", sig_sig, self.dash_signals_table, sig_rows, center_cols={1}, bold_cols={1}
        )

    def _refresh_positions(self) -> None:
        trade = self.engine.open_trade
        if trade is None:
            self.pos_empty.setVisible(True)
            self.pos_box.setVisible(False)
            self.btn_close_pos.setEnabled(False)
            return
        self.pos_empty.setVisible(False)
        self.pos_box.setVisible(True)
        price = self.engine.last_price
        self.pos_symbol.setText(trade.symbol)
        self.pos_side.setText("Long (Kauf)")
        self.pos_stake.setText(fmt_eur(trade.stake_eur))
        self.pos_qty.setText(fmt_qty(trade.quantity))
        self.pos_entry.setText(fmt_price(trade.entry_price))
        self.pos_price.setText(fmt_price(price) if price is not None else "–")
        self.pos_sl.setText(fmt_price(trade.stop_price))
        self.pos_tp.setText(fmt_price(trade.take_price) if trade.take_price > 0 else "– (Trailing/Strategie)")
        self.pos_time.setText(fmt_daytime(trade.entry_time))
        if price is not None:
            unreal = self.engine.account.unrealized_pnl(trade, price)
            pct = unreal / trade.stake_eur * 100.0 if trade.stake_eur else 0.0
            self.pos_pnl.setText(f"{fmt_eur(unreal, signed=True)}  ({fmt_pct(pct, signed=True)})")
            self.pos_pnl.setStyleSheet(f"color: {value_color(unreal)};")
        else:
            self.pos_pnl.setText("–")
            self.pos_pnl.setStyleSheet("")
        self.btn_close_pos.setEnabled(not self.engine.halted and price is not None)

    def _ai_footnote(self) -> str:
        cfg = self.config
        if cfg.strategy_mode == "lmstudio":
            model = cfg.lm_model.strip() or "erstes geladenes Modell"
            return (
                f"Lokale KI über LM Studio ({model}) · Antwort nur als Signal – "
                "Risiko-Regeln, Stop-Loss, Take-Profit und Not-Aus entscheiden in der App."
            )
        name = self.engine.strategy.name
        veto = "KI als Veto aktiv" if getattr(self.engine.strategy, "ai_veto", False) else "KI-Veto aus"
        return (
            f"{name} · {veto} · Angezeigt wird nur, was die Strategie wirklich berechnet. "
            "Keine Gewinnzusage – Verluste sind möglich."
        )

    def _strategy_rules_text(self) -> str:
        cf = self.config
        strategy = self.engine.strategy
        if cf.strategy_mode == "lmstudio":
            model = cf.lm_model.strip() or "erstes geladenes Modell"
            return (
                f"{strategy.description}\n\n"
                f"LM Studio: {cf.lm_base_url} · Modell: {model} · Zeitlimit {cf.lm_timeout:g} s · "
                f"Mindest-Konfidenz {cf.lm_min_confidence:.2f}.\n\n"
                "Harte Leitplanken: Ungültige Antwort, Zeitüberschreitung, Verbindungsfehler oder eine "
                "Konfidenz unter der Schwelle bedeuten HOLD (nicht handeln). Bei ungültiger Antwort fragt "
                "die App genau einmal erneut. Die KI gibt nie eine Order auf: erst die Risiko-Prüfung der "
                "App (Einsatz, Stop-Loss, Take-Profit, Tagesverlust, Trade-Limits, Not-Aus) entscheidet "
                "über einen Paper-Trade."
            )
        if cf.strategy_mode in ("trend_dca", "donchian"):
            veto = "KI als Veto aktiv (LM Studio muss antworten, sonst kein Kauf)" if cf.ai_veto else "KI-Veto aus"
            filt = "Schutzfilter aktiv (dünne Stunden, Spread, Verlustserie, Chop/ATR, EMA 200)" if cf.trade_filters else "Schutzfilter aus"
            return (
                f"{strategy.description}\n\n{filt} · {veto}.\n\n"
                "Jede Ablehnung steht als „Kein Trade: Grund“ im KI-Bereich und im Audit-Protokoll. "
                "Keine Gewinnzusage – die Vergangenheit garantiert nichts."
            )
        return (
            f"{strategy.description}\n\n"
            f"Parameter: EMA {cf.ema_fast} / EMA {cf.ema_slow}, RSI {cf.rsi_period}, "
            f"Kaufgrenze RSI {fmt_number(cf.rsi_buy_max, 0)}, Verkaufsgrenze RSI {fmt_number(cf.rsi_sell_min, 0)}. "
            f"Der Chart zeigt zusätzlich EMA {cf.ema_trend} als Trendlinie."
        )

    def _refresh_ai_view(self) -> None:
        self.ai_panel_full.update_insight(self.insight, self._last_signal_text())
        self.ai_panel_full.footnote.setText(self._ai_footnote())
        self.ai_rules_label.setText(self._strategy_rules_text())
        if hasattr(self, "ai_knowledge_label"):
            self.ai_knowledge_label.setText(prompt_summary(self._lessons_cache))
        cfg = self.config
        labels = self.ind_labels
        closes = [c.close for c in self.candles]
        if closes:
            ef = _last_value(ema(closes, cfg.ema_fast))
            es = _last_value(ema(closes, cfg.ema_slow))
            et = _last_value(ema(closes, cfg.ema_trend))
            rv = _last_value(rsi(closes, cfg.rsi_period))
            macd_line, signal_line, hist = macd(closes, 12, 26, 9)
            mv = _last_value(macd_line)
            sv = _last_value(signal_line)
            hv = _last_value(hist)
        else:
            ef = es = et = rv = mv = sv = hv = None
        labels["ema_fast"].setText(fmt_price(ef) if ef is not None else "–")
        labels["ema_slow"].setText(fmt_price(es) if es is not None else "–")
        labels["ema_trend"].setText(fmt_price(et) if et is not None else "–")
        labels["rsi"].setText(fmt_number(rv, 1) if rv is not None else "–")
        for key, value in (("macd", mv), ("macd_signal", sv), ("hist", hv)):
            labels[key].setText(fmt_number(value, 4, signed=True) if value is not None else "–")
        s = self.sentiment
        if s.available:
            labels["gap"].setText(fmt_pct(s.ema_gap_pct, signed=True))
            labels["sentiment"].setText(f"{s.label} ({fmt_number(s.score, 2, signed=True)})")
            tone = COLORS["green"] if s.score > 0.15 else COLORS["red"] if s.score < -0.15 else COLORS["amber"]
            labels["sentiment"].setStyleSheet(f"color: {tone};")
        else:
            labels["gap"].setText("–")
            labels["sentiment"].setText("Zu wenig Daten")
            labels["sentiment"].setStyleSheet(f"color: {COLORS['muted']};")

    def _refresh_history(self) -> None:
        stats = overall_stats(self.engine.trades)
        self.tile_count.set_value(str(stats.count), sub="abgeschlossen")
        self.tile_wl.set_value(f"{stats.wins} / {stats.losses}")
        self.tile_winrate_h.set_value(fmt_pct(stats.win_rate))
        self.tile_gross_profit.set_value(
            fmt_eur(stats.gross_profit, signed=True), color=COLORS["green"] if stats.wins else None
        )
        self.tile_gross_loss.set_value(
            fmt_eur(stats.gross_loss, signed=True), color=COLORS["red"] if stats.losses else None
        )
        self.tile_fees.set_value(fmt_fee(stats.fees))
        self.tile_net.set_value(fmt_eur(stats.net, signed=True), color=value_color(stats.net))

        closed = list(reversed(self.engine.closed_trades))
        signature = (
            len(closed),
            closed[0].id if closed else 0,
            closed[0].exit_time if closed else 0,
        )
        rows = []
        for t in closed:
            pnl = t.pnl if t.pnl is not None else 0.0
            rows.append([
                str(t.id),
                fmt_short(t.entry_time),
                fmt_short(t.exit_time),
                t.symbol,
                fmt_eur(t.stake_eur),
                fmt_price(t.entry_price),
                fmt_price(t.exit_price),
                fmt_qty(t.quantity),
                fmt_fee(t.total_fees),
                (fmt_eur(pnl, signed=True), value_color(pnl)),
                EXIT_REASON_LABELS.get(t.exit_reason or "", t.exit_reason or ""),
            ])
        self._set_table_rows(
            "trades", signature, self.trades_table, rows,
            numeric_cols={4, 5, 6, 7, 8, 9}, center_cols={0, 3, 10}, bold_cols={9},
        )

        days = daily_stats(self.engine.trades)
        daily_sig = tuple((d.date_iso, d.count, d.net) for d in days)
        day_rows = []
        for day in days:
            try:
                day_text = date.fromisoformat(day.date_iso).strftime("%d.%m.%Y")
            except ValueError:
                day_text = day.date_iso
            day_rows.append([
                day_text,
                str(day.count),
                fmt_fee(day.fees),
                (fmt_eur(day.net, signed=True), value_color(day.net)),
            ])
        self._set_table_rows(
            "daily", daily_sig, self.daily_table, day_rows, numeric_cols={1, 2, 3}, bold_cols={3}
        )
        self.settings_balance.setText(fmt_eur(self.engine.equity()))

    def _refresh_rules(self) -> None:
        cfg = self.config
        self.rule_labels["stake"].setText(fmt_eur(cfg.stake_eur))
        self.rule_labels["sl"].setText(fmt_pct(cfg.stop_loss_pct))
        self.rule_labels["tp"].setText(fmt_pct(cfg.take_profit_pct))
        self.rule_labels["loss"].setText(fmt_eur(cfg.max_daily_loss_eur))
        self.rule_labels["hour"].setText(f"{cfg.max_trades_per_hour} Trades")
        self.rule_labels["day"].setText(f"{cfg.max_trades_per_day} Trades")

    def _refresh_risk(self) -> None:
        now = int(time.time() * 1000)
        cfg = self.config
        risk = self.engine.risk
        engine_state, engine_text = self.engine.status(now)
        state, text = engine_state, engine_text
        live_error = self.engine.last_live_error if self.engine.mode == "live" else ""
        if live_error:
            state = "halted"
            text = f"Börsenfehler: {live_error} – Position bleibt unverändert, kein automatischer Retry."
        day = risk.trades_today(self.engine.trades, now)
        hour = risk.trades_last_hour(self.engine.trades, now)
        pnl_today = risk.realized_pnl_today(self.engine.trades, now)
        for card in self._risk_cards:
            card["status"].setText(text)
            set_state(card["status"], state)
            card["day"].setText(f"{day} / {cfg.max_trades_per_day}")
            card["hour"].setText(f"{hour} / {cfg.max_trades_per_hour}")
            card["pnl"].setText(fmt_eur(pnl_today, signed=True))
            card["pnl"].setStyleSheet(f"color: {value_color(pnl_today)};")
            card["limit"].setText(fmt_eur(-cfg.max_daily_loss_eur))

        if engine_state == "halted":
            self.banner.setText(
                "NOT-AUS aktiv – der Handel ist gestoppt. Offene Positionen wurden geschlossen. "
                "Zum Fortsetzen „Not-Aus aufheben“ drücken und bestätigen."
            )
            set_state(self.banner, "halted")
            self.banner.setVisible(True)
        elif engine_state == "paused":
            self.banner.setText(f"{engine_text}. Neue Einstiege werden blockiert, offene Positionen bleiben verwaltet.")
            set_state(self.banner, "paused")
            self.banner.setVisible(True)
        elif live_error:
            self.banner.setText(
                f"Börsenfehler im Live-Modus: {live_error}. Es wird nichts blind wiederholt – Position und "
                "Abgleich bleiben konsistent. Details stehen im Audit-Protokoll (Historie)."
            )
            set_state(self.banner, "halted")
            self.banner.setVisible(True)
        else:
            self.banner.setVisible(False)

        if self.engine.halted:
            self.emergency_btn.setText("Not-Aus aufheben")
            new_mode = "halted"
        else:
            self.emergency_btn.setText("NOT-AUS")
            new_mode = "normal"
        if self.emergency_btn.property("mode") != new_mode:
            self.emergency_btn.setProperty("mode", new_mode)
            repolish(self.emergency_btn)
        self.btn_reset.setEnabled(
            self.engine.open_trade is None and not self.engine.halted and self.engine.mode != "live"
        )

    def _refresh_status(self) -> None:
        pill = self.status_pill
        if self.last_error:
            pill.setText("● Verbindung gestört")
            pill.setToolTip(self.last_error)
            set_state(pill, "error")
            return
        if self._config_save_error:
            pill.setText("● Einstellungen nicht gespeichert")
            pill.setToolTip(f"Speichern fehlgeschlagen: {self._config_save_error}")
            set_state(pill, "error")
            return
        if self.last_data_ts is None:
            pill.setText("● Verbinde …")
            pill.setToolTip("Warte auf die ersten Kerzen von der Börse.")
            set_state(pill, "idle")
            return
        age = max(0.0, time.time() - self.last_data_ts)
        if age > 20:
            pill.setText(f"● Daten veraltet · {int(age)} s")
            pill.setToolTip("Seit über 20 Sekunden keine neuen Kerzen erhalten.")
            set_state(pill, "error")
            return
        pill.setText(f"● Online · Live · {self.provider_label} · {fmt_clock(self.last_data_ts)}")
        pill.setToolTip(
            f"Live-Kurse: {self.current_symbol} · {self.current_timeframe} · Quelle {self.provider_label} "
            f"· zuletzt {fmt_clock(self.last_data_ts)}"
        )
        set_state(pill, "ok")
