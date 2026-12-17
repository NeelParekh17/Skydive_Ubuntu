"""Clean compatibility layer supporting both PyQt5 (zero-sudo default on Ubuntu 24.04) and PyQt6."""

from __future__ import annotations

try:
    from PyQt5 import QtCore, QtGui, QtWidgets

    QT_API = "PyQt5"
except ImportError:
    from PyQt6 import QtCore, QtGui, QtWidgets  # type: ignore[no-redef]

    QT_API = "PyQt6"

Qt = QtCore.Qt


def _enum(parent, qt6_group: str, name: str):
    if hasattr(parent, name):
        return getattr(parent, name)
    grp = getattr(parent, qt6_group, None)
    if grp is not None and hasattr(grp, name):
        return getattr(grp, name)
    raise AttributeError(f"Missing Qt enum {qt6_group}.{name}")


# Window flags
WF_Frameless = _enum(Qt, "WindowType", "FramelessWindowHint")
WF_StayOnTop = _enum(Qt, "WindowType", "WindowStaysOnTopHint")
WF_Tool = _enum(Qt, "WindowType", "Tool")
WF_TransparentInput = _enum(Qt, "WindowType", "WindowTransparentForInput")
WF_NoFocus = _enum(Qt, "WindowType", "WindowDoesNotAcceptFocus")
WF_BypassWM = _enum(Qt, "WindowType", "X11BypassWindowManagerHint")

# Widget attributes
WA_Translucent = _enum(Qt, "WidgetAttribute", "WA_TranslucentBackground")
WA_TransparentMouse = _enum(Qt, "WidgetAttribute", "WA_TransparentForMouseEvents")
WA_ShowWithoutActivating = _enum(Qt, "WidgetAttribute", "WA_ShowWithoutActivating")

# Alignment & pen/brush constants
AlignCenter = _enum(Qt, "AlignmentFlag", "AlignCenter")
AlignLeft = _enum(Qt, "AlignmentFlag", "AlignLeft")
AlignRight = _enum(Qt, "AlignmentFlag", "AlignRight")
AlignVCenter = _enum(Qt, "AlignmentFlag", "AlignVCenter")
NoPen = _enum(Qt, "PenStyle", "NoPen")
SolidLine = _enum(Qt, "PenStyle", "SolidLine")
DashLine = _enum(Qt, "PenStyle", "DashLine")
RoundCap = _enum(Qt, "PenCapStyle", "RoundCap")
RoundJoin = _enum(Qt, "PenJoinStyle", "RoundJoin")
Antialiasing = _enum(QtGui.QPainter, "RenderHint", "Antialiasing")
SmoothPixmap = _enum(QtGui.QPainter, "RenderHint", "SmoothPixmapTransform")
PointingHand = _enum(Qt, "CursorShape", "PointingHandCursor")
Key_Escape = _enum(Qt, "Key", "Key_Escape")
Key_Return = _enum(Qt, "Key", "Key_Return")
Key_Enter = _enum(Qt, "Key", "Key_Enter")
EchoPassword = _enum(QtWidgets.QLineEdit, "EchoMode", "Password")
EchoNormal = _enum(QtWidgets.QLineEdit, "EchoMode", "Normal")
TrayTrigger = _enum(QtWidgets.QSystemTrayIcon, "ActivationReason", "Trigger")


def exec_app(app: QtWidgets.QApplication) -> int:
    return app.exec_() if hasattr(app, "exec_") else app.exec()


def exec_dialog(dlg: QtWidgets.QDialog) -> int:
    return dlg.exec_() if hasattr(dlg, "exec_") else dlg.exec()


__all__ = [
    "QT_API",
    "QtCore",
    "QtGui",
    "QtWidgets",
    "Qt",
    "WF_Frameless",
    "WF_StayOnTop",
    "WF_Tool",
    "WF_TransparentInput",
    "WF_NoFocus",
    "WF_BypassWM",
    "WA_Translucent",
    "WA_TransparentMouse",
    "WA_ShowWithoutActivating",
    "AlignCenter",
    "AlignLeft",
    "AlignRight",
    "AlignVCenter",
    "NoPen",
    "SolidLine",
    "DashLine",
    "RoundCap",
    "RoundJoin",
    "Antialiasing",
    "SmoothPixmap",
    "PointingHand",
    "Key_Escape",
    "Key_Return",
    "Key_Enter",
    "EchoPassword",
    "EchoNormal",
    "TrayTrigger",
    "exec_app",
    "exec_dialog",
]
