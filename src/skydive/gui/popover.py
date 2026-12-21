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
    WA_ShowWithoutActivating,
    WF_Tool,
    WF_Frameless,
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
        super().__init__(None, WF_StayOnTop | WF_Tool | WF_Frameless)
        self.setAttribute(WA_ShowWithoutActivating)
        self._compact = False
        self._history = False
        self._editing_pause = False
        self._question = False
        self._capture_depth = 0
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
        self.setFixedWidth(438)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 14)
        root.setSpacing(10)

        # Minimal header
        hdr = QtWidgets.QHBoxLayout()
        hdr.setContentsMargins(2, 0, 2, 0)
        lbl_brand = QtWidgets.QLabel("TuxDive")
        lbl_brand.setStyleSheet("font-size: 14px; font-weight: 600; color: #F4F4F5;")
        lbl_brand.setToolTip("Drag to move")
        lbl_brand.mousePressEvent = lambda _: self.windowHandle().startSystemMove()
        hdr.addWidget(lbl_brand)

        self.dot = QtWidgets.QLabel("●")
        self.dot.setStyleSheet("color: #71717A; font-size: 9px;")
        self.dot.setVisible(False)
        hdr.addWidget(self.dot)

        self.lbl_status = QtWidgets.QLabel("")
        self.lbl_status.setStyleSheet("color: #71717A; font-size: 12px;")
        self.lbl_status.setVisible(False)
        hdr.addStretch()
        self.lbl_status.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_status.setMinimumWidth(0)
        self.lbl_status.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        self.lbl_status.setStyleSheet("color:#C4C4CE; font-size:12px")
        self.meter = QtWidgets.QLabel()
        self.meter.setStyleSheet("color:#FF9659")
        self.meter.hide()
        root.addWidget(self.meter)
        self.pause = QtWidgets.QPushButton("Pause")
        self.pause.clicked.connect(lambda: self._on_submit(self.pause.text(), self._current_mode))
        self.pause.hide()
        hdr.addWidget(self.pause)
        self.fold = QtWidgets.QPushButton("−")
        self.fold.setToolTip("Collapse or expand")
        self.fold.clicked.connect(self.toggle_compact)
        self.history = QtWidgets.QPushButton("≡")
        self.history.setToolTip("Activity history")
        self.history.clicked.connect(self.toggle_history)
        for button in (self.history, self.fold):
            button.setObjectName("IconBtn")
            button.setFixedSize(26, 28)
            hdr.addWidget(button)

        btn_settings = QtWidgets.QPushButton()
        btn_settings.setObjectName("IconBtn")
        btn_settings.setIcon(make_icon("sliders", "#A1A1AA", 16))
        btn_settings.setFixedSize(28, 28)
        btn_settings.setToolTip("Settings")
        btn_settings.setCursor(PointingHand)
        btn_settings.clicked.connect(self._on_open_settings)
        hdr.addWidget(btn_settings)
        close = QtWidgets.QPushButton("×")
        close.setObjectName("IconBtn")
        close.setFixedSize(26, 28)
        close.setToolTip("Hide panel (task continues)")
        close.clicked.connect(self.hide)
        hdr.addWidget(close)
        root.addLayout(hdr)
        root.addWidget(self.lbl_status)
        self.reply = QtWidgets.QLabel()
        self.reply.setTextFormat(Qt.TextFormat.PlainText)
        self.reply.setWordWrap(True)
        self.reply.setStyleSheet("color:#F4F4F5; font-size:14px; padding:4px")
        self.reply.hide()
        root.addWidget(self.reply)
        self.choices = QtWidgets.QWidget()
        options = QtWidgets.QHBoxLayout(self.choices)
        options.setContentsMargins(0, 0, 0, 0)
        for value in ("First", "Second"):
            choice = QtWidgets.QPushButton(value)
            choice.clicked.connect(lambda _, v=value: self.fill_choice(v))
            options.addWidget(choice)
        self.choices.hide()
        root.addWidget(self.choices)

        # Single clean input pill
        bar_card = QtWidgets.QFrame()
        bar_card.setObjectName("BarCard")
        input_row = QtWidgets.QHBoxLayout(bar_card)
        input_row.setContentsMargins(14, 8, 8, 8)
        input_row.setSpacing(6)

        self.txt_ask = QtWidgets.QLineEdit()
        self.txt_ask.setObjectName("BarInput")
        self.txt_ask.setPlaceholderText("Ask TuxDive…")
        self.txt_ask.textEdited.connect(self._editing)
        self.txt_ask.returnPressed.connect(self._submit_clicked)
        input_row.addWidget(self.txt_ask, 1)

        self.btn_mic = QtWidgets.QPushButton()
        self.btn_mic.setObjectName("CircleMic")
        self.btn_mic.setIcon(make_icon("mic", "#A1A1AA", 16))
        self.btn_mic.setFixedSize(32, 32)
        self.btn_mic.setCursor(PointingHand)
        self.btn_mic.clicked.connect(self._on_toggle_mic)
        hdr.insertWidget(3, self.btn_mic)

        self.btn_stop = QtWidgets.QPushButton()
        self.btn_stop.setObjectName("CircleStop")
        self.btn_stop.setIcon(make_icon("stop", "#FFFFFF", 13))
        self.btn_stop.setFixedSize(32, 32)
        self.btn_stop.setToolTip(f"Stop ({stop_shortcut()})")
        self.btn_stop.setCursor(PointingHand)
        self.btn_stop.setVisible(False)
        self.btn_stop.clicked.connect(self._on_stop)
        hdr.insertWidget(3, self.btn_stop)

        self.btn_run = QtWidgets.QPushButton()
        self.btn_run.setObjectName("CircleSend")
        self.btn_run.setIcon(make_icon("arrow_up", "#09090B", 15))
        self.btn_run.setFixedSize(32, 32)
        self.btn_run.setToolTip("Send")
        self.btn_run.setCursor(PointingHand)
        self.btn_run.clicked.connect(self._submit_clicked)
        input_row.addWidget(self.btn_run)

        self.bar_card = bar_card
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

    def _editing(self, text):
        if self._running and text and self.pause.text() == "Pause" and not self.pause.isHidden():
            self._editing_pause = True
            self._on_submit("pause", self._current_mode)

    def fill_choice(self, value):
        self.txt_ask.setText("The " + value.lower() + " one")
        self.txt_ask.setFocus()

    def show_reply(self, text, question=False):
        self._question = question
        self.reply.setText(text[-420:])
        self.reply.setVisible(bool(text))
        self.choices.setVisible(question and " or " in text.lower())
        self.txt_ask.setPlaceholderText("Your answer…" if question else "Ask TuxDive…")
        self._compact = False
        self.fold.setText("−")
        self.bar_card.show()
        self.list_steps.setVisible(self._history)
        self.adjustSize()

    def toggle_compact(self):
        self._compact = not self._compact
        self.fold.setText("+" if self._compact else "−")
        self.bar_card.setVisible(not self._compact)
        self.reply.setVisible(not self._compact and bool(self.reply.text()))
        self.choices.setVisible(not self._compact and " or " in self.reply.text().lower() and self._question)
        self.list_steps.setVisible(not self._compact and self._history)
        self.adjustSize()

    def toggle_history(self):
        if self._compact:
            self.toggle_compact()
        self._history = not self._history
        self.list_steps.setVisible(self._history)
        self.adjustSize()

    def follow(self):
        """Show without taking keyboard focus away from the application being driven."""
        if not self.isVisible():
            self.adjustSize()
            geo = self.screen().availableGeometry()
            self.move(geo.right() - self.width() - 18, geo.top() + 42)
            self.show()

    def set_capture_hidden(self, hidden):
        if not self.isVisible() and not self._capture_depth:
            return False
        self._capture_depth = max(0, self._capture_depth + (1 if hidden else -1))
        self.setWindowOpacity(0.0 if self._capture_depth else 1.0)
        return True

    def avoid(self, x, y):
        if self.isVisible() and self.frameGeometry().adjusted(-14, -14, 14, 14).contains(x, y):
            geo = self.screen().availableGeometry()
            left = geo.left() + 14 if x > geo.center().x() else geo.right() - self.width() - 14
            top = geo.top() + 14 if y > geo.center().y() else geo.bottom() - self.height() - 14
            self.move(left, top)
            return True
        return False

    def set_level(self, level):
        bars = "▁▂▃▄▅▆▇█"
        self.meter.setText((self.meter.text() + bars[max(0, min(7, int(level * 8)))])[-7:])

    def _submit_clicked(self) -> None:
        text = self.txt_ask.text().strip()
        if not text:
            return
        if not self._running:  # a correction keeps the steps shown so far
            self.list_steps.clear()
        self.list_steps.setVisible(self._history and not self._compact)
        self.adjustSize()
        if self._on_submit(text, self._current_mode) is not False:
            self.txt_ask.clear()
            if self._editing_pause and self.pause.text() == "Resume" and text.lower().strip(" .!?") not in {"pause", "wait", "hold on", "pause task"}:
                self._on_submit("resume", self._current_mode)
            self._editing_pause = False

    def set_running(self, running: bool, *, can_steer: bool = True) -> None:
        self._editing_pause = False
        self._running = running
        self.pause.setVisible(running and can_steer)
        self.pause.setText("Pause")
        if running:
            self.list_steps.clear()
            self.reply.clear()
            self.reply.hide()
            self.choices.hide()
        self.txt_ask.setPlaceholderText("Interrupt or ask for status…" if running else "Ask TuxDive…")
        self.btn_stop.setVisible(running)
        self.btn_run.setVisible(not running or can_steer)
        self.btn_run.setToolTip("Correct the running task" if running else "Send")

    def set_mic_active(self, active: bool) -> None:
        self.meter.setVisible(active)
        self.meter.setText("▁▁▁▁▁▁▁" if active else "")
        self.btn_mic.setObjectName("CircleMicActive" if active else "CircleMic")
        self.btn_mic.setIcon(make_icon("mic", "#FFFFFF" if active else "#A1A1AA", 16))
        self.btn_mic.style().unpolish(self.btn_mic)
        self.btn_mic.style().polish(self.btn_mic)

    def set_state(self, state: CompanionState, detail: str = "") -> None:
        active = state not in (CompanionState.IDLE, CompanionState.DONE)
        self.dot.setVisible(active)
        self.lbl_status.setVisible(active or bool(detail))
        self.lbl_status.setText((detail or state.value.capitalize())[:56])
        self.lbl_status.setToolTip(detail)
        if active:
            col = STATE_COLORS.get(state, "#F97316")
            self.dot.setStyleSheet(f"color: {col}; font-size: 9px;")

    def add_step(self, step: TaskStep) -> None:
        icons = {"done": "✓", "dry-run": "◦", "denied": "×", "cancelled": "·", "error": "!"}
        badge = icons.get(step.status, "·")
        text = f"{badge} {step.command}"
        if step.detail and step.detail != step.command:
            text += f" — {step.detail[:80]}"
        self.list_steps.setVisible(self._history and not self._compact)
        if self.list_steps.count() >= 80:
            self.list_steps.takeItem(0)
        self.list_steps.addItem(text)
        self.list_steps.scrollToBottom()
        self.adjustSize()

    def show_progress(self, text: str) -> None:
        self.lbl_status.setText(text[:36])
        self.lbl_status.show()

    def add_log(self, text: str) -> None:
        self.list_steps.setVisible(self._history and not self._compact)
        if self.list_steps.count() >= 80:
            self.list_steps.takeItem(0)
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
        if self._compact:
            self.toggle_compact()
        self.txt_ask.setFocus()

    def keyPressEvent(self, event) -> None:
        if event.key() == Key_Escape:
            if self._running:
                self._on_stop()
            else:
                self.hide()
            return
        super().keyPressEvent(event)
