"""Modern Ubuntu dark glassmorphic QSS theme and programmatic Skydive icon renderer."""

from __future__ import annotations

from ..types import CompanionState
from .qt_compat import Antialiasing, NoPen, QtCore, QtGui

STATE_COLORS: dict[CompanionState, str] = {
    CompanionState.IDLE: "#FF7A2F",
    CompanionState.LISTENING: "#38BDF8",
    CompanionState.THINKING: "#A78BFA",
    CompanionState.WORKING: "#FF7A2F",
    CompanionState.PAUSED: "#F59E0B",
    CompanionState.ERROR: "#EF4444",
    CompanionState.DONE: "#10B981",
}

DARK_QSS = """
QWidget {
    background-color: #14171F;
    color: #EEF2F8;
    font-family: "Ubuntu", "Cantarell", "Inter", "DejaVu Sans", sans-serif;
    font-size: 13px;
}
QLabel {
    background-color: transparent;
}
QDialog, QMainWindow {
    background-color: #14171F;
}
QFrame#Card {
    background-color: #1C212D;
    border: 1px solid #2A3244;
    border-radius: 14px;
}
QFrame#Pill {
    background-color: #202636;
    border: 1px solid #303A50;
    border-radius: 10px;
}
QLabel#Title {
    font-size: 16px;
    font-weight: 700;
    color: #FFFFFF;
}
QLabel#Subtitle {
    font-size: 12px;
    color: #94A3B8;
}
QLabel#Section {
    font-size: 12px;
    font-weight: 700;
    color: #CBD5E1;
    letter-spacing: 0.4px;
}
QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox {
    background-color: #0F1219;
    color: #F8FAFC;
    border: 1px solid #2E374B;
    border-radius: 10px;
    padding: 8px 10px;
    selection-background-color: #FF7A2F;
}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus {
    border: 1px solid #FF7A2F;
}
QPushButton {
    background-color: #232A3A;
    color: #F1F5F9;
    border: 1px solid #333E56;
    border-radius: 9px;
    padding: 7px 13px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #2D364B;
    border-color: #475569;
}
QPushButton:pressed {
    background-color: #1C2230;
}
QPushButton#Primary {
    background-color: #FF7A2F;
    color: #0B0E14;
    border: none;
}
QPushButton#Primary:hover {
    background-color: #FF8E4D;
}
QPushButton#Danger {
    background-color: #DC2626;
    color: #FFFFFF;
    border: none;
}
QPushButton#Danger:hover {
    background-color: #EF4444;
}
QPushButton#MicActive {
    background-color: #0EA5E9;
    color: #FFFFFF;
    border: none;
}
QPushButton#ModeBtn {
    background-color: #171B26;
    color: #94A3B8;
    border: 1px solid #283044;
    border-radius: 8px;
    padding: 6px 8px;
    font-size: 12px;
}
QPushButton#ModeBtn:checked {
    background-color: #FF7A2F;
    color: #0B0E14;
    border: 1px solid #FF7A2F;
    font-weight: 700;
}
QTabWidget::pane {
    border: 1px solid #2A3244;
    border-radius: 10px;
    background-color: #181C26;
    padding: 6px;
}
QTabBar::tab {
    background-color: #14171F;
    color: #94A3B8;
    padding: 8px 14px;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    margin-right: 4px;
    font-weight: 600;
}
QTabBar::tab:selected {
    background-color: #232A3A;
    color: #FFFFFF;
}
QListWidget {
    background-color: #0F1219;
    border: 1px solid #2A3244;
    border-radius: 10px;
    padding: 4px;
}
QListWidget::item {
    padding: 6px 8px;
    border-radius: 6px;
}
QListWidget::item:selected {
    background-color: #263045;
}
QCheckBox {
    spacing: 8px;
    color: #E2E8F0;
}
QProgressBar {
    background-color: #0F1219;
    border: none;
    border-radius: 4px;
    height: 6px;
    text-align: center;
}
QProgressBar::chunk {
    background-color: #FF7A2F;
    border-radius: 4px;
}
QScrollBar:vertical {
    background: transparent;
    width: 6px;
}
QScrollBar::handle:vertical {
    background: #334155;
    border-radius: 3px;
    min-height: 24px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
    height: 0px;
}
"""


def make_app_icon(color_hex: str = "#FF7A2F", size: int = 64) -> QtGui.QIcon:
    """Render a crisp geometric Skydive Ubuntu orb/wing icon."""
    pm = QtGui.QPixmap(size, size)
    pm.fill(QtGui.QColor(0, 0, 0, 0))
    p = QtGui.QPainter(pm)
    p.setRenderHint(Antialiasing, True)

    accent = QtGui.QColor(color_hex)
    bg = QtGui.QColor("#14171F")

    # Outer glowing ring
    p.setPen(QtGui.QPen(accent, max(2, size // 12)))
    p.setBrush(bg)
    margin = size // 10
    p.drawEllipse(margin, margin, size - 2 * margin, size - 2 * margin)

    # Inner canopy arc (skydive motif)
    p.setPen(NoPen)
    p.setBrush(accent)
    path = QtGui.QPainterPath()
    cx, cy = size / 2.0, size / 2.0
    r = size * 0.28
    path.moveTo(cx - r, cy + r * 0.15)
    path.quadTo(cx, cy - r * 1.15, cx + r, cy + r * 0.15)
    path.lineTo(cx, cy + r * 0.85)
    path.closeSubpath()
    p.drawPath(path)

    # Center highlight dot
    p.setBrush(QtGui.QColor("#FFFFFF"))
    dot_r = max(2, int(size * 0.07))
    p.drawEllipse(QtCore.QPointF(cx, cy - r * 0.15), dot_r, dot_r)
    p.end()
    return QtGui.QIcon(pm)
