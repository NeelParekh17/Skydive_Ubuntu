"""Movable voice pill with an optional composer and activity history."""

from __future__ import annotations

from typing import Callable

from ..config import Config, config_dir
from ..types import CompanionState, Mode, TaskStep
from ..ubuntu.env import stop_shortcut
from .qt_compat import (
    Key_Escape,
    PointingHand,
    Qt,
    QtWidgets,
    QtCore,
    QtGui,
    Antialiasing,
    WA_Translucent,
    WA_TransparentMouse,
    WA_ShowWithoutActivating,
    WF_Tool,
    WF_Frameless,
    WF_StayOnTop,
)
from .theme import DARK_QSS, STATE_COLORS, make_app_icon, make_icon

POPOVER_QSS = (
    DARK_QSS
    + """
QWidget#PopoverRoot {
    background: transparent;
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
    color: #D4D4DB; font-size: 17px;
    border-radius: 13px;
    padding: 0px;
}
QPushButton#IconBtn:hover {
    background-color: #222226;
}
QPushButton#CircleMic {
    background-color: #313138;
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
    background-color: #CA394E;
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
)


class Wave(QtWidgets.QWidget):
    """The quiet waveform is also a drag handle."""

    def __init__(self):
        super().__init__()
        self.setAttribute(WA_TransparentMouse)
        self.setMinimumSize(36, 26)
        self.levels = [4, 10, 18, 8, 14, 6, 4]
        self.color = "#FF935A"

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(Antialiasing)
        pen = QtGui.QPen(QtGui.QColor(self.color), 3)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        cy = self.height() // 2
        for i, h in enumerate(self.levels):
            x = self.width() // 2 + (i - 3) * 5
            painter.drawLine(x, cy - h // 2, x, cy + h // 2)


class CommandPopover(QtWidgets.QWidget):
    """Floating voice controls. Geometry changes only on user interaction or a view change."""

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
        self.setAttribute(WA_Translucent)
        self.setMouseTracking(True)
        self._drag = None
        self._placed = False
        self._prefs = QtCore.QSettings(str(config_dir() / "companion.ini"), QtCore.QSettings.Format.IniFormat)
        self._compact = True
        self._history = False
        self.has_question = False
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
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)
        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(4)
        root.addLayout(hdr)
        self.meter = Wave()
        hdr.addWidget(self.meter, 1)

        def tool(symbol, hint, action):
            button = QtWidgets.QPushButton(symbol)
            button.setObjectName("IconBtn")
            button.setFixedSize(28, 28)
            button.setCursor(PointingHand)
            button.setToolTip(hint)
            button.clicked.connect(action)
            hdr.addWidget(button)
            return button

        self._paused = False
        self.pause = tool(
            "Ⅱ", "Pause", lambda: self._on_submit("resume" if self._paused else "pause", self._current_mode)
        )
        self.pause.hide()
        self.fold = tool("⌄", "Expand", self.toggle_compact)
        self.more = tool("⋯", "More", self._menu)
        self.close_button = tool("×", "Hide panel", self.hide)
        self.lbl_status = QtWidgets.QLabel()
        self.lbl_status.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_status.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred
        )
        self.lbl_status.setStyleSheet("color:#B5B5BF; font-size:12px; padding-left:6px")
        self.lbl_status.setAttribute(WA_TransparentMouse)
        self.lbl_status.hide()
        root.addWidget(self.lbl_status)
        self.reply = QtWidgets.QLabel()
        self.reply.setTextFormat(Qt.TextFormat.PlainText)
        self.reply.setWordWrap(True)
        self.reply.setStyleSheet("color:#F4F4F5; font-size:14px; padding:4px")
        self.reply.hide()
        self.reply_area = QtWidgets.QScrollArea()
        self.reply_area.setWidgetResizable(True)
        self.reply_area.setStyleSheet("QScrollArea {border:0; background:transparent}")
        self.reply_area.setWidget(self.reply)
        self.reply_area.setMinimumHeight(38)
        self.reply_area.hide()
        root.addWidget(self.reply_area, 1)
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
        self.txt_ask.setPlaceholderText("Ask…")
        self.txt_ask.returnPressed.connect(self._submit_clicked)
        input_row.addWidget(self.txt_ask, 1)

        self.btn_mic = QtWidgets.QPushButton()
        self.btn_mic.setObjectName("CircleMic")
        self.btn_mic.setIcon(make_icon("mic", "#A1A1AA", 16))
        self.btn_mic.setFixedSize(32, 32)
        self.btn_mic.setCursor(PointingHand)
        self.btn_mic.clicked.connect(self._on_toggle_mic)
        hdr.insertWidget(1, self.btn_mic)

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
        self.list_steps.setMinimumHeight(62)
        self.list_steps.setWordWrap(True)
        pol = getattr(Qt, "ScrollBarAlwaysOff", None) or Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        self.list_steps.setHorizontalScrollBarPolicy(pol)
        self.list_steps.setVisible(False)
        root.addWidget(self.list_steps, 1)

        self.refresh_config(config)
        self._layout_view()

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

    def fill_choice(self, value):
        self.txt_ask.setText("The " + value.lower() + " one")
        self.txt_ask.setFocus()

    def set_paused(self, paused):
        self._paused = paused
        self.pause.setText("▶" if paused else "Ⅱ")
        self.pause.setToolTip("Resume" if paused else "Pause")

    def _menu(self):
        menu = QtWidgets.QMenu(self)
        menu.addAction(
            "Hide history" if self._history and not self._compact else "History", self.toggle_history
        )
        menu.addAction("Settings", self._on_open_settings)
        menu.addAction("Reset size", self._reset_size)
        menu.popup(self.more.mapToGlobal(self.more.rect().bottomLeft()))
        menu.aboutToHide.connect(menu.deleteLater)

    def _view(self):
        if self._compact:
            return "pill"
        if self._history:
            return "history"
        return "answer" if self.reply.text() else "composer"

    def _reset_size(self):
        self._prefs.remove(self._view())
        self._layout_view()

    def _layout_view(self):
        expanded = not self._compact
        self.fold.setText("⌃" if expanded else "⌄")
        self.fold.setToolTip("Collapse" if expanded else "Expand")
        self.bar_card.setVisible(expanded)
        self.reply.setVisible(expanded and bool(self.reply.text()))
        self.reply_area.setVisible(expanded and bool(self.reply.text()))
        self.choices.setVisible(expanded and self.has_question and " or " in self.reply.text().lower())
        self.list_steps.setVisible(expanded and self._history)
        self.lbl_status.setVisible(expanded and self._running and bool(self.lbl_status.text()))
        self.layout().activate()
        view = self._view()
        sizes = {"pill": (244, 54), "composer": (354, 132), "answer": (368, 224), "history": (380, 350)}
        size = self._prefs.value(view, QtCore.QSize(*sizes[view]))
        screen = self.screen().availableGeometry()
        self.resize(size.boundedTo(screen.size()))
        if self._placed:
            self._fit_position(self._prefs.value("position", self.pos()), screen)
        self.update()

    def show_reply(self, text, question=False):
        self.has_question = question
        self.reply.setText(text)
        self.reply_area.verticalScrollBar().setValue(0)
        self.txt_ask.setPlaceholderText("Reply…" if question else "Ask…")
        if question or (self._running and text):
            self._compact = False
        self._layout_view()

    def toggle_compact(self):
        self._compact = not self._compact
        self._layout_view()
        if not self._compact:
            self.txt_ask.setFocus()

    def toggle_history(self):
        self._history = self._compact or not self._history
        self._compact = False
        self._layout_view()

    def _fit_position(self, pos, screen):
        x = max(screen.left(), min(pos.x(), screen.right() - self.width() + 1))
        y = max(screen.top(), min(pos.y(), screen.bottom() - self.height() + 1))
        self.move(x, y)

    def follow(self):
        if not self._placed:
            geo = self.screen().availableGeometry()
            pos = self._prefs.value(
                "position", QtCore.QPoint(geo.right() - self.width() - 18, geo.top() + 42)
            )
            if not any(
                screen.availableGeometry().contains(pos) for screen in QtWidgets.QApplication.screens()
            ):
                pos = geo.center()
            screen = QtWidgets.QApplication.screenAt(pos)
            self._fit_position(pos, screen.availableGeometry() if screen else geo)
            self._placed = True
        if not self.isVisible():
            self.show()

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(Antialiasing)
        painter.setPen(QtGui.QPen(QtGui.QColor("#43434B"), 1))
        painter.setBrush(QtGui.QColor("#161619"))
        radius = min(self.height() / 2 - 1, 30 if self._compact else 22)
        painter.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        painter.setPen(QtGui.QPen(QtGui.QColor("#777781"), 1.5))
        for inset in (11, 15):
            painter.drawLine(
                self.width() - inset - 5,
                self.height() - inset + 1,
                self.width() - inset + 1,
                self.height() - inset - 5,
            )

    def _edges(self, pos):
        x, y = pos.x(), pos.y()
        edge = Qt.Edge
        edges = edge.LeftEdge if x < 9 else edge.RightEdge if x >= self.width() - 9 else edge(0)
        if y < 8:
            edges |= edge.TopEdge
        if y >= self.height() - 8:
            edges |= edge.BottomEdge
        if x >= self.width() - 22 and y >= self.height() - 19:
            edges = edge.RightEdge | edge.BottomEdge
        return edges

    @staticmethod
    def _global_pos(event):
        return event.globalPosition().toPoint() if hasattr(event, "globalPosition") else event.globalPos()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        edges = self._edges(event.pos())
        self._drag = (self._global_pos(event), self.geometry(), edges)
        if QtWidgets.QApplication.platformName().startswith("wayland"):
            handle = self.windowHandle()
            started = handle.startSystemResize(edges) if edges else handle.startSystemMove()
            if started:
                self._drag = None
                return
        event.accept()

    def mouseMoveEvent(self, event):
        edge = Qt.Edge
        if not self._drag:
            edges = self._edges(event.pos())
            cursor = Qt.CursorShape
            shapes = {
                edge.LeftEdge: cursor.SizeHorCursor,
                edge.RightEdge: cursor.SizeHorCursor,
                edge.TopEdge: cursor.SizeVerCursor,
                edge.BottomEdge: cursor.SizeVerCursor,
                edge.TopEdge | edge.LeftEdge: cursor.SizeFDiagCursor,
                edge.BottomEdge | edge.RightEdge: cursor.SizeFDiagCursor,
            }
            self.setCursor(shapes.get(edges, cursor.SizeBDiagCursor if edges else cursor.OpenHandCursor))
            return
        origin, rect, edges = self._drag
        delta = self._global_pos(event) - origin
        if not edges:
            self.move(rect.topLeft() + delta)
            return
        new = QtCore.QRect(rect)
        if edges & edge.LeftEdge:
            new.setLeft(min(rect.left() + delta.x(), rect.right() - self.minimumWidth() + 1))
        if edges & edge.TopEdge:
            new.setTop(min(rect.top() + delta.y(), rect.bottom() - self.minimumHeight() + 1))
        if edges & edge.RightEdge:
            new.setWidth(max(self.minimumWidth(), rect.width() + delta.x()))
        if edges & edge.BottomEdge:
            new.setHeight(max(self.minimumHeight(), rect.height() + delta.y()))
        self.setGeometry(new)

    def mouseReleaseEvent(self, event):
        if self._drag:
            self._prefs.setValue("position", self.pos())
            self._prefs.setValue(self._view(), self.size())
            self._prefs.sync()
            self._drag = None

    def set_capture_hidden(self, hidden):
        if not self.isVisible() and not self._capture_depth:
            return False
        self._capture_depth = max(0, self._capture_depth + (1 if hidden else -1))
        if QtWidgets.QApplication.platformName().startswith("wayland"):
            # The native Wayland plugin cannot change the opacity of a top-level window.
            self.setVisible(not self._capture_depth)
        else:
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
        self.meter.levels = self.meter.levels[1:] + [max(2, min(22, int(level * 26)))]
        self.meter.update()

    def _submit_clicked(self) -> None:
        text = self.txt_ask.text().strip()
        if not text:
            return
        if not self._running:  # a correction keeps the steps shown so far
            self.list_steps.clear()
        self.list_steps.setVisible(self._history and not self._compact)
        if self._on_submit(text, self._current_mode) is not False:
            self.txt_ask.clear()

    def set_running(self, running: bool, *, can_steer: bool = True) -> None:
        self._running = running
        self.pause.setVisible(running and can_steer)
        self.set_paused(False)
        if running:
            self.list_steps.clear()
            self.has_question = False
            self.reply.clear()
            self.reply.hide()
            self.choices.hide()
        self.txt_ask.setPlaceholderText("Correct…" if running else "Ask…")
        self.btn_stop.setVisible(running)
        self.btn_run.setVisible(not running or can_steer)
        self._layout_view()

    def set_mic_active(self, active: bool) -> None:
        self.meter.levels = [4, 10, 18, 8, 14, 6, 4]
        self.meter.update()
        self.btn_mic.setObjectName("CircleMicActive" if active else "CircleMic")
        self.btn_mic.setIcon(make_icon("mic", "#FFFFFF" if active else "#A1A1AA", 16))
        self.btn_mic.style().unpolish(self.btn_mic)
        self.btn_mic.style().polish(self.btn_mic)

    def set_state(self, state: CompanionState, detail: str = "") -> None:
        self.meter.color = STATE_COLORS.get(state, "#FF935A") if self._running else "#FF935A"
        self.meter.update()
        self.show_progress(detail or state.value.capitalize())

    def add_step(self, step: TaskStep) -> None:
        icons = {"done": "✓", "dry-run": "◦", "denied": "×", "cancelled": "·", "error": "!"}
        badge = icons.get(step.status, "·")
        text = f"{badge} {step.command}"
        if step.detail and step.detail != step.command:
            text += f" — {step.detail[:80]}"
        self.add_log(text)

    def show_progress(self, text: str) -> None:
        self.lbl_status.setText(text[:56])
        self.lbl_status.setVisible(not self._compact and self._running)
        self.setToolTip(text)

    def add_log(self, text: str) -> None:
        self.list_steps.setVisible(self._history and not self._compact)
        if self.list_steps.count() >= 80:
            self.list_steps.takeItem(0)
        self.list_steps.addItem(text)
        self.list_steps.scrollToBottom()

    def show_anchored(self) -> None:
        self.follow()
        self.raise_()
        self.activateWindow()

    def keyPressEvent(self, event) -> None:
        if event.key() == Key_Escape:
            if self._running:
                self._on_stop()
            else:
                self.hide()
            return
        super().keyPressEvent(event)
