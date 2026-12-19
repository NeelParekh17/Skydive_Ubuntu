"""Minimal, serene native Ubuntu desktop window for Skydive Ubuntu.

Designed for calm focus:
- Collapsible history sidebar (hidden by default)
- Borderless top header with only Sidebar toggle, New Chat, and Settings
- Centered distraction-free conversation canvas
- Single floating rounded composer with Mic and Send/Stop controls
"""

from __future__ import annotations

import time
from typing import Callable

from ..chat_store import ChatMessage, ChatStore, ChatThread
from ..config import Config
from ..types import CompanionState, Mode, TaskStep
from ..audio.handsfree import is_stop
from ..ubuntu.env import stop_shortcut
from .model_browser import ModelBrowserDialog
from .qt_compat import (
    AlignCenter,
    Key_Enter,
    Key_Escape,
    Key_Return,
    PointingHand,
    Qt,
    QtCore,
    QtWidgets,
    exec_dialog,
)
from .theme import DARK_QSS, STATE_COLORS, make_app_icon, make_icon

CHAT_MODE_KEY = "chat"

APP_WINDOW_QSS = DARK_QSS + """
QWidget#MainRoot, QWidget#ChatCanvas, QWidget#ComposerWrap, QWidget#ChatColumn, QWidget#WelcomeBox, QWidget#MsgRow {
    background-color: #111113;
}
QScrollArea#ChatScroll {
    background-color: #111113;
    border: none;
}
QFrame#Sidebar {
    background-color: #0C0C0E;
    border-right: 1px solid #1E1E22;
}
QFrame#TopBar {
    background-color: #111113;
    border: none;
}
QFrame#Composer {
    background-color: #18181B;
    border: 1px solid #27272A;
    border-radius: 22px;
}
QFrame#UserBubble {
    background-color: #232327;
    border: none;
    border-radius: 18px;
}
QFrame#AssistantWrap {
    background-color: transparent;
    border: none;
}
QFrame#StepsBox {
    background-color: transparent;
    border: none;
    border-left: 2px solid #27272A;
}
QPushButton#SidebarNewBtn {
    background-color: #18181B;
    color: #F4F4F5;
    border: 1px solid #27272A;
    border-radius: 10px;
    padding: 8px 12px;
    font-weight: 500;
    text-align: left;
}
QPushButton#SidebarNewBtn:hover {
    background-color: #222226;
    border-color: #3F3F46;
}
QPushButton#IconBtn {
    background-color: transparent;
    border: none;
    border-radius: 9px;
    padding: 0px;
}
QPushButton#IconBtn:hover {
    background-color: #1E1E22;
}
QPushButton#IconBtn:pressed {
    background-color: #27272A;
}
QPushButton#CircleMic {
    background-color: transparent;
    border: none;
    border-radius: 17px;
    padding: 0px;
}
QPushButton#CircleMic:hover {
    background-color: #27272A;
}
QPushButton#CircleMicActive {
    background-color: #0284C7;
    border: none;
    border-radius: 17px;
    padding: 0px;
}
QPushButton#CircleSend {
    background-color: #F4F4F5;
    border: none;
    border-radius: 17px;
    padding: 0px;
}
QPushButton#CircleSend:hover {
    background-color: #FFFFFF;
}
QPushButton#CircleStop {
    background-color: #EF4444;
    border: none;
    border-radius: 17px;
    padding: 0px;
}
QPushButton#CircleStop:hover {
    background-color: #F87171;
}
QPlainTextEdit#ComposerInput {
    background-color: transparent;
    border: none;
    color: #F4F4F5;
    font-size: 14px;
    padding: 4px 2px;
}
QListWidget#ThreadList {
    background-color: transparent;
    border: none;
    padding: 0px;
    outline: none;
}
QListWidget#ThreadList::item {
    padding: 8px 10px;
    border-radius: 8px;
    color: #A1A1AA;
    margin-bottom: 2px;
}
QListWidget#ThreadList::item:hover {
    background-color: #18181B;
    color: #F4F4F5;
}
QListWidget#ThreadList::item:selected {
    background-color: #1E1E22;
    color: #FAFAFA;
    font-weight: 500;
}
"""


class _ComposerTextEdit(QtWidgets.QPlainTextEdit):
    """Enter submits, Shift+Enter inserts a newline."""

    submitted = QtCore.pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("ComposerInput")
        self.setFixedHeight(40)
        self.textChanged.connect(self._auto_resize)

    def _auto_resize(self) -> None:
        doc_h = max(1, int(self.document().size().height()))
        line_h = self.fontMetrics().lineSpacing()
        target = max(40, min(136, doc_h * line_h + 14))
        self.setFixedHeight(target)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Key_Return, Key_Enter):
            mods = event.modifiers()
            shift_mod = getattr(Qt, "ShiftModifier", None) or Qt.KeyboardModifier.ShiftModifier
            if not (mods & shift_mod):
                self.submitted.emit()
                return
        super().keyPressEvent(event)


class _AutoHeightBrowser(QtWidgets.QTextBrowser):
    """Borderless markdown viewer that grows cleanly to fit its content."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setOpenExternalLinks(True)
        no_frame = getattr(QtWidgets.QFrame, "NoFrame", None) or QtWidgets.QFrame.Shape.NoFrame
        self.setFrameShape(no_frame)
        self.setStyleSheet(
            "QTextBrowser { background: transparent; border: none; padding: 0px; color: #E4E4E7; font-size: 14px; }"
        )
        pol = getattr(Qt, "ScrollBarAlwaysOff", None) or Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        self.setVerticalScrollBarPolicy(pol)
        self.setHorizontalScrollBarPolicy(pol)
        self.document().contentsChanged.connect(self._sync_height)

    def _sync_height(self) -> None:
        self.document().setTextWidth(max(240, self.viewport().width()))
        h = int(self.document().size().height()) + 16
        self.setMinimumHeight(max(26, h))
        self.setMaximumHeight(max(26, h))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_height()


class MessageBubble(QtWidgets.QWidget):
    """Minimal user pill or borderless assistant reply."""

    def __init__(
        self,
        role: str,
        content: str = "",
        *,
        model: str = "",
        mode: str = "",
        had_screen: bool = False,
        steps: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("MsgRow")
        self.role = role
        self._raw_text = content
        self._steps: list[dict[str, str]] = list(steps or [])

        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(0, 6, 0, 6)

        if role == "user":
            outer.addStretch(1)
            card = QtWidgets.QFrame()
            card.setObjectName("UserBubble")
            card.setMaximumWidth(520)
            lay = QtWidgets.QVBoxLayout(card)
            lay.setContentsMargins(16, 10, 16, 10)
            lbl = QtWidgets.QLabel(content)
            lbl.setWordWrap(len(content) > 48 or "\n" in content)
            lbl.setTextInteractionFlags(
                getattr(Qt, "TextSelectableByMouse", None) or Qt.TextInteractionFlag.TextSelectableByMouse
            )
            lbl.setStyleSheet("font-size: 14px; color: #FAFAFA; background: transparent;")
            lay.addWidget(lbl)
            outer.addWidget(card)
        else:
            wrap = QtWidgets.QFrame()
            wrap.setObjectName("AssistantWrap")
            lay = QtWidgets.QVBoxLayout(wrap)
            lay.setContentsMargins(2, 4, 2, 4)
            lay.setSpacing(6)

            self.browser = _AutoHeightBrowser()
            self.set_markdown(content or "_Thinking…_")
            lay.addWidget(self.browser)

            # Subtle inline action steps (hidden unless the agent ran desktop actions)
            self.steps_box = QtWidgets.QFrame()
            self.steps_box.setObjectName("StepsBox")
            self.steps_lay = QtWidgets.QVBoxLayout(self.steps_box)
            self.steps_lay.setContentsMargins(12, 2, 0, 2)
            self.steps_lay.setSpacing(3)
            self.steps_box.setVisible(False)
            lay.addWidget(self.steps_box)

            for st in self._steps:
                self._append_step_label(st.get("status", "done"), st.get("command", ""), st.get("detail", ""))

            # Quiet footer copy button
            ftr = QtWidgets.QHBoxLayout()
            ftr.setContentsMargins(0, 2, 0, 0)
            self.btn_copy = QtWidgets.QPushButton()
            self.btn_copy.setObjectName("IconBtn")
            self.btn_copy.setIcon(make_icon("copy", "#52525B", 14))
            self.btn_copy.setFixedSize(26, 26)
            self.btn_copy.setToolTip("Copy")
            self.btn_copy.setCursor(PointingHand)
            self.btn_copy.clicked.connect(self._copy)
            ftr.addWidget(self.btn_copy)
            ftr.addStretch(1)
            lay.addLayout(ftr)

            outer.addWidget(wrap, 1)

    def set_markdown(self, text: str) -> None:
        self._raw_text = text
        if hasattr(self, "browser"):
            if hasattr(self.browser, "setMarkdown"):
                self.browser.setMarkdown(text)
            else:
                self.browser.setPlainText(text)
            self.browser._sync_height()

    def append_token(self, chunk: str) -> None:
        if self._raw_text == "_Thinking…_":
            self._raw_text = ""
        self._raw_text += chunk
        self.set_markdown(self._raw_text)

    def add_step(self, step: TaskStep) -> None:
        self._steps.append({"status": step.status, "command": step.command, "detail": step.detail})
        self._append_step_label(step.status, step.command, step.detail)

    def _append_step_label(self, status: str, command: str, detail: str) -> None:
        if not hasattr(self, "steps_box"):
            return
        self.steps_box.setVisible(True)
        icons = {"done": "✓", "dry-run": "◦", "denied": "×", "cancelled": "·", "error": "!"}
        colors = {
            "done": "#10B981",
            "dry-run": "#38BDF8",
            "denied": "#EF4444",
            "cancelled": "#F59E0B",
            "error": "#EF4444",
        }
        ic = icons.get(status, "·")
        col = colors.get(status, "#71717A")
        line = f'<span style="color:{col};">{ic}</span> <span style="color:#A1A1AA;">{command[:80]}</span>'
        if detail and detail != command:
            clean_det = detail.replace("\n", " ")[:80]
            line += f' <span style="color:#52525B;">— {clean_det}</span>'
        lbl = QtWidgets.QLabel(line)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("font-size: 12px; background: transparent;")
        self.steps_lay.addWidget(lbl)

    def finalize(self, _latency_ms: float = 0.0) -> None:
        pass

    def _copy(self) -> None:
        cb = QtWidgets.QApplication.clipboard()
        if cb:
            cb.setText(self._raw_text)
            self.btn_copy.setIcon(make_icon("copy", "#10B981", 14))
            QtCore.QTimer.singleShot(1200, lambda: self.btn_copy.setIcon(make_icon("copy", "#52525B", 14)))


class SkydiveMainWindow(QtWidgets.QMainWindow):
    """Minimal, distraction-free desktop window for Skydive Ubuntu."""

    def __init__(
        self,
        config: Config,
        *,
        on_submit_chat: Callable[[str, list[ChatMessage], bool], None],
        on_submit_agent: Callable[[str, Mode], None],
        on_stop: Callable[[], None],
        on_toggle_mic: Callable[[], None],
        on_model_changed: Callable[[str], None],
        on_private_app_changed: Callable[[str], None],
        on_open_settings: Callable[[], None],
        on_open_compact: Callable[[], None],
        on_clear_overlay: Callable[[], None],
        on_close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.config = config
        self._on_submit_chat = on_submit_chat
        self._on_submit_agent = on_submit_agent
        self._on_stop = on_stop
        self._on_toggle_mic = on_toggle_mic
        self._on_model_changed = on_model_changed
        self._on_private_app_changed = on_private_app_changed
        self._on_open_settings = on_open_settings
        self._on_open_compact = on_open_compact
        self._on_clear_overlay = on_clear_overlay
        self._on_close = on_close

        self.store = ChatStore()
        self.threads: list[ChatThread] = self.store.load_all()
        self.current_thread = ChatThread(model=config.provider)
        self._active_bubble: MessageBubble | None = None
        self._turn_started = 0.0
        self._running = False
        self._attach_screen = True
        self.mic_idle_text = ""
        self._mode_key: str = self._valid_mode(config.default_mode)

        self.setWindowTitle("Skydive")
        self.setWindowIcon(make_app_icon())
        self.setStyleSheet(APP_WINDOW_QSS)
        self.resize(900, 640)
        self.setMinimumSize(620, 460)

        central = QtWidgets.QWidget()
        central.setObjectName("MainRoot")
        self.setCentralWidget(central)
        main_h = QtWidgets.QHBoxLayout(central)
        main_h.setContentsMargins(0, 0, 0, 0)
        main_h.setSpacing(0)

        # Collapsible history sidebar — hidden by default for a serene canvas
        self.sidebar = self._build_sidebar()
        self.sidebar.setVisible(False)
        main_h.addWidget(self.sidebar)

        # Right main workspace
        right = QtWidgets.QWidget()
        right.setObjectName("MainRoot")
        right_v = QtWidgets.QVBoxLayout(right)
        right_v.setContentsMargins(0, 0, 0, 0)
        right_v.setSpacing(0)

        right_v.addWidget(self._build_top_bar())
        right_v.addWidget(self._build_update_bar())
        right_v.addWidget(self._build_chat_area(), 1)
        right_v.addWidget(self._build_composer_area())
        main_h.addWidget(right, 1)

        self._refresh_sidebar_threads()
        self.sync_config()
        self._show_welcome()

    @staticmethod
    def _valid_mode(mode_key: str) -> str:
        allowed = {
            CHAT_MODE_KEY,
            Mode.GUIDE.value,
            Mode.DRY_RUN.value,
            Mode.BACKGROUND.value,
            Mode.DRIVE.value,
        }
        return mode_key if mode_key in allowed else Mode.BACKGROUND.value

    # ------------------------------------------------------------------ UI builders
    def _build_sidebar(self) -> QtWidgets.QFrame:
        sb = QtWidgets.QFrame()
        sb.setObjectName("Sidebar")
        sb.setFixedWidth(232)
        lay = QtWidgets.QVBoxLayout(sb)
        lay.setContentsMargins(12, 14, 12, 14)
        lay.setSpacing(10)

        btn_new = QtWidgets.QPushButton("  New chat")
        btn_new.setObjectName("SidebarNewBtn")
        btn_new.setIcon(make_icon("plus", "#E4E4E7", 15))
        btn_new.setCursor(PointingHand)
        btn_new.clicked.connect(self.new_chat)
        lay.addWidget(btn_new)

        self.list_threads = QtWidgets.QListWidget()
        self.list_threads.setObjectName("ThreadList")
        pol = getattr(Qt, "ScrollBarAlwaysOff", None) or Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        self.list_threads.setHorizontalScrollBarPolicy(pol)
        ctx_pol = getattr(Qt, "CustomContextMenu", None) or Qt.ContextMenuPolicy.CustomContextMenu
        self.list_threads.setContextMenuPolicy(ctx_pol)
        self.list_threads.customContextMenuRequested.connect(self._thread_context_menu)
        self.list_threads.itemClicked.connect(self._load_selected_thread)
        lay.addWidget(self.list_threads, 1)
        return sb

    def _build_top_bar(self) -> QtWidgets.QFrame:
        bar = QtWidgets.QFrame()
        bar.setObjectName("TopBar")
        bar.setFixedHeight(52)
        lay = QtWidgets.QHBoxLayout(bar)
        lay.setContentsMargins(14, 10, 14, 6)
        lay.setSpacing(6)

        btn_sb = QtWidgets.QPushButton()
        btn_sb.setObjectName("IconBtn")
        btn_sb.setIcon(make_icon("sidebar", "#A1A1AA", 18))
        btn_sb.setFixedSize(34, 34)
        btn_sb.setToolTip("History")
        btn_sb.setCursor(PointingHand)
        btn_sb.clicked.connect(lambda: self.sidebar.setVisible(not self.sidebar.isVisible()))
        lay.addWidget(btn_sb)

        btn_new = QtWidgets.QPushButton()
        btn_new.setObjectName("IconBtn")
        btn_new.setIcon(make_icon("plus", "#A1A1AA", 17))
        btn_new.setFixedSize(34, 34)
        btn_new.setToolTip("New chat")
        btn_new.setCursor(PointingHand)
        btn_new.clicked.connect(self.new_chat)
        lay.addWidget(btn_new)

        lay.addStretch(1)

        btn_settings = QtWidgets.QPushButton()
        btn_settings.setObjectName("IconBtn")
        btn_settings.setIcon(make_icon("sliders", "#A1A1AA", 18))
        btn_settings.setFixedSize(34, 34)
        btn_settings.setToolTip("Settings")
        btn_settings.setCursor(PointingHand)
        btn_settings.clicked.connect(self._on_open_settings)
        lay.addWidget(btn_settings)

        return bar

    def _build_update_bar(self) -> QtWidgets.QFrame:
        """One line above the chat, only there when a new version can be installed."""
        self.update_bar = QtWidgets.QFrame()
        self.update_bar.setObjectName("UpdateBar")
        self.update_bar.setStyleSheet("QFrame#UpdateBar { background-color: #18181B; border-bottom: 1px solid #27272A; }")
        lay = QtWidgets.QHBoxLayout(self.update_bar)
        lay.setContentsMargins(16, 8, 16, 8)
        lay.setSpacing(8)
        self.lbl_update = QtWidgets.QLabel()
        self.lbl_update.setWordWrap(True)
        self.btn_update_notes = QtWidgets.QPushButton("What's new")
        self.btn_update_later = QtWidgets.QPushButton("Later")
        self.btn_update = QtWidgets.QPushButton("Update now")
        for btn in (self.btn_update_notes, self.btn_update_later):
            btn.setObjectName("GhostBtn")
        self.btn_update.setObjectName("Primary")
        lay.addWidget(self.lbl_update, 1)
        for btn in (self.btn_update_notes, self.btn_update_later, self.btn_update):
            lay.addWidget(btn)
        self.update_bar.setVisible(False)
        return self.update_bar

    def show_update(self, text: str, *, busy: bool = False) -> None:
        self.lbl_update.setText(text)
        for btn in (self.btn_update_notes, self.btn_update_later, self.btn_update):
            btn.setVisible(not busy)
        self.update_bar.setVisible(True)

    def _build_chat_area(self) -> QtWidgets.QScrollArea:
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setObjectName("ChatScroll")
        self.scroll.setWidgetResizable(True)
        no_frame = getattr(QtWidgets.QFrame, "NoFrame", None) or QtWidgets.QFrame.Shape.NoFrame
        self.scroll.setFrameShape(no_frame)

        container = QtWidgets.QWidget()
        container.setObjectName("ChatCanvas")
        h = QtWidgets.QHBoxLayout(container)
        h.setContentsMargins(24, 12, 24, 12)

        h.addStretch(1)
        self.chat_column = QtWidgets.QWidget()
        self.chat_column.setObjectName("ChatColumn")
        self.chat_column.setMaximumWidth(680)
        self.chat_column.setMinimumWidth(420)
        self.chat_lay = QtWidgets.QVBoxLayout(self.chat_column)
        self.chat_lay.setContentsMargins(0, 0, 0, 0)
        self.chat_lay.setSpacing(10)
        self.chat_lay.addStretch(1)
        h.addWidget(self.chat_column, 10)
        h.addStretch(1)

        self.scroll.setWidget(container)
        return self.scroll

    def _build_composer_area(self) -> QtWidgets.QWidget:
        wrap = QtWidgets.QWidget()
        wrap.setObjectName("ComposerWrap")
        outer_v = QtWidgets.QVBoxLayout(wrap)
        outer_v.setContentsMargins(24, 4, 24, 16)
        outer_v.setSpacing(8)

        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)

        composer = QtWidgets.QFrame()
        composer.setObjectName("Composer")
        composer.setMaximumWidth(680)
        composer.setMinimumWidth(420)
        v = QtWidgets.QVBoxLayout(composer)
        v.setContentsMargins(16, 10, 12, 10)
        v.setSpacing(6)

        self.txt_input = _ComposerTextEdit()
        self.txt_input.setPlaceholderText("Ask anything…")
        self.txt_input.submitted.connect(self._send_clicked)
        v.addWidget(self.txt_input)

        # Minimal action row: live status on left (only when active), Mic + Send/Stop on right
        bar = QtWidgets.QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(6)

        self.dot_status = QtWidgets.QLabel("●")
        self.dot_status.setStyleSheet("color: #71717A; font-size: 9px; background: transparent;")
        self.dot_status.setVisible(False)
        bar.addWidget(self.dot_status)

        self.lbl_status = QtWidgets.QLabel("")
        self.lbl_status.setStyleSheet("color: #71717A; font-size: 12px; background: transparent;")
        self.lbl_status.setVisible(False)
        bar.addWidget(self.lbl_status)

        bar.addStretch(1)

        self.btn_mic = QtWidgets.QPushButton()
        self.btn_mic.setObjectName("CircleMic")
        self.btn_mic.setIcon(make_icon("mic", "#A1A1AA", 17))
        self.btn_mic.setFixedSize(34, 34)
        self.btn_mic.setCursor(PointingHand)
        self.btn_mic.clicked.connect(self._on_toggle_mic)
        bar.addWidget(self.btn_mic)

        self.btn_stop = QtWidgets.QPushButton()
        self.btn_stop.setObjectName("CircleStop")
        self.btn_stop.setIcon(make_icon("stop", "#FFFFFF", 14))
        self.btn_stop.setFixedSize(34, 34)
        self.btn_stop.setToolTip(f"Stop ({stop_shortcut()})")
        self.btn_stop.setCursor(PointingHand)
        self.btn_stop.setVisible(False)
        self.btn_stop.clicked.connect(self._on_stop)
        bar.addWidget(self.btn_stop)

        self.btn_send = QtWidgets.QPushButton()
        self.btn_send.setObjectName("CircleSend")
        self.btn_send.setIcon(make_icon("arrow_up", "#09090B", 16))
        self.btn_send.setFixedSize(34, 34)
        self.btn_send.setToolTip("Send")
        self.btn_send.setCursor(PointingHand)
        self.btn_send.clicked.connect(self._send_clicked)
        bar.addWidget(self.btn_send)

        v.addLayout(bar)
        row.addWidget(composer, 10)
        row.addStretch(1)
        outer_v.addLayout(row)

        # Ultra-quiet single-line hint beneath the composer
        self.lbl_hint = QtWidgets.QLabel("")
        self.lbl_hint.setAlignment(AlignCenter)
        self.lbl_hint.setStyleSheet("color: #52525B; font-size: 11px; background: transparent;")
        outer_v.addWidget(self.lbl_hint)

        return wrap

    # ------------------------------------------------------------------ Welcome & Chat Canvas
    def _clear_canvas(self) -> None:
        while self.chat_lay.count() > 1:
            item = self.chat_lay.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _show_welcome(self) -> None:
        self._clear_canvas()
        welcome = QtWidgets.QWidget()
        welcome.setObjectName("WelcomeBox")
        wl = QtWidgets.QVBoxLayout(welcome)
        wl.setContentsMargins(0, 140, 0, 20)
        wl.setSpacing(14)

        ico = QtWidgets.QLabel()
        ico.setPixmap(make_app_icon("#F97316", 42).pixmap(42, 42))
        ico.setAlignment(AlignCenter)
        ico.setStyleSheet("background: transparent;")
        wl.addWidget(ico)

        h1 = QtWidgets.QLabel("How can I help?")
        h1.setAlignment(AlignCenter)
        h1.setStyleSheet("font-size: 26px; font-weight: 500; color: #F4F4F5; background: transparent;")
        wl.addWidget(h1)

        self.chat_lay.insertWidget(0, welcome)

    def _scroll_to_bottom(self) -> None:
        QtCore.QTimer.singleShot(
            20, lambda: self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().maximum())
        )

    # ------------------------------------------------------------------ Config & Model Sync
    def sync_config(self) -> None:
        """Refresh subtle hints and active mode from config."""
        self._mode_key = self._valid_mode(self.config.default_mode)
        self.current_thread.model = self.config.provider
        self._update_hint()

    def _update_hint(self) -> None:
        shortcut = self.config.talk_shortcut.replace("+", " + ").title()
        if self.config.hands_free:
            self.lbl_hint.setText(f'Say "Hey Skydive"  ·  {stop_shortcut()} to stop')
            self.btn_mic.setToolTip('Voice (or say "Hey Skydive")')
        else:
            self.lbl_hint.setText(f"Hold {shortcut} to speak  ·  {stop_shortcut()} to stop")
            self.btn_mic.setToolTip(f"Speak (or hold {shortcut})")

    def refresh_model_combo(self) -> None:
        self.sync_config()

    def refresh_running_apps(self) -> None:
        pass

    def open_model_browser(self) -> None:
        dlg = ModelBrowserDialog(self.config, parent=self)
        if exec_dialog(dlg):
            spec = dlg.selected_spec
            self.config.provider = spec
            self.config.save()
            self.sync_config()
            self._on_model_changed(spec)

    def select_mode(self, mode_key: str) -> None:
        self._mode_key = self._valid_mode(mode_key)
        if self._mode_key != CHAT_MODE_KEY:
            self.config.default_mode = self._mode_key
            self.config.save()

    # ------------------------------------------------------------------ Threads & Messaging
    def _refresh_sidebar_threads(self) -> None:
        self.list_threads.blockSignals(True)
        self.list_threads.clear()
        for th in self.threads:
            it = QtWidgets.QListWidgetItem(th.title[:32])
            it.setData(256, th.id)
            self.list_threads.addItem(it)
            if th.id == self.current_thread.id:
                self.list_threads.setCurrentItem(it)
        self.list_threads.blockSignals(False)

    def _thread_context_menu(self, pos) -> None:
        item = self.list_threads.itemAt(pos)
        if not item:
            return
        menu = QtWidgets.QMenu(self)
        act_del = menu.addAction("Delete")
        chosen = menu.exec_(self.list_threads.mapToGlobal(pos)) if hasattr(menu, "exec_") else menu.exec(
            self.list_threads.mapToGlobal(pos)
        )
        if chosen == act_del:
            tid = str(item.data(256) or "")
            self.threads = self.store.delete(tid)
            if self.current_thread.id == tid:
                self.new_chat()
            else:
                self._refresh_sidebar_threads()

    def new_chat(self) -> None:
        if self._running:
            self._on_stop()
        self._on_clear_overlay()
        self.current_thread = ChatThread(model=self.config.provider)
        self._active_bubble = None
        self._show_welcome()
        self._refresh_sidebar_threads()
        self.txt_input.setFocus()

    def _load_selected_thread(self, item: QtWidgets.QListWidgetItem) -> None:
        tid = str(item.data(256) or "")
        found = next((t for t in self.threads if t.id == tid), None)
        if not found:
            return
        self.current_thread = found
        self._active_bubble = None
        self._clear_canvas()
        if not found.messages:
            self._show_welcome()
            return
        for m in found.messages:
            bubble = MessageBubble(
                m.role,
                m.content,
                model=m.model,
                mode=m.mode,
                had_screen=m.had_screen,
                steps=m.steps,
            )
            bubble.finalize(m.latency_ms)
            self.chat_lay.insertWidget(self.chat_lay.count() - 1, bubble)
        self._scroll_to_bottom()

    def _send_clicked(self) -> None:
        text = self.txt_input.toPlainText().strip()
        if text and self.submit_user_message(text):
            self.txt_input.clear()

    def _steer(self, text: str) -> bool:
        """A message during a running task corrects that task."""
        mode = Mode.GUIDE if self._mode_key == CHAT_MODE_KEY else Mode.parse(self._mode_key)
        if self._on_submit_agent(text, mode) is False:
            return False
        if not self.current_thread.messages:
            self._clear_canvas()
            self.current_thread.title = text[:42] + ("…" if len(text) > 42 else "")
        self.current_thread.messages.append(
            ChatMessage(role="user", content=text, model=self.config.provider, mode=self._mode_key, had_screen=True)
        )
        # Above the answer that is still being written; a task started by voice or in the compact bar has none here
        at = self.chat_lay.count() - 1 if self._active_bubble is None else self.chat_lay.indexOf(self._active_bubble)
        self.chat_lay.insertWidget(
            at, MessageBubble("user", text, mode=self._mode_key, had_screen=True)
        )
        self._scroll_to_bottom()
        return True

    def submit_user_message(self, text: str) -> bool:
        """False when the message could not be used now, so the caller can keep the text."""
        if not text.strip():
            return False
        if is_stop(text):
            self._on_stop()
            return True
        if self._running:
            return self._steer(text)
        if not self.current_thread.messages:
            self._clear_canvas()
            self.current_thread.title = text[:42] + ("…" if len(text) > 42 else "")
            self.current_thread.model = self.config.provider

        had_screen = self._attach_screen if self._mode_key == CHAT_MODE_KEY else True
        user_msg = ChatMessage(
            role="user",
            content=text,
            model=self.config.provider,
            mode=self._mode_key,
            had_screen=had_screen,
        )
        self.current_thread.messages.append(user_msg)
        u_bubble = MessageBubble("user", text, mode=self._mode_key, had_screen=had_screen)
        self.chat_lay.insertWidget(self.chat_lay.count() - 1, u_bubble)

        self._turn_started = time.perf_counter()
        self._active_bubble = MessageBubble("assistant", "_Thinking…_", model=self.config.provider, mode=self._mode_key)
        self.chat_lay.insertWidget(self.chat_lay.count() - 1, self._active_bubble)
        self._scroll_to_bottom()

        if self._mode_key == CHAT_MODE_KEY:
            return self._on_submit_chat(text, self.current_thread.messages[:-1], self._attach_screen) is not False
        return self._on_submit_agent(text, Mode.parse(self._mode_key)) is not False

    # ------------------------------------------------------------------ Live streaming updates
    def on_token(self, chunk: str) -> None:
        if self._active_bubble:
            self._active_bubble.append_token(chunk)
            self._scroll_to_bottom()

    def on_answer(self, text: str) -> None:
        if self._active_bubble and text.strip():
            self._active_bubble.set_markdown(text)
            self._scroll_to_bottom()

    def on_step(self, step: TaskStep) -> None:
        if self._active_bubble:
            self._active_bubble.add_step(step)
            self._scroll_to_bottom()

    def on_finished(self, ok: bool, summary: str, answer_text: str = "") -> None:
        self.set_running(False)
        elapsed_ms = (time.perf_counter() - self._turn_started) * 1000.0 if self._turn_started else 0.0
        final_text = answer_text.strip() or (
            self._active_bubble._raw_text
            if (self._active_bubble and self._active_bubble._raw_text != "_Thinking…_")
            else summary
        )
        if not ok and not final_text.startswith("Error"):
            final_text = f"**Stopped:** {final_text or summary}"
        if self._active_bubble:
            self._active_bubble.set_markdown(final_text or "Done.")
            self._active_bubble.finalize(elapsed_ms)
            steps_saved = list(self._active_bubble._steps)
        else:
            steps_saved = []
            if self.current_thread.messages:  # this conversation is on screen: show what it now also stores
                self.chat_lay.insertWidget(
                    self.chat_lay.count() - 1,
                    MessageBubble("assistant", final_text or "Done.", model=self.config.provider, mode=self._mode_key),
                )

        self.current_thread.messages.append(
            ChatMessage(
                role="assistant",
                content=final_text or "Done.",
                model=self.config.provider,
                mode=self._mode_key,
                steps=steps_saved,
                latency_ms=elapsed_ms,
            )
        )
        self.threads = self.store.upsert(self.current_thread)
        self._refresh_sidebar_threads()
        self._active_bubble = None
        self._scroll_to_bottom()

    def show_system_notice(self, text: str) -> None:
        if not self.current_thread.messages:
            self._clear_canvas()
        bubble = MessageBubble("assistant", text, model="Skydive", mode="system")
        self.chat_lay.insertWidget(self.chat_lay.count() - 1, bubble)
        self._scroll_to_bottom()

    def set_running(self, running: bool, *, can_steer: bool = True) -> None:
        self._running = running
        self.btn_stop.setVisible(running)
        self.btn_send.setVisible(not running or can_steer)
        self.btn_send.setToolTip("Correct the running task" if running else "Send")

    def set_mic_active(self, active: bool) -> None:
        self.btn_mic.setObjectName("CircleMicActive" if active else "CircleMic")
        self.btn_mic.setIcon(make_icon("mic", "#FFFFFF" if active else "#A1A1AA", 17))
        self.btn_mic.style().unpolish(self.btn_mic)
        self.btn_mic.style().polish(self.btn_mic)
        self._update_hint()

    def set_state(self, state: CompanionState, detail: str = "") -> None:
        active = state not in (CompanionState.IDLE, CompanionState.DONE)
        self.dot_status.setVisible(active)
        self.lbl_status.setVisible(active)
        if active:
            col = STATE_COLORS.get(state, "#F97316")
            self.dot_status.setStyleSheet(f"color: {col}; font-size: 9px; background: transparent;")
            self.lbl_status.setText((detail or state.value.capitalize())[:46])

    def keyPressEvent(self, event) -> None:
        if event.key() == Key_Escape and self._running:
            self._on_stop()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        event.accept()
        if self._on_close is not None:
            self._on_close()
