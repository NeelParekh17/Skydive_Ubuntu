"""Main floating Command Popover window anchored to the Ubuntu desktop top-right / tray."""

from __future__ import annotations

from typing import Callable

from ..config import Config
from ..types import CompanionState, Mode, TaskStep
from ..ubuntu.apps import list_running_windows
from .qt_compat import (
    Key_Escape,
    QtWidgets,
    WF_StayOnTop,
)
from .theme import DARK_QSS, STATE_COLORS, make_app_icon


class CommandPopover(QtWidgets.QWidget):
    """Floating control center: Ask box, Push-to-Talk, Mode switcher, Target App, and Live Steps."""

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

        self.setWindowTitle("Skydive Ubuntu")
        self.setWindowIcon(make_app_icon())
        self.setStyleSheet(DARK_QSS)
        self.setFixedWidth(430)
        self.setMinimumHeight(480)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        # ---- Top header ----
        hdr = QtWidgets.QHBoxLayout()
        title_box = QtWidgets.QVBoxLayout()
        title_box.setSpacing(2)
        lbl_brand = QtWidgets.QLabel("Skydive Ubuntu")
        lbl_brand.setObjectName("Title")
        self.lbl_meta = QtWidgets.QLabel("")
        self.lbl_meta.setObjectName("Subtitle")
        title_box.addWidget(lbl_brand)
        title_box.addWidget(self.lbl_meta)
        hdr.addLayout(title_box)
        hdr.addStretch()

        btn_guide_wiz = QtWidgets.QPushButton("Setup")
        btn_guide_wiz.setToolTip("Open onboarding wizard")
        btn_guide_wiz.clicked.connect(self._on_open_onboarding)
        hdr.addWidget(btn_guide_wiz)

        btn_settings = QtWidgets.QPushButton("Settings")
        btn_settings.setToolTip("Models, API Keys, Voice & Privacy")
        btn_settings.clicked.connect(self._on_open_settings)
        hdr.addWidget(btn_settings)
        root.addLayout(hdr)

        # ---- Ask input card ----
        ask_card = QtWidgets.QFrame()
        ask_card.setObjectName("Card")
        ask_lay = QtWidgets.QVBoxLayout(ask_card)
        ask_lay.setContentsMargins(12, 12, 12, 12)
        ask_lay.setSpacing(8)

        input_row = QtWidgets.QHBoxLayout()
        self.txt_ask = QtWidgets.QLineEdit()
        self.txt_ask.setPlaceholderText(f"Ask Skydive… or hold {config.talk_shortcut}")
        self.txt_ask.returnPressed.connect(self._submit_clicked)
        input_row.addWidget(self.txt_ask, 1)

        self.btn_mic = QtWidgets.QPushButton("Mic")
        self.btn_mic.setToolTip(f"Click to talk (or hold {config.talk_shortcut} from any app)")
        self.btn_mic.clicked.connect(self._on_toggle_mic)
        input_row.addWidget(self.btn_mic)

        self.btn_run = QtWidgets.QPushButton("Run")
        self.btn_run.setObjectName("Primary")
        self.btn_run.clicked.connect(self._submit_clicked)
        input_row.addWidget(self.btn_run)
        ask_lay.addLayout(input_row)

        # Mode switcher
        mode_row = QtWidgets.QHBoxLayout()
        mode_row.setSpacing(6)
        self._mode_buttons: dict[Mode, QtWidgets.QPushButton] = {}
        mode_tips = {
            Mode.DRY_RUN: "Plans and previews on overlay — clicks nothing",
            Mode.BACKGROUND: "Acts via AT-SPI2 without moving your mouse pointer",
            Mode.DRIVE: "Controls real Ubuntu mouse & keyboard (move mouse to take over)",
            Mode.GUIDE: "Answers & draws arrows/boxes on screen — never clicks",
        }
        for m in (Mode.DRY_RUN, Mode.BACKGROUND, Mode.DRIVE, Mode.GUIDE):
            b = QtWidgets.QPushButton(m.value.replace("-", " ").title())
            b.setObjectName("ModeBtn")
            b.setCheckable(True)
            b.setToolTip(mode_tips[m])
            b.clicked.connect(lambda _chk, mode=m: self._select_mode(mode))
            mode_row.addWidget(b)
            self._mode_buttons[m] = b
        ask_lay.addLayout(mode_row)

        # Target / Private app row
        app_row = QtWidgets.QHBoxLayout()
        lbl_scope = QtWidgets.QLabel("Scope:")
        lbl_scope.setObjectName("Subtitle")
        app_row.addWidget(lbl_scope)
        self.cmb_app = QtWidgets.QComboBox()
        self.cmb_app.setToolTip("Limit capture & AT-SPI to one Ubuntu app (Private Mode) or Whole Screen")
        self.cmb_app.currentIndexChanged.connect(self._app_selection_changed)
        app_row.addWidget(self.cmb_app, 1)
        btn_refresh = QtWidgets.QPushButton("↻")
        btn_refresh.setFixedWidth(34)
        btn_refresh.setToolTip("Refresh running Ubuntu apps")
        btn_refresh.clicked.connect(self.refresh_running_apps)
        app_row.addWidget(btn_refresh)
        ask_lay.addLayout(app_row)

        root.addWidget(ask_card)

        # ---- Status bar + Stop button ----
        status_pill = QtWidgets.QFrame()
        status_pill.setObjectName("Pill")
        st_lay = QtWidgets.QHBoxLayout(status_pill)
        st_lay.setContentsMargins(10, 8, 10, 8)
        self.dot = QtWidgets.QLabel("●")
        self.dot.setStyleSheet("color: #FF7A2F; font-size: 14px;")
        st_lay.addWidget(self.dot)
        self.lbl_status = QtWidgets.QLabel("Ready — Esc twice stops everything")
        self.lbl_status.setObjectName("Subtitle")
        st_lay.addWidget(self.lbl_status, 1)
        self.btn_stop = QtWidgets.QPushButton("Stop (Esc ×2)")
        self.btn_stop.setObjectName("Danger")
        self.btn_stop.setVisible(False)
        self.btn_stop.clicked.connect(self._on_stop)
        st_lay.addWidget(self.btn_stop)
        root.addWidget(status_pill)

        # ---- Live step timeline ----
        lbl_steps = QtWidgets.QLabel("ACTIVITY & STREAMING STEPS")
        lbl_steps.setObjectName("Section")
        root.addWidget(lbl_steps)

        self.list_steps = QtWidgets.QListWidget()
        self.list_steps.setMinimumHeight(180)
        self.list_steps.setWordWrap(True)
        if hasattr(self.list_steps, "setHorizontalScrollBarPolicy"):
            from .qt_compat import Qt

            pol = getattr(Qt, "ScrollBarAlwaysOff", None) or Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            self.list_steps.setHorizontalScrollBarPolicy(pol)
        root.addWidget(self.list_steps, 1)

        # Quick demo chips
        chip_row = QtWidgets.QHBoxLayout()
        for label, prompt in (
            ("Scroll down", "scroll down"),
            ("Guide me", "Show me what is on my screen"),
            ("Clear ink", "clear"),
        ):
            cb = QtWidgets.QPushButton(label)
            cb.setStyleSheet("font-size: 11px; padding: 4px 8px;")
            cb.clicked.connect(lambda _c, p=prompt: self._run_quick(p))
            chip_row.addWidget(cb)
        chip_row.addStretch()
        root.addLayout(chip_row)

        self.refresh_config(config)
        self.refresh_running_apps()
        self._update_mode_buttons()

    def refresh_config(self, config: Config) -> None:
        self.config = config
        scope = f"Private: {config.private_app}" if (config.private_mode and config.private_app) else "Whole screen"
        self.lbl_meta.setText(f"{config.provider}  •  {scope}")
        self.txt_ask.setPlaceholderText(f"Ask Skydive… or hold {config.talk_shortcut}")

    def refresh_running_apps(self) -> None:
        self.cmb_app.blockSignals(True)
        self.cmb_app.clear()
        self.cmb_app.addItem("Whole Screen (All Windows)", "")
        seen: set[str] = set()
        for win in list_running_windows():
            name = win.app_name.strip()
            if name and name.lower() not in seen and "skydive" not in name.lower():
                seen.add(name.lower())
                self.cmb_app.addItem(f"Private: {name}", name)
        if self.config.private_mode and self.config.private_app:
            idx = self.cmb_app.findData(self.config.private_app)
            if idx >= 0:
                self.cmb_app.setCurrentIndex(idx)
        self.cmb_app.blockSignals(False)

    def _app_selection_changed(self, _idx: int) -> None:
        app_name = str(self.cmb_app.currentData() or "")
        self._on_private_app_changed(app_name)

    def _select_mode(self, mode: Mode) -> None:
        if mode == Mode.DRIVE and not self.config.allow_drive_mode:
            res = QtWidgets.QMessageBox.question(
                self,
                "Enable Drive Mode?",
                "Drive mode moves your real Ubuntu mouse and types on your keyboard.\n\n"
                "Moving your mouse or pressing a key pauses it, and pressing Esc twice stops everything.\n"
                "Enable Drive mode now?",
            )
            if res != QtWidgets.QMessageBox.Yes:
                self._update_mode_buttons()
                return
            self.config.allow_drive_mode = True
            self.config.save()
        self._current_mode = mode
        self._update_mode_buttons()
        self._on_mode_changed(mode)

    def set_mode(self, mode: Mode) -> None:
        self._current_mode = mode
        self._update_mode_buttons()

    def _update_mode_buttons(self) -> None:
        for m, b in self._mode_buttons.items():
            b.blockSignals(True)
            b.setChecked(m == self._current_mode)
            b.blockSignals(False)

    def _run_quick(self, prompt: str) -> None:
        self.txt_ask.setText(prompt)
        self._submit_clicked()

    def _submit_clicked(self) -> None:
        text = self.txt_ask.text().strip()
        if not text:
            return
        self.txt_ask.clear()
        self.list_steps.clear()
        self.add_log(f"Task ({self._current_mode.value}): {text}")
        self._on_submit(text, self._current_mode)

    def set_running(self, running: bool) -> None:
        self._running = running
        self.btn_stop.setVisible(running)
        self.btn_run.setEnabled(not running)

    def set_mic_active(self, active: bool) -> None:
        self.btn_mic.setObjectName("MicActive" if active else "")
        self.btn_mic.setText("Listening…" if active else "Mic")
        self.btn_mic.style().unpolish(self.btn_mic)
        self.btn_mic.style().polish(self.btn_mic)

    def set_state(self, state: CompanionState, detail: str = "") -> None:
        col = STATE_COLORS.get(state, "#FF7A2F")
        self.dot.setStyleSheet(f"color: {col}; font-size: 14px;")
        self.lbl_status.setText(detail or state.value.capitalize())

    def add_step(self, step: TaskStep) -> None:
        icons = {
            "done": "✓",
            "dry-run": "◎",
            "denied": "✕",
            "cancelled": "⊘",
            "error": "!",
            "running": "▶",
            "pending": "•",
        }
        badge = icons.get(step.status, "•")
        text = f"{badge} {step.command}"
        if step.detail and step.detail != step.command:
            text += f"\n   {step.detail[:110]}"
        self.list_steps.addItem(text)
        self.list_steps.scrollToBottom()

    def add_log(self, text: str) -> None:
        self.list_steps.addItem(text)
        self.list_steps.scrollToBottom()

    def show_anchored(self) -> None:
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
