"""Zero-key, zero-risk Offline Practice Sandbox for first-run onboarding and safe testing."""

from __future__ import annotations

from typing import Callable

from ..types import OverlayShape
from .qt_compat import QtCore, QtWidgets
from .theme import DARK_QSS


class PracticeSandboxWindow(QtWidgets.QWidget):
    """Self-contained mock Ubuntu workspace where users can test Guide ink, numbered targets, and clicks safely."""

    def __init__(
        self,
        *,
        on_emit_overlay: Callable[[OverlayShape], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._on_emit_overlay = on_emit_overlay
        self._clicks = 0
        self.setWindowTitle("Skydive Practice Sandbox (Offline — Safe to Click)")
        self.setStyleSheet(DARK_QSS)
        self.resize(620, 440)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        hdr = QtWidgets.QLabel("Offline Practice Sandbox")
        hdr.setObjectName("Title")
        root.addWidget(hdr)

        sub = QtWidgets.QLabel(
            "Try Skydive safely here with zero API key and zero risk to your real apps. "
            "Say or type 'show numbers', 'click 1', or use Guide Preview below."
        )
        sub.setObjectName("Subtitle")
        sub.setWordWrap(True)
        root.addWidget(sub)

        card = QtWidgets.QFrame()
        card.setObjectName("Card")
        form = QtWidgets.QFormLayout(card)
        form.setContentsMargins(14, 14, 14, 14)
        form.setSpacing(10)

        self.txt_title = QtWidgets.QLineEdit()
        self.txt_title.setAccessibleName("Note Title")
        self.txt_title.setPlaceholderText("Type a practice note title…")
        form.addRow("Note Title", self.txt_title)

        self.cmb_priority = QtWidgets.QComboBox()
        self.cmb_priority.setAccessibleName("Priority")
        self.cmb_priority.addItems(["Normal", "High", "Urgent"])
        form.addRow("Priority", self.cmb_priority)

        self.chk_archive = QtWidgets.QCheckBox("Pin to dashboard")
        self.chk_archive.setAccessibleName("Pin to dashboard")
        form.addRow("", self.chk_archive)

        btn_row = QtWidgets.QHBoxLayout()
        self.btn_new = QtWidgets.QPushButton("New Note")
        self.btn_new.setAccessibleName("New Note")
        self.btn_new.clicked.connect(self._on_new)
        btn_row.addWidget(self.btn_new)

        self.btn_save = QtWidgets.QPushButton("Save Draft")
        self.btn_save.setObjectName("Primary")
        self.btn_save.setAccessibleName("Save Draft")
        self.btn_save.clicked.connect(self._on_save)
        btn_row.addWidget(self.btn_save)

        self.btn_reset = QtWidgets.QPushButton("Reset")
        self.btn_reset.setAccessibleName("Reset")
        self.btn_reset.clicked.connect(self._on_reset)
        btn_row.addWidget(self.btn_reset)
        form.addRow("Actions", btn_row)
        root.addWidget(card)

        self.lbl_status = QtWidgets.QLabel("Status: Waiting for your first practice action.")
        self.lbl_status.setObjectName("Subtitle")
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)

        footer = QtWidgets.QHBoxLayout()
        self.btn_guide = QtWidgets.QPushButton("Preview Guide Ink Over Sandbox")
        self.btn_guide.clicked.connect(self.preview_guide_ink)
        footer.addWidget(self.btn_guide)
        footer.addStretch()
        btn_close = QtWidgets.QPushButton("Close")
        btn_close.clicked.connect(self.close)
        footer.addWidget(btn_close)
        root.addLayout(footer)

    def _on_new(self) -> None:
        self._clicks += 1
        self.txt_title.setText(f"Practice Note #{self._clicks}")
        self.lbl_status.setText(f"Status: Created Practice Note #{self._clicks} (clicks={self._clicks}).")

    def _on_save(self) -> None:
        self._clicks += 1
        title = self.txt_title.text().strip() or "(untitled)"
        prio = self.cmb_priority.currentText()
        pinned = "pinned" if self.chk_archive.isChecked() else "unpinned"
        self.lbl_status.setText(f"Status: Saved '{title}' [{prio}, {pinned}] (clicks={self._clicks}).")

    def _on_reset(self) -> None:
        self.txt_title.clear()
        self.cmb_priority.setCurrentIndex(0)
        self.chk_archive.setChecked(False)
        self.lbl_status.setText("Status: Sandbox reset.")

    def _global_rect(self, widget: QtWidgets.QWidget) -> tuple[int, int, int, int]:
        pt = widget.mapToGlobal(QtCore.QPoint(0, 0))
        return pt.x(), pt.y(), widget.width(), widget.height()

    def preview_guide_ink(self) -> None:
        """Emit offline Guide overlay callouts targeting the sandbox controls."""
        if not self._on_emit_overlay:
            self.lbl_status.setText("Status: Guide preview ready (connect overlay callback to render callouts).")
            return
        tx, ty, tw, th = self._global_rect(self.txt_title)
        sx, sy, sw, sh = self._global_rect(self.btn_save)
        self._on_emit_overlay(OverlayShape(kind="clear"))
        self._on_emit_overlay(OverlayShape(kind="box", x=tx, y=ty, w=tw, h=th, label="1. Type a note title"))
        self._on_emit_overlay(OverlayShape(kind="step", x=tx - 16, y=ty + th // 2, step_num=1))
        self._on_emit_overlay(OverlayShape(kind="box", x=sx, y=sy, w=sw, h=sh, label="2. Click Save Draft"))
        self._on_emit_overlay(
            OverlayShape(kind="arrow", x=tx + tw // 2, y=ty + th + 6, x2=sx + sw // 2, y2=sy - 6, label="Next")
        )
        self.lbl_status.setText("Status: Drew click-through Guide ink over the sandbox (nothing was clicked).")
