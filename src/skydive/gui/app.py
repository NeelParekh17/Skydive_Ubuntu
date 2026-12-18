"""Native Ubuntu Desktop Application (`skydive gui`):
ChatGPT/Gemini-style Main Window + Compact Floating Popover + GNOME System Tray +
Transparent Click-Through Companion & Guide Overlay + Global Ctrl+Space Push-to-Talk.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time

from ..audio.handsfree import HandsFreeListener, StopSpotter, VoiceRouter, is_local_stt, is_stop, stop_word_stt
from ..audio.recorder import MicRecorder
from ..audio.stt import get_stt
from ..audio.spoken import spoken_result
from ..audio.tts import LocalSpeaker, preload_tts
from ..brain.loop import BrainAgent, RunCallbacks
from ..chat_store import ChatMessage
from ..config import Config
from ..consent import format_disclosure, record_consent, unaccepted_services
from ..safety.gate import Verdict
from ..types import CompanionState, Message, Mode, OverlayShape
from ..ubuntu.env import is_wayland, screen_locked, stop_shortcut
from ..ubuntu.hotkeys import GlobalInputMonitor
from .main_window import SkydiveMainWindow
from .onboarding import OnboardingWizard
from .overlay import AnswerCardWindow, CompanionOverlay, ConfirmationPillWindow
from .popover import CommandPopover
from .qt_compat import QtCore, QtWidgets, TrayTrigger, exec_app, exec_dialog
from .replay import ReplayDialog
from .sandbox import PracticeSandboxWindow
from .settings import SettingsDialog
from .theme import DARK_QSS, STATE_COLORS, make_app_icon


def play_chime() -> None:
    """Short sound: Skydive heard its name and is listening."""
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
    answer_received = QtCore.pyqtSignal(str)
    log_added = QtCore.pyqtSignal(str)
    overlay_shape = QtCore.pyqtSignal(object)
    companion_move = QtCore.pyqtSignal(int, int, str)
    voice_level = QtCore.pyqtSignal(float)
    run_finished = QtCore.pyqtSignal(bool, str, str)
    confirm_requested = QtCore.pyqtSignal(str, str, object, object, bytes)
    hide_overlay_req = QtCore.pyqtSignal(bool, object)
    transcript_ready = QtCore.pyqtSignal(str, float)
    system_notice = QtCore.pyqtSignal(str)
    ptt_pressed = QtCore.pyqtSignal()
    voice_heard = QtCore.pyqtSignal(str, float)
    stop_heard = QtCore.pyqtSignal()
    voice_timeout = QtCore.pyqtSignal(str)
    ptt_released = QtCore.pyqtSignal()


class SkydiveDesktopApp:
    """Orchestrates the full ChatGPT/Gemini-style Ubuntu desktop app + tray + overlay."""

    def __init__(self, config: Config, *, fake: bool = False, compact: bool = False) -> None:
        self.config = config
        self.fake = fake
        self.compact = compact
        self.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["skydive-ubuntu"])
        self.qt_app.setApplicationName("Skydive Ubuntu")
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
        self._chatting = False  # what runs is a chat answer, which cannot be steered
        self._quitting = False
        self.voice = VoiceRouter()
        self.listener: HandsFreeListener | None = None
        self._one_shot = False  # Talk was clicked while hands-free is off: listen for one request
        self._next_voice_task = ""
        self._voice_task = False  # the running task was spoken hands-free, so follow-ups are welcome
        self._spoken_task = False  # the running task was spoken in any way (also push-to-talk)
        self._task_started = 0.0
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
        self.bridge.answer_received.connect(self.main_window.on_answer)
        self.bridge.log_added.connect(self.popover.add_log)
        self.bridge.overlay_shape.connect(self._ui_overlay_shape)
        self.bridge.companion_move.connect(self.overlay.move_companion)
        self.bridge.voice_level.connect(self.overlay.set_voice_level)
        self.bridge.run_finished.connect(self._ui_run_finished)
        self.bridge.confirm_requested.connect(self._ui_confirm_request)
        self.bridge.hide_overlay_req.connect(self._ui_hide_overlay)
        self.bridge.transcript_ready.connect(self._ui_transcript_ready)
        self.bridge.system_notice.connect(self.main_window.show_system_notice)
        self.bridge.ptt_pressed.connect(self._start_listening)
        self.bridge.voice_heard.connect(self._ui_voice_heard)
        self.bridge.stop_heard.connect(self._voice_stop)
        self.bridge.voice_timeout.connect(self._ui_voice_timeout)
        self.bridge.ptt_released.connect(self._finish_listening)

        # Pre-warm local offline speech models in background so first voice turn & reply are snappy!
        from ..audio.stt import preload_stt

        if not fake:
            preload_stt(config.stt, config)
        if not fake and (config.speak_replies or config.hands_free):
            preload_tts(config)

        # GNOME System Tray (ubuntu-appindicators)
        stop_hint = stop_shortcut()
        self.tray = QtWidgets.QSystemTrayIcon(make_app_icon(), self.qt_app)
        self.tray.setToolTip(f"Skydive Ubuntu — Click to open, Hold {config.talk_shortcut} to talk, {stop_hint} to stop")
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

    def _build_tray_menu(self) -> None:
        stop_hint = stop_shortcut()
        menu = QtWidgets.QMenu()
        act_main = menu.addAction("Open Skydive")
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
        act_quit = menu.addAction("Quit")
        act_quit.triggered.connect(self.quit)
        self.tray.setContextMenu(menu)

    def _hide_overlay_for_capture(self, hidden: bool) -> bool:
        """True if something was on screen, which the desktop still needs a moment to remove."""
        if self._quitting:
            return False
        if threading.current_thread() is threading.main_thread():
            drawn = self.overlay.set_capture_hidden(hidden)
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
            drawn_out.append(self.overlay.set_capture_hidden(hidden))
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
        self.bridge.log_added.emit(f"Skydive: {text}")
        self._said = text

    def _task_begins(self) -> None:
        self.speaker.stop()
        self._running = True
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
            self.speaker.speak(line)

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

    def _on_user_takeover(self, reason: str) -> None:
        if self.agent.executor.admin_running:
            return  # typing the sudo password; Esc twice still stops
        if self._running and self._current_mode == Mode.DRIVE:
            self.agent.killswitch.trigger(f"Paused — {reason}")

    def emergency_stop(self) -> None:
        self._next_voice_task = ""
        self.speaker.stop()
        self.agent.killswitch.trigger("Stopped by user")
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
        self.main_window.set_running(True, can_steer=False)
        self.popover.set_running(True, can_steer=False)

        msg_history = [Message(m.role, m.content) for m in history if m.role in ("user", "assistant")]

        async def _run_chat() -> None:
            cb = RunCallbacks(
                on_state=lambda st, d: self.bridge.state_changed.emit(st, d),
                on_token=lambda ch: self.bridge.token_received.emit(ch),
                on_log=lambda m: self.bridge.log_added.emit(m),
            )
            if self._card_closing:
                await asyncio.sleep(0.3)  # GNOME fades windows out
            res = await self.agent.chat(text, history=msg_history, attach_screen=attach_screen, callbacks=cb, keep_stop=True)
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
            if self._chatting or self.agent.killswitch.stopped:
                self.popover.add_log("Still finishing the last request; send this again in a moment.")
                return False
            self.agent.steer(text)
            self.popover.add_log(f"Steer: {text}")
            self._ui_state(CompanionState.WORKING, f"Steering: {text[:36]}")
            return True
        if not self.fake and not self._ensure_consent():
            self.popover.add_log("Cancelled: privacy disclosure not accepted.")
            self.main_window.on_finished(False, "Cancelled: privacy disclosure not accepted.", "")
            return False
        self._task_begins()
        self._current_mode = mode
        self.popover.set_running(True)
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
            win.mic_idle_text = "● Say “Hey Skydive”" if on else ("● Talk" if win is self.main_window else "Mic")
            win.set_mic_active(False)
        if on:
            self._start_listener()

    def _start_listener(self) -> None:
        stt = get_stt(self.config.stt, self.config)
        barge_in = bool(self.config.barge_in)

        def muted() -> bool:
            """Not listening to itself: only echo cancellation makes it safe to listen while Skydive speaks."""
            return self.mic.is_recording or (self.speaker.speaking and not (barge_in and self.speaker.echo_cancelled))

        def transcribe(pcm: bytes, rate: int) -> str:
            return asyncio.run(asyncio.wait_for(stt.transcribe(pcm, rate), timeout=30.0))

        self.listener = HandsFreeListener(
            transcribe=transcribe,
            on_text=self.bridge.voice_heard.emit,
            on_tick=self._voice_tick,
            on_error=self.bridge.system_notice.emit,
            is_muted=muted,
            quick_replies=lambda: (self._running or self.confirm_pill.waiting) and not self.voice.armed,
            on_level=lambda lvl: self.voice.listening and self.bridge.voice_level.emit(lvl),
            on_speech_start=(self.speaker.stop if barge_in else None),
            echo_cancel=True,
            use_cancelled=barge_in,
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
        if barge_in and not self.speaker.sink:
            self.main_window.show_system_notice(
                "Interrupting Skydive by voice is off: the sound server has no echo cancellation."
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
        if self.speaker.speaking:  # the wait starts after Skydive's own words
            if self.voice.armed_until:
                self.voice.arm()
            if self.voice.follow_until:
                self.voice.follow(self.config.follow_up_seconds)
        elif lst.speaking or lst.pending:
            self.voice.hold_open()
        elif (held := self.voice.expired()) is not None:
            self.bridge.voice_timeout.emit(held)

    def _show_armed(self, detail: str = "Listening…") -> None:
        self.popover.set_mic_active(True)
        self.main_window.set_mic_active(True)
        px, py = self.agent.executor.pointer_position()
        self.overlay.move_companion(px, py, "Listening…")
        self._ui_state(CompanionState.LISTENING, detail)

    def _ui_voice_timeout(self, held: str) -> None:
        self.popover.set_mic_active(False)
        self.main_window.set_mic_active(False)
        if held:
            self._voice_command(held, 0.0)
        elif not self._running:
            on = self.listener is not None and self.config.hands_free
            self._ui_state(CompanionState.IDLE, "Say “Hey Skydive” to continue" if on else "Ready")
        if self._one_shot:
            self._stop_listener()

    def _ui_voice_heard(self, text: str, stt_ms: float) -> None:
        if self.listener is None:
            return
        action, said = self.voice.route(text, busy=self._running, confirming=self.confirm_pill.waiting)
        if action == "ignore":
            return  # not for Skydive: dropped, never logged
        if not self._one_shot and screen_locked():
            self.voice.disarm()
            self._ui_voice_timeout("")
            return  # nobody should be able to talk to a locked computer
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
            self.speaker.speak("Yes or no?", force=True)
        elif action == "armed":
            self._show_armed(f"{said[-30:]} …" if said else "Listening…")
            play_chime()
        elif action == "steer" and (self._chatting or self.agent.killswitch.stopped):
            self._ui_voice_timeout("")
            self._voice_command(said, stt_ms)  # starts as soon as the current answer is finished
        elif action == "steer":
            self._ui_voice_timeout("")
            self.popover.add_log(f"Voice steer ({stt_ms:.0f} ms): “{said}”")
            self.agent.steer(said)
            self._ui_state(CompanionState.WORKING, f"Steering: {said[:36]}")
        else:
            self._ui_voice_timeout("")
            self._voice_command(said, stt_ms)

    def _voice_stop(self) -> None:
        """Said "stop": silence at once, and the running task ends."""
        spoken_task = self._voice_task
        self.voice.disarm()
        self.emergency_stop()
        self._voice_task = spoken_task and self._running  # "stop" ends the task, not the conversation
        self._ui_voice_timeout("")

    def _voice_command(self, text: str, stt_ms: float) -> None:
        self.popover.add_log(f"Voice ({stt_ms:.0f} ms): “{text}”")
        if self._running:
            self._next_voice_task = text  # starts when the current task ends
            self._ui_state(CompanionState.WORKING, "Next: " + text[:30])
            return
        self._start_voice_task(text, stt_ms)

    def _start_voice_task(self, text: str, stt_ms: float) -> None:
        self._ui_transcript_ready(text, stt_ms)
        self._voice_task = self._running and not self._one_shot

    def _end_follow_up(self) -> None:
        """Esc twice, Stop or taking over the mouse also ends listening without the phrase (any thread)."""
        self._voice_task = False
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
        if self.mic.is_recording:
            return
        self.speaker.stop()
        try:
            self.mic.start()
        except Exception as exc:
            self.popover.add_log(f"Mic error: {exc}")
            return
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
            self._ui_state(CompanionState.IDLE, "Ready")
            return
        self._ui_state(CompanionState.THINKING, "Transcribing speech…")

        async def _transcribe() -> None:
            import time as _time

            t0 = _time.perf_counter()
            try:
                stt = get_stt(self.config.stt, self.config)
                text = await asyncio.wait_for(stt.transcribe(pcm, rate), timeout=15.0)
                stt_ms = (_time.perf_counter() - t0) * 1000.0
                if not text:
                    self.bridge.state_changed.emit(CompanionState.IDLE, "Heard silence — try again")
                    return
                self.bridge.log_added.emit(f'Voice ({stt_ms:.0f} ms): “{text}”')
                self.bridge.transcript_ready.emit(text, stt_ms)
            except asyncio.TimeoutError:
                err_msg = f"Speech-to-text ({self.config.stt}) timed out after 15s."
                self.bridge.log_added.emit(err_msg)
                self.bridge.state_changed.emit(CompanionState.ERROR, err_msg)
                self.bridge.system_notice.emit(err_msg)
            except Exception as exc:
                err_msg = str(exc)
                self.bridge.log_added.emit(f"STT error: {err_msg}")
                self.bridge.state_changed.emit(CompanionState.ERROR, err_msg[:80])
                self.bridge.system_notice.emit(f"Voice error: {err_msg}")

        asyncio.run_coroutine_threadsafe(_transcribe(), self._loop)

    def _ui_transcript_ready(self, text: str, stt_ms: float) -> None:
        if is_stop(text):
            self._voice_stop()
            return
        self._ui_state(CompanionState.WORKING, f'Heard ({stt_ms:.0f} ms): "{text[:45]}"')
        if self.main_window.isVisible():
            self.main_window.submit_user_message(text)
        else:
            self.submit_task(text, self._current_mode)
        self._spoken_task = self._running

    def _ui_state(self, state: CompanionState, detail: str) -> None:
        self.popover.set_state(state, detail)
        self.main_window.set_state(state, detail)
        self.overlay.set_companion_state(state, detail)
        self.tray.setIcon(make_app_icon(STATE_COLORS.get(state, "#F97316") if state != CompanionState.IDLE else "#F97316"))

    def _ui_step_added(self, step) -> None:
        self.popover.add_step(step)
        self.main_window.on_step(step)

    def _ui_overlay_shape(self, shape: OverlayShape) -> None:
        if shape.kind == "answer":
            # Show floating AnswerCard only when main chat window isn't focused in front
            if not self.main_window.isActiveWindow():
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
            self.speaker.speak(f"{reason[:280]} Yes or no?", force=True)

    def _ui_run_finished(self, ok: bool, summary: str, answer_text: str) -> None:
        self._running = self._chatting = False
        self.monitor.watch_takeover = False
        self.popover.set_running(False)
        self.popover.add_log(("✓ " if ok else "✕ ") + summary)
        self.main_window.on_finished(ok, summary, answer_text)
        reply = (answer_text or summary).strip()
        was_voice, self._voice_task = self._voice_task, False
        hands_free = self.listener is not None and self.config.hands_free
        if self._next_voice_task:
            text, self._next_voice_task = self._next_voice_task, ""
            self._start_voice_task(text, 0.0)
            return
        self._speak_result(ok, summary, answer_text)
        follow = hands_free and was_voice and self.config.follow_up_seconds > 0
        if follow:
            self.voice.follow(self.config.follow_up_seconds)
        if hands_free and reply.endswith("?"):
            self.voice.arm()  # Skydive asked something: the answer needs no wake phrase
            self._show_armed("Listening for your answer…")
        elif follow:
            self._show_armed("Listening for your next request…")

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
