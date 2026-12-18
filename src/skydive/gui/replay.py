"""GUI Session Replay Timeline: inspect saved runs, latency clocks, optional frames, and export scrubbed JSON."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..telemetry import export_scrubbed_run, format_replay_table, list_runs, load_run
from .qt_compat import AlignCenter, QtCore, QtGui, QtWidgets
from .theme import DARK_QSS


class ReplayDialog(QtWidgets.QDialog):
    """Interactive read-only session replay viewer (never executes any commands)."""

    def __init__(self, directory: Path | None = None, parent=None) -> None:
        super().__init__(parent)
        self._directory = directory
        self._runs: list[Path] = []
        self._records: list[dict[str, Any]] = []
        self._actions: list[dict[str, Any]] = []
        self._frames_by_turn: dict[int, Path] = {}

        self.setWindowTitle("Session Replay & Telemetry")
        self.setStyleSheet(DARK_QSS)
        self.resize(860, 560)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        split = QtWidgets.QSplitter()
        # Left: list of recent runs
        left = QtWidgets.QWidget()
        llay = QtWidgets.QVBoxLayout(left)
        llay.setContentsMargins(0, 0, 0, 0)
        lbl_runs = QtWidgets.QLabel("Saved Runs")
        lbl_runs.setObjectName("Title")
        llay.addWidget(lbl_runs)
        self.lst_runs = QtWidgets.QListWidget()
        self.lst_runs.currentRowChanged.connect(self._on_run_selected)
        llay.addWidget(self.lst_runs, 1)
        split.addWidget(left)

        # Right: step scrubber + frame preview + timing table
        right = QtWidgets.QWidget()
        rlay = QtWidgets.QVBoxLayout(right)
        rlay.setContentsMargins(6, 0, 0, 0)
        rlay.setSpacing(8)

        self.lbl_header = QtWidgets.QLabel("Select a run to inspect its steps.")
        self.lbl_header.setWordWrap(True)
        rlay.addWidget(self.lbl_header)

        self.lbl_frame = QtWidgets.QLabel("No recorded screenshots for this run.\n(Turn on 'Save local screenshots for Session Replay' in Settings → Advanced)")
        self.lbl_frame.setAlignment(AlignCenter)
        self.lbl_frame.setMinimumHeight(210)
        self.lbl_frame.setStyleSheet(
            "QLabel { background: #0C0C0E; border: 1px solid #27272A; border-radius: 10px; color: #71717A; padding: 8px; }"
        )
        rlay.addWidget(self.lbl_frame)

        scrub = QtWidgets.QHBoxLayout()
        self.lbl_step = QtWidgets.QLabel("Step 0 / 0")
        self.lbl_step.setObjectName("Subtitle")
        scrub.addWidget(self.lbl_step)
        self.slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.slider.setEnabled(False)
        self.slider.valueChanged.connect(self._on_step_changed)
        scrub.addWidget(self.slider, 1)
        rlay.addLayout(scrub)

        self.txt_table = QtWidgets.QPlainTextEdit()
        self.txt_table.setReadOnly(True)
        self.txt_table.setStyleSheet(
            "QPlainTextEdit { font-family: monospace; font-size: 12px; background: #0C0C0E; border: 1px solid #27272A; border-radius: 8px; }"
        )
        rlay.addWidget(self.txt_table, 1)
        split.addWidget(right)
        split.setSizes([240, 600])
        root.addWidget(split, 1)

        btns = QtWidgets.QHBoxLayout()
        btn_refresh = QtWidgets.QPushButton("Refresh")
        btn_refresh.clicked.connect(self.refresh)
        btns.addWidget(btn_refresh)

        self.btn_export = QtWidgets.QPushButton("Export Scrubbed JSON…")
        self.btn_export.setEnabled(False)
        self.btn_export.clicked.connect(self._export_current)
        btns.addWidget(self.btn_export)

        btns.addStretch()
        btn_close = QtWidgets.QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        btns.addWidget(btn_close)
        root.addLayout(btns)

        self.refresh()

    def refresh(self) -> None:
        self.lst_runs.clear()
        self._runs = list_runs(self._directory)
        for p in self._runs:
            recs = load_run(p)
            start = next((r for r in recs if r.get("kind") == "start"), {})
            task = str(start.get("task") or p.stem)[:42]
            mode = str(start.get("mode") or "")
            label = f"{p.stem.removeprefix('run-')}\n{mode}: {task}" if mode else f"{p.stem}\n{task}"
            self.lst_runs.addItem(label)
        if self._runs:
            self.lst_runs.setCurrentRow(0)
        else:
            self.lbl_header.setText("No saved runs found yet.")
            self.txt_table.setPlainText("")
            self.btn_export.setEnabled(False)

    def _on_run_selected(self, row: int) -> None:
        if row < 0 or row >= len(self._runs):
            self.btn_export.setEnabled(False)
            return
        run_path = self._runs[row]
        self._records = load_run(run_path)
        self._actions = [r for r in self._records if r.get("kind") == "action"]
        self._frames_by_turn = {}
        for r in self._records:
            if r.get("kind") == "frame" and r.get("frame_file"):
                fp = run_path.parent / str(r["frame_file"])
                if fp.is_file():
                    self._frames_by_turn[int(r.get("turn", 0))] = fp

        start = next((r for r in self._records if r.get("kind") == "start"), {})
        finish = next((r for r in reversed(self._records) if r.get("kind") in ("finish", "error")), {})
        hdr = f"Task: {start.get('task', '(direct)')}  |  Mode: {start.get('mode', '?')}  |  Provider: {start.get('provider', '?')}"
        if finish:
            hdr += f"\nResult: {finish.get('summary') or finish.get('error') or ''}"
        self.lbl_header.setText(hdr)
        self.txt_table.setPlainText(format_replay_table(self._records))
        self.btn_export.setEnabled(True)

        if self._actions:
            self.slider.setEnabled(True)
            self.slider.setRange(0, len(self._actions) - 1)
            self.slider.setValue(0)
            self._on_step_changed(0)
        else:
            self.slider.setEnabled(False)
            self.lbl_step.setText("Step 0 / 0")
            self._show_frame_for_turn(1)

    def _on_step_changed(self, idx: int) -> None:
        if not self._actions or idx < 0 or idx >= len(self._actions):
            return
        act = self._actions[idx]
        turn = int(act.get("turn", 1))
        self.lbl_step.setText(
            f"Step {idx + 1} / {len(self._actions)} — Turn {turn}: {act.get('command', '')} [{act.get('status', '')}]"
        )
        self._show_frame_for_turn(turn)

    def _show_frame_for_turn(self, turn: int) -> None:
        fp = self._frames_by_turn.get(turn)
        if fp is None and self._frames_by_turn:
            # Nearest earlier turn
            earlier = [t for t in self._frames_by_turn if t <= turn]
            if earlier:
                fp = self._frames_by_turn[max(earlier)]
        if fp is None or not fp.is_file():
            self.lbl_frame.setPixmap(QtGui.QPixmap())
            self.lbl_frame.setText(
                "No recorded screenshots for this run.\n"
                "(Turn on 'Save local screenshots for Session Replay' in Settings → Advanced)"
            )
            return
        pix = QtGui.QPixmap(str(fp))
        if pix.isNull():
            self.lbl_frame.setText(f"Could not decode {fp.name}")
            return
        scaled = pix.scaled(560, 220, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)
        self.lbl_frame.setText("")
        self.lbl_frame.setPixmap(scaled)

    def _export_current(self) -> None:
        row = self.lst_runs.currentRow()
        if row < 0 or row >= len(self._runs):
            return
        run_path = self._runs[row]
        dest_str, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Export Scrubbed Session JSON",
            str(Path.home() / f"{run_path.stem}-scrubbed.json"),
            "JSON Files (*.json)",
        )
        if not dest_str:
            return
        out = export_scrubbed_run(run_path, Path(dest_str))
        QtWidgets.QMessageBox.information(self, "Exported", f"Saved secret-scrubbed run log to:\n{out}")
