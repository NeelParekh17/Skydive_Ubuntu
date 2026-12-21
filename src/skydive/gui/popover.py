"""Minimal floating command bar anchored to the Ubuntu desktop top-right."""

from __future__ import annotations

from typing import Callable

from ..config import Config
from ..types import CompanionState, Mode, TaskStep
from ..ubuntu.env import stop_shortcut
from .qt_compat import (
    Key_Escape,
    PointingHand,
    Qt,
    QtWidgets,
    WF_StayOnTop,
)
from .theme import DARK_QSS, STATE_COLORS, make_app_icon, make_icon

POPOVER_QSS = DARK_QSS + """
QWidget#PopoverRoot {
    background-color: #111113;
}
QFrame#BarCard {
    background-color: #18181B;
    border: 1px solid #27272A;
    border-radius: 16px;
}
QLineEdit#BarInput {
    background-color: transparent;
    border: none;
    color: #F4F4F5;
    font-size: 14px;
    padding: 4px 2px;
}
QPushButton#IconBtn {
    background-color: transparent;
    border: none;
    border-radius: 8px;
    padding: 0px;
}
QPushButton#IconBtn:hover {
    background-color: #222226;
}
QPushButton#CircleMic {
    background-color: transparent;
    border: none;
    border-radius: 16px;
    padding: 0px;
}
QPushButton#CircleMic:hover {
    background-color: #27272A;
}
QPushButton#CircleMicActive {
    background-color: #0284C7;
    border: none;
    border-radius: 16px;
    padding: 0px;
}
QPushButton#CircleSend {
    background-color: #F4F4F5;
    border: none;
    border-radius: 16px;
    padding: 0px;
}
QPushButton#CircleSend:hover {
    background-color: #FFFFFF;
}
QPushButton#CircleStop {
    background-color: #EF4444;
    border: none;
    border-radius: 16px;
    padding: 0px;
}
QListWidget#ActivityList {
    background-color: #18181B;
    border: 1px solid #27272A;
    border-radius: 12px;
    padding: 6px;
    color: #A1A1AA;
    font-size: 12px;
}
QListWidget#ActivityList::item {
    padding: 4px 6px;
    border-radius: 6px;
}
"""


class CommandPopover(QtWidgets.QWidget):
    """Compact minimal floating command bar: Ask, Mic, Send/Stop, and quiet activity log."""

    def __init__(
        self,
        config: Config,
        *,
        on_submit: Callable[[str, Mode], None],
        on_stop: Callable[[], None],
        on_toggle_mic: Callable[[], None],
        on_open_settings: Callable[[], None],
        on_open_onboarding: Callable[[], None],
        on_mode_changed: Callable[[Mode], None],
        on_private_app_changed: Callable[[str], None],
    ) -> None:
        super().__init__(None, WF_StayOnTop)
        self.config = config
        self._on_submit = on_submit
        self._on_stop = on_stop
        self._on_toggle_mic = on_toggle_mic
        self._on_open_settings = on_open_settings
        self._on_open_onboarding = on_open_onboarding
        self._on_mode_changed = on_mode_changed
        self._on_private_app_changed = on_private_app_changed
        self._current_mode = Mode.parse(config.default_mode)
        self._running = False
        self.mic_idle_text = ""

        self.setObjectName("PopoverRoot")
        self.setWindowTitle("TuxDive")
        self.setWindowIcon(make_app_icon())
        self.setStyleSheet(POPOVER_QSS)
        self.setFixedWidth(400)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 14)
        root.setSpacing(10)

        # Minimal header
        hdr = QtWidgets.QHBoxLayout()
        hdr.setContentsMargins(2, 0, 2, 0)
        lbl_brand = QtWidgets.QLabel("TuxDive")
        lbl_brand.setStyleSheet("font-size: 14px; font-weight: 600; color: #F4F4F5;")
        hdr.addWidget(lbl_brand)

        self.dot = QtWidgets.QLabel("●")
        self.dot.setStyleSheet("color: #71717A; font-size: 9px;")
        self.dot.setVisible(False)
        hdr.addWidget(self.dot)

        self.lbl_status = QtWidgets.QLabel("")
        self.lbl_status.setStyleSheet("color: #71717A; font-size: 12px;")
        self.lbl_status.setVisible(False)
        hdr.addWidget(self.lbl_status, 1)
        hdr.addStretch()

        btn_settings = QtWidgets.QPushButton()
        btn_settings.setObjectName("IconBtn")
        btn_settings.setIcon(make_icon("sliders", "#A1A1AA", 16))
        btn_settings.setFixedSize(28, 28)
        btn_settings.setToolTip("Settings")
        btn_settings.setCursor(PointingHand)
        btn_settings.clicked.connect(self._on_open_settings)
        hdr.addWidget(btn_settings)
        root.addLayout(hdr)

        # Single clean input pill
        bar_card = QtWidgets.QFrame()
        bar_card.setObjectName("BarCard")
        input_row = QtWidgets.QHBoxLayout(bar_card)
        input_row.setContentsMargins(14, 8, 8, 8)
        input_row.setSpacing(6)

        self.txt_ask = QtWidgets.QLineEdit()
        self.txt_ask.setObjectName("BarInput")
        self.txt_ask.setPlaceholderText("Ask TuxDive…")
        self.txt_ask.returnPressed.connect(self._submit_clicked)
        input_row.addWidget(self.txt_ask, 1)

        self.btn_mic = QtWidgets.QPushButton()
        self.btn_mic.setObjectName("CircleMic")
        self.btn_mic.setIcon(make_icon("mic", "#A1A1AA", 16))
        self.btn_mic.setFixedSize(32, 32)
        self.btn_mic.setCursor(PointingHand)
        self.btn_mic.clicked.connect(self._on_toggle_mic)
        input_row.addWidget(self.btn_mic)

        self.btn_stop = QtWidgets.QPushButton()
        self.btn_stop.setObjectName("CircleStop")
        self.btn_stop.setIcon(make_icon("stop", "#FFFFFF", 13))
        self.btn_stop.setFixedSize(32, 32)
        self.btn_stop.setToolTip(f"Stop ({stop_shortcut()})")
        self.btn_stop.setCursor(PointingHand)
        self.btn_stop.setVisible(False)
        self.btn_stop.clicked.connect(self._on_stop)
        input_row.addWidget(self.btn_stop)

        self.btn_run = QtWidgets.QPushButton()
        self.btn_run.setObjectName("CircleSend")
        self.btn_run.setIcon(make_icon("arrow_up", "#09090B", 15))
        self.btn_run.setFixedSize(32, 32)
        self.btn_run.setToolTip("Send")
        self.btn_run.setCursor(PointingHand)
        self.btn_run.clicked.connect(self._submit_clicked)
        input_row.addWidget(self.btn_run)

        root.addWidget(bar_card)

        # Quiet activity list — hidden until there are items
        self.list_steps = QtWidgets.QListWidget()
        self.list_steps.setObjectName("ActivityList")
        self.list_steps.setMinimumHeight(140)
        self.list_steps.setMaximumHeight(260)
        self.list_steps.setWordWrap(True)
        pol = getattr(Qt, "ScrollBarAlwaysOff", None) or Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        self.list_steps.setHorizontalScrollBarPolicy(pol)
        self.list_steps.setVisible(False)
        root.addWidget(self.list_steps)

        self.refresh_config(config)

    def refresh_config(self, config: Config) -> None:
        self.config = config
        if config.default_mode != "chat":
            self._current_mode = Mode.parse(config.default_mode)
        shortcut = config.talk_shortcut.replace("+", " + ").title()
        self.btn_mic.setToolTip(f"Speak (or hold {shortcut})")

    def refresh_running_apps(self) -> None:
        pass

    def set_mode(self, mode: Mode) -> None:
        self._current_mode = mode

    def _submit_clicked(self) -> None:
        text = self.txt_ask.text().strip()
        if not text:
            return
        if not self._running:  # a correction keeps the steps shown so far
            self.list_steps.clear()
        self.list_steps.setVisible(True)
        self.adjustSize()
        if self._on_submit(text, self._current_mode) is not False:
            self.txt_ask.clear()

    def set_running(self, running: bool, *, can_steer: bool = True) -> None:
        self._running = running
        self.btn_stop.setVisible(running)
        self.btn_run.setVisible(not running or can_steer)
        self.btn_run.setToolTip("Correct the running task" if running else "Send")

    def set_mic_active(self, active: bool) -> None:
        self.btn_mic.setObjectName("CircleMicActive" if active else "CircleMic")
        self.btn_mic.setIcon(make_icon("mic", "#FFFFFF" if active else "#A1A1AA", 16))
        self.btn_mic.style().unpolish(self.btn_mic)
        self.btn_mic.style().polish(self.btn_mic)

    def set_state(self, state: CompanionState, detail: str = "") -> None:
        active = state not in (CompanionState.IDLE, CompanionState.DONE)
        self.dot.setVisible(active)
        self.lbl_status.setVisible(active)
        if active:
            col = STATE_COLORS.get(state, "#F97316")
            self.dot.setStyleSheet(f"color: {col}; font-size: 9px;")
            self.lbl_status.setText((detail or state.value.capitalize())[:36])

    def add_step(self, step: TaskStep) -> None:
        icons = {"done": "✓", "dry-run": "◦", "denied": "×", "cancelled": "·", "error": "!"}
        badge = icons.get(step.status, "·")
        text = f"{badge} {step.command}"
        if step.detail and step.detail != step.command:
            text += f" — {step.detail[:80]}"
        self.list_steps.setVisible(True)
        self.list_steps.addItem(text)
        self.list_steps.scrollToBottom()
        self.adjustSize()

    def show_progress(self, text: str) -> None:
        self.lbl_status.setText(text[:36])
        self.lbl_status.show()

    def add_log(self, text: str) -> None:
        self.list_steps.setVisible(True)
        self.list_steps.addItem(text)
        self.list_steps.scrollToBottom()
        self.adjustSize()

    def show_anchored(self) -> None:
        self.adjustSize()
        app = QtWidgets.QApplication.instance()
        if app and app.primaryScreen():
            geo = app.primaryScreen().availableGeometry()
            self.move(geo.right() - self.width() - 18, geo.top() + 42)
        self.show()
        self.raise_()
        self.activateWindow()
        self.txt_ask.setFocus()

    def keyPressEvent(self, event) -> None:
        if event.key() == Key_Escape:
            if self._running:
                self._on_stop()
            else:
                self.hide()
            return
        super().keyPressEvent(event)
