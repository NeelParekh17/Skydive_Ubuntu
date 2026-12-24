"""Clean, minimal Settings dialog for TuxDive."""

from __future__ import annotations

from ..audio.stt import speech_model
from ..audio.tts import DEFAULT_KOKORO_VOICE, KOKORO_VOICE_PRESETS, LocalSpeaker
from ..config import MODEL_PRESETS, Config, split_spec
from ..secrets import SUDO_KEY, key_vendor, keyring_delete, keyring_get, keyring_set, list_available_keys
from ..ubuntu.shell import sudo_password_works
from ..ubuntu.apps import is_own_name, list_running_windows
from ..ubuntu.env import collect_diagnostics
from .model_browser import ModelBrowserDialog
from .qt_compat import EchoPassword, QtCore, QtWidgets, exec_dialog
from .theme import DARK_QSS

_MODE_CHOICES = [
    ("drive", "Drive — controls mouse & keyboard"),
    ("background", "Background — acts without moving mouse"),
    ("guide", "Guide — draws on screen, never clicks"),
    ("dry-run", "Dry-Run — previews actions only"),
    ("chat", "Chat — conversation only"),
]


class SettingsDialog(QtWidgets.QDialog):
    """Minimal two-tab settings dialog: General essentials & Advanced options."""

    voice_error = QtCore.pyqtSignal(str)  # sent from the speech thread

    def __init__(self, config: Config, parent=None) -> None:
        super().__init__(parent)
        self.voice_error.connect(lambda msg: QtWidgets.QMessageBox.warning(self, "Voice", msg))
        self.config = config
        self._preview_speaker: LocalSpeaker | None = None
        self.setWindowTitle("Settings")
        self.setStyleSheet(DARK_QSS)
        self.resize(520, 480)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 18)
        root.setSpacing(14)

        tabs = QtWidgets.QTabWidget()
        tabs.addTab(self._build_general_tab(), "General")
        tabs.addTab(self._build_advanced_tab(), "Advanced")
        root.addWidget(tabs, 1)

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch()
        btn_cancel = QtWidgets.QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        btns.addWidget(btn_cancel)
        btn_save = QtWidgets.QPushButton("Save")
        btn_save.setObjectName("Primary")
        btn_save.clicked.connect(self._save)
        btns.addWidget(btn_save)
        root.addLayout(btns)

    def _build_general_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(2, 6, 2, 0)
        lay.setSpacing(14)

        form = QtWidgets.QFormLayout()
        form.setSpacing(10)

        # Model row
        mrow = QtWidgets.QHBoxLayout()
        mrow.setSpacing(6)
        self.cmb_model = QtWidgets.QComboBox()
        self._populate_models()
        mrow.addWidget(self.cmb_model, 1)
        btn_browse = QtWidgets.QPushButton("Browse…")
        btn_browse.clicked.connect(self._browse_models)
        mrow.addWidget(btn_browse)
        form.addRow("Model", mrow)

        # Mode row
        self.cmb_mode = QtWidgets.QComboBox()
        for key, label in _MODE_CHOICES:
            self.cmb_mode.addItem(label, key)
        midx = self.cmb_mode.findData(self.config.default_mode)
        if midx >= 0:
            self.cmb_mode.setCurrentIndex(midx)
        form.addRow("Mode", self.cmb_mode)

        lay.addLayout(form)

        # Compact API Key row
        key_card = QtWidgets.QFrame()
        key_card.setObjectName("Card")
        klay = QtWidgets.QVBoxLayout(key_card)
        klay.setContentsMargins(12, 10, 12, 10)
        klay.setSpacing(8)

        krow = QtWidgets.QHBoxLayout()
        krow.setSpacing(6)
        self.cmb_key_vendor = QtWidgets.QComboBox()
        for v in ("gemini", "openai", "anthropic", "openrouter", "deepseek", "groq"):
            self.cmb_key_vendor.addItem(v, v)
        krow.addWidget(self.cmb_key_vendor)

        self.txt_api_key = QtWidgets.QLineEdit()
        self.txt_api_key.setEchoMode(EchoPassword)
        self.txt_api_key.setPlaceholderText("API key (stored in keyring)")
        krow.addWidget(self.txt_api_key, 1)

        btn_store = QtWidgets.QPushButton("Save")
        btn_store.clicked.connect(self._store_key)
        krow.addWidget(btn_store)

        btn_del = QtWidgets.QPushButton("Clear")
        btn_del.clicked.connect(self._delete_key)
        krow.addWidget(btn_del)
        klay.addLayout(krow)

        self.lbl_keys_summary = QtWidgets.QLabel("")
        self.lbl_keys_summary.setObjectName("Subtitle")
        self.lbl_keys_summary.setWordWrap(True)
        klay.addWidget(self.lbl_keys_summary)
        self._refresh_keys_summary()
        lay.addWidget(key_card)

        # Simple voice & safety toggles
        self.chk_hands_free = QtWidgets.QCheckBox('Hands-free listening ("Hey TuxDive")')
        self.chk_hands_free.setChecked(bool(self.config.hands_free))
        lay.addWidget(self.chk_hands_free)

        self.chk_speak = QtWidgets.QCheckBox("Speak replies aloud")
        self.chk_speak.setChecked(bool(self.config.speak_replies))
        lay.addWidget(self.chk_speak)

        vrow = QtWidgets.QHBoxLayout()
        vrow.setSpacing(6)
        lbl_v = QtWidgets.QLabel("Voice")
        lbl_v.setObjectName("Subtitle")
        vrow.addWidget(lbl_v)
        self.cmb_tts_voice = QtWidgets.QComboBox()
        self.cmb_tts_voice.setEditable(True)
        for vspec, vlabel in KOKORO_VOICE_PRESETS:
            self.cmb_tts_voice.addItem(f"{vlabel}  ({vspec})", vspec)
        cur_voice = (self.config.tts_voice or DEFAULT_KOKORO_VOICE).strip()
        idx_v = self.cmb_tts_voice.findData(cur_voice)
        if idx_v >= 0:
            self.cmb_tts_voice.setCurrentIndex(idx_v)
        else:
            self.cmb_tts_voice.setEditText(cur_voice)
        self.cmb_tts_voice.setToolTip(
            "Kokoro ONNX voice or blend (e.g. af_heart or af_heart:0.75+hf_alpha:0.25)"
        )
        vrow.addWidget(self.cmb_tts_voice, 1)
        btn_test_voice = QtWidgets.QPushButton("Test")
        btn_test_voice.clicked.connect(self._test_voice)
        vrow.addWidget(btn_test_voice)
        lay.addLayout(vrow)

        self.chk_confirm = QtWidgets.QCheckBox("Ask before risky actions")
        self.chk_confirm.setChecked(bool(self.config.confirmations))
        self.chk_confirm.setToolTip("Dangerous commands such as sudo and rm -rf always ask, even when this is off.")
        lay.addWidget(self.chk_confirm)

        srow = QtWidgets.QHBoxLayout()
        srow.addWidget(QtWidgets.QLabel("sudo password:"))
        self.txt_sudo = QtWidgets.QLineEdit()
        self.txt_sudo.setEchoMode(EchoPassword)
        self.txt_sudo.setToolTip("Kept in GNOME Keyring and given only to sudo, after you say yes to a command.")
        srow.addWidget(self.txt_sudo, 1)
        btn_sudo_save = QtWidgets.QPushButton("Save")
        btn_sudo_save.clicked.connect(self._store_sudo)
        srow.addWidget(btn_sudo_save)
        btn_sudo_del = QtWidgets.QPushButton("Forget")
        btn_sudo_del.clicked.connect(self._forget_sudo)
        srow.addWidget(btn_sudo_del)
        lay.addLayout(srow)
        self._refresh_sudo()

        lay.addStretch(1)
        return w

    def _build_advanced_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(2, 6, 2, 0)
        lay.setSpacing(12)

        form = QtWidgets.QFormLayout()
        form.setSpacing(10)

        self.txt_provider = QtWidgets.QLineEdit(self.config.provider)
        self.txt_provider.setPlaceholderText("vendor:model")
        form.addRow("Model Spec", self.txt_provider)

        self.cmb_scope = QtWidgets.QComboBox()
        self.cmb_scope.addItem("Whole Screen", "")
        seen: set[str] = set()
        for win in list_running_windows():
            name = win.app_name.strip()
            if name and name.lower() not in seen and not is_own_name(name):
                seen.add(name.lower())
                self.cmb_scope.addItem(f"Only {name}", name)
        if self.config.private_mode and self.config.private_app:
            idx = self.cmb_scope.findData(self.config.private_app)
            if idx < 0:
                self.cmb_scope.addItem(f"Only {self.config.private_app}", self.config.private_app)
                idx = self.cmb_scope.count() - 1
            self.cmb_scope.setCurrentIndex(idx)
        form.addRow("Screen Scope", self.cmb_scope)

        self.txt_shortcut = QtWidgets.QLineEdit(self.config.talk_shortcut)
        self.txt_shortcut.setPlaceholderText("ctrl+space")
        form.addRow("Voice Shortcut", self.txt_shortcut)

        self.txt_stt = QtWidgets.QLineEdit(self.config.stt)
        self.txt_stt.setPlaceholderText("local:base")
        form.addRow("Speech Model", self.txt_stt)

        self.language = QtWidgets.QComboBox()
        self.language.setEditable(True)
        self.language.setInsertPolicy(QtWidgets.QComboBox.InsertPolicy.NoInsert)
        self.language.addItem("Auto-detect each recording", "auto")
        for code, name in (
            ("en", "English"), ("hi", "Hindi"), ("bn", "Bengali"), ("ta", "Tamil"),
            ("te", "Telugu"), ("mr", "Marathi"), ("gu", "Gujarati"), ("pa", "Punjabi"),
            ("ur", "Urdu"), ("es", "Spanish"), ("fr", "French"), ("de", "German"),
            ("it", "Italian"), ("pt", "Portuguese"), ("ar", "Arabic"), ("zh", "Chinese"),
            ("ja", "Japanese"), ("ko", "Korean"), ("ru", "Russian"),
        ):
            self.language.addItem(f"{name} ({code})", code)
        current = self.config.stt_language.strip().lower()
        if not current:
            current = "en" if self.config.stt.endswith(".en") else "auto"
        index = self.language.findData(current)
        if index < 0:
            self.language.setEditText(current)
        else:
            self.language.setCurrentIndex(index)
        self.language.setToolTip(
            "Choose a language or type its code. Auto switches English-only local Whisper "
            "models to the multilingual version, which may require a download."
        )
        form.addRow("Speech language", self.language)

        self.spn_follow = QtWidgets.QSpinBox()
        self.spn_follow.setRange(0, 120)
        self.spn_follow.setSuffix(" s")
        self.spn_follow.setSpecialValueText("Off")
        self.spn_follow.setValue(int(self.config.follow_up_seconds))
        form.addRow("Follow-up Window", self.spn_follow)

        self.cmb_tts_backend = QtWidgets.QComboBox()
        for val, label in (
            ("kokoro", "Kokoro (natural voice — GPU or CPU)"),
            ("local", "System (spd-say / espeak-ng)"),
            ("off", "Off"),
        ):
            self.cmb_tts_backend.addItem(label, val)
        idx_tb = self.cmb_tts_backend.findData((self.config.tts_backend or "kokoro").strip().lower())
        self.cmb_tts_backend.setCurrentIndex(idx_tb if idx_tb >= 0 else 0)
        form.addRow("Voice Engine", self.cmb_tts_backend)

        self.spn_tts_speed = QtWidgets.QDoubleSpinBox()
        self.spn_tts_speed.setRange(0.7, 1.5)
        self.spn_tts_speed.setSingleStep(0.05)
        self.spn_tts_speed.setDecimals(2)
        self.spn_tts_speed.setSuffix("×")
        self.spn_tts_speed.setValue(max(0.7, min(1.5, float(self.config.tts_speed or 1.0))))
        form.addRow("Voice Speed", self.spn_tts_speed)

        self.txt_shield_apps = QtWidgets.QLineEdit(self.config.shield_apps)
        self.txt_shield_apps.setPlaceholderText("Extra apps or titles to mask (comma-separated)")
        form.addRow("Privacy Mask", self.txt_shield_apps)

        self.txt_grounder = QtWidgets.QLineEdit(self.config.grounder)
        self.txt_grounder.setPlaceholderText("Optional click grounder (vendor:model)")
        form.addRow("Click Grounder", self.txt_grounder)

        lay.addLayout(form)

        self.chk_tree_first = QtWidgets.QCheckBox("Fast Tree (accessibility tree before screenshots)")
        self.chk_tree_first.setChecked(bool(self.config.tree_first))
        lay.addWidget(self.chk_tree_first)

        self.chk_privacy_shield = QtWidgets.QCheckBox("Privacy Shield (hide password managers && auth prompts)")
        self.chk_privacy_shield.setChecked(bool(self.config.privacy_shield))
        lay.addWidget(self.chk_privacy_shield)

        self.chk_barge_in = QtWidgets.QCheckBox("Voice Barge-In (TuxDive goes quiet and listens when you talk)")
        self.chk_barge_in.setChecked(bool(self.config.barge_in))
        lay.addWidget(self.chk_barge_in)

        self.chk_browser_bridge = QtWidgets.QCheckBox("Browser CDP Bridge (use `tuxdive browser` DOM controls)")
        self.chk_browser_bridge.setChecked(bool(self.config.browser_bridge))
        lay.addWidget(self.chk_browser_bridge)

        self.chk_record_frames = QtWidgets.QCheckBox("Save local screenshots for Session Replay")
        self.chk_record_frames.setChecked(bool(self.config.record_frames))
        lay.addWidget(self.chk_record_frames)

        self.chk_updates = QtWidgets.QCheckBox("Check for new versions once a day (asks GitHub; sends nothing about you)")
        self.chk_updates.setChecked(bool(self.config.check_updates))
        lay.addWidget(self.chk_updates)

        # Compact system check button
        btn_diag = QtWidgets.QPushButton("System Diagnostics…")
        btn_diag.clicked.connect(self._show_diagnostics)
        lay.addWidget(btn_diag)

        lay.addStretch(1)
        return w

    def _populate_models(self) -> None:
        self.cmb_model.blockSignals(True)
        self.cmb_model.clear()
        cur = self.config.provider
        seen: set[str] = set()
        preset_specs = [p["spec"] for p in MODEL_PRESETS]
        if cur and cur not in preset_specs:
            self.cmb_model.addItem(cur, cur)
            seen.add(cur)
        for p in MODEL_PRESETS:
            if p["spec"] not in seen:
                self.cmb_model.addItem(p["label"], p["spec"])
                seen.add(p["spec"])
        idx = self.cmb_model.findData(cur)
        if idx >= 0:
            self.cmb_model.setCurrentIndex(idx)
        self.cmb_model.currentIndexChanged.connect(self._combo_model_changed)
        self.cmb_model.blockSignals(False)

    def _combo_model_changed(self, _idx: int) -> None:
        spec = str(self.cmb_model.currentData() or "").strip()
        if spec:
            self.txt_provider.setText(spec)
            vendor, _ = split_spec(spec)
            vidx = self.cmb_key_vendor.findData(key_vendor(vendor))
            if vidx >= 0:
                self.cmb_key_vendor.setCurrentIndex(vidx)

    def _browse_models(self) -> None:
        dlg = ModelBrowserDialog(self.config, parent=self)
        if exec_dialog(dlg) and dlg.selected_spec:
            spec = dlg.selected_spec
            self.txt_provider.setText(spec)
            idx = self.cmb_model.findData(spec)
            if idx < 0:
                self.cmb_model.insertItem(0, spec, spec)
                idx = 0
            self.cmb_model.setCurrentIndex(idx)

    def _refresh_keys_summary(self) -> None:
        avail = list_available_keys()
        if not avail:
            self.lbl_keys_summary.setText("No API keys saved (local & agy CLI need none).")
        else:
            parts = [f"{v} ({src})" for v, src in sorted(avail.items())]
            self.lbl_keys_summary.setText("Available: " + ", ".join(parts))

    def _store_key(self) -> bool:
        """Save the typed key. False if there is one and it could not be saved."""
        vendor = str(self.cmb_key_vendor.currentData())
        val = self.txt_api_key.text().strip()
        if not val:
            return True
        if keyring_set(vendor, val):
            self.txt_api_key.clear()
            self._refresh_keys_summary()
            QtWidgets.QMessageBox.information(self, "Saved", f"Saved {vendor} key in GNOME Keyring.")
            return True
        QtWidgets.QMessageBox.warning(
            self,
            "Keyring unavailable",
            "Could not access unlocked GNOME Keyring. Export the key in ~/.config/skydive/.env.",
        )
        return False

    def _delete_key(self) -> None:
        vendor = str(self.cmb_key_vendor.currentData())
        keyring_delete(vendor)
        self._refresh_keys_summary()

    def _refresh_sudo(self) -> None:
        saved = bool(keyring_get(SUDO_KEY))
        self.txt_sudo.setPlaceholderText("Saved: sudo only asks yes or no" if saved else "Not saved: asked each time")

    def _store_sudo(self) -> None:
        password = self.txt_sudo.text()
        if not password:
            return
        if not sudo_password_works(password):
            QtWidgets.QMessageBox.warning(self, "Not saved", "sudo did not accept this password.")
            return
        if not keyring_set(SUDO_KEY, password):
            QtWidgets.QMessageBox.warning(self, "Not saved", "Could not access an unlocked GNOME Keyring.")
            return
        self.txt_sudo.clear()
        self._refresh_sudo()

    def _forget_sudo(self) -> None:
        if not keyring_delete(SUDO_KEY):
            QtWidgets.QMessageBox.warning(self, "Not removed", "Could not access an unlocked GNOME Keyring.")
        self._refresh_sudo()

    def _show_diagnostics(self) -> None:
        d = collect_diagnostics()

        def ok(b: bool) -> str:
            return "OK" if b else "Missing"

        from ..ubuntu import shell_ext

        lines = [
            f"OS: {d.os_name}",
            f"Session: {d.session_type} ({d.desktop})",
            f"Monitors: {len(d.monitors)} " + (", ".join(f"{m.width}x{m.height}" for m in d.monitors) if d.monitors else ""),
            f"Qt: {d.qt_backend}",
        ]
        if d.session_type == "wayland":
            lines.append(f"GNOME Extension: {ok(shell_ext.available(recheck=True))}  |  Wayland Portal: via XDG ScreenCast/RemoteDesktop")
        else:
            lines.append(f"XTest: {ok(d.xtest_ok)}  |  XRecord: {ok(d.xrecord_ok)}  |  xdotool: {ok(d.tools.get('xdotool', False))}")
        lines += [
            f"AT-SPI2: {ok(d.atspi_ok)} ({d.atspi_apps} apps)",
            f"Mic: {ok(bool(d.mic_sources))} ({len(d.mic_sources)})  |  TTS: Kokoro={ok(d.kokoro_ok)}, System={ok(d.tools.get('spd-say', False) or d.tools.get('espeak-ng', False))}",
            f"Keyring: {ok(d.keyring_ok)}  |  Tray: {ok(d.tray_extension_ok)}",
        ]
        QtWidgets.QMessageBox.information(self, "System Diagnostics", "\n".join(lines))

    def _selected_tts_voice(self) -> str:
        idx = self.cmb_tts_voice.currentIndex()
        txt = self.cmb_tts_voice.currentText().strip()
        if idx >= 0 and txt == self.cmb_tts_voice.itemText(idx).strip():
            data = str(self.cmb_tts_voice.itemData(idx) or "").strip()
            if data:
                return data
        return txt or DEFAULT_KOKORO_VOICE

    def _test_voice(self) -> None:
        if self._preview_speaker is not None:
            self._preview_speaker.stop()
        backend = str(self.cmb_tts_backend.currentData() or "kokoro")
        voice = self._selected_tts_voice()
        speed = float(self.spn_tts_speed.value())
        self._preview_speaker = LocalSpeaker(
            enabled=True,
            backend=backend,
            voice=voice,
            speed=speed,
            on_error=self.voice_error.emit,
        )
        self._preview_speaker.speak("Hi! I'm TuxDive, ready to help on Ubuntu.", force=True)

    def closeEvent(self, event) -> None:
        if self._preview_speaker is not None:
            self._preview_speaker.stop()
        super().closeEvent(event)

    def reject(self) -> None:
        if self._preview_speaker is not None:
            self._preview_speaker.stop()
        super().reject()

    def _save(self) -> None:
        if self._preview_speaker is not None:
            self._preview_speaker.stop()
        if not self._store_key():  # typed, but its own Save button was not pressed
            return
        spec = self.txt_provider.text().strip() or str(self.cmb_model.currentData() or "").strip() or "fake:demo"
        self.config.provider = spec
        mode_key = str(self.cmb_mode.currentData() or self.config.default_mode)
        self.config.default_mode = mode_key
        if mode_key == "drive":
            self.config.allow_drive_mode = True
        app_scope = str(self.cmb_scope.currentData() or "")
        self.config.private_mode = bool(app_scope)
        self.config.private_app = app_scope
        self.config.talk_shortcut = self.txt_shortcut.text().strip() or "ctrl+space"
        selected = self.language.currentText().strip()
        index = self.language.findText(selected)
        language = self.language.itemData(index) if index >= 0 else selected.lower() or "auto"
        self.config.stt_language = language
        self.config.stt = speech_model(self.txt_stt.text().strip() or "local:base", language)
        self.config.hands_free = bool(self.chk_hands_free.isChecked())
        self.config.follow_up_seconds = int(self.spn_follow.value())
        self.config.speak_replies = bool(self.chk_speak.isChecked())
        self.config.tts_backend = str(self.cmb_tts_backend.currentData() or "kokoro")
        self.config.tts_voice = self._selected_tts_voice()
        self.config.tts_speed = float(self.spn_tts_speed.value())
        self.config.confirmations = bool(self.chk_confirm.isChecked())
        self.config.tree_first = bool(self.chk_tree_first.isChecked())
        self.config.privacy_shield = bool(self.chk_privacy_shield.isChecked())
        self.config.shield_apps = self.txt_shield_apps.text().strip()
        self.config.barge_in = bool(self.chk_barge_in.isChecked())
        self.config.browser_bridge = bool(self.chk_browser_bridge.isChecked())
        self.config.grounder = self.txt_grounder.text().strip()
        self.config.record_frames = bool(self.chk_record_frames.isChecked())
        self.config.check_updates = bool(self.chk_updates.isChecked())
        self.config.save()
        self.accept()
