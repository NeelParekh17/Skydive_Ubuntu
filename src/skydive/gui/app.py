"""Native Ubuntu Desktop Application (`tuxdive gui`):
ChatGPT/Gemini-style Main Window + Compact Floating Popover + GNOME System Tray +
Transparent Click-Through Companion & Guide Overlay + Global Ctrl+Space Push-to-Talk.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from collections import deque
import time
from typing import Callable

from ..audio.handsfree import (
    ASK,
    HandsFreeListener,
    StopSpotter,
    VoiceRouter,
    is_local_stt,
    is_stop,
    repeats_request,
    stop_word_stt,
)
from ..audio.recorder import MicRecorder, playback_command
from ..audio.stt import get_stt
from ..audio.spoken import asks_user, spoken_result
from ..audio.tts import LocalSpeaker, preload_tts
from ..brain.live import live_intent
from ..brain.loop import BrainAgent, RunCallbacks
from ..chat_store import ChatMessage
from ..config import Config, data_dir
from ..consent import format_disclosure, record_consent, unaccepted_services
from ..safety.gate import Verdict
from ..types import CompanionState, Message, Mode, OverlayShape
from .. import updater
from ..ubuntu.env import is_wayland, screen_locked, stop_shortcut
from ..ubuntu.hotkeys import GlobalInputMonitor
from .main_window import SkydiveMainWindow
from .onboarding import OnboardingWizard
from .overlay import AnswerCardWindow, CompanionOverlay, ConfirmationPillWindow
from .popover import CommandPopover
from .qt_compat import QtCore, QtGui, QtWidgets, TrayTrigger, exec_app, exec_dialog
from .replay import ReplayDialog
from .sandbox import PracticeSandboxWindow
from .settings import SettingsDialog
from .theme import DARK_QSS, STATE_COLORS, make_app_icon

SAME_STOP_S = 4.0  # both listeners hear the same "stop", one a little later
HOLD_REPLY_S = 8.0  # a reply waits this long for the user to finish talking


def play_chime() -> None:
    """Short sound: TuxDive heard its name and is listening."""
    try:
        subprocess.Popen(
            ["paplay", "--volume=40000", "/usr/share/sounds/freedesktop/stereo/message.oga"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
    except OSError:
        pass


class _QtSignalBridge(QtCore.QObject):
    """Thread-safe signal bridge from background asyncio / XRecord / audio threads to Qt UI thread."""

    state_changed = QtCore.pyqtSignal(object, str)
    step_added = QtCore.pyqtSignal(object)
    token_received = QtCore.pyqtSignal(str)
    side_reply = QtCore.pyqtSignal(int, str)
    answer_received = QtCore.pyqtSignal(str)
    log_added = QtCore.pyqtSignal(str)
    overlay_shape = QtCore.pyqtSignal(object)
    clear_target = QtCore.pyqtSignal(int, int, object)
    companion_move = QtCore.pyqtSignal(int, int, str)
    voice_level = QtCore.pyqtSignal(float)
    run_finished = QtCore.pyqtSignal(bool, str, str)
    confirm_requested = QtCore.pyqtSignal(str, str, object, object, bytes)
    hide_overlay_req = QtCore.pyqtSignal(bool, object)
    ptt_result = QtCore.pyqtSignal(int, str, float)
    system_notice = QtCore.pyqtSignal(str)
    ptt_pressed = QtCore.pyqtSignal()
    voice_heard = QtCore.pyqtSignal(str, float, bool, float)
    stop_heard = QtCore.pyqtSignal()
    voice_timeout = QtCore.pyqtSignal(str)
    ptt_released = QtCore.pyqtSignal()
    update_found = QtCore.pyqtSignal(str)
    update_progress = QtCore.pyqtSignal(str)
    update_finished = QtCore.pyqtSignal(str)


class SkydiveDesktopApp:
    """Orchestrates the full ChatGPT/Gemini-style Ubuntu desktop app + tray + overlay."""

    def __init__(self, config: Config, *, fake: bool = False, compact: bool = False) -> None:
        self.config = config
        self.fake = fake
        self.compact = compact
        self.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["skydive-ubuntu"])
        self.qt_app.setApplicationName("TuxDive")
        self.qt_app.setDesktopFileName("skydive-ubuntu")  # Wayland's name for our windows
        self.qt_app.setQuitOnLastWindowClosed(False)
        self.qt_app.setStyleSheet(DARK_QSS)

        self.bridge = _QtSignalBridge()
        self.speaker = LocalSpeaker(
            enabled=config.speak_replies,
            backend=config.tts_backend,
            voice=config.tts_voice,
            speed=config.tts_speed,
            on_error=self.bridge.system_notice.emit,
        )

        # Dedicated background asyncio loop for streaming LLM + BrainAgent
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self._loop.run_forever, name="skydive-brain-loop", daemon=True)
        self._loop_thread.start()

        self.agent = BrainAgent(config, fake=fake)
        self.agent.executor.on_overlay = lambda shape: self.bridge.overlay_shape.emit(shape)
        self.agent.executor.on_wait_for_mouse = lambda waiting: self.bridge.state_changed.emit(
            CompanionState.PAUSED if waiting else CompanionState.WORKING,
            "Waiting until you stop moving the mouse…" if waiting else "Continuing…",
        )
        self.agent.executor.on_move_companion = lambda x, y, lbl: self.bridge.companion_move.emit(x, y, lbl)
        self.agent.capturer.start_background(fps=2.0)
        self._prewarm_provider()

        self.mic = MicRecorder(on_level=lambda lvl: self.bridge.voice_level.emit(lvl))
        self._current_mode = Mode.parse(config.default_mode)
        self._running = False
        self._replacement = None
        self._progress = "Starting…"
        self._speech_epoch = self._recording_epoch = 0
        self._transcribing = False
        self._chatting = False
        self._chat_updates = None
        self._side_id = 0
        self._side_future = None
        self._quitting = False
        self.voice = VoiceRouter()
        self.listener: HandsFreeListener | None = None
        self._task_text = ""
        self._stop_spotted_at = float("-inf")
        self._one_shot = False  # Talk was clicked while hands-free is off: listen for one request
        self._next_voice_task = ""
        self._voice_task = False  # the running task was spoken hands-free, so follow-ups are welcome
        self._spoken_task = False  # the running task was spoken in any way (also push-to-talk)
        self._task_started = 0.0
        self._line_seq = 0  # the latest line to be spoken; older ones still waiting are dropped
        self._said = ""  # the model's own spoken line, said when the task ends

        # Transparent Overlay, Answer Card, Confirmation Pill, Sandbox
        self.overlay = CompanionOverlay()
        self.answer_card = AnswerCardWindow()
        self.confirm_pill = ConfirmationPillWindow()
        self._sandbox: PracticeSandboxWindow | None = None
        self.agent.capturer.hide_own_windows = self._hide_overlay_for_capture

        # Full ChatGPT/Gemini-style Main Window
        self.main_window = SkydiveMainWindow(
            config,
            on_submit_chat=self.submit_chat,
            on_submit_agent=self.submit_task,
            on_stop=self.emergency_stop,
            on_toggle_mic=self.toggle_mic,
            on_model_changed=self._on_model_changed,
            on_private_app_changed=self._on_private_app_changed,
            on_open_settings=self.open_settings,
            on_open_compact=self.show_compact_popover,
            on_clear_overlay=self._clear_all_overlay,
            on_close=self.quit,
        )

        # Compact Floating Popover (optional quick overlay mode)
        self.popover = CommandPopover(
            config,
            on_submit=self.submit_task,
            on_stop=self.emergency_stop,
            on_toggle_mic=self.toggle_mic,
            on_open_settings=self.open_settings,
            on_open_onboarding=self.open_onboarding,
            on_mode_changed=self._on_mode_changed,
            on_private_app_changed=self._on_private_app_changed,
        )

        # Wire thread-safe Qt signals
        self.bridge.state_changed.connect(self._ui_state)
        self.bridge.step_added.connect(self._ui_step_added)
        self.bridge.token_received.connect(self.main_window.on_token)
        self.bridge.side_reply.connect(self._show_side_reply)
        self.bridge.answer_received.connect(self.main_window.on_answer)
        self.bridge.log_added.connect(self.popover.add_log)
        self.bridge.overlay_shape.connect(self._ui_overlay_shape)
        self.bridge.clear_target.connect(self._ui_clear_target)
        self.agent.executor.clear_target = self._clear_target
        self.bridge.companion_move.connect(self.overlay.move_companion)
        self.bridge.voice_level.connect(self.overlay.set_voice_level)
        self.bridge.voice_level.connect(self.popover.set_level)
        self.popover.txt_ask.textChanged.connect(self._editing_changed)
        self.main_window.txt_input.textChanged.connect(self._editing_changed)
        self.bridge.run_finished.connect(self._ui_run_finished)
        self.bridge.confirm_requested.connect(self._ui_confirm_request)
        self.bridge.hide_overlay_req.connect(self._ui_hide_overlay)
        self.bridge.system_notice.connect(self.main_window.show_system_notice)
        self.bridge.ptt_result.connect(self._ptt_result)
        self.bridge.ptt_pressed.connect(self._start_listening)
        self.bridge.voice_heard.connect(self._ui_voice_heard)
        self.bridge.stop_heard.connect(self._ui_stop_spotted)
        self.bridge.voice_timeout.connect(self._ui_voice_timeout)
        self.bridge.ptt_released.connect(self._finish_listening)
        self.bridge.update_found.connect(self._ui_update_found)
        self.bridge.update_progress.connect(lambda text: self.main_window.show_update(text, busy=True))
        self.bridge.update_finished.connect(self._ui_update_finished)
        self.main_window.btn_update.clicked.connect(self.install_update)
        self.main_window.btn_update_later.clicked.connect(self._postpone_update)
        self.main_window.btn_update_notes.clicked.connect(
            lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(updater.release_page(self._new_version)))
        )

        self._new_version = ""  # a release that can be installed
        self._updating = False
        self._update_told = False
        self._update_timer = QtCore.QTimer()
        self._update_timer.timeout.connect(self._look_for_update)

        # Pre-warm local offline speech models in background so first voice turn & reply are snappy!
        from ..audio import stt as stt_module

        if not fake:
            stt_module.on_device_change = self._speech_device_changed
            stt_module.preload_stt(config.stt, config)
        if not fake and (config.speak_replies or config.hands_free):
            preload_tts(config)

        # GNOME System Tray (ubuntu-appindicators)
        stop_hint = stop_shortcut()
        self.tray = QtWidgets.QSystemTrayIcon(make_app_icon(), self.qt_app)
        self.tray.setToolTip(f"TuxDive — Click to open, Hold {config.talk_shortcut} to talk, {stop_hint} to stop")
        self.tray.activated.connect(self._tray_activated)
        self._build_tray_menu()
        self.tray.show()

        # Global X11 Hotkeys (Push-to-Talk, Double-Esc Kill Switch, Drive Takeover)
        self.monitor = GlobalInputMonitor(
            killswitch=self.agent.killswitch,
            talk_shortcut=config.talk_shortcut,
            on_ptt_press=lambda: self.bridge.ptt_pressed.emit(),
            on_ptt_release=lambda: self.bridge.ptt_released.emit(),
            on_user_takeover=self._on_user_takeover,
            on_user_mouse=lambda clicked: self.agent.executor.user_mouse.used(clicked=clicked),
            synthetic_ts_getter=lambda: self.agent.executor.last_synthetic_ts,
            synthetic_pointer_ts_getter=lambda: self.agent.executor.last_synthetic_pointer_ts,
            synthetic_escape_ts_getter=lambda: self.agent.executor.last_synthetic_escape_ts,
        )
        self.agent.killswitch.on_stop(lambda _reason: self.speaker.stop())
        self.agent.killswitch.on_stop(lambda _reason: self._end_follow_up())
        self.agent.killswitch.on_stop(lambda reason: self.bridge.state_changed.emit(CompanionState.PAUSED, reason))
        if not fake:
            self.monitor.start()
            self._apply_hands_free()
            self._update_timer.start(3600_000)  # daily_check() itself goes online once a day
            QtCore.QTimer.singleShot(5000, self._look_for_update)

    def _build_tray_menu(self) -> None:
        stop_hint = stop_shortcut()
        menu = QtWidgets.QMenu()
        act_main = menu.addAction("Open TuxDive")
        act_main.triggered.connect(self.show_main_window)
        act_pop = menu.addAction("Compact Bar")
        act_pop.triggered.connect(self.show_compact_popover)
        act_stop = menu.addAction(f"Stop ({stop_hint})")
        act_stop.triggered.connect(self.emergency_stop)
        menu.addSeparator()
        act_undo = menu.addAction("Undo Last Step")
        act_undo.triggered.connect(self.undo_last_step)
        act_replay = menu.addAction("Session Replay…")
        act_replay.triggered.connect(self.open_replay)
        act_sandbox = menu.addAction("Practice Sandbox…")
        act_sandbox.triggered.connect(self.open_sandbox)
        act_clear = menu.addAction("Clear Overlay")
        act_clear.triggered.connect(self._clear_all_overlay)
        act_set = menu.addAction("Settings…")
        act_set.triggered.connect(self.open_settings)
        menu.addSeparator()
        self.act_update = menu.addAction("Update TuxDive…")
        self.act_update.triggered.connect(self.install_update)
        self.act_update.setVisible(False)
        act_quit = menu.addAction("Quit")
        act_quit.triggered.connect(self.quit)
        self.tray.setContextMenu(menu)

    def _clear_target(self, x, y):
        # Executor runs this off the UI thread. Missing the acknowledgement means no click.
        done = threading.Event()
        result = []
        self.bridge.clear_target.emit(x, y, (done, result))
        return done.wait(0.5) and result == [True]

    def _ui_clear_target(self, x, y, request):
        done, result = request

        def check():
            bar = self.popover
            result.append(not bar.isVisible() or not bar.frameGeometry().contains(x, y))
            done.set()

        if self.popover.avoid(x, y):
            QtCore.QTimer.singleShot(60, check)
        else:
            check()

    def _hide_overlay_for_capture(self, hidden: bool) -> bool:
        """True if something was on screen, which the desktop still needs a moment to remove."""
        if self._quitting:
            return False
        if threading.current_thread() is threading.main_thread():
            drawn = self.overlay.set_capture_hidden(hidden) | self.popover.set_capture_hidden(hidden)
            self.qt_app.processEvents()
            return drawn
        done = threading.Event()
        drawn_out: list[bool] = []
        self.bridge.hide_overlay_req.emit(hidden, (done, drawn_out))
        if not hidden:
            return False  # nobody waits for it to come back
        done.wait(timeout=0.5)
        return drawn_out != [False]

    def _ui_hide_overlay(self, hidden: bool, reply: tuple[threading.Event, list[bool]]) -> None:
        done, drawn_out = reply
        try:
            drawn_out.append(self.overlay.set_capture_hidden(hidden) | self.popover.set_capture_hidden(hidden))
            self.qt_app.processEvents()
        finally:
            done.set()

    def open_replay(self) -> None:
        parent = self.main_window if self.main_window.isVisible() else self.popover
        dlg = ReplayDialog(parent=parent)
        exec_dialog(dlg)

    def open_sandbox(self) -> None:
        if self._sandbox is None:
            self._sandbox = PracticeSandboxWindow(on_emit_overlay=self._ui_overlay_shape)
        self._sandbox.show()
        self._sandbox.raise_()
        self._sandbox.activateWindow()

    def undo_last_step(self) -> None:
        if self._running:
            self.popover.add_log("Wait for the running task to stop before undoing.")
            return
        if not self.agent.can_undo:
            self.main_window.show_system_notice("Nothing recent that can be undone safely.")
            return
        self.submit_task("undo last step", self._current_mode)

    def _tray_activated(self, reason) -> None:
        if reason == TrayTrigger:
            if self.main_window.isVisible() and not self.main_window.isMinimized():
                self.main_window.hide()
            else:
                self.show_main_window()

    def show_main_window(self) -> None:
        self.popover.hide()
        self.main_window.refresh_running_apps()
        self.main_window.show()
        self.main_window.raise_()
        self.main_window.activateWindow()
        self.main_window.txt_input.setFocus()

    def show_compact_popover(self) -> None:
        self.main_window.hide()
        self.popover.refresh_running_apps()
        self.popover.show_anchored()

    def _prewarm_provider(self) -> None:
        """Let providers with a slow cold start (agy CLI) get ready before the first request."""
        if self.fake:
            return
        for prov in (self.agent.provider, self.agent.grounder):
            prewarm = getattr(prov, "prewarm", None)
            if prewarm is not None:
                asyncio.run_coroutine_threadsafe(prewarm(), self._loop)

    def _reconfigure_agent(self) -> None:
        old_provs = (self.agent.provider, self.agent.grounder)
        self.agent.reconfigure(self.config)
        for old in old_provs:
            if (close := getattr(old, "close", None)) is not None:
                self._loop.call_soon_threadsafe(close)
        self._prewarm_provider()

    def _clear_all_overlay(self) -> None:
        self.overlay.clear_shapes()
        self.answer_card.hide()

    def _handle_say(self, text: str) -> None:
        self.bridge.log_added.emit(f"TuxDive: {text}")
        self._said = text

    def _cancel_side(self):
        self._side_id += 1
        if self._side_future is not None:
            self._side_future.cancel()
            self._side_future = None

    def _ask_side(self, question):
        self._cancel_side()
        ticket = self._side_id
        goal, progress = self._task_text, self._progress
        self.popover.show_reply("Answering your question…")
        async def answer():
            try:
                reply = await self.agent.side_answer(question, goal, progress)
            except Exception:
                reply = "Could not answer that question. The current task is unchanged."
            self.bridge.side_reply.emit(ticket, reply)

        self._side_future = asyncio.run_coroutine_threadsafe(answer(), self._loop)

    def _show_side_reply(self, ticket, reply):
        if ticket != self._side_id or self.agent.killswitch.stopped or not reply:
            return
        self.popover.add_log(reply)
        if self._running or not self.popover.has_question:
            self.popover.show_reply(reply)
        self.popover.follow()

    def _task_begins(self) -> None:
        self._cancel_side()
        self.speaker.stop()
        self._running = True
        self._progress = "Starting…"
        self.agent.hold.clear()
        self.agent.killswitch.reset()  # here and not when the task really starts, so that a stop in between counts
        self._task_started = time.monotonic()
        self._said = ""
        # The last answer would cover part of the screen that this task is about
        self._card_closing = self.answer_card.isVisible()
        self.answer_card.hide()

    def _speak_result(self, ok: bool, summary: str, answer_text: str) -> None:
        spoken, self._spoken_task = self._spoken_task, False
        if not self.speaker.enabled:
            return
        ks = self.agent.killswitch
        line = spoken_result(
            ok,
            summary,
            answer_text,
            said=self._said,
            seconds=time.monotonic() - self._task_started,
            by_voice=spoken,
            stop_reason=(ks.reason or "Stopped") if ks.stopped else "",
        )
        if line and not screen_locked():
            self._speak_when_quiet(line, still=lambda: not self._running)

    def _speak_when_quiet(self, line: str, *, force: bool = False, still: Callable[[], bool] = lambda: True) -> None:
        """Say `line`, but never over the user: wait until they have finished, and drop it if it no longer matters."""
        self._line_seq += 1
        seq = self._line_seq
        give_up = time.monotonic() + HOLD_REPLY_S  # a TV in the room must not hold back a question forever

        if not line:
            return

        def attempt() -> None:
            if seq != self._line_seq or self._quitting or not still():
                return  # something newer is to be said, or the user has moved on
            lst = self.listener
            talking = lst is not None and bool(
                getattr(lst, "speaking", False) or getattr(lst, "pending", 0) or self.voice.mid_request
            )
            if talking and time.monotonic() < give_up:
                QtCore.QTimer.singleShot(100, attempt)
            elif force or not talking:
                self.speaker.speak(line, force=force)

        attempt()

    def _on_model_changed(self, _spec: str) -> None:
        self._reconfigure_agent()
        self.popover.refresh_config(self.config)
        self.main_window.refresh_model_combo()

    def _on_mode_changed(self, mode: Mode) -> None:
        self._current_mode = mode
        self.config.default_mode = mode.value
        self.config.save()

    def _on_private_app_changed(self, app_name: str) -> None:
        self.config.private_mode = bool(app_name)
        self.config.private_app = app_name
        self.config.save()
        self.agent.capturer.set_private_app(app_name or None)
        self.popover.refresh_config(self.config)

    def _editing_changed(self):
        if not self._running or self._chatting:
            return
        if self.popover.txt_ask.text() or self.main_window.txt_input.toPlainText():
            self.agent.hold.editing.set()
            self.popover.show_progress("Editing correction…")
        else:
            self.agent.hold.editing.clear()
            if self.agent.hold.manual.is_set():
                self.popover.show_progress("Paused")

    def _on_user_takeover(self, reason: str) -> None:
        if self.agent.hold.editing.is_set():
            return  # dispatch is already blocked while editing the correction
        if self.agent.executor.admin_running:
            return  # typing the sudo password; Esc twice still stops
        if self._running and self._current_mode == Mode.DRIVE:
            self.agent.killswitch.trigger(f"Paused — {reason}")

    def emergency_stop(self) -> None:
        self._cancel_side()
        self._replacement = None
        self._next_voice_task = ""
        self.speaker.stop()
        self.agent.killswitch.trigger("Stopped by user")
        self.agent.hold.clear()
        self.confirm_pill.answer(False)
        self.monitor.watch_takeover = False
        self.popover.set_running(False)
        self.main_window.set_running(False)
        if not self._running:
            self._ui_state(CompanionState.IDLE, "Ready")

    def _ensure_consent(self) -> bool:
        pending = unaccepted_services(self.config)
        if not pending:
            return True
        parent = self.main_window if self.main_window.isVisible() else self.popover
        msg = format_disclosure(pending, private_app=self.config.private_app if self.config.private_mode else "")
        res = QtWidgets.QMessageBox.question(
            parent,
            "Privacy Disclosure — Accept to Continue",
            msg + "\n\nSend frames and requests to the service(s) above?",
        )
        if res == QtWidgets.QMessageBox.Yes:
            record_consent(pending)
            return True
        return False

    def submit_chat(self, text: str, history: list[ChatMessage], attach_screen: bool) -> bool:
        """ChatGPT / Gemini-style streaming chat with optional live desktop screenshot. False if it did not start."""
        if self._running:
            return False
        if not self.fake and not self._ensure_consent():
            self.main_window.on_finished(False, "Cancelled: privacy disclosure not accepted.", "")
            return False
        self._task_begins()
        self._chatting = True
        updates = self._chat_updates = deque()
        self.main_window.set_running(True)
        self.popover.set_running(True)
        self.popover.pause.hide()

        msg_history = [Message(m.role, m.content) for m in history if m.role in ("user", "assistant")]

        async def _run_chat() -> None:
            cb = RunCallbacks(
                on_state=lambda st, d: self.bridge.state_changed.emit(st, d),
                on_answer=self.bridge.answer_received.emit,
                on_token=lambda ch: self.bridge.token_received.emit(ch),
                on_log=lambda m: self.bridge.log_added.emit(m),
            )
            if self._card_closing:
                await asyncio.sleep(0.3)  # GNOME fades windows out
            res = await self.agent.chat(text, history=msg_history, attach_screen=attach_screen, callbacks=cb, keep_stop=True, updates=updates)
            self.bridge.run_finished.emit(res.ok, res.summary, res.answer_text)

        asyncio.run_coroutine_threadsafe(_run_chat(), self._loop)
        return True

    def submit_task(self, text: str, mode: Mode) -> bool:
        """Computer-use agent execution (Guide / Dry-Run / Background / Drive).

        Submitting text while a task is already running steers it mid-flight. Returns False when the text
        could not be used now, so that the window it was typed in can keep it.
        """
        if is_stop(text):
            self.emergency_stop()
            return True
        if self._running:
            if self._chatting and self._chat_updates is not None and not self.agent.killswitch.stopped:
                self._chat_updates.append(text)
                return True
            if self._chatting or self.agent.killswitch.stopped:
                self.popover.add_log("Still finishing the last request; send this again in a moment.")
                return False
            intent, value = live_intent(text)
            if intent == "question":
                self._ask_side(value)
                return True
            if intent == "status":
                self.popover.follow()
                self.popover.add_log(self._progress)
                self.popover.show_progress(self._progress)
                return True
            if intent == "replace":
                current = self._current_mode
                self.emergency_stop()
                self._replacement = (value, current)
                return True
            if intent == "add":
                self.agent.steer(text)
                self.popover.add_log("Added: " + text)
                self._task_text += " / " + text
                self.popover.show_progress("Added to this task")
                return True
            if self.confirm_pill.waiting:
                self.confirm_pill.answer(False)
            if intent == "pause":
                self.agent.hold.manual.set()
                self.popover.set_paused(True)
                self.popover.show_progress("Paused")
                return True
            if intent == "resume":
                self.agent.hold.editing.clear()
                if not self.agent.hold.manual.is_set():
                    return True
                text = "Resume the current task from a fresh observation. Skip completed steps."
            else:
                self._task_text += " / " + text
            self.agent.steer(text)
            self.agent.hold.manual.clear()
            self.popover.set_paused(False)
            self.popover.add_log(f"Update: {text}")
            self._ui_state(CompanionState.WORKING, "Applying changes…")
            return True
        if not self.fake and not self._ensure_consent():
            self.popover.add_log("Cancelled: privacy disclosure not accepted.")
            self.main_window.on_finished(False, "Cancelled: privacy disclosure not accepted.", "")
            return False
        self._task_begins()
        self._task_text = text
        self._current_mode = mode
        self.popover.set_mode(mode)
        self.popover.set_running(True)
        self.popover.follow()
        self.main_window.set_running(True)
        self.monitor.watch_takeover = mode == Mode.DRIVE

        async def _run() -> None:
            loop = asyncio.get_running_loop()

            async def _confirm(cmd, verdict: Verdict) -> bool:
                fut: asyncio.Future[bool] = loop.create_future()

                def _resolve(approved: bool) -> None:
                    loop.call_soon_threadsafe(lambda: not fut.done() and fut.set_result(approved))

                # Clicking Allow must not count as the user taking over
                self.monitor.watch_takeover = False
                self.bridge.confirm_requested.emit(
                    cmd.describe(), verdict.reason, _resolve, verdict.anchor, verdict.preview
                )
                try:
                    return await fut
                finally:
                    await asyncio.sleep(0.3)
                    self.monitor.watch_takeover = self._running and mode == Mode.DRIVE

            cb = RunCallbacks(
                on_state=lambda st, d: self.bridge.state_changed.emit(st, d),
                on_step=lambda step: self.bridge.step_added.emit(step),
                on_say=self._handle_say,
                on_answer=lambda ans: self.bridge.answer_received.emit(ans),
                on_log=lambda m: self.bridge.log_added.emit(m),
                on_confirm=_confirm,
            )
            if self._card_closing:
                await asyncio.sleep(0.3)  # GNOME fades windows out
            res = await self.agent.run(text, mode=mode, callbacks=cb, keep_stop=True)
            self.bridge.run_finished.emit(res.ok, res.summary, res.answer_text)

        asyncio.run_coroutine_threadsafe(_run(), self._loop)
        return True

    # ---- Hands-free voice ----
    def _apply_hands_free(self) -> None:
        """Start or stop continuous listening to match the settings."""
        self._stop_listener()
        on = self.config.hands_free
        if on and not is_local_stt(self.config.stt):
            on = False
            self.main_window.show_system_notice(
                "Hands-free voice is off: it needs a speech model on this computer (Settings > Voice), "
                "so that room audio never leaves it."
            )
        for win in (self.main_window, self.popover):
            win.mic_idle_text = "● Say “Hey TuxDive”" if on else ("● Talk" if win is self.main_window else "Mic")
            win.set_mic_active(False)
        if on:
            self._start_listener()

    def _start_listener(self) -> None:
        stt = get_stt(self.config.stt, self.config)
        playback = playback_command() if self.config.barge_in else None
        barge_in = playback is not None

        def muted() -> bool:
            """Not listening to itself: without knowing what the speakers play, it is deaf while TuxDive speaks."""
            return self.mic.is_recording or (self.speaker.speaking and not barge_in)

        def transcribe(pcm: bytes, rate: int) -> str:
            return asyncio.run(asyncio.wait_for(stt.transcribe(pcm, rate), timeout=30.0))

        self.listener = HandsFreeListener(
            transcribe=transcribe,
            on_text=self.bridge.voice_heard.emit,
            on_tick=self._voice_tick,
            on_error=self.bridge.system_notice.emit,
            is_muted=muted,
            quick_replies=lambda: (
                self.confirm_pill.waiting or (self._running and not self._takes_next())
            ) and not self.voice.armed,
            is_complete=self.voice.complete,
            on_level=lambda lvl: self.voice.listening and self.bridge.voice_level.emit(lvl),
            on_speech_start=(self.speaker.interrupt if barge_in else None),  # the user talks: be quiet and listen
            on_nothing=self.speaker.resume,  # it was only a noise
            own_speech=lambda: self.speaker.text if self.speaker.speaking else "",
            own_audible=lambda: self.speaker.audible,
            playback=playback,
            echo_cancel=True,  # for StopSpotter; the listener removes TuxDive's voice itself, see audio/echo.py
            use_cancelled=False,
        )
        self.listener.start()
        self.spotter = StopSpotter(
            transcribe=transcribe if self.config.stt.startswith("fake") else stop_word_stt(transcribe),
            on_stop=self.bridge.stop_heard.emit,
            busy=lambda: self._running and not self.mic.is_recording,
            speaking=lambda: self.speaker.text if self.speaker.speaking else "",
        )
        self.spotter.start()
        self.speaker.sink = self.listener.echo_cancel_sink
        if self.config.barge_in and not barge_in:
            self.main_window.show_system_notice(
                "Talking over TuxDive is off: it needs `parecord` (sudo apt install pulseaudio-utils)."
            )

    def _takes_next(self) -> bool:
        """During a spoken task the conversation stays open: what is said is the next request or a correction, also
        without the wake phrase. It must count from the first second on, or the user talks to a deaf assistant."""
        return (
            self._running
            and self._voice_task
            and not self._chatting
            and self.config.hands_free
            and self.config.follow_up_seconds > 0
        )

    def _stop_listener(self) -> None:
        self._one_shot = False
        self.voice.disarm()
        if self.listener is not None:
            self.speaker.sink = ""
            self.spotter.stop()
            self.listener.stop()
            self.listener = None

    def _voice_tick(self) -> None:
        """Audio thread: end the wait for a request, but never while someone is still talking."""
        lst = self.listener
        if lst is None or not (self.voice.armed_until or self.voice.follow_until):
            return
        if self.speaker.speaking:  # the wait starts after TuxDive's own words
            if self.voice.armed_until:
                self.voice.arm()
            if self.voice.follow_until:
                self.voice.follow(self.config.follow_up_seconds)
        elif lst.speaking or lst.pending:
            self.voice.hold_open()
        elif (held := self.voice.expired()) is not None:
            self.bridge.voice_timeout.emit(held)

    def _show_armed(self, detail: str = "Listening…", *, show_cursor: bool = True) -> None:
        self.popover.follow()
        self.popover.set_mic_active(True)
        self.main_window.set_mic_active(True)
        if show_cursor:
            px, py = self.agent.executor.pointer_position()
            self.overlay.move_companion(px, py, "Listening…")
        self._ui_state(CompanionState.LISTENING, detail, show_cursor=show_cursor)

    def _ui_voice_timeout(self, held: str) -> None:
        self.popover.set_mic_active(False)
        self.main_window.set_mic_active(False)
        if held:
            self._voice_command(held, 0.0)
        elif not self._running:
            on = self.listener is not None and self.config.hands_free
            self._ui_state(CompanionState.IDLE, "Say “Hey TuxDive” to continue" if on else "Ready")
        if self._one_shot:
            self._stop_listener()

    def _ui_voice_heard(self, text: str, stt_ms: float, continues: bool = False, loudness: float = 0.0) -> None:
        if self.listener is None:
            return
        if is_stop(text) and not self._running and time.monotonic() - self._stop_spotted_at < SAME_STOP_S:
            self._note_voice("same-stop", text, stt_ms)
            return  # it has ended the task already; a second one would end the conversation too
        action, said = self.voice.route(
            text,
            busy=self._running,
            confirming=self.confirm_pill.waiting,
            continues=continues,
            take_next=self._takes_next(),
            loudness=loudness,
        )
        self._note_voice(action, text, stt_ms)
        if action in {"ignore", "quiet", "unsure"}:
            self.speaker.resume()  # a cough or a stray word must not end an answer halfway
        if action in {"ignore", "quiet"}:
            return  # not for TuxDive: dropped, never logged
        if not self._one_shot and screen_locked():
            self.voice.disarm()
            self._ui_voice_timeout("")
            return  # nobody should be able to talk to a locked computer
        if action == "unsure" and self._running:
            return  # the task's own state stays on screen
        if action == "unsure":
            self._show_armed(f"Heard “{said[:30]}”, not sure what to do with it")  # shown only, never logged
        elif action == "no" and not self.confirm_pill.waiting:
            self._show_armed("Okay, not doing that. Listening…")
        elif action in {"yes", "no"}:
            self.confirm_pill.answer(action == "yes")
        elif action == "stop":
            self._voice_stop()
        elif action == "ask":
            self._show_armed(f"“{said[:40]}”: yes or no?")
            self._speak_when_quiet(ASK, force=True)
        elif action == "armed":
            self._show_armed(f"{said[-30:]} …" if said else "Listening…")
            play_chime()
        elif action == "steer" and (self._chatting or self.agent.killswitch.stopped):
            self._ui_voice_timeout("")
            self._voice_command(said, stt_ms)  # starts as soon as the current answer is finished
        elif action == "steer":
            self._ui_voice_timeout("")
            self.popover.add_log(f"Voice steer ({stt_ms:.0f} ms): “{said}”")
            self.submit_task(said, self._current_mode)
        else:
            self._ui_voice_timeout("")
            self._voice_command(said, stt_ms)

    def _speech_device_changed(self, device: str) -> None:
        """Any thread: speech recognition is many times slower without the graphics card, so say why."""
        self.bridge.system_notice.emit(
            "The graphics card is full, so understanding speech is slower for now. "
            "TuxDive switches back by itself when another app frees some of its memory."
            if device == "cpu"
            else "Speech recognition is back on the graphics card and fast again."
        )

    def _note_voice(self, action: str, text: str, stt_ms: float) -> None:
        """What became of each thing heard, to find out why something was missed. Never the words themselves."""
        if self.fake:
            return
        from ..audio.stt import current_device

        path = data_dir() / "voice.log"
        try:
            if path.exists() and path.stat().st_size > 200_000:
                path.write_text("")
            with path.open("a") as f:
                f.write(
                    f"{time.strftime('%F %T')} {action} words={len(text.split())} stt_ms={stt_ms:.0f} device={current_device() or '-'} busy={int(self._running)} "
                    f"voice_task={int(self._voice_task)} following={int(self.voice.following)} speaking={int(self.speaker.speaking)}\n"
                )
        except OSError:
            pass

    def _ui_stop_spotted(self) -> None:
        self._stop_spotted_at = time.monotonic()
        self._voice_stop()

    def _voice_stop(self) -> None:
        """Said "stop": silence at once, and the running task ends."""
        spoken_task = self._voice_task
        self.voice.disarm()
        self.emergency_stop()
        self._voice_task = spoken_task and self._running  # "stop" ends the task, not the conversation
        self._ui_voice_timeout("")

    def _voice_command(self, text: str, stt_ms: float) -> None:
        self.popover.add_log(f"Voice ({stt_ms:.0f} ms): “{text}”")
        if self._running and not self.agent.killswitch.stopped and repeats_request(text, self._task_text):
            self._ui_state(CompanionState.WORKING, "Already on it…")
            return
        if self._running:
            if self._chatting and self._chat_updates is not None and not self.agent.killswitch.stopped:
                self._chat_updates.append(text)
                return
            if not self._chatting and not self.agent.killswitch.stopped and live_intent(text)[0] != "correct":
                self.submit_task(text, self._current_mode)
                return
            # Starts when the current task ends; a second sentence belongs to it as well
            self._next_voice_task = f"{self._next_voice_task.rstrip(' .')}. {text}" if self._next_voice_task else text
            self.agent.next_waiting = True
            self._ui_state(CompanionState.WORKING, "Next: " + self._next_voice_task[:30])
            return
        self._start_voice_task(text, stt_ms)

    def _start_voice_task(self, text: str, stt_ms: float) -> None:
        self._ui_transcript_ready(text, stt_ms)
        self._voice_task = self._running and not self._one_shot

    def _end_follow_up(self) -> None:
        """Esc twice, Stop or taking over the mouse also ends listening without the phrase (any thread)."""
        self._voice_task = False
        self._speech_epoch += 1
        self.agent.hold.clear()
        self._replacement = None
        self._next_voice_task = ""
        if self.voice.follow_until:
            self.voice.disarm()
            self.bridge.voice_timeout.emit("")

    def toggle_mic(self) -> None:
        """Talk button: one click, then the request is sent when the speaker stops talking."""
        if self.mic.is_recording:
            self._finish_listening()
        elif self.voice.listening:
            self.voice.disarm()
            self._ui_voice_timeout("")
        else:
            self.speaker.stop()
            if self.listener is None:
                try:
                    self._start_listener()
                except Exception as exc:
                    self.main_window.show_system_notice(f"Voice error: {exc}")
                    return
                self._one_shot = True
            self.voice.arm()
            self._show_armed()

    def _start_listening(self) -> None:
        if self.mic.is_recording or self._transcribing:
            return
        self.speaker.stop()
        try:
            if self._running and not self._chatting:
                self.agent.hold.speech.set()
            self._recording_epoch = self._speech_epoch
            self.mic.start()
        except Exception as exc:
            self.agent.hold.speech.clear()
            self.popover.add_log(f"Mic error: {exc}")
            return
        self.popover.follow()
        self.popover.set_mic_active(True)
        self.main_window.set_mic_active(True)
        px, py = self.agent.executor.pointer_position()
        self.overlay.move_companion(px, py, "Listening…")
        self._ui_state(CompanionState.LISTENING, "Listening…")

    def _finish_listening(self) -> None:
        if not self.mic.is_recording:
            return
        pcm, rate = self.mic.stop()
        self.popover.set_mic_active(False)
        self.main_window.set_mic_active(False)
        if len(pcm) < 3200:
            self.agent.hold.speech.clear()
            self._ui_state(CompanionState.IDLE, "Ready")
            return
        self._ui_state(CompanionState.THINKING, "Transcribing speech…")

        epoch = self._recording_epoch
        if epoch != self._speech_epoch:
            return
        self._transcribing = True
        # CPU language detection can exceed the English-only timeout on a cold start.
        timeout = 45.0 if is_local_stt(self.config.stt) and self.config.stt_language != "en" else 15.0

        async def _transcribe() -> None:
            import time as _time

            t0 = _time.perf_counter()
            try:
                stt = get_stt(self.config.stt, self.config)
                text = await asyncio.wait_for(stt.transcribe(pcm, rate), timeout=timeout)
                stt_ms = (_time.perf_counter() - t0) * 1000.0
                if not text:
                    self.bridge.ptt_result.emit(epoch, "", 0.0)
                    self.bridge.state_changed.emit(CompanionState.IDLE, "Speech unclear — try again")
                    return
                self.bridge.log_added.emit(f'Voice ({stt_ms:.0f} ms): “{text}”')
                self.bridge.ptt_result.emit(epoch, text, stt_ms)
                return
            except asyncio.TimeoutError:
                err_msg = f"Speech-to-text ({self.config.stt}) timed out after {timeout:g}s."
                self.bridge.log_added.emit(err_msg)
                self.bridge.state_changed.emit(CompanionState.ERROR, err_msg)
                self.bridge.system_notice.emit(err_msg)
            except Exception as exc:
                err_msg = str(exc)
                self.bridge.log_added.emit(f"STT error: {err_msg}")
                self.bridge.state_changed.emit(CompanionState.ERROR, err_msg[:80])
                self.bridge.system_notice.emit(f"Voice error: {err_msg}")

            self.bridge.ptt_result.emit(epoch, "", 0.0)

        asyncio.run_coroutine_threadsafe(_transcribe(), self._loop)

    def _ptt_result(self, epoch, text, ms):
        self._transcribing = False
        if epoch != self._speech_epoch:
            return
        try:
            if text:
                self._ui_transcript_ready(text, ms)
        finally:
            self.agent.hold.speech.clear()

    def _ui_transcript_ready(self, text: str, stt_ms: float) -> None:
        if is_stop(text):
            self._voice_stop()
            return
        if self._running:
            self.submit_task(text, self._current_mode)
            return
        self._ui_state(CompanionState.WORKING, f'Heard ({stt_ms:.0f} ms): "{text[:45]}"')
        if self.main_window.isVisible():
            self.main_window.submit_user_message(text)
        else:
            self.submit_task(text, self._current_mode)
        self._spoken_task = self._running

    def _ui_state(self, state: CompanionState, detail: str, *, show_cursor: bool = True) -> None:
        if self._running and detail and state == CompanionState.WORKING:
            self._progress = detail
        if self.agent.hold.manual.is_set() and state not in (CompanionState.LISTENING, CompanionState.ERROR):
            self.popover.show_progress("Paused")
        else:
            self.popover.set_state(state, detail)
        self.main_window.set_state(state, detail)
        if show_cursor:
            self.overlay.set_companion_state(state, detail)
        self.tray.setIcon(make_app_icon(STATE_COLORS.get(state, "#F97316") if state != CompanionState.IDLE else "#F97316"))

    def _ui_step_added(self, step) -> None:
        self._progress = f"{step.status}: {step.command}"
        self.popover.add_step(step)
        self.main_window.on_step(step)

    def _ui_overlay_shape(self, shape: OverlayShape) -> None:
        if shape.kind == "answer":
            # Show floating AnswerCard only when main chat window isn't focused in front
            if not self.main_window.isActiveWindow() and not self.popover.isVisible():
                self.answer_card.show_answer(shape.label)
        else:
            self.overlay.add_shape(shape)

    def _ui_confirm_request(
        self,
        cmd_desc: str,
        reason: str,
        resolve_cb,
        anchor=None,
        preview: bytes = b"",
    ) -> None:
        self.confirm_pill.ask(cmd_desc, reason, resolve_cb, timeout_s=60, anchor=anchor, preview=preview)
        if self.listener is not None and self.config.hands_free:
            self._speak_when_quiet(f"{reason[:280]} {ASK}", force=True, still=lambda: self.confirm_pill.waiting)

    def _ui_run_finished(self, ok: bool, summary: str, answer_text: str) -> None:
        self.overlay.set_companion_state(CompanionState.IDLE)
        chat_reply = self._chatting
        self._running = self._chatting = False
        self.agent.hold.editing.clear()
        self.monitor.watch_takeover = False
        self.popover.set_running(False)
        self.popover.add_log(("✓ " if ok else "✕ ") + summary)
        self.main_window.on_finished(ok, summary, answer_text)
        reply = (answer_text or summary).strip()
        was_voice, self._voice_task = self._voice_task, False
        hands_free = self.listener is not None and self.config.hands_free
        late = self.agent.take_unread_steering()
        updates, self._chat_updates = self._chat_updates, None
        if chat_reply and updates and not self.agent.killswitch.stopped:
            # A message that arrived between stream completion and Qt handling this event stays chat-only.
            self.submit_chat(" ".join(updates), self.main_window.current_thread.messages, False)
            return
        if self._replacement:
            text, mode = self._replacement
            self._replacement = None
            if not screen_locked():
                self.submit_task(text, mode)
            return
        if late and not self.agent.killswitch.stopped:
            # A correction that arrived after the task had ended, but before this window knew
            if self.submit_task(late, self._current_mode):
                self._voice_task = was_voice
                self._spoken_task = was_voice
                return
        if self._next_voice_task:
            text, self._next_voice_task = self._next_voice_task, ""
            self._start_voice_task(text, 0.0)
            if answer_text and ok and was_voice and self.speaker.enabled and not screen_locked():
                # The user asked something: the next task must not swallow the answer
                self._speak_when_quiet(spoken_result(True, summary, answer_text, by_voice=True))
            return
        if (not chat_reply or self.popover.isVisible()) and reply:
            self.popover.show_reply(reply, asks_user(reply))
            if asks_user(reply):
                self.popover.follow()
        self._speak_result(ok, summary, answer_text)
        follow = hands_free and was_voice and self.config.follow_up_seconds > 0
        if follow:
            self.voice.follow(self.config.follow_up_seconds)
        # Passive follow-up keeps the mic indicators without restoring the task cursor.
        if hands_free and asks_user(reply):
            self.voice.arm()
            self._show_armed("Listening for your answer…", show_cursor=False)
        elif follow:
            self._show_armed("Listening for your next request…", show_cursor=False)

    def open_settings(self) -> None:
        parent = self.main_window if self.main_window.isVisible() else self.popover
        dlg = SettingsDialog(self.config, parent=parent)
        if exec_dialog(dlg):
            from ..audio.stt import preload_stt

            self._reconfigure_agent()
            if self.config.default_mode != "chat":
                self._current_mode = Mode.parse(self.config.default_mode)
            self.agent.capturer.set_private_app(self.config.private_app if self.config.private_mode else None)
            self.speaker.configure(
                enabled=self.config.speak_replies,
                backend=self.config.tts_backend,
                voice=self.config.tts_voice,
                speed=self.config.tts_speed,
            )
            self.monitor.set_talk_shortcut(self.config.talk_shortcut)
            self.popover.refresh_config(self.config)
            self.main_window.sync_config()
            if not self.fake:
                preload_stt(self.config.stt, self.config)
            if not self.fake and (self.config.speak_replies or self.config.hands_free):
                preload_tts(self.config)
            self._apply_hands_free()

    def open_onboarding(self) -> None:
        def _run_demo() -> None:
            old = self.config.provider
            self.config.provider = "fake:demo"
            self._reconfigure_agent()
            self.submit_task("Show me the offline demo", Mode.DRY_RUN)
            self.config.provider = old

        parent = self.main_window if self.main_window.isVisible() else self.popover
        wiz = OnboardingWizard(
            self.config,
            on_try_demo=_run_demo,
            on_open_sandbox=self.open_sandbox,
            parent=parent,
        )
        if exec_dialog(wiz):
            self._reconfigure_agent()
            self.popover.refresh_config(self.config)
            self.main_window.refresh_model_combo()

    def run(self) -> int:
        if self.compact:
            self.popover.show_anchored()
        else:
            self.show_main_window()
        return exec_app(self.qt_app)

    # ---- New versions ----
    def _look_for_update(self) -> None:
        if not self.config.check_updates or self._updating or self._quitting:
            return

        def check() -> None:
            if version := updater.daily_check():
                self.bridge.update_found.emit(version)

        threading.Thread(target=check, name="skydive-update-check", daemon=True).start()

    def _ui_update_found(self, version: str) -> None:
        if self._updating:
            return
        self._new_version = version
        self.act_update.setText(f"Update to {version}…")
        self.act_update.setVisible(True)
        if updater.is_postponed(version):
            return
        self.main_window.show_update(f"Version {version} is available.")
        if not self._update_told and not self.main_window.isVisible():
            self._update_told = True
            self.tray.showMessage("TuxDive", f"Version {version} is available. Update it from this icon's menu.")

    def _postpone_update(self) -> None:
        updater.postpone(self._new_version)
        self.main_window.update_bar.setVisible(False)

    def install_update(self) -> None:
        """One click: download, check, ask for the password, install and start again."""
        if self._updating or not self._new_version:
            return
        if not self.main_window.isVisible():
            self.show_main_window()  # the progress is shown there
        if self._running:
            self.main_window.show_update("TuxDive is busy. Stop the task or let it finish, then update.")
            return
        self._updating = True
        version = self._new_version
        self.main_window.show_update(f"Updating to {version}…", busy=True)

        def work() -> None:
            error = ""
            try:
                updater.install(version, self.bridge.update_progress.emit)
            except updater.UpdateError as exc:
                error = str(exc)
            except Exception as exc:
                error = f"The update failed: {exc}"
            self.bridge.update_finished.emit(error)

        threading.Thread(target=work, name="skydive-update", daemon=True).start()

    def _ui_update_finished(self, error: str) -> None:
        self._updating = False
        if error:
            self.main_window.show_update(error)
            return
        self.main_window.show_update("Updated. Starting again…", busy=True)
        self._restart_when_idle()

    def _restart_when_idle(self) -> None:
        if self._quitting:
            return
        if self._running:  # a request came in during the update: it is not cut off
            QtCore.QTimer.singleShot(1000, self._restart_when_idle)
            return
        updater.restart(*(["--compact"] if self.compact else []))
        self.quit()

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self._stop_listener()
        if self.mic.is_recording:
            self.mic.stop()
        self.emergency_stop()
        self.monitor.stop()
        self.agent.capturer.stop_background()
        self.overlay.close()
        self.answer_card.close()
        self.confirm_pill.close()
        if self._sandbox is not None:
            self._sandbox.close()
        self.popover.close()
        self.main_window.close()
        self.tray.hide()
        if self._loop.is_running():
            if (close := getattr(self.agent.provider, "close", None)) is not None:
                self._loop.call_soon_threadsafe(close)
            self._loop.call_soon_threadsafe(self._loop.stop)
        self.qt_app.quit()


def _xwayland_reachable() -> bool:
    disp = os.environ.get("DISPLAY", "")
    if not disp or not disp.startswith(":"):
        return False
    num = disp[1:].split(".", 1)[0]
    if not num.isdigit():
        return False
    sock_path = f"/tmp/.X11-unix/X{num}"
    if not os.path.exists(sock_path):
        return False
    try:
        res = subprocess.run(
            [sys.executable, "-c", "from Xlib import display; display.Display().close()"],
            capture_output=True,
            timeout=1.5,
        )
        return res.returncode == 0
    except Exception:
        return False


def choose_qt_platform() -> None:
    # On GNOME Wayland, XWayland (`xcb`) lets frameless confirmation pills place themselves
    # at exact target coordinates; fall back cleanly to native `wayland` when XWayland isn't up.
    if is_wayland() and not os.environ.get("QT_QPA_PLATFORM"):
        os.environ["QT_QPA_PLATFORM"] = "xcb" if _xwayland_reachable() else "wayland"


def launch_gui(config: Config | None = None, *, fake: bool = False, compact: bool = False) -> int:
    choose_qt_platform()
    app = SkydiveDesktopApp(config or Config.load(), fake=fake, compact=compact)
    return app.run()
