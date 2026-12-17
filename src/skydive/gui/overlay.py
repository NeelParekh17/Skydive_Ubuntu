"""Transparent click-through Companion & Guide Drawing Overlay, Answer Card, and Confirmation Pill."""

from __future__ import annotations

import math
import time
from typing import Callable

from ..types import CompanionState, OverlayShape
from .qt_compat import (
    Antialiasing,
    DashLine,
    Key_Escape,
    NoPen,
    Qt,
    QtCore,
    QtGui,
    QtWidgets,
    RoundCap,
    RoundJoin,
    SolidLine,
    WA_ShowWithoutActivating,
    WA_Translucent,
    WA_TransparentMouse,
    WF_Frameless,
    WF_NoFocus,
    WF_StayOnTop,
    WF_Tool,
    WF_TransparentInput,
)
from .theme import DARK_QSS, STATE_COLORS


class CompanionOverlay(QtWidgets.QWidget):
    """Full-screen transparent click-through overlay for the animated Skydive Companion & Guide ink."""

    SHAPE_TTL_S = 7.0

    def __init__(self) -> None:
        flags = WF_Frameless | WF_StayOnTop | WF_Tool | WF_TransparentInput | WF_NoFocus
        super().__init__(None, flags)
        self.setAttribute(WA_Translucent, True)
        self.setAttribute(WA_TransparentMouse, True)
        self.setAttribute(WA_ShowWithoutActivating, True)

        self._state = CompanionState.IDLE
        self._label = ""
        self._voice_level = 0.0
        self._cur_x = 120.0
        self._cur_y = 120.0
        self._target_x = 120.0
        self._target_y = 120.0
        self._visible_companion = False
        self._trail: list[tuple[float, float]] = []
        self._shapes: list[OverlayShape] = []
        self._phase = 0.0

        self._fit_screen()
        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)  # ~30 FPS smooth animation

    def _fit_screen(self) -> None:
        app = QtWidgets.QApplication.instance()
        if app is None:
            return
        screen = app.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.geometry())

    def set_companion_state(self, state: CompanionState, detail: str = "") -> None:
        self._state = state
        self._label = detail[:70]
        self._visible_companion = state != CompanionState.IDLE or bool(self._shapes)
        if self._visible_companion and not self.isVisible():
            self._fit_screen()
            self.show()
        self.update()

    def set_voice_level(self, level: float) -> None:
        self._voice_level = max(0.0, min(1.0, float(level)))

    def move_companion(self, sx: int, sy: int, label: str = "") -> None:
        self._target_x = float(sx)
        self._target_y = float(sy)
        if label:
            self._label = label[:70]
        self._visible_companion = True
        if not self.isVisible():
            self._fit_screen()
            self.show()
        self.update()

    def add_shape(self, shape: OverlayShape) -> None:
        if shape.kind == "clear":
            self._shapes.clear()
            self.update()
            return
        if shape.kind == "answer":
            return  # Handled by AnswerCardWindow
        self._shapes.append(shape)
        if len(self._shapes) > 24:
            self._shapes = self._shapes[-24:]
        if not self.isVisible():
            self._fit_screen()
            self.show()
        self.update()

    def clear_shapes(self) -> None:
        self._shapes.clear()
        self.update()

    def _tick(self) -> None:
        now = time.time()
        self._phase = (self._phase + 0.14) % (math.tau)

        # Smooth exponential glide toward target
        dx = self._target_x - self._cur_x
        dy = self._target_y - self._cur_y
        if abs(dx) > 0.8 or abs(dy) > 0.8:
            self._cur_x += dx * 0.25
            self._cur_y += dy * 0.25
            if self._state == CompanionState.WORKING:
                self._trail.append((self._cur_x, self._cur_y))
                if len(self._trail) > 14:
                    self._trail.pop(0)
        elif self._trail:
            self._trail.pop(0)

        # Expire transient shapes
        self._shapes = [s for s in self._shapes if s.keep or (now - s.created_at) < self.SHAPE_TTL_S]

        if not self._visible_companion and not self._shapes:
            if self.isVisible():
                self.hide()
            return

        if self.isVisible():
            self.update()

    def paintEvent(self, _event) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(Antialiasing, True)
        now = time.time()

        # 1. Draw Guide & Markup Ink shapes
        for s in self._shapes:
            alpha = 1.0
            if not s.keep:
                age = now - s.created_at
                if age > self.SHAPE_TTL_S - 1.2:
                    alpha = max(0.0, (self.SHAPE_TTL_S - age) / 1.2)
            col = QtGui.QColor(s.color or "#FF7A2F")
            col.setAlphaF(alpha)
            glow = QtGui.QColor(col)
            glow.setAlphaF(alpha * 0.22)

            if s.kind in ("box", "highlight"):
                rect = QtCore.QRectF(s.x, s.y, s.w, s.h)
                p.setPen(NoPen)
                p.setBrush(glow)
                p.drawRoundedRect(rect, 10, 10)
                pen = QtGui.QPen(col, 3.0, SolidLine, RoundCap, RoundJoin)
                p.setPen(pen)
                p.setBrush(QtGui.QColor(0, 0, 0, 0))
                p.drawRoundedRect(rect, 10, 10)
                if s.label:
                    self._draw_pill_label(p, s.x, max(28, s.y - 28), s.label, col, alpha)

            elif s.kind == "circle":
                p.setPen(QtGui.QPen(col, 3.0))
                p.setBrush(glow)
                p.drawEllipse(QtCore.QPointF(s.x, s.y), s.radius, s.radius)
                if s.label:
                    self._draw_pill_label(p, s.x + s.radius + 8, s.y - 12, s.label, col, alpha)

            elif s.kind == "arrow":
                pen = QtGui.QPen(col, 3.5, SolidLine, RoundCap, RoundJoin)
                p.setPen(pen)
                p1 = QtCore.QPointF(s.x, s.y)
                p2 = QtCore.QPointF(s.x2, s.y2)
                p.drawLine(p1, p2)
                angle = math.atan2(s.y2 - s.y, s.x2 - s.x)
                head = 14.0
                a1 = QtCore.QPointF(
                    s.x2 - head * math.cos(angle - 0.45),
                    s.y2 - head * math.sin(angle - 0.45),
                )
                a2 = QtCore.QPointF(
                    s.x2 - head * math.cos(angle + 0.45),
                    s.y2 - head * math.sin(angle + 0.45),
                )
                p.drawLine(p2, a1)
                p.drawLine(p2, a2)
                if s.label:
                    self._draw_pill_label(p, (s.x + s.x2) // 2, (s.y + s.y2) // 2 - 26, s.label, col, alpha)

            elif s.kind == "step":
                p.setPen(NoPen)
                p.setBrush(col)
                p.drawEllipse(QtCore.QPointF(s.x, s.y), 16, 16)
                p.setPen(QtGui.QColor("#0B0E14"))
                font = p.font()
                font.setBold(True)
                font.setPointSize(11)
                p.setFont(font)
                p.drawText(QtCore.QRectF(s.x - 16, s.y - 16, 32, 32), Qt.AlignCenter, str(s.step_num))
                if s.label:
                    self._draw_pill_label(p, s.x + 22, s.y - 12, s.label, col, alpha)

            elif s.kind in ("label", "point"):
                if s.kind == "point":
                    p.setPen(QtGui.QPen(col, 2.5))
                    p.setBrush(glow)
                    p.drawEllipse(QtCore.QPointF(s.x, s.y), 10, 10)
                if s.label:
                    self._draw_pill_label(p, s.x + 14, s.y - 12, s.label, col, alpha)

        # 2. Draw Companion Orb + Trail
        if self._visible_companion:
            accent = QtGui.QColor(STATE_COLORS.get(self._state, "#FF7A2F"))

            # Working trail
            for i, (tx, ty) in enumerate(self._trail):
                frac = (i + 1) / max(1, len(self._trail))
                tc = QtGui.QColor(accent)
                tc.setAlphaF(frac * 0.35)
                p.setPen(NoPen)
                p.setBrush(tc)
                p.drawEllipse(QtCore.QPointF(tx, ty), 4 + frac * 7, 4 + frac * 7)

            # Listening voice-reactive rings
            if self._state == CompanionState.LISTENING:
                r1 = 22 + self._voice_level * 26 + math.sin(self._phase * 2) * 3
                ring = QtGui.QColor(accent)
                ring.setAlphaF(0.35)
                p.setPen(QtGui.QPen(ring, 2.5))
                p.setBrush(QtGui.QColor(0, 0, 0, 0))
                p.drawEllipse(QtCore.QPointF(self._cur_x, self._cur_y), r1, r1)

            # Thinking dashed orbit
            if self._state == CompanionState.THINKING:
                p.setPen(QtGui.QPen(accent, 2.0, DashLine))
                p.setBrush(QtGui.QColor(0, 0, 0, 0))
                r_orb = 20 + math.sin(self._phase) * 3
                p.drawEllipse(QtCore.QPointF(self._cur_x, self._cur_y), r_orb, r_orb)

            # Outer glow + core orb
            outer = QtGui.QColor(accent)
            outer.setAlphaF(0.28)
            p.setPen(NoPen)
            p.setBrush(outer)
            p.drawEllipse(QtCore.QPointF(self._cur_x, self._cur_y), 18, 18)

            p.setPen(QtGui.QPen(QtGui.QColor("#FFFFFF"), 2.0))
            p.setBrush(accent)
            p.drawEllipse(QtCore.QPointF(self._cur_x, self._cur_y), 10, 10)

            badge = self._label or self._state.value.capitalize()
            self._draw_pill_label(p, int(self._cur_x + 18), int(self._cur_y - 14), badge, accent, 0.95)

        p.end()

    def _draw_pill_label(
        self, p: QtGui.QPainter, x: int, y: int, text: str, border_col: QtGui.QColor, alpha: float
    ) -> None:
        font = QtGui.QFont("Ubuntu", 10)
        font.setBold(True)
        p.setFont(font)
        fm = QtGui.QFontMetrics(font)
        tw = fm.horizontalAdvance(text) if hasattr(fm, "horizontalAdvance") else fm.width(text)
        th = fm.height()
        rect = QtCore.QRectF(x, y, tw + 18, th + 10)
        bg = QtGui.QColor(18, 22, 32, int(230 * alpha))
        p.setPen(QtGui.QPen(border_col, 1.4))
        p.setBrush(bg)
        p.drawRoundedRect(rect, 8, 8)
        fg = QtGui.QColor(248, 250, 252, int(255 * alpha))
        p.setPen(fg)
        p.drawText(rect.adjusted(9, 0, -9, 0), Qt.AlignVCenter | Qt.AlignLeft, text)


class AnswerCardWindow(QtWidgets.QWidget):
    """Floating dark glass card for Guide mode answers and Q&A replies."""

    def __init__(self) -> None:
        super().__init__(None, WF_Frameless | WF_StayOnTop | WF_Tool)
        self.setAttribute(WA_Translucent, True)
        self.setStyleSheet(DARK_QSS)
        self.setFixedWidth(420)

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QtWidgets.QFrame()
        card.setObjectName("Card")
        lay = QtWidgets.QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        hdr = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("Skydive Answer")
        title.setObjectName("Title")
        hdr.addWidget(title)
        hdr.addStretch()
        btn_close = QtWidgets.QPushButton("Close")
        btn_close.clicked.connect(self.hide)
        hdr.addWidget(btn_close)
        lay.addLayout(hdr)

        self.body = QtWidgets.QTextBrowser()
        self.body.setMinimumHeight(140)
        self.body.setMaximumHeight(340)
        self.body.setStyleSheet("QTextBrowser { background: #0F1219; border: 1px solid #2A3244; border-radius: 10px; padding: 10px; }")
        lay.addWidget(self.body)
        outer.addWidget(card)

    def show_answer(self, text: str) -> None:
        if hasattr(self.body, "setMarkdown"):
            self.body.setMarkdown(text)
        else:
            self.body.setPlainText(text)
        self.adjustSize()
        app = QtWidgets.QApplication.instance()
        if app and app.primaryScreen():
            geo = app.primaryScreen().availableGeometry()
            self.move(geo.right() - self.width() - 24, geo.bottom() - self.height() - 24)
        self.show()
        self.raise_()


class ConfirmationPillWindow(QtWidgets.QWidget):
    """Floating interactive confirmation pill shown before sending, deleting, paying, or closing."""

    def __init__(self) -> None:
        super().__init__(None, WF_Frameless | WF_StayOnTop | WF_Tool)
        self.setAttribute(WA_Translucent, True)
        self.setStyleSheet(DARK_QSS)
        self.setFixedWidth(480)

        self._callback: Callable[[bool], None] | None = None
        self._remaining = 30
        self._countdown = QtCore.QTimer(self)
        self._countdown.timeout.connect(self._tick)

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QtWidgets.QFrame()
        card.setObjectName("Card")
        card.setStyleSheet("QFrame#Card { background: #1E1A16; border: 2px solid #F59E0B; border-radius: 14px; }")
        lay = QtWidgets.QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        self.lbl_title = QtWidgets.QLabel("Confirm sensitive action")
        self.lbl_title.setObjectName("Title")
        lay.addWidget(self.lbl_title)

        self.lbl_cmd = QtWidgets.QLabel("")
        self.lbl_cmd.setWordWrap(True)
        self.lbl_cmd.setStyleSheet("font-family: monospace; color: #FDE68A; font-size: 13px;")
        lay.addWidget(self.lbl_cmd)

        self.lbl_reason = QtWidgets.QLabel("")
        self.lbl_reason.setObjectName("Subtitle")
        self.lbl_reason.setWordWrap(True)
        lay.addWidget(self.lbl_reason)

        self.progress = QtWidgets.QProgressBar()
        self.progress.setRange(0, 30)
        self.progress.setTextVisible(False)
        lay.addWidget(self.progress)

        btns = QtWidgets.QHBoxLayout()
        self.lbl_timer = QtWidgets.QLabel("Cancels in 30s")
        self.lbl_timer.setObjectName("Subtitle")
        btns.addWidget(self.lbl_timer)
        btns.addStretch()

        self.btn_cancel = QtWidgets.QPushButton("Cancel (Esc)")
        self.btn_cancel.clicked.connect(lambda: self._resolve(False))
        btns.addWidget(self.btn_cancel)

        self.btn_allow = QtWidgets.QPushButton("Allow Now")
        self.btn_allow.setObjectName("Primary")
        self.btn_allow.clicked.connect(lambda: self._resolve(True))
        btns.addWidget(self.btn_allow)
        lay.addLayout(btns)
        outer.addWidget(card)

    def ask(self, command_desc: str, reason: str, callback: Callable[[bool], None], timeout_s: int = 30) -> None:
        self._callback = callback
        self._remaining = timeout_s
        self.lbl_cmd.setText(command_desc)
        self.lbl_reason.setText(f"Safety check: {reason}")
        self.progress.setRange(0, timeout_s)
        self.progress.setValue(timeout_s)
        self.lbl_timer.setText(f"Auto-cancels in {timeout_s}s")
        self.adjustSize()

        app = QtWidgets.QApplication.instance()
        if app and app.primaryScreen():
            geo = app.primaryScreen().availableGeometry()
            self.move(geo.center().x() - self.width() // 2, geo.top() + 56)

        self._countdown.start(1000)
        self.show()
        self.raise_()
        self.activateWindow()

    def _tick(self) -> None:
        self._remaining -= 1
        self.progress.setValue(max(0, self._remaining))
        self.lbl_timer.setText(f"Auto-cancels in {self._remaining}s")
        if self._remaining <= 0:
            self._resolve(False)

    def _resolve(self, approved: bool) -> None:
        self._countdown.stop()
        self.hide()
        cb = self._callback
        self._callback = None
        if cb:
            cb(approved)

    def keyPressEvent(self, event) -> None:
        if event.key() == Key_Escape:
            self._resolve(False)
            return
        super().keyPressEvent(event)
