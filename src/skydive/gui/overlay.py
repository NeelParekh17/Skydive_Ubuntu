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


EDGE_PX = 8
ORB_MARGIN_PX = 30  # the orb with its glow


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(value, max(low, high)))


def place_label(
    x: float, y: float, w: float, h: float, area: tuple[float, float, float, float], flip_x: float | None = None
) -> tuple[float, float]:
    """Top-left corner for a label so that all of it is inside `area` (left, top, right, bottom).

    If it does not fit to the right of its anchor, it goes to the left, ending at `flip_x`.
    """
    left, top, right, bottom = area
    if flip_x is not None and x + w > right - EDGE_PX and flip_x - w >= left + EDGE_PX:
        x = flip_x - w
    return clamp(x, left + EDGE_PX, right - EDGE_PX - w), clamp(y, top + EDGE_PX, bottom - EDGE_PX - h)


class CompanionOverlay(QtWidgets.QWidget):
    """Full-screen transparent click-through overlay for the animated TuxDive Companion & Guide ink."""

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
        self._capture_hidden = False
        self._pulse = None

        self._fit_screen()
        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)  # ~30 FPS smooth animation

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # On native Qt Wayland, QWindow.setMask() controls the wl_surface input region
        # without clipping painting. Note: Qt ignores an empty QRegion(), so a 1x1 corner
        # region makes the rest of the full-screen overlay truly click-through.
        app = QtWidgets.QApplication.instance()
        if app is not None and "wayland" in (app.platformName() or "").lower():
            wh = self.windowHandle()
            if wh is not None:
                wh.setMask(QtGui.QRegion(0, 0, 1, 1))

    def _fit_screen(self) -> None:
        app = QtWidgets.QApplication.instance()
        if app is None:
            return
        screen = app.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.virtualGeometry())  # all monitors

    def _visible_area(self, x: float, y: float) -> tuple[float, float, float, float]:
        """The usable part (without top bar and dock) of the monitor at or nearest to this point."""
        best, best_dist = (0.0, 0.0, float(self.width()), float(self.height())), math.inf
        for screen in QtWidgets.QApplication.screens():
            g, a = screen.geometry(), screen.availableGeometry()
            dist = math.hypot(
                x - clamp(x, g.x(), g.x() + g.width() - 1), y - clamp(y, g.y(), g.y() + g.height() - 1)
            )
            if dist < best_dist:
                best_dist = dist
                best = (float(a.x()), float(a.y()), float(a.x() + a.width()), float(a.y() + a.height()))
        return best

    def set_companion_state(self, state: CompanionState, detail: str = "") -> None:
        self._state = state
        if state in (CompanionState.IDLE, CompanionState.DONE, CompanionState.ERROR):
            # Guide annotations have their own lifetime, independent of the cursor.
            self._visible_companion = False
            self._label = ""
            self._pulse = None
            self._trail.clear()
            self._cur_x, self._cur_y = self._target_x, self._target_y
            if not self._shapes:
                self.hide()
            else:
                self.update()
            return
        self._label = detail[:70]
        self._visible_companion = True
        if not self.isVisible():
            self._fit_screen()
            self.show()
        self.update()

    def set_voice_level(self, level: float) -> None:
        self._voice_level = max(0.0, min(1.0, float(level)))

    def move_companion(self, sx: int, sy: int, label: str = "") -> None:
        if label.startswith(("click ", "double click")):
            self._pulse = (sx, sy, time.monotonic())
        left, top, right, bottom = self._visible_area(sx, sy)
        self._target_x = clamp(sx, left + ORB_MARGIN_PX, right - ORB_MARGIN_PX)
        self._target_y = clamp(sy, top + ORB_MARGIN_PX, bottom - ORB_MARGIN_PX)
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
        cap = 90 if shape.kind == "number" else 24
        if len(self._shapes) > cap:
            self._shapes = self._shapes[-cap:]
        if not self.isVisible():
            self._fit_screen()
            self.show()
        self.update()

    def set_capture_hidden(self, hidden: bool) -> bool:
        """Temporarily hide overlay during screenshot capture so it never pollutes frames.
        True if something was drawn, so that the caller must wait until the desktop has removed it."""
        # An empty picture instead of hide(): GNOME would fade the window out and in on every screenshot
        self._capture_hidden = hidden
        self.repaint()
        return self.isVisible() and (self._visible_companion or bool(self._shapes))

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
        if self._capture_hidden:
            return  # the translucent background is already cleared
        p = QtGui.QPainter(self)
        p.setRenderHint(Antialiasing, True)
        origin = self.mapToGlobal(QtCore.QPoint(0, 0))  # everything below is in screen coordinates
        p.translate(-origin.x(), -origin.y())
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

            elif s.kind == "number":
                rect = QtCore.QRectF(s.x, s.y, max(8, s.w), max(8, s.h))
                border = QtGui.QColor("#38BDF8")
                border.setAlphaF(alpha * 0.85)
                p.setPen(QtGui.QPen(border, 1.5, DashLine))
                p.setBrush(QtGui.QColor(56, 189, 248, int(24 * alpha)))
                p.drawRoundedRect(rect, 6, 6)
                tag = str(s.step_num)
                font = QtGui.QFont("Ubuntu", 9)
                font.setBold(True)
                p.setFont(font)
                fm = QtGui.QFontMetrics(font)
                tw = fm.horizontalAdvance(tag) if hasattr(fm, "horizontalAdvance") else fm.width(tag)
                bw, bh = max(20, tw + 10), fm.height() + 4
                bx = clamp(s.x, 4, max(4, self.width() - bw - 4))
                by = clamp(s.y - bh // 2, 4, max(4, self.height() - bh - 4))
                badge = QtCore.QRectF(bx, by, bw, bh)
                p.setPen(QtGui.QPen(QtGui.QColor("#0B0E14"), 1.2))
                p.setBrush(QtGui.QColor("#F97316"))
                p.drawRoundedRect(badge, 5, 5)
                p.setPen(QtGui.QColor("#0B0E14"))
                p.drawText(badge, Qt.AlignCenter, tag)

            elif s.kind in ("label", "point"):
                if s.kind == "point":
                    p.setPen(QtGui.QPen(col, 2.5))
                    p.setBrush(glow)
                    p.drawEllipse(QtCore.QPointF(s.x, s.y), 10, 10)
                if s.label:
                    self._draw_pill_label(p, s.x + 14, s.y - 12, s.label, col, alpha)

        if self._pulse:
            x, y, start = self._pulse
            age = (time.monotonic() - start) / 0.42
            if age < 1:
                color = QtGui.QColor("#FF964D")
                color.setAlphaF(1 - age)
                p.setPen(QtGui.QPen(color, 2.5))
                p.setBrush(QtGui.QBrush())
                p.drawEllipse(QtCore.QPointF(x, y), 12 + 26 * age, 12 + 26 * age)
            else:
                self._pulse = None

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
            self._draw_pill_label(
                p, int(self._cur_x + 18), int(self._cur_y - 14), badge, accent, 0.95, flip_x=int(self._cur_x - 18)
            )

        p.end()

    def _draw_pill_label(
        self,
        p: QtGui.QPainter,
        x: int,
        y: int,
        text: str,
        border_col: QtGui.QColor,
        alpha: float,
        flip_x: int | None = None,
    ) -> None:
        font = QtGui.QFont("Ubuntu", 10)
        font.setBold(True)
        p.setFont(font)
        fm = QtGui.QFontMetrics(font)
        area = self._visible_area(x if flip_x is None else flip_x, y)
        text = fm.elidedText(" ".join(text.split()), Qt.ElideRight, int((area[2] - area[0]) * 0.45))
        tw = fm.horizontalAdvance(text) if hasattr(fm, "horizontalAdvance") else fm.width(text)
        th = fm.height()
        w, h = tw + 18, th + 10
        rect = QtCore.QRectF(*place_label(x, y, w, h, area, flip_x), w, h)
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
        title = QtWidgets.QLabel("TuxDive Answer")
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
        self.body.setStyleSheet(
            "QTextBrowser { background: #111113; border: 1px solid #27272A; border-radius: 10px; padding: 10px; color: #E4E4E7; }"
        )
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
        self._paused_hover = False
        self._countdown = QtCore.QTimer(self)
        self._countdown.timeout.connect(self._tick)

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QtWidgets.QFrame()
        card.setObjectName("Card")
        card.setStyleSheet("QFrame#Card { background: #18181B; border: 1px solid #F59E0B; border-radius: 14px; }")
        lay = QtWidgets.QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        self.lbl_title = QtWidgets.QLabel("Confirm sensitive action")
        self.lbl_title.setObjectName("Title")
        lay.addWidget(self.lbl_title)

        self.lbl_cmd = QtWidgets.QLabel("")
        self.lbl_cmd.setWordWrap(True)
        self.lbl_cmd.setTextFormat(QtCore.Qt.PlainText)  # show commands literally, never as HTML
        self.lbl_cmd.setStyleSheet("font-family: monospace; color: #FDE68A; font-size: 13px;")
        lay.addWidget(self.lbl_cmd)

        self.lbl_preview = QtWidgets.QLabel("")
        self.lbl_preview.setAlignment(Qt.AlignCenter)
        self.lbl_preview.setStyleSheet(
            "QLabel { background: #0C0C0E; border: 1px solid #27272A; border-radius: 8px; padding: 4px; }"
        )
        self.lbl_preview.hide()
        lay.addWidget(self.lbl_preview)

        self.lbl_reason = QtWidgets.QLabel("")
        self.lbl_reason.setObjectName("Subtitle")
        self.lbl_reason.setWordWrap(True)
        self.lbl_reason.setTextFormat(QtCore.Qt.PlainText)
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

    def ask(
        self,
        command_desc: str,
        reason: str,
        callback: Callable[[bool], None],
        timeout_s: int = 30,
        *,
        anchor: tuple[int, int, int, int] | None = None,
        preview: bytes = b"",
    ) -> None:
        self._callback = callback
        self._remaining = timeout_s
        self._paused_hover = False
        self.lbl_cmd.setText(command_desc)
        self.lbl_reason.setText(f"Safety check: {reason}")
        if preview:
            pix = QtGui.QPixmap()
            if pix.loadFromData(preview):
                self.lbl_preview.setPixmap(pix)
                self.lbl_preview.show()
            else:
                self.lbl_preview.hide()
        else:
            self.lbl_preview.clear()
            self.lbl_preview.hide()
        self.progress.setRange(0, timeout_s)
        self.progress.setValue(timeout_s)
        self.lbl_timer.setText(f"Auto-cancels in {timeout_s}s (hover to pause)")
        self.adjustSize()

        self._place_pill(anchor)
        self._countdown.start(1000)
        self.show()
        self.raise_()
        self.activateWindow()

    def _place_pill(self, anchor: tuple[int, int, int, int] | None) -> None:
        app = QtWidgets.QApplication.instance()
        if not app:
            return
        if anchor is not None:
            ax, ay, aw, ah = anchor
            cx, cy = ax + aw // 2, ay + ah // 2
            screen = None
            for sc in QtWidgets.QApplication.screens():
                if sc.geometry().contains(cx, cy):
                    screen = sc
                    break
            screen = screen or app.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                area = (float(geo.left()), float(geo.top()), float(geo.right()), float(geo.bottom()))
                below_y = ay + ah + 14
                above_y = ay - self.height() - 14
                want_y = below_y if below_y + self.height() <= geo.bottom() - 8 else above_y
                px, py = place_label(cx - self.width() // 2, want_y, self.width(), self.height(), area)
                self.move(int(px), int(py))
                return
        if app.primaryScreen():
            geo = app.primaryScreen().availableGeometry()
            self.move(geo.center().x() - self.width() // 2, geo.top() + 56)

    @property
    def waiting(self) -> bool:
        return self._callback is not None

    def answer(self, approved: bool) -> None:
        """A spoken yes or no."""
        if self.waiting:
            self._resolve(approved)

    def enterEvent(self, event) -> None:
        self._paused_hover = True
        if self.waiting:
            self.lbl_timer.setText(f"Paused while hovering ({self._remaining}s left)")
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._paused_hover = False
        if self.waiting:
            self.lbl_timer.setText(f"Auto-cancels in {self._remaining}s (hover to pause)")
        super().leaveEvent(event)

    def _tick(self) -> None:
        if self._paused_hover:
            return
        self._remaining -= 1
        self.progress.setValue(max(0, self._remaining))
        self.lbl_timer.setText(f"Auto-cancels in {self._remaining}s (hover to pause)")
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
