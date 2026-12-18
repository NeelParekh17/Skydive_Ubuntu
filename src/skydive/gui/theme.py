"""Refined minimal dark obsidian QSS theme and crisp vector Qt icon renderers."""

from __future__ import annotations

from ..types import CompanionState
from .qt_compat import (
    Antialiasing,
    NoPen,
    QtCore,
    QtGui,
    RoundCap,
    RoundJoin,
    SolidLine,
)

STATE_COLORS: dict[CompanionState, str] = {
    CompanionState.IDLE: "#71717A",
    CompanionState.LISTENING: "#38BDF8",
    CompanionState.THINKING: "#A78BFA",
    CompanionState.WORKING: "#F97316",
    CompanionState.PAUSED: "#F59E0B",
    CompanionState.ERROR: "#EF4444",
    CompanionState.DONE: "#10B981",
}

DARK_QSS = """
QWidget {
    background-color: #111113;
    color: #F4F4F5;
    font-family: "Inter", "Ubuntu", "Cantarell", "DejaVu Sans", sans-serif;
    font-size: 13px;
}
QLabel {
    background-color: transparent;
}
QDialog, QMainWindow {
    background-color: #111113;
}
QFrame#Card {
    background-color: #18181B;
    border: 1px solid #27272A;
    border-radius: 14px;
}
QFrame#Pill {
    background-color: #18181B;
    border: 1px solid #27272A;
    border-radius: 10px;
}
QLabel#Title {
    font-size: 15px;
    font-weight: 600;
    color: #FAFAFA;
}
QLabel#Subtitle {
    font-size: 12px;
    color: #A1A1AA;
}
QLabel#Section {
    font-size: 11px;
    font-weight: 600;
    color: #71717A;
    letter-spacing: 0.6px;
}
QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox {
    background-color: #18181B;
    color: #F4F4F5;
    border: 1px solid #27272A;
    border-radius: 10px;
    padding: 8px 11px;
    selection-background-color: #3F3F46;
}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {
    border: 1px solid #52525B;
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QComboBox QAbstractItemView {
    background-color: #18181B;
    color: #F4F4F5;
    border: 1px solid #27272A;
    border-radius: 8px;
    padding: 4px;
    selection-background-color: #27272A;
}
QPushButton {
    background-color: #1E1E22;
    color: #E4E4E7;
    border: 1px solid #2E2E34;
    border-radius: 9px;
    padding: 7px 14px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #27272C;
    border-color: #3F3F46;
    color: #FFFFFF;
}
QPushButton:pressed {
    background-color: #18181B;
}
QPushButton#Primary {
    background-color: #F4F4F5;
    color: #09090B;
    border: none;
    font-weight: 600;
}
QPushButton#Primary:hover {
    background-color: #FFFFFF;
}
QPushButton#Primary:disabled {
    background-color: #27272A;
    color: #71717A;
}
QPushButton#Danger {
    background-color: #DC2626;
    color: #FFFFFF;
    border: none;
    font-weight: 600;
}
QPushButton#Danger:hover {
    background-color: #EF4444;
}
QPushButton#MicActive {
    background-color: #0284C7;
    color: #FFFFFF;
    border: none;
}
QPushButton#GhostBtn {
    background-color: transparent;
    color: #A1A1AA;
    border: none;
    border-radius: 8px;
    padding: 6px;
}
QPushButton#GhostBtn:hover {
    background-color: #1E1E22;
    color: #FAFAFA;
}
QPushButton#GhostBtn:pressed {
    background-color: #27272A;
}
QTabWidget::pane {
    border: none;
    border-top: 1px solid #27272A;
    background-color: transparent;
    padding-top: 12px;
}
QTabBar::tab {
    background-color: transparent;
    color: #71717A;
    padding: 8px 14px;
    border-bottom: 2px solid transparent;
    margin-right: 4px;
    font-weight: 500;
}
QTabBar::tab:hover {
    color: #D4D4D8;
}
QTabBar::tab:selected {
    color: #FAFAFA;
    border-bottom: 2px solid #F4F4F5;
}
QListWidget {
    background-color: #18181B;
    border: 1px solid #27272A;
    border-radius: 10px;
    padding: 4px;
}
QListWidget::item {
    padding: 7px 10px;
    border-radius: 7px;
    color: #D4D4D8;
}
QListWidget::item:hover {
    background-color: #222226;
}
QListWidget::item:selected {
    background-color: #27272A;
    color: #FAFAFA;
}
QCheckBox {
    spacing: 10px;
    color: #E4E4E7;
}
QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border-radius: 4px;
    border: 1.5px solid #3F3F46;
    background-color: #18181B;
}
QCheckBox::indicator:hover {
    border-color: #71717A;
}
QCheckBox::indicator:checked {
    background-color: #F97316;
    border: 1.5px solid #F97316;
}
QMenu {
    background-color: #18181B;
    color: #F4F4F5;
    border: 1px solid #27272A;
    border-radius: 8px;
    padding: 4px;
}
QMenu::item {
    padding: 6px 14px;
    border-radius: 5px;
}
QMenu::item:selected {
    background-color: #27272A;
}
QProgressBar {
    background-color: #27272A;
    border: none;
    border-radius: 3px;
    height: 4px;
    text-align: center;
}
QProgressBar::chunk {
    background-color: #F97316;
    border-radius: 3px;
}
QScrollBar:vertical {
    background: transparent;
    width: 6px;
    margin: 2px 0;
}
QScrollBar::handle:vertical {
    background: #2E2E34;
    border-radius: 3px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover {
    background: #3F3F46;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
    height: 0px;
}
"""


def make_app_icon(color_hex: str = "#F97316", size: int = 64) -> QtGui.QIcon:
    """Render a refined minimal geometric Skydive mark."""
    pm = QtGui.QPixmap(size, size)
    pm.fill(QtGui.QColor(0, 0, 0, 0))
    p = QtGui.QPainter(pm)
    p.setRenderHint(Antialiasing, True)

    accent = QtGui.QColor(color_hex)
    bg = QtGui.QColor("#18181B")
    margin = size * 0.08
    rect = QtCore.QRectF(margin, margin, size - 2 * margin, size - 2 * margin)

    # Soft rounded squircle tile
    p.setPen(QtGui.QPen(QtGui.QColor("#2E2E34"), max(1.2, size * 0.03)))
    p.setBrush(bg)
    p.drawRoundedRect(rect, size * 0.26, size * 0.26)

    # Minimal dual-arc gliding canopy strokes
    cx, cy = size * 0.5, size * 0.5
    w = size * 0.27
    pen = QtGui.QPen(accent, max(2.2, size * 0.085), SolidLine, RoundCap, RoundJoin)
    p.setPen(pen)
    p.setBrush(QtGui.QColor(0, 0, 0, 0))

    top_arc = QtGui.QPainterPath()
    top_arc.moveTo(cx - w, cy - size * 0.01)
    top_arc.quadTo(cx, cy - size * 0.30, cx + w, cy - size * 0.01)
    p.drawPath(top_arc)

    # Subtle downward glide chevron underneath
    lower = QtGui.QPainterPath()
    lower.moveTo(cx - w * 0.55, cy + size * 0.11)
    lower.lineTo(cx, cy + size * 0.24)
    lower.lineTo(cx + w * 0.55, cy + size * 0.11)
    pen_low = QtGui.QPen(QtGui.QColor("#F4F4F5"), max(1.8, size * 0.065), SolidLine, RoundCap, RoundJoin)
    p.setPen(pen_low)
    p.drawPath(lower)

    p.end()
    return QtGui.QIcon(pm)


def make_icon(kind: str, color_hex: str = "#A1A1AA", size: int = 18) -> QtGui.QIcon:
    """Render crisp, anti-aliased minimal stroke icons for toolbar and composer buttons."""
    pm = QtGui.QPixmap(size, size)
    pm.fill(QtGui.QColor(0, 0, 0, 0))
    p = QtGui.QPainter(pm)
    p.setRenderHint(Antialiasing, True)

    col = QtGui.QColor(color_hex)
    stroke = max(1.5, size * 0.095)
    pen = QtGui.QPen(col, stroke, SolidLine, RoundCap, RoundJoin)
    p.setPen(pen)
    p.setBrush(QtGui.QColor(0, 0, 0, 0))

    s = float(size)
    c = s / 2.0

    if kind == "sidebar":
        r = QtCore.QRectF(s * 0.14, s * 0.18, s * 0.72, s * 0.64)
        p.drawRoundedRect(r, s * 0.12, s * 0.12)
        p.drawLine(QtCore.QPointF(s * 0.38, s * 0.19), QtCore.QPointF(s * 0.38, s * 0.81))

    elif kind == "plus":
        p.drawLine(QtCore.QPointF(c, s * 0.22), QtCore.QPointF(c, s * 0.78))
        p.drawLine(QtCore.QPointF(s * 0.22, c), QtCore.QPointF(s * 0.78, c))

    elif kind == "sliders":
        # Clean 2-row minimal settings sliders
        y1, y2 = s * 0.34, s * 0.66
        p.drawLine(QtCore.QPointF(s * 0.16, y1), QtCore.QPointF(s * 0.84, y1))
        p.drawLine(QtCore.QPointF(s * 0.16, y2), QtCore.QPointF(s * 0.84, y2))
        p.setBrush(QtGui.QColor("#111113"))
        p.drawEllipse(QtCore.QPointF(s * 0.36, y1), s * 0.11, s * 0.11)
        p.drawEllipse(QtCore.QPointF(s * 0.64, y2), s * 0.11, s * 0.11)

    elif kind == "mic":
        # Clean capsule microphone
        cap = QtCore.QRectF(c - s * 0.14, s * 0.15, s * 0.28, s * 0.42)
        p.drawRoundedRect(cap, s * 0.14, s * 0.14)
        arc_rect = QtCore.QRectF(c - s * 0.27, s * 0.28, s * 0.54, s * 0.42)
        p.drawArc(arc_rect, 180 * 16, 180 * 16)
        p.drawLine(QtCore.QPointF(c, s * 0.70), QtCore.QPointF(c, s * 0.85))
        p.drawLine(QtCore.QPointF(c - s * 0.16, s * 0.85), QtCore.QPointF(c + s * 0.16, s * 0.85))

    elif kind == "arrow_up":
        pen.setWidthF(max(1.8, size * 0.115))
        p.setPen(pen)
        p.drawLine(QtCore.QPointF(c, s * 0.76), QtCore.QPointF(c, s * 0.24))
        p.drawLine(QtCore.QPointF(s * 0.28, s * 0.46), QtCore.QPointF(c, s * 0.24))
        p.drawLine(QtCore.QPointF(s * 0.72, s * 0.46), QtCore.QPointF(c, s * 0.24))

    elif kind == "stop":
        p.setPen(NoPen)
        p.setBrush(col)
        r = QtCore.QRectF(s * 0.28, s * 0.28, s * 0.44, s * 0.44)
        p.drawRoundedRect(r, s * 0.10, s * 0.10)

    elif kind == "copy":
        r1 = QtCore.QRectF(s * 0.34, s * 0.34, s * 0.48, s * 0.48)
        p.drawRoundedRect(r1, s * 0.08, s * 0.08)
        path = QtGui.QPainterPath()
        path.moveTo(s * 0.64, s * 0.34)
        path.lineTo(s * 0.64, s * 0.20)
        path.lineTo(s * 0.20, s * 0.20)
        path.lineTo(s * 0.20, s * 0.64)
        path.lineTo(s * 0.34, s * 0.64)
        p.drawPath(path)

    p.end()
    return QtGui.QIcon(pm)
