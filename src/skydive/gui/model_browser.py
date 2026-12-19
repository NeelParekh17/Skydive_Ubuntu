"""Interactive Model Browser & Custom Spec Dialog (OpenRouter live vision models + Ollama + Any vendor:model)."""

from __future__ import annotations

import asyncio
import threading

from ..config import MODEL_PRESETS, Config
from ..providers import discover_ollama_models, discover_openrouter_vision_models, get_provider
from ..types import Message
from .qt_compat import QtCore, QtWidgets
from .theme import DARK_QSS


class _LoaderSignals(QtCore.QObject):
    loaded = QtCore.pyqtSignal(list, list)
    ping_done = QtCore.pyqtSignal(bool, str)


class ModelBrowserDialog(QtWidgets.QDialog):
    """Search and select any model: presets, live OpenRouter vision catalog, local Ollama, or custom."""

    def __init__(self, config: Config, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.selected_spec = config.provider
        self._all_items: list[tuple[str, str, str]] = []  # (label, spec, tag)
        self._sig = _LoaderSignals()
        self._sig.loaded.connect(self._on_catalog_loaded)
        self._sig.ping_done.connect(self._on_ping_done)

        self.setWindowTitle("Select Model — Any Provider")
        self.setStyleSheet(DARK_QSS)
        self.resize(620, 520)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(10)

        title = QtWidgets.QLabel("Choose Any Model")
        title.setObjectName("Title")
        root.addWidget(title)

        sub = QtWidgets.QLabel(
            "Pick a preset, search live OpenRouter vision models, select a local Ollama model, "
            "or type any vendor:model string below."
        )
        sub.setObjectName("Subtitle")
        sub.setWordWrap(True)
        root.addWidget(sub)

        # Search filter
        srow = QtWidgets.QHBoxLayout()
        self.txt_search = QtWidgets.QLineEdit()
        self.txt_search.setPlaceholderText("Filter models… (e.g. gemini, claude, gpt, qwen, ollama)")
        self.txt_search.textChanged.connect(self._apply_filter)
        srow.addWidget(self.txt_search, 1)
        self.lbl_count = QtWidgets.QLabel("Loading live catalog…")
        self.lbl_count.setObjectName("Subtitle")
        srow.addWidget(self.lbl_count)
        root.addLayout(srow)

        # Model list
        self.list_models = QtWidgets.QListWidget()
        self.list_models.setWordWrap(True)
        if hasattr(self.list_models, "setHorizontalScrollBarPolicy"):
            from .qt_compat import Qt

            pol = getattr(Qt, "ScrollBarAlwaysOff", None) or Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            self.list_models.setHorizontalScrollBarPolicy(pol)
        self.list_models.itemClicked.connect(self._item_clicked)
        self.list_models.itemDoubleClicked.connect(self._item_double_clicked)
        root.addWidget(self.list_models, 1)

        # Custom spec input + Ping test
        crow = QtWidgets.QHBoxLayout()
        self.txt_spec = QtWidgets.QLineEdit(config.provider)
        self.txt_spec.setPlaceholderText("vendor:model (e.g. gemini:gemini-3.5-flash-lite, anthropic:claude-haiku-5-5)")
        crow.addWidget(self.txt_spec, 1)
        self.btn_ping = QtWidgets.QPushButton("Test / Ping")
        self.btn_ping.clicked.connect(self._ping_current)
        crow.addWidget(self.btn_ping)
        root.addLayout(crow)

        self.lbl_ping = QtWidgets.QLabel("")
        self.lbl_ping.setObjectName("Subtitle")
        self.lbl_ping.setWordWrap(True)
        root.addWidget(self.lbl_ping)

        # Bottom buttons
        brow = QtWidgets.QHBoxLayout()
        brow.addStretch()
        btn_cancel = QtWidgets.QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        brow.addWidget(btn_cancel)
        btn_use = QtWidgets.QPushButton("Use Selected Model")
        btn_use.setObjectName("Primary")
        btn_use.clicked.connect(self._accept_spec)
        brow.addWidget(btn_use)
        root.addLayout(brow)

        # Populate presets immediately, then fetch Ollama + OpenRouter in background thread
        for p in MODEL_PRESETS:
            self._all_items.append((p["label"], p["spec"], p["note"]))
        self._apply_filter("")
        threading.Thread(target=self._fetch_live, daemon=True).start()

    def _fetch_live(self) -> None:
        async def _go():
            ollama = await discover_ollama_models(self.config.base_url("ollama"))
            openrouter = await discover_openrouter_vision_models(limit=120)
            return ollama, openrouter

        try:
            ollama, openrouter = asyncio.run(_go())
            self._sig.loaded.emit(ollama, openrouter)
        except Exception:
            self._sig.loaded.emit([], [])

    def _on_catalog_loaded(self, ollama: list, openrouter: list) -> None:
        seen = {spec for _, spec, _ in self._all_items}
        for m in ollama:
            spec = f"ollama:{m}"
            if spec not in seen:
                self._all_items.insert(0, (f"Ollama Local: {m}", spec, "100% local on this Ubuntu PC"))
                seen.add(spec)
        for m in openrouter:
            spec = m["spec"]
            if spec not in seen:
                self._all_items.append((m["name"], spec, "OpenRouter live vision"))
                seen.add(spec)
        self._apply_filter(self.txt_search.text())

    def _apply_filter(self, query: str) -> None:
        q = query.strip().lower()
        self.list_models.clear()
        shown = 0
        for label, spec, note in self._all_items:
            hay = f"{label} {spec} {note}".lower()
            if q and not all(tok in hay for tok in q.split()):
                continue
            it = QtWidgets.QListWidgetItem(f"{label}\n   {spec}  •  {note}")
            it.setData(256, spec)
            self.list_models.addItem(it)
            shown += 1
        self.lbl_count.setText(f"{shown} models")

    def _item_clicked(self, item: QtWidgets.QListWidgetItem) -> None:
        spec = str(item.data(256) or "")
        if spec:
            self.txt_spec.setText(spec)

    def _item_double_clicked(self, item: QtWidgets.QListWidgetItem) -> None:
        self._item_clicked(item)
        self._accept_spec()

    def _ping_current(self) -> None:
        spec = self.txt_spec.text().strip()
        if not spec:
            return
        self.btn_ping.setEnabled(False)
        self.lbl_ping.setText(f"Testing {spec}…")

        def _worker() -> None:
            async def _ping():
                prov = get_provider(spec, self.config)
                out = []
                async for ch in prov.stream([Message("user", "Reply with OK.")], max_tokens=16):
                    out.append(ch)
                ms = prov.timing.transport_ms + prov.timing.inference_ms
                return "".join(out).strip(), ms

            try:
                reply, ms = asyncio.run(_ping())
                if not reply:
                    raise RuntimeError(f"{spec} sent an empty reply")
                self._sig.ping_done.emit(True, f"✓ Connected to {spec} ({ms:.0f} ms): {reply[:50]!r}")
            except Exception as exc:
                self._sig.ping_done.emit(False, f"✕ {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_ping_done(self, ok: bool, msg: str) -> None:
        self.btn_ping.setEnabled(True)
        col = "#10B981" if ok else "#EF4444"
        self.lbl_ping.setStyleSheet(f"color: {col}; font-size: 12px;")
        self.lbl_ping.setText(msg)

    def _accept_spec(self) -> None:
        spec = self.txt_spec.text().strip()
        if not spec:
            return
        self.selected_spec = spec
        self.accept()
