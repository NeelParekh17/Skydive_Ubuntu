"""Multi-tab Settings dialog: Any Model + GNOME Keyring API Keys, Voice, Safety/Privacy, Notes, System Check."""

from __future__ import annotations

import asyncio

from ..config import MODEL_PRESETS, Config, split_spec
from ..notes import AppNotesStore
from ..providers import discover_ollama_models
from ..secrets import keyring_available, keyring_delete, keyring_set, list_available_keys
from ..ubuntu.env import collect_diagnostics
from .qt_compat import EchoPassword, QtWidgets
from .theme import DARK_QSS


class SettingsDialog(QtWidgets.QDialog):
    def __init__(self, config: Config, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.notes_store = AppNotesStore()
        self.setWindowTitle("Skydive Ubuntu — Settings")
        self.setStyleSheet(DARK_QSS)
        self.resize(620, 520)

        root = QtWidgets.QVBoxLayout(self)
        tabs = QtWidgets.QTabWidget()
        root.addWidget(tabs, 1)

        tabs.addTab(self._build_models_tab(), "Models & Keys")
        tabs.addTab(self._build_voice_tab(), "Voice & Shortcuts")
        tabs.addTab(self._build_privacy_tab(), "Safety & Privacy")
        tabs.addTab(self._build_system_tab(), "Ubuntu Check")

        btns = QtWidgets.QHBoxLayout()
        btns.addStretch()
        btn_cancel = QtWidgets.QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        btns.addWidget(btn_cancel)
        btn_save = QtWidgets.QPushButton("Save & Apply")
        btn_save.setObjectName("Primary")
        btn_save.clicked.connect(self._save)
        btns.addWidget(btn_save)
        root.addLayout(btns)

    def _build_models_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setSpacing(10)

        form = QtWidgets.QFormLayout()

        # Preset selector
        self.cmb_preset = QtWidgets.QComboBox()
        self.cmb_preset.addItem("— Select a preset or type any vendor:model below —", "")
        for p in MODEL_PRESETS:
            self.cmb_preset.addItem(f"{p['label']}  ({p['spec']})", p["spec"])
        # Auto-discover local Ollama models quickly
        try:
            ollama_models = asyncio.run(discover_ollama_models(self.config.base_url("ollama")))
            for om in ollama_models:
                self.cmb_preset.addItem(f"Ollama Local (installed): {om}", f"ollama:{om}")
        except Exception:
            pass
        self.cmb_preset.currentIndexChanged.connect(self._preset_picked)
        form.addRow("Model Preset:", self.cmb_preset)

        self.txt_provider = QtWidgets.QLineEdit(self.config.provider)
        self.txt_provider.setPlaceholderText("e.g. gemini:gemini-2.5-flash, anthropic:claude-sonnet-4-5, ollama:qwen2.5vl:7b")
        form.addRow("Planner Model:", self.txt_provider)

        self.txt_decider = QtWidgets.QLineEdit(self.config.decider)
        self.txt_decider.setPlaceholderText("local (default) or structured:gemini:gemini-2.5-flash")
        form.addRow("Decision Model:", self.txt_decider)

        self.spn_width = QtWidgets.QSpinBox()
        self.spn_width.setRange(480, 3840)
        self.spn_width.setSingleStep(160)
        self.spn_width.setValue(int(self.config.max_width))
        self.spn_width.setSuffix(" px")
        form.addRow("Max Screenshot Width:", self.spn_width)
        lay.addLayout(form)

        # Secure Keyring API key card
        key_card = QtWidgets.QFrame()
        key_card.setObjectName("Card")
        klay = QtWidgets.QVBoxLayout(key_card)
        kr_status = "Ubuntu GNOME Keyring (SecretService)" if keyring_available() else "Environment variables (.env)"
        lbl_kr = QtWidgets.QLabel(f"API Key Storage: {kr_status}")
        lbl_kr.setObjectName("Section")
        klay.addWidget(lbl_kr)

        krow = QtWidgets.QHBoxLayout()
        self.cmb_key_vendor = QtWidgets.QComboBox()
        for v in ("gemini", "openai", "anthropic", "openrouter", "deepseek", "groq"):
            self.cmb_key_vendor.addItem(v, v)
        krow.addWidget(self.cmb_key_vendor)

        self.txt_api_key = QtWidgets.QLineEdit()
        self.txt_api_key.setEchoMode(EchoPassword)
        self.txt_api_key.setPlaceholderText("Paste API key (saved to GNOME Keyring, never config.toml)")
        krow.addWidget(self.txt_api_key, 1)

        btn_store = QtWidgets.QPushButton("Save Key")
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
        lay.addStretch()
        return w

    def _build_voice_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(w)
        form.setSpacing(10)

        self.txt_shortcut = QtWidgets.QLineEdit(self.config.talk_shortcut)
        self.txt_shortcut.setPlaceholderText("ctrl+space or ctrl+shift+space")
        form.addRow("Push-to-Talk Shortcut:", self.txt_shortcut)

        self.txt_stt = QtWidgets.QLineEdit(self.config.stt)
        self.txt_stt.setPlaceholderText("parakeet:v3 (fastest ~180ms offline) | local:tiny.en | openai:... | groq:... | gemini:...")
        form.addRow("Speech-to-Text (STT):", self.txt_stt)

        self.txt_lang = QtWidgets.QLineEdit(self.config.stt_language)
        self.txt_lang.setPlaceholderText("auto (empty) or ISO code: en, hi, es, fr, de, ja, zh…")
        form.addRow("Spoken Language:", self.txt_lang)

        self.chk_speak = QtWidgets.QCheckBox("Speak replies aloud using local Ubuntu TTS (spd-say, offline)")
        self.chk_speak.setChecked(bool(self.config.speak_replies))
        form.addRow("", self.chk_speak)

        hint = QtWidgets.QLabel(
            "Local voice privacy: set STT to `whisper-local` to transcribe exclusively on "
            "http://127.0.0.1:8178/v1 (whisper.cpp / faster-whisper). Audio never leaves Ubuntu."
        )
        hint.setObjectName("Subtitle")
        hint.setWordWrap(True)
        form.addRow("", hint)
        return w

    def _build_privacy_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setSpacing(10)

        self.chk_drive = QtWidgets.QCheckBox("Allow Drive mode (real mouse & keyboard control)")
        self.chk_drive.setChecked(bool(self.config.allow_drive_mode))
        lay.addWidget(self.chk_drive)

        self.chk_confirm = QtWidgets.QCheckBox(
            "Ask confirmation before sending, deleting, paying, or entering passwords"
        )
        self.chk_confirm.setChecked(bool(self.config.confirmations))
        lay.addWidget(self.chk_confirm)

        self.chk_notes = QtWidgets.QCheckBox("Send per-app custom notes when that app is active")
        self.chk_notes.setChecked(bool(self.config.app_notes_enabled))
        lay.addWidget(self.chk_notes)

        # Per-app notes editor
        lbl_n = QtWidgets.QLabel("PER-APP NOTES (ONLY SENT WHILE THAT APP IS ACTIVE)")
        lbl_n.setObjectName("Section")
        lay.addWidget(lbl_n)

        nrow = QtWidgets.QHBoxLayout()
        self.txt_note_app = QtWidgets.QLineEdit()
        self.txt_note_app.setPlaceholderText("App name (e.g. Thunderbird, Firefox)")
        nrow.addWidget(self.txt_note_app, 1)
        self.txt_note_body = QtWidgets.QLineEdit()
        self.txt_note_body.setPlaceholderText("Instruction (e.g. Sign emails with 'Best, Neel')")
        nrow.addWidget(self.txt_note_body, 2)
        btn_add_note = QtWidgets.QPushButton("Add")
        btn_add_note.clicked.connect(self._add_note)
        nrow.addWidget(btn_add_note)
        lay.addLayout(nrow)

        self.list_notes = QtWidgets.QListWidget()
        lay.addWidget(self.list_notes, 1)
        btn_rm_note = QtWidgets.QPushButton("Remove Selected App Notes")
        btn_rm_note.clicked.connect(self._remove_note)
        lay.addWidget(btn_rm_note)
        self._refresh_notes()
        return w

    def _build_system_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        d = collect_diagnostics()

        def ok(b: bool) -> str:
            return "✓ OK" if b else "✕ Missing"
        lines = [
            f"OS:               {d.os_name}",
            f"Session:          {d.session_type} ({d.desktop})",
            f"Monitors:         {len(d.monitors)} "
            + (", ".join(f"{m.width}x{m.height}" for m in d.monitors) if d.monitors else ""),
            f"Qt UI Backend:    {d.qt_backend}",
            f"X11 XTest Input:  {ok(d.xtest_ok)}",
            f"X11 XRecord Keys: {ok(d.xrecord_ok)}",
            f"xdotool:          {ok(d.tools.get('xdotool', False))}",
            f"AT-SPI2 Bridge:   {ok(d.atspi_ok)} ({d.atspi_apps} desktop apps visible)",
            f"PipeWire Mic:     {ok(bool(d.mic_sources))} ({len(d.mic_sources)} input source(s))",
            f"Local TTS:        {ok(d.tools.get('spd-say', False) or d.tools.get('espeak-ng', False))}",
            f"GNOME Keyring:    {ok(d.keyring_ok)}",
            f"GNOME Tray Icon:  {ok(d.tray_extension_ok)}",
        ]
        txt = QtWidgets.QPlainTextEdit("\n".join(lines))
        txt.setReadOnly(True)
        txt.setStyleSheet("font-family: monospace; font-size: 12px;")
        lay.addWidget(txt)
        return w

    def _preset_picked(self, _idx: int) -> None:
        spec = str(self.cmb_preset.currentData() or "")
        if spec:
            self.txt_provider.setText(spec)
            vendor, _ = split_spec(spec)
            vidx = self.cmb_key_vendor.findData(vendor)
            if vidx >= 0:
                self.cmb_key_vendor.setCurrentIndex(vidx)

    def _refresh_keys_summary(self) -> None:
        avail = list_available_keys()
        if not avail:
            self.lbl_keys_summary.setText("Configured keys: none yet (local Ollama & fake:demo need no key).")
        else:
            parts = [f"{v} ({src})" for v, src in sorted(avail.items())]
            self.lbl_keys_summary.setText("Detected keys: " + ", ".join(parts))

    def _store_key(self) -> None:
        vendor = str(self.cmb_key_vendor.currentData())
        val = self.txt_api_key.text().strip()
        if not val:
            return
        if keyring_set(vendor, val):
            self.txt_api_key.clear()
            self._refresh_keys_summary()
            QtWidgets.QMessageBox.information(self, "Saved", f"Saved {vendor} API key securely in Ubuntu GNOME Keyring.")
        else:
            QtWidgets.QMessageBox.warning(
                self,
                "Keyring unavailable",
                "Could not access unlocked GNOME Keyring. Export the API key in your shell or ~/.config/skydive/.env.",
            )

    def _delete_key(self) -> None:
        vendor = str(self.cmb_key_vendor.currentData())
        keyring_delete(vendor)
        self._refresh_keys_summary()

    def _refresh_notes(self) -> None:
        self.list_notes.clear()
        for app_name, items in self.notes_store.load().items():
            for n in items:
                it = QtWidgets.QListWidgetItem(f"[{app_name}] {n}")
                it.setData(256, app_name)
                self.list_notes.addItem(it)

    def _add_note(self) -> None:
        app_name = self.txt_note_app.text().strip()
        body = self.txt_note_body.text().strip()
        if not app_name or not body:
            return
        try:
            self.notes_store.add(app_name, body)
            self.txt_note_body.clear()
            self._refresh_notes()
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(self, "Cannot add note", str(exc))

    def _remove_note(self) -> None:
        item = self.list_notes.currentItem()
        if item:
            app_name = str(item.data(256) or "")
            if app_name:
                self.notes_store.remove(app_name)
                self._refresh_notes()

    def _save(self) -> None:
        self.config.provider = self.txt_provider.text().strip() or "fake:demo"
        self.config.decider = self.txt_decider.text().strip() or "local"
        self.config.max_width = int(self.spn_width.value())
        self.config.talk_shortcut = self.txt_shortcut.text().strip() or "ctrl+space"
        self.config.stt = self.txt_stt.text().strip() or "openai:gpt-4o-mini-transcribe"
        self.config.stt_language = self.txt_lang.text().strip()
        self.config.speak_replies = bool(self.chk_speak.isChecked())
        self.config.allow_drive_mode = bool(self.chk_drive.isChecked())
        self.config.confirmations = bool(self.chk_confirm.isChecked())
        self.config.app_notes_enabled = bool(self.chk_notes.isChecked())
        self.config.save()
        self.accept()
