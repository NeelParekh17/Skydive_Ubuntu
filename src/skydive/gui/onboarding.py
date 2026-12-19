"""Friendly 4-step Onboarding Wizard for first launch on Ubuntu."""

from __future__ import annotations

from typing import Callable

from ..config import MODEL_PRESETS, Config, split_spec
from ..consent import format_disclosure, record_consent
from ..secrets import KEYLESS_VENDORS, VENDOR_KEY_ENVS, keyring_set
from ..ubuntu.env import collect_diagnostics
from .qt_compat import EchoPassword, QtWidgets
from .theme import DARK_QSS


class OnboardingWizard(QtWidgets.QDialog):
    def __init__(
        self,
        config: Config,
        *,
        on_try_demo: Callable[[], None] | None = None,
        on_open_sandbox: Callable[[], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self._on_try_demo = on_try_demo
        self._on_open_sandbox = on_open_sandbox
        self.setWindowTitle("Welcome to Skydive Ubuntu")
        self.setStyleSheet(DARK_QSS)
        self.resize(560, 440)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(14)

        self.lbl_step = QtWidgets.QLabel("Step 1 of 4")
        self.lbl_step.setObjectName("Subtitle")
        root.addWidget(self.lbl_step)

        self.stack = QtWidgets.QStackedWidget()
        root.addWidget(self.stack, 1)

        self.stack.addWidget(self._page_welcome())
        self.stack.addWidget(self._page_model())
        self.stack.addWidget(self._page_privacy())
        self.stack.addWidget(self._page_ready())

        nav = QtWidgets.QHBoxLayout()
        self.btn_back = QtWidgets.QPushButton("Back")
        self.btn_back.clicked.connect(self._prev)
        nav.addWidget(self.btn_back)
        nav.addStretch()
        self.btn_next = QtWidgets.QPushButton("Next")
        self.btn_next.setObjectName("Primary")
        self.btn_next.clicked.connect(self._next)
        nav.addWidget(self.btn_next)
        root.addLayout(nav)
        self._sync_nav()

    def _page_welcome(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setSpacing(12)
        t = QtWidgets.QLabel("Talk, it clicks — natively on Ubuntu.")
        t.setObjectName("Title")
        lay.addWidget(t)

        desc = QtWidgets.QLabel(
            "Skydive Ubuntu is an open-source, model-agnostic voice and screen agent for Ubuntu Linux (X11 & GNOME Wayland).\n\n"
            "• Works with any model: Antigravity (`agy`), ChatGPT/Codex CLI, Gemini, Claude, OpenAI, OpenRouter, DeepSeek, or local Ollama.\n"
            "• Four safe modes: Background (AT-SPI2, default), Guide (draws on screen, never clicks), Dry-run, and Drive.\n"
            "• Code-enforced SafetyGate & Privacy Shield: asks before sending, deleting, paying, closing, or running risky commands, and hides password managers automatically.\n"
            "• Emergency stop at any moment: Esc twice on X11, or Ctrl+Shift+Esc on GNOME Wayland."
        )
        desc.setWordWrap(True)
        lay.addWidget(desc)

        if self._on_open_sandbox:
            btn_sb = QtWidgets.QPushButton("Open Offline Practice Sandbox (zero key, zero risk)")
            btn_sb.setObjectName("Primary")
            btn_sb.clicked.connect(self._on_open_sandbox)
            lay.addWidget(btn_sb)
        if self._on_try_demo:
            btn_demo = QtWidgets.QPushButton("Run Offline Dry-Run Check")
            btn_demo.clicked.connect(self._on_try_demo)
            lay.addWidget(btn_demo)
        lay.addStretch()
        return w

    def _page_model(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setSpacing(10)
        t = QtWidgets.QLabel("Pick any model")
        t.setObjectName("Title")
        lay.addWidget(t)

        self.cmb_model = QtWidgets.QComboBox()
        if self.config.provider not in [p["spec"] for p in MODEL_PRESETS]:
            self.cmb_model.addItem(self.config.provider, self.config.provider)
        for p in MODEL_PRESETS:
            self.cmb_model.addItem(f"{p['label']} — {p['note']}", p["spec"])
        # What is shown must be what is used, also if the user changes nothing
        self.cmb_model.setCurrentIndex(self.cmb_model.findData(self.config.provider))
        lay.addWidget(self.cmb_model)

        self.txt_custom = QtWidgets.QLineEdit(self.config.provider)
        self.txt_custom.setPlaceholderText("Or type any vendor:model (e.g. ollama:qwen2.5vl:7b)")
        self.cmb_model.currentIndexChanged.connect(
            lambda: self.txt_custom.setText(str(self.cmb_model.currentData() or ""))
        )
        lay.addWidget(self.txt_custom)

        self.txt_key = QtWidgets.QLineEdit()
        self.txt_key.setEchoMode(EchoPassword)
        self.txt_key.setPlaceholderText("API key (optional for Ollama / Demo; stored in GNOME Keyring)")
        lay.addWidget(self.txt_key)
        lay.addStretch()
        return w

    def _page_privacy(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setSpacing(10)
        t = QtWidgets.QLabel("What leaves your Ubuntu computer")
        t.setObjectName("Title")
        lay.addWidget(t)

        self.txt_disclosure = QtWidgets.QPlainTextEdit()
        self.txt_disclosure.setReadOnly(True)
        lay.addWidget(self.txt_disclosure, 1)

        self.chk_accept = QtWidgets.QCheckBox("I understand what is shared with my chosen model provider.")
        lay.addWidget(self.chk_accept)
        return w

    def _page_ready(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setSpacing(10)
        t = QtWidgets.QLabel("Ubuntu Readiness Check")
        t.setObjectName("Title")
        lay.addWidget(t)

        d = collect_diagnostics()
        from ..ubuntu import shell_ext

        if d.session_type == "wayland":
            input_line = (
                f"Wayland Portal + GNOME Extension: "
                f"{'Ready' if shell_ext.available(recheck=True) else 'Run `skydive setup wayland` for shortcuts & windows'}"
            )
            stop_hint = "Press Ctrl+Shift+Esc at any time for an instant emergency stop."
        else:
            input_line = (
                f"Input Backend (XTest/xdotool): "
                f"{'Ready' if (d.xtest_ok or d.tools.get('xdotool')) else 'Limited'}"
            )
            stop_hint = "Press Esc twice at any time for an instant emergency stop."
        summary = (
            f"OS: {d.os_name} ({d.session_type})\n"
            f"Screen Capture: {'Ready' if (d.monitors or d.session_type == 'wayland') else 'Check display'}\n"
            f"{input_line}\n"
            f"AT-SPI2 Accessibility: {'Ready' if d.atspi_ok else 'Unavailable'} ({d.atspi_apps} apps)\n"
            f"Microphone (PipeWire): {'Ready' if d.mic_sources else 'No mic detected'}\n\n"
            f"Hold {self.config.talk_shortcut} from any app to speak, or click the top-bar tray icon to type.\n"
            f"{stop_hint}"
        )
        lbl = QtWidgets.QLabel(summary)
        lbl.setWordWrap(True)
        lay.addWidget(lbl)
        lay.addStretch()
        return w

    def _sync_nav(self) -> None:
        idx = self.stack.currentIndex()
        self.lbl_step.setText(f"Step {idx + 1} of 4")
        self.btn_back.setEnabled(idx > 0)
        self.btn_next.setText("Finish && Launch" if idx == 3 else "Next")

    def _prev(self) -> None:
        self.stack.setCurrentIndex(max(0, self.stack.currentIndex() - 1))
        self._sync_nav()

    def _next(self) -> None:
        idx = self.stack.currentIndex()
        if idx == 1:
            spec = self.txt_custom.text().strip() or "fake:demo"
            vendor, _ = split_spec(spec)
            key = self.txt_key.text().strip()
            if key and vendor in VENDOR_KEY_ENVS and not keyring_set(vendor, key):
                QtWidgets.QMessageBox.warning(
                    self,
                    "Key not saved",
                    "Could not access an unlocked GNOME Keyring. Unlock it and try again, or leave the key field "
                    "empty and put the key in ~/.config/skydive/.env.",
                )
                return
            if not key and vendor not in KEYLESS_VENDORS and not self.config.api_key(vendor):
                QtWidgets.QMessageBox.information(
                    self, "API key needed", f"{spec} needs an API key. Enter one, or pick a model that needs none."
                )
                return
            self.config.provider = spec
            svcs = self.config.hosted_services()
            if svcs:
                self.txt_disclosure.setPlainText(format_disclosure(svcs))
            else:
                self.txt_disclosure.setPlainText(
                    "Local / Offline model selected!\n\n"
                    "Nothing leaves your Ubuntu computer — screen frames and voice stay strictly local."
                )
                self.chk_accept.setChecked(True)
        elif idx == 2:
            if not self.chk_accept.isChecked():
                QtWidgets.QMessageBox.information(self, "Consent required", "Please confirm the disclosure to continue.")
                return
            svcs = self.config.hosted_services()
            if svcs:
                record_consent(svcs)
        elif idx == 3:
            self.config.onboarding_complete = True
            self.config.save()
            self.accept()
            return
        self.stack.setCurrentIndex(idx + 1)
        self._sync_nav()
