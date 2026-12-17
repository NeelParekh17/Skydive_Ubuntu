"""ChatGPT / Gemini-style native Ubuntu desktop application window for Skydive Ubuntu.

Features:
- Collapsible left sidebar with New Chat, persistent multi-thread chat history, and Ubuntu status
- Top header bar with one-click Model Selector dropdown (Gemini, Claude, GPT, Qwen, Ollama, Demo),
  live Model Browser/Ping button, and 5-mode switcher (Chat | Guide | Dry-Run | Background | Drive)
- Centered ChatGPT/Gemini-style scrollable conversation canvas with Welcome starter cards,
  live streaming Markdown assistant bubbles, and inline collapsible computer-use action steps
- Floating rounded Composer pill at the bottom (Enter to send, Shift+Enter newline,
  Screen Scope selector, Push-to-Talk Mic button, Clear Ink, Send / Emergency Stop)
"""

from __future__ import annotations

import time
from typing import Callable

from ..chat_store import ChatMessage, ChatStore, ChatThread
from ..config import MODEL_PRESETS, Config
from ..types import CompanionState, Mode, TaskStep
from ..ubuntu.apps import list_running_windows
from .model_browser import ModelBrowserDialog
from .qt_compat import (
    Key_Enter,
    Key_Escape,
    Key_Return,
    Qt,
    QtCore,
    QtWidgets,
    exec_dialog,
)
from .theme import DARK_QSS, STATE_COLORS, make_app_icon

CHAT_MODE_KEY = "chat"

APP_WINDOW_QSS = DARK_QSS + """
QWidget#ChatCanvas, QWidget#ComposerWrap {
    background-color: #0F1219;
}
QFrame#Sidebar {
    background-color: #11141C;
    border-right: 1px solid #222838;
}
QFrame#TopBar {
    background-color: #141821;
    border-bottom: 1px solid #222838;
}
QFrame#Composer {
    background-color: #1B202C;
    border: 1px solid #2F384E;
    border-radius: 18px;
}
QFrame#UserBubble {
    background-color: #262E40;
    border: 1px solid #343F57;
    border-radius: 16px;
}
QFrame#AssistantBubble {
    background-color: #161A24;
    border: 1px solid #232A3B;
    border-radius: 16px;
}
QFrame#StepsBox {
    background-color: #0F1219;
    border: 1px solid #252D40;
    border-radius: 10px;
}
QPushButton#NewChatBtn {
    background-color: #FF7A2F;
    color: #0B0E14;
    border: none;
    border-radius: 10px;
    padding: 9px 14px;
    font-weight: 700;
    text-align: left;
}
QPushButton#NewChatBtn:hover {
    background-color: #FF8E4D;
}
QPushButton#StarterCard {
    background-color: #191E2A;
    color: #E2E8F0;
    border: 1px solid #2A3245;
    border-radius: 14px;
    padding: 14px 16px;
    text-align: left;
    font-weight: 500;
}
QPushButton#StarterCard:hover {
    background-color: #212838;
    border-color: #FF7A2F;
}
QPushButton#SidebarItem {
    background-color: transparent;
    color: #CBD5E1;
    border: none;
    border-radius: 8px;
    padding: 8px 10px;
    text-align: left;
    font-weight: 500;
}
QPushButton#SidebarItem:hover {
    background-color: #1D2332;
    color: #FFFFFF;
}
QPushButton#ChipBtn {
    background-color: #222938;
    color: #CBD5E1;
    border: 1px solid #323C54;
    border-radius: 12px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#ChipBtn:hover {
    background-color: #2C354A;
    color: #FFFFFF;
}
QPushButton#ChipBtn:checked {
    background-color: #1E3A5F;
    border-color: #38BDF8;
    color: #E0F2FE;
}
QPlainTextEdit#ComposerInput {
    background-color: transparent;
    border: none;
    color: #F8FAFC;
    font-size: 14px;
    padding: 4px 2px;
}
"""


class _ComposerTextEdit(QtWidgets.QPlainTextEdit):
    """Enter submits, Shift+Enter inserts a newline — just like ChatGPT & Gemini."""

    submitted = QtCore.pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("ComposerInput")
        self.setMinimumHeight(44)
        self.setMaximumHeight(140)
        self.textChanged.connect(self._auto_resize)

    def _auto_resize(self) -> None:
        doc_h = int(self.document().size().height())
        line_h = self.fontMetrics().lineSpacing()
        target = max(44, min(140, doc_h * line_h + 16))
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
    """Markdown viewer that grows cleanly to fit its text without internal scrollbars."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setOpenExternalLinks(True)
        self.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.setStyleSheet(
            "QTextBrowser { background: transparent; border: none; padding: 0px; color: #F1F5F9; font-size: 14px; }"
        )
        pol = getattr(Qt, "ScrollBarAlwaysOff", None) or Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        self.setVerticalScrollBarPolicy(pol)
        self.setHorizontalScrollBarPolicy(pol)
        self.document().contentsChanged.connect(self._sync_height)

    def _sync_height(self) -> None:
        self.document().setTextWidth(max(240, self.viewport().width()))
        h = int(self.document().size().height()) + 22
        self.setMinimumHeight(max(32, h))
        self.setMaximumHeight(max(32, h))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_height()


class MessageBubble(QtWidgets.QWidget):
    """Single user or assistant turn card in the conversation canvas."""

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
        self.role = role
        self._raw_text = content
        self._steps: list[dict[str, str]] = list(steps or [])

        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(0, 4, 0, 4)

        if role == "user":
            outer.addStretch(1)
            card = QtWidgets.QFrame()
            card.setObjectName("UserBubble")
            card.setMaximumWidth(560)
            lay = QtWidgets.QVBoxLayout(card)
            lay.setContentsMargins(14, 10, 14, 10)
            lay.setSpacing(4)
            if had_screen or mode:
                meta = QtWidgets.QLabel(
                    " • ".join(p for p in ([mode.upper()] if mode else []) + (["Screen attached"] if had_screen else []))
                )
                meta.setStyleSheet("color: #93C5FD; font-size: 11px; font-weight: 600;")
                lay.addWidget(meta)
            lbl = QtWidgets.QLabel(content)
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(
                getattr(Qt, "TextSelectableByMouse", None) or Qt.TextInteractionFlag.TextSelectableByMouse
            )
            lbl.setStyleSheet("font-size: 14px; color: #F8FAFC;")
            lay.addWidget(lbl)
            outer.addWidget(card)
        else:
            card = QtWidgets.QFrame()
            card.setObjectName("AssistantBubble")
            lay = QtWidgets.QVBoxLayout(card)
            lay.setContentsMargins(16, 12, 16, 12)
            lay.setSpacing(8)

            # Header row: avatar + model badge + copy button
            hdr = QtWidgets.QHBoxLayout()
            badge = QtWidgets.QLabel("✦")
            badge.setStyleSheet("color: #FF7A2F; font-size: 16px; font-weight: 700;")
            hdr.addWidget(badge)

            meta_parts = [p for p in (model or "Skydive", mode.title() if mode else "") if p]
            self.lbl_meta = QtWidgets.QLabel("  •  ".join(meta_parts))
            self.lbl_meta.setStyleSheet("color: #94A3B8; font-size: 12px; font-weight: 600;")
            hdr.addWidget(self.lbl_meta)
            hdr.addStretch()

            btn_copy = QtWidgets.QPushButton("Copy")
            btn_copy.setStyleSheet(
                "QPushButton { background: transparent; color: #94A3B8; border: 1px solid #2A3244; "
                "border-radius: 6px; padding: 2px 8px; font-size: 11px; } "
                "QPushButton:hover { color: #FFFFFF; border-color: #475569; }"
            )
            btn_copy.clicked.connect(self._copy)
            hdr.addWidget(btn_copy)
            lay.addLayout(hdr)

            # Markdown body
            self.browser = _AutoHeightBrowser()
            self.set_markdown(content or "_Thinking…_")
            lay.addWidget(self.browser)

            # Inline streaming computer-use action steps card (hidden if pure chat with no steps)
            self.steps_box = QtWidgets.QFrame()
            self.steps_box.setObjectName("StepsBox")
            self.steps_lay = QtWidgets.QVBoxLayout(self.steps_box)
            self.steps_lay.setContentsMargins(10, 8, 10, 8)
            self.steps_lay.setSpacing(4)
            lbl_st_hdr = QtWidgets.QLabel("DESKTOP ACTIONS & SAFETY CHECKS")
            lbl_st_hdr.setStyleSheet("color: #94A3B8; font-size: 10px; font-weight: 700; letter-spacing: 0.5px;")
            self.steps_lay.addWidget(lbl_st_hdr)
            self.steps_box.setVisible(False)
            lay.addWidget(self.steps_box)

            for st in self._steps:
                self._append_step_label(st.get("status", "done"), st.get("command", ""), st.get("detail", ""))

            outer.addWidget(card, 1)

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
        icons = {"done": "✓", "dry-run": "◎", "denied": "✕", "cancelled": "⊘", "error": "!"}
        colors = {
            "done": "#10B981",
            "dry-run": "#38BDF8",
            "denied": "#EF4444",
            "cancelled": "#F59E0B",
            "error": "#EF4444",
        }
        ic = icons.get(status, "•")
        col = colors.get(status, "#CBD5E1")
        line = f'<span style="color:{col}; font-weight:700;">{ic}</span> <code>{command[:90]}</code>'
        if detail and detail != command:
            clean_det = detail.replace("\n", " ")[:95]
            line += f' <span style="color:#94A3B8;">— {clean_det}</span>'
        lbl = QtWidgets.QLabel(line)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("font-size: 12px;")
        self.steps_lay.addWidget(lbl)

    def finalize(self, latency_ms: float = 0.0) -> None:
        if hasattr(self, "lbl_meta") and latency_ms > 0:
            cur = self.lbl_meta.text()
            if "ms" not in cur and "s" not in cur.split("•")[-1]:
                sec = f"{latency_ms / 1000.0:.1f}s" if latency_ms >= 1000 else f"{latency_ms:.0f}ms"
                self.lbl_meta.setText(f"{cur}  •  {sec}")

    def _copy(self) -> None:
        cb = QtWidgets.QApplication.clipboard()
        if cb:
            cb.setText(self._raw_text)


class SkydiveMainWindow(QtWidgets.QMainWindow):
    """Full ChatGPT / Gemini-style desktop application window for Ubuntu."""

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

        self.store = ChatStore()
        self.threads: list[ChatThread] = self.store.load_all()
        self.current_thread = ChatThread(model=config.provider)
        self._active_bubble: MessageBubble | None = None
        self._turn_started = 0.0
        self._running = False
        self._mode_key: str = config.default_mode if config.default_mode in {
            CHAT_MODE_KEY,
            Mode.GUIDE.value,
            Mode.DRY_RUN.value,
            Mode.BACKGROUND.value,
            Mode.DRIVE.value,
        } else Mode.BACKGROUND.value
        self._attach_screen = True

        self.setWindowTitle("Skydive Ubuntu — Any-Model AI Desktop Agent")
        self.setWindowIcon(make_app_icon())
        self.setStyleSheet(APP_WINDOW_QSS)
        self.resize(1120, 740)
        self.setMinimumSize(820, 560)

        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        main_h = QtWidgets.QHBoxLayout(central)
        main_h.setContentsMargins(0, 0, 0, 0)
        main_h.setSpacing(0)

        # ---- Left Sidebar ----
        self.sidebar = self._build_sidebar()
        main_h.addWidget(self.sidebar)

        # ---- Right Main Area (TopBar + Scrollable Chat + Composer) ----
        right = QtWidgets.QWidget()
        right_v = QtWidgets.QVBoxLayout(right)
        right_v.setContentsMargins(0, 0, 0, 0)
        right_v.setSpacing(0)

        right_v.addWidget(self._build_top_bar())
        right_v.addWidget(self._build_chat_area(), 1)
        right_v.addWidget(self._build_composer_area())
        main_h.addWidget(right, 1)

        self.refresh_model_combo()
        self.refresh_running_apps()
        self._refresh_sidebar_threads()
        self.select_mode(self._mode_key)
        self._show_welcome()

    # ------------------------------------------------------------------ UI builders
    def _build_sidebar(self) -> QtWidgets.QFrame:
        sb = QtWidgets.QFrame()
        sb.setObjectName("Sidebar")
        sb.setFixedWidth(256)
        lay = QtWidgets.QVBoxLayout(sb)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(10)

        # Brand header
        brand_row = QtWidgets.QHBoxLayout()
        icon_lbl = QtWidgets.QLabel()
        icon_lbl.setPixmap(make_app_icon("#FF7A2F", 30).pixmap(30, 30))
        brand_row.addWidget(icon_lbl)
        brand_txt = QtWidgets.QLabel("Skydive")
        brand_txt.setStyleSheet("font-size: 18px; font-weight: 800; color: #FFFFFF;")
        brand_row.addWidget(brand_txt)
        ub_badge = QtWidgets.QLabel("Ubuntu")
        ub_badge.setStyleSheet(
            "background: #232A3A; color: #FF9C66; border-radius: 6px; padding: 2px 6px; font-size: 11px; font-weight: 700;"
        )
        brand_row.addWidget(ub_badge)
        brand_row.addStretch()
        lay.addLayout(brand_row)

        btn_new = QtWidgets.QPushButton("＋  New Chat")
        btn_new.setObjectName("NewChatBtn")
        btn_new.clicked.connect(self.new_chat)
        lay.addWidget(btn_new)

        lbl_hist = QtWidgets.QLabel("RECENT SESSIONS")
        lbl_hist.setStyleSheet("color: #64748B; font-size: 11px; font-weight: 700; margin-top: 6px;")
        lay.addWidget(lbl_hist)

        self.list_threads = QtWidgets.QListWidget()
        pol = getattr(Qt, "ScrollBarAlwaysOff", None) or Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        self.list_threads.setHorizontalScrollBarPolicy(pol)
        self.list_threads.setStyleSheet(
            "QListWidget { background: transparent; border: none; padding: 0; } "
            "QListWidget::item { padding: 8px 10px; border-radius: 8px; color: #CBD5E1; } "
            "QListWidget::item:hover { background: #1A202E; } "
            "QListWidget::item:selected { background: #232B3D; color: #FFFFFF; font-weight: 600; }"
        )
        self.list_threads.itemClicked.connect(self._load_selected_thread)
        lay.addWidget(self.list_threads, 1)

        btn_del_chat = QtWidgets.QPushButton("Delete Selected Chat")
        btn_del_chat.setObjectName("SidebarItem")
        btn_del_chat.setStyleSheet("QPushButton#SidebarItem { color: #94A3B8; font-size: 12px; }")
        btn_del_chat.clicked.connect(self._delete_selected_thread)
        lay.addWidget(btn_del_chat)

        sep = QtWidgets.QFrame()
        sep.setFrameShape(QtWidgets.QFrame.HLine)
        sep.setStyleSheet("color: #222838;")
        lay.addWidget(sep)

        btn_browse = QtWidgets.QPushButton("✦  Browse All Models…")
        btn_browse.setObjectName("SidebarItem")
        btn_browse.clicked.connect(self.open_model_browser)
        lay.addWidget(btn_browse)

        btn_compact = QtWidgets.QPushButton("◫  Compact Floating Bar")
        btn_compact.setObjectName("SidebarItem")
        btn_compact.clicked.connect(self._on_open_compact)
        lay.addWidget(btn_compact)

        btn_settings = QtWidgets.QPushButton("⚙  Settings && API Keys")
        btn_settings.setObjectName("SidebarItem")
        btn_settings.clicked.connect(self._on_open_settings)
        lay.addWidget(btn_settings)

        # Live status pill
        st_row = QtWidgets.QHBoxLayout()
        self.dot_status = QtWidgets.QLabel("●")
        self.dot_status.setStyleSheet("color: #10B981; font-size: 13px;")
        st_row.addWidget(self.dot_status)
        self.lbl_status = QtWidgets.QLabel("Ready • Esc ×2 stops")
        self.lbl_status.setStyleSheet("color: #94A3B8; font-size: 11px;")
        st_row.addWidget(self.lbl_status, 1)
        lay.addLayout(st_row)
        return sb

    def _build_top_bar(self) -> QtWidgets.QFrame:
        bar = QtWidgets.QFrame()
        bar.setObjectName("TopBar")
        lay = QtWidgets.QHBoxLayout(bar)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(8)

        btn_sb = QtWidgets.QPushButton("☰")
        btn_sb.setFixedWidth(36)
        btn_sb.setToolTip("Toggle sidebar")
        btn_sb.clicked.connect(lambda: self.sidebar.setVisible(not self.sidebar.isVisible()))
        lay.addWidget(btn_sb)

        # Prominent Model Selector Dropdown (just like ChatGPT / Gemini!)
        self.cmb_model = QtWidgets.QComboBox()
        self.cmb_model.setMinimumWidth(260)
        self.cmb_model.setMaximumWidth(340)
        self.cmb_model.setToolTip("Switch model instantly (Gemini, Claude, GPT, Qwen, Ollama, or any custom model)")
        self.cmb_model.currentIndexChanged.connect(self._model_combo_changed)
        lay.addWidget(self.cmb_model)

        btn_all_models = QtWidgets.QPushButton("All Models")
        btn_all_models.setToolTip("Search 200+ OpenRouter vision models, local Ollama, or enter custom vendor:model")
        btn_all_models.clicked.connect(self.open_model_browser)
        lay.addWidget(btn_all_models)

        lay.addStretch(1)

        # 5-way Mode Switcher
        self._mode_btns: dict[str, QtWidgets.QPushButton] = {}
        modes = [
            (CHAT_MODE_KEY, "Chat", "ChatGPT/Gemini-style conversation (optional live screen vision)"),
            (Mode.GUIDE.value, "Guide", "Explains in chat + draws boxes/arrows/steps on screen (never clicks)"),
            (Mode.DRY_RUN.value, "Dry-Run", "Plans desktop actions & previews on overlay — clicks nothing"),
            (Mode.BACKGROUND.value, "Background", "Operates Ubuntu apps via AT-SPI2 without moving your mouse"),
            (Mode.DRIVE.value, "Drive", "Controls real mouse & keyboard (move mouse to take over)"),
        ]
        for key, label, tip in modes:
            b = QtWidgets.QPushButton(label)
            b.setObjectName("ModeBtn")
            b.setCheckable(True)
            b.setToolTip(tip)
            b.clicked.connect(lambda _c, k=key: self.select_mode(k))
            lay.addWidget(b)
            self._mode_btns[key] = b
        self._sync_mode_buttons()
        return bar

    def _build_chat_area(self) -> QtWidgets.QScrollArea:
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.scroll.setStyleSheet("QScrollArea { background: #0F1219; }")

        container = QtWidgets.QWidget()
        container.setObjectName("ChatCanvas")
        h = QtWidgets.QHBoxLayout(container)
        h.setContentsMargins(24, 20, 24, 20)

        h.addStretch(1)
        self.chat_column = QtWidgets.QWidget()
        self.chat_column.setMaximumWidth(780)
        self.chat_column.setMinimumWidth(520)
        self.chat_lay = QtWidgets.QVBoxLayout(self.chat_column)
        self.chat_lay.setContentsMargins(0, 0, 0, 0)
        self.chat_lay.setSpacing(12)
        self.chat_lay.addStretch(1)
        h.addWidget(self.chat_column, 10)
        h.addStretch(1)

        self.scroll.setWidget(container)
        return self.scroll

    def _build_composer_area(self) -> QtWidgets.QWidget:
        wrap = QtWidgets.QWidget()
        wrap.setObjectName("ComposerWrap")
        h = QtWidgets.QHBoxLayout(wrap)
        h.setContentsMargins(24, 6, 24, 18)
        h.addStretch(1)

        composer = QtWidgets.QFrame()
        composer.setObjectName("Composer")
        composer.setMaximumWidth(780)
        composer.setMinimumWidth(520)
        v = QtWidgets.QVBoxLayout(composer)
        v.setContentsMargins(16, 10, 14, 10)
        v.setSpacing(8)

        self.txt_input = _ComposerTextEdit()
        self.txt_input.setPlaceholderText("Message Skydive… (Enter to send, Shift+Enter for newline, or hold Ctrl+Space)")
        self.txt_input.submitted.connect(self._send_clicked)
        v.addWidget(self.txt_input)

        # Composer bottom control bar
        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(8)

        self.btn_screen = QtWidgets.QPushButton("◉ Screen: On")
        self.btn_screen.setObjectName("ChipBtn")
        self.btn_screen.setCheckable(True)
        self.btn_screen.setChecked(True)
        self.btn_screen.setToolTip("Attach a live Ubuntu screenshot to Chat messages")
        self.btn_screen.clicked.connect(self._toggle_screen_attach)
        bar.addWidget(self.btn_screen)

        self.btn_fast_tree = QtWidgets.QPushButton(
            "⚡ Fast Tree" if self.config.tree_first else "◉ Vision"
        )
        self.btn_fast_tree.setObjectName("ChipBtn")
        self.btn_fast_tree.setCheckable(True)
        self.btn_fast_tree.setChecked(bool(self.config.tree_first))
        self.btn_fast_tree.setToolTip(
            "Use agent-desktop accessibility tree with NO screenshot for maximum speed (auto-falls back to Vision if needed)"
        )
        self.btn_fast_tree.clicked.connect(self._toggle_fast_tree)
        bar.addWidget(self.btn_fast_tree)

        self.cmb_scope = QtWidgets.QComboBox()
        self.cmb_scope.setMaximumWidth(200)
        self.cmb_scope.setStyleSheet("QComboBox { padding: 4px 8px; font-size: 12px; border-radius: 10px; }")
        self.cmb_scope.setToolTip("Whole Screen or Private Mode (single Ubuntu window only)")
        self.cmb_scope.currentIndexChanged.connect(self._scope_changed)
        bar.addWidget(self.cmb_scope)

        self.btn_mic = QtWidgets.QPushButton("● Talk")
        self.btn_mic.setObjectName("ChipBtn")
        self.btn_mic.setToolTip(f"Click to speak (or hold {self.config.talk_shortcut} anywhere on Ubuntu)")
        self.btn_mic.clicked.connect(self._on_toggle_mic)
        bar.addWidget(self.btn_mic)

        btn_clr = QtWidgets.QPushButton("Clear Ink")
        btn_clr.setObjectName("ChipBtn")
        btn_clr.setToolTip("Clear boxes/arrows drawn on desktop overlay")
        btn_clr.clicked.connect(self._on_clear_overlay)
        bar.addWidget(btn_clr)

        bar.addStretch(1)

        self.btn_stop = QtWidgets.QPushButton("■ Stop (Esc ×2)")
        self.btn_stop.setObjectName("Danger")
        self.btn_stop.setVisible(False)
        self.btn_stop.clicked.connect(self._on_stop)
        bar.addWidget(self.btn_stop)

        self.btn_send = QtWidgets.QPushButton("Send ↑")
        self.btn_send.setObjectName("Primary")
        self.btn_send.setMinimumWidth(84)
        self.btn_send.clicked.connect(self._send_clicked)
        bar.addWidget(self.btn_send)

        v.addLayout(bar)
        h.addWidget(composer, 10)
        h.addStretch(1)
        return wrap

    # ------------------------------------------------------------------ Welcome & Chat Canvas
    def _clear_canvas(self) -> None:
        while self.chat_lay.count() > 1:
            item = self.chat_lay.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

    def _show_welcome(self) -> None:
        self._clear_canvas()
        welcome = QtWidgets.QWidget()
        wl = QtWidgets.QVBoxLayout(welcome)
        wl.setContentsMargins(10, 40, 10, 20)
        wl.setSpacing(14)

        ico = QtWidgets.QLabel()
        ico.setPixmap(make_app_icon("#FF7A2F", 56).pixmap(56, 56))
        ico.setAlignment(Qt.AlignCenter)
        wl.addWidget(ico)

        h1 = QtWidgets.QLabel("What can I help you do on Ubuntu?")
        h1.setAlignment(Qt.AlignCenter)
        h1.setStyleSheet("font-size: 24px; font-weight: 800; color: #FFFFFF;")
        wl.addWidget(h1)

        h2 = QtWidgets.QLabel(
            f"Active model: {self.config.provider}  •  Switch models anytime from the top bar"
        )
        h2.setAlignment(Qt.AlignCenter)
        h2.setStyleSheet("font-size: 13px; color: #94A3B8;")
        wl.addWidget(h2)

        grid = QtWidgets.QGridLayout()
        grid.setSpacing(10)
        starters = [
            ("◎  Guide me on screen", "Explain what's open and box the main window", Mode.GUIDE.value),
            ("✦  Chat with live vision", "Summarize what I'm working on right now", CHAT_MODE_KEY),
            ("⚡  Safe Dry-Run preview", "Open Firefox and focus the address bar", Mode.DRY_RUN.value),
            ("◉  Background mode", "Scroll down safely without moving my mouse", Mode.BACKGROUND.value),
        ]
        for idx, (title, prompt, mkey) in enumerate(starters):
            btn = QtWidgets.QPushButton(f"{title}\n{prompt}")
            btn.setObjectName("StarterCard")
            btn.clicked.connect(lambda _c, p=prompt, mk=mkey: self._run_starter(p, mk))
            grid.addWidget(btn, idx // 2, idx % 2)
        wl.addLayout(grid)
        self.chat_lay.insertWidget(0, welcome)

    def _run_starter(self, prompt: str, mode_key: str) -> None:
        self.select_mode(mode_key)
        self.txt_input.setPlainText(prompt)
        self._send_clicked()

    def _scroll_to_bottom(self) -> None:
        QtCore.QTimer.singleShot(
            20, lambda: self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().maximum())
        )

    # ------------------------------------------------------------------ Model & Mode Controls
    def refresh_model_combo(self) -> None:
        self.cmb_model.blockSignals(True)
        self.cmb_model.clear()
        seen: set[str] = set()
        # Ensure current model is always selectable
        cur = self.config.provider
        preset_specs = [p["spec"] for p in MODEL_PRESETS]
        if cur and cur not in preset_specs:
            self.cmb_model.addItem(f"★ {cur}", cur)
            seen.add(cur)
        for p in MODEL_PRESETS:
            if p["spec"] not in seen:
                self.cmb_model.addItem(p["label"], p["spec"])
                seen.add(p["spec"])
        idx = self.cmb_model.findData(cur)
        if idx >= 0:
            self.cmb_model.setCurrentIndex(idx)
        self.cmb_model.blockSignals(False)

    def _model_combo_changed(self, _idx: int) -> None:
        spec = str(self.cmb_model.currentData() or "").strip()
        if spec and spec != self.config.provider:
            self.config.provider = spec
            self.config.save()
            self.current_thread.model = spec
            self._on_model_changed(spec)

    def open_model_browser(self) -> None:
        dlg = ModelBrowserDialog(self.config, parent=self)
        if exec_dialog(dlg):
            spec = dlg.selected_spec
            self.config.provider = spec
            self.config.save()
            self.refresh_model_combo()
            self._on_model_changed(spec)

    def select_mode(self, mode_key: str) -> None:
        if mode_key == Mode.DRIVE.value and not self.config.allow_drive_mode:
            res = QtWidgets.QMessageBox.question(
                self,
                "Enable Drive Mode?",
                "Drive mode moves your real Ubuntu mouse and types on your keyboard.\n\n"
                "Moving your mouse or pressing a key pauses it, and pressing Esc twice stops everything.\n"
                "Enable Drive mode now?",
            )
            if res != QtWidgets.QMessageBox.Yes:
                self._sync_mode_buttons()
                return
            self.config.allow_drive_mode = True
            self.config.save()
        if mode_key != CHAT_MODE_KEY:
            self.config.default_mode = mode_key
            self.config.save()
        self._mode_key = mode_key
        self._sync_mode_buttons()
        placeholders = {
            CHAT_MODE_KEY: "Ask anything (like Gemini / ChatGPT)… toggle Screen On to discuss your desktop",
            Mode.GUIDE.value: "Ask 'How do I…?' — Skydive answers & draws arrows/boxes on screen, never clicks",
            Mode.DRY_RUN.value: "Describe a desktop task to preview safely (clicks nothing)…",
            Mode.BACKGROUND.value: "Operate an app in the background via AT-SPI2 (pointer stays untouched)…",
            Mode.DRIVE.value: "Tell Skydive what to do on Ubuntu (move mouse or press Esc ×2 to stop)…",
        }
        self.txt_input.setPlaceholderText(placeholders.get(mode_key, "Message Skydive…"))
        self.btn_screen.setVisible(mode_key == CHAT_MODE_KEY)
        self.btn_fast_tree.setVisible(mode_key in (Mode.BACKGROUND.value, Mode.DRIVE.value, Mode.DRY_RUN.value))

    def _toggle_fast_tree(self) -> None:
        self.config.tree_first = self.btn_fast_tree.isChecked()
        self.config.save()
        self.btn_fast_tree.setText("⚡ Fast Tree" if self.config.tree_first else "◉ Vision")

    def _sync_mode_buttons(self) -> None:
        for k, b in self._mode_btns.items():
            b.blockSignals(True)
            b.setChecked(k == self._mode_key)
            b.blockSignals(False)

    def _toggle_screen_attach(self) -> None:
        self._attach_screen = self.btn_screen.isChecked()
        self.btn_screen.setText("◉ Screen: On" if self._attach_screen else "○ Screen: Off")

    def refresh_running_apps(self) -> None:
        self.cmb_scope.blockSignals(True)
        self.cmb_scope.clear()
        self.cmb_scope.addItem("Whole Screen", "")
        seen: set[str] = set()
        for win in list_running_windows():
            name = win.app_name.strip()
            if name and name.lower() not in seen and "skydive" not in name.lower():
                seen.add(name.lower())
                self.cmb_scope.addItem(f"Private: {name}", name)
        if self.config.private_mode and self.config.private_app:
            idx = self.cmb_scope.findData(self.config.private_app)
            if idx >= 0:
                self.cmb_scope.setCurrentIndex(idx)
        self.cmb_scope.blockSignals(False)

    def _scope_changed(self, _idx: int) -> None:
        app_name = str(self.cmb_scope.currentData() or "")
        self._on_private_app_changed(app_name)

    # ------------------------------------------------------------------ Threads & Messaging
    def _refresh_sidebar_threads(self) -> None:
        self.list_threads.blockSignals(True)
        self.list_threads.clear()
        for th in self.threads:
            it = QtWidgets.QListWidgetItem(th.title[:34])
            it.setData(256, th.id)
            self.list_threads.addItem(it)
            if th.id == self.current_thread.id:
                self.list_threads.setCurrentItem(it)
        self.list_threads.blockSignals(False)

    def new_chat(self) -> None:
        if self._running:
            self._on_stop()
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

    def _delete_selected_thread(self) -> None:
        it = self.list_threads.currentItem()
        if not it:
            return
        tid = str(it.data(256) or "")
        self.threads = self.store.delete(tid)
        if self.current_thread.id == tid:
            self.new_chat()
        else:
            self._refresh_sidebar_threads()

    def _send_clicked(self) -> None:
        if self._running:
            return
        text = self.txt_input.toPlainText().strip()
        if not text:
            return
        self.txt_input.clear()
        self.submit_user_message(text)

    def submit_user_message(self, text: str) -> None:
        if self._running or not text.strip():
            return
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

        # Create streaming assistant bubble immediately
        self._turn_started = time.perf_counter()
        self._active_bubble = MessageBubble("assistant", "_Thinking…_", model=self.config.provider, mode=self._mode_key)
        self.chat_lay.insertWidget(self.chat_lay.count() - 1, self._active_bubble)
        self._scroll_to_bottom()

        if self._mode_key == CHAT_MODE_KEY:
            self._on_submit_chat(text, self.current_thread.messages[:-1], self._attach_screen)
        else:
            self._on_submit_agent(text, Mode.parse(self._mode_key))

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
            final_text = f"**Stopped / Error:** {final_text or summary}"
        if self._active_bubble:
            self._active_bubble.set_markdown(final_text or "Done.")
            self._active_bubble.finalize(elapsed_ms)
            steps_saved = list(self._active_bubble._steps)
        else:
            steps_saved = []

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
        bubble = MessageBubble("assistant", f"**Notice:** {text}", model="Skydive", mode="system")
        self.chat_lay.insertWidget(self.chat_lay.count() - 1, bubble)
        self._scroll_to_bottom()

    def set_running(self, running: bool) -> None:
        self._running = running
        self.btn_stop.setVisible(running)
        self.btn_send.setVisible(not running)

    def set_mic_active(self, active: bool) -> None:
        self.btn_mic.setObjectName("MicActive" if active else "ChipBtn")
        self.btn_mic.setText("● Listening…" if active else "● Talk")
        self.btn_mic.style().unpolish(self.btn_mic)
        self.btn_mic.style().polish(self.btn_mic)

    def set_state(self, state: CompanionState, detail: str = "") -> None:
        col = STATE_COLORS.get(state, "#FF7A2F")
        self.dot_status.setStyleSheet(f"color: {col}; font-size: 13px;")
        self.lbl_status.setText((detail or state.value.capitalize())[:36])

    def keyPressEvent(self, event) -> None:
        if event.key() == Key_Escape and self._running:
            self._on_stop()
            return
        super().keyPressEvent(event)
