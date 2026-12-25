"""Streaming Brain Planner Loop with instant commands, incremental dispatch, and safety gate."""

from __future__ import annotations

import asyncio
import re
import time
from collections import deque
from dataclasses import dataclass, field, replace
from typing import AsyncIterator, Awaitable, Callable

from ..coding import delegate_line
from PIL import Image

from ..commands import MUTATING, Command, LineParser, Rejected, parse_line, quote
from ..config import Config, data_dir
from ..decide import Decider, get_decider
from ..instant import f11_is_full_screen, intent_to_command_line, is_browser, match_instant, match_last_file, normalize_link
from ..memory import MemoryStore, files_of
from ..notes import AppNotesStore
from ..providers import Provider, ProviderError, get_provider
from ..providers.base import blip_delay, error_message, is_self_tool_abort
from ..safety.gate import SafetyGate, Verdict
from ..safety.killswitch import KillSwitch
from ..safety.shield import PrivacyShield
from ..telemetry import ActionTiming, Telemetry
from ..types import CompanionState, ElementTable, Frame, Message, Mode, OverlayShape, TaskItem, TaskStep
from ..ubuntu.agent_desktop import AgentDesktopBridge
from ..ubuntu.apps import list_override_popups, list_running_windows, resolve_desktop_app, work_window
from ..ubuntu.atspi import AtspiBridge
from ..ubuntu.capture import ScreenCapturer
from ..ubuntu.cdp import CdpBridge
from ..ubuntu.downloads import new_downloads
from ..ubuntu.env import screen_locked
from ..ubuntu.executor import UbuntuExecutor
from ..ubuntu.github import UploadError, plan_upload
from ..ubuntu.shell import fix_command_case, is_terminal
from ..ubuntu.windows import find_one, user_windows, window_id, is_claude_session, is_window_id, list_for_model, short_title
from ..workflows import WorkflowStore
from .grounder import locate as ground_locate
from .numbers import parse_numbers
from .prompt import build_system_prompt, build_turn_context
from .undo import UNDO_REQUEST, undo_line

# Requests that can be answered with `open` alone, so reading the screen first (~3s for Firefox) is wasted
_OPEN_ONLY = re.compile(r"^(?:\W*(?:hey|ok|okay|please|so|now|can you)\b)*\W*(?:open|launch|go to|search|look up|visit)\b", re.I)
_NEEDS_SCREEN = re.compile(
    r"\b(?:click|press|type|button|select|fill|scroll|play|this|here|screen|page|window|close|reply|write|first|second|"
    r"give|prompt|create|make|ask|tell|add|delete|remove|edit|put|set|enter|use|run|start|change|rename|install|"
    r"last|log ?in|sign|download|settings?|message|send|copy|paste|tabs?|chats?|conversations?|threads?|posts?|links?|"
    r"results?|notifications?|comments?|third|next|previous|latest)\b",
    re.I,
)


# Tasks on a known site can start by opening the right page, whatever is on screen now
_KNOWN_SITE = re.compile(r"\b(?:github|youtube|you tube|linkedin|gmail|google|reddit|wikipedia|amazon|\w+\.(?:com|org|in))\b", re.I)
_ABOUT_SCREEN = re.compile(
    r"\b(?:this|that|these|here|screen|page|window|current|click|press|play|scroll|close|select|first|second|last|"
    r"reply|already|it)\b",
    re.I,
)


# Work on files and repositories happens through run / upload, not through windows
_FILE_TASK = re.compile(r"\b(?:folders?|files?|director(?:y|ies)|upload|push|commit|clone|git)\b", re.I)
_POINTS_AT_SCREEN = re.compile(r"\b(?:browser|editor|(?:is|are) open|screen|page|window|click|press|scroll|tab|here|selected|highlighted)\b", re.I)


LOCKED = "The screen is locked, so nothing was done."


def can_skip_screen(task: str) -> bool:
    if _FILE_TASK.search(task) and not _POINTS_AT_SCREEN.search(task):
        return True
    text = re.sub(r"\b(?:same|new|current|this)\s+tab\b", "", task, flags=re.I)
    if _OPEN_ONLY.match(text) and not _NEEDS_SCREEN.search(text):
        return True
    return bool(_KNOWN_SITE.search(text)) and not _ABOUT_SCREEN.search(text)


# "open Antigravity and <do something in it>"
_OPEN_THEN = re.compile(r"^\W*(?:(?:hey|ok|okay|please)\W+)*(?:open|launch|start)\s+(.{2,30}?)(?:\s*,\s*|\s+)(?:and|then)\b", re.I)

_WINDOW_BUTTONS = frozenset({"minimise", "minimize", "restore", "restore down", "maximise", "maximize", "close"})
_STRUCTURE_ROLES = frozenset({"group", "webarea", "window", "separator", "toolbar", "scrollarea", "element", "panel"})


_GAVE_UP = re.compile(r"\W*(?:sorry\W+)?(?:i\s+)?(?:can['’]?t|cannot|can not|couldn['’]?t|could not|(?:am |was |['’]m )?unable to)\b", re.I)
PEEK_S = 0.3  # a page that stands still this long after a click is sent to the model, see _Watch
TAB_BAR_H = 44  # height of a browser's row of tabs
_ASKS_TO_WAIT = re.compile(r"\b(?:wait|pause|seconds?|secs?|minutes?|mins?)\b", re.I)  # then a wait lasts as long as it says
# After these, the next look has to wait for what they bring up
LONG_CHECK_TURNS = 10  # a task that took this many turns is compared with its request once before it counts as done
DETAILED_WORDS, DETAILED_TURNS = 70, 5  # so is one with a detailed request, already after fewer turns; everyday ones have up to 60 words
FILE_WORK = 5  # so is one that used `run` and `view` this often: the screen does not show what they did
SAME_SCREEN_TIMES = 4  # a screen that comes back this often means that the model goes round in circles
_SHOWS_RESULT = frozenset({"open", "click", "double", "press", "el_press", "el_double", "el_right_click", "el_select"})
_NO_SCREEN_VERBS = frozenset({"open", "close", "run", "upload", "switch", "view"})
_IN_BACKGROUND = frozenset({"run", "view", "inspect", "note", "say", "answer"})  # nothing on screen to wait for after these
_LAUNCHES = re.compile(r"\b(?:xdg-open|gio\s+open|gtk-launch|nohup|setsid|systemd-run|flatpak\s+run|snap\s+run)\b|(?<![&>])&(?:\s*$|\s+[^&>\d\s])")
CHECK_AHEAD = 2  # turns before a check is due, the model is told to check along the way: later it costs turns of its own
MAX_PICTURES = 6  # that `inspect` and `view` add to one turn
_CHANGES = MUTATING | {"switch"}  # `open` counts as "switch" if the window was already there, so nothing has to load
_FORM_INPUT_ROLES = frozenset(
    {"combobox", "textfield", "textarea", "searchfield", "entry", "incrementor", "spinbutton", "slider"}
)


def tree_is_useful(elements: ElementTable) -> bool:
    """Electron apps (Antigravity, VS Code, ...) often expose only unnamed boxes: nothing to act on."""
    named = [
        e
        for e in elements.elements.values()
        if e.display_name.strip()
        and e.role not in _STRUCTURE_ROLES
        and e.display_name.strip().lower() not in _WINDOW_BUTTONS
    ]
    return len(named) >= 4


def tree_needs_vision(elements: ElementTable) -> bool:
    """True when the accessibility tree alone may miss context and a screenshot should accompany it."""
    if len(elements) == 0 or elements.truncated:
        return True
    if not tree_is_useful(elements):
        return True
    unnamed_inputs = sum(
        1
        for e in elements.elements.values()
        if e.normalized_role in _FORM_INPUT_ROLES and not e.display_name.strip()
    )
    return unnamed_inputs > 0


def _work_app_name() -> str:
    win = work_window()
    return win.app_name if win else ""


@dataclass
class _Watch:
    """A page that showed no result yet when the model was asked about it."""

    before: Image.Image | None  # the screen before the action
    old_title: str
    verbs: set[str]
    since: float  # when the action was done
    until: float  # after this, no result is expected any more
    tabs: tuple[int, int, int, int] | None


ConfirmCallback = Callable[[Command, Verdict], Awaitable[bool]]


@dataclass
class RunCallbacks:
    on_state: Callable[[CompanionState, str], None] | None = None
    on_step: Callable[[TaskStep], None] | None = None
    on_say: Callable[[str], None] | None = None
    on_answer: Callable[[str], None] | None = None
    on_token: Callable[[str], None] | None = None
    on_log: Callable[[str], None] | None = None
    on_confirm: ConfirmCallback | None = None


@dataclass
class RunResult:
    ok: bool
    summary: str
    task: TaskItem
    turns: int = 0
    instant: bool = False
    error: str = ""
    answer_text: str = ""
    telemetry_path: str = ""
    steps_executed: list[str] = field(default_factory=list)


STOP_GRACE_S = 1.0  # what is under way may end cleanly for this long after a stop, then it is cut off


async def _until(stream: AsyncIterator[str], stop: Callable[[], bool]) -> AsyncIterator[str]:
    """The chunks of a model's reply, ending at once when `stop` becomes true, also while the model is still thinking."""

    async def following() -> str | None:
        return await anext(stream, None)

    pending: asyncio.Task[str | None] | None = None
    try:
        while not stop():
            pending = asyncio.create_task(following())
            while not pending.done():
                await asyncio.wait({pending}, timeout=0.05)
                if stop() and not pending.done():
                    return
            if (chunk := pending.result()) is None:
                return
            yield chunk
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            await asyncio.wait({pending}, timeout=1.0)
        if (close := getattr(stream, "aclose", None)) is not None and (pending is None or pending.done()):
            await close()


class BrainAgent:
    """Orchestrates screen capture, AT-SPI2, instant commands, streaming LLM, safety gate, and execution."""

    def __init__(
        self,
        config: Config,
        *,
        provider: Provider | None = None,
        decider: Decider | None = None,
        capturer: ScreenCapturer | None = None,
        atspi: AtspiBridge | None = None,
        cdp: CdpBridge | None = None,
        executor: UbuntuExecutor | None = None,
        killswitch: KillSwitch | None = None,
        notes_store: AppNotesStore | None = None,
        memory: MemoryStore | None = None,
        workflows: WorkflowStore | None = None,
        fake: bool = False,
    ):
        self.config = config
        self.fake = fake
        self.provider = provider or get_provider(config.provider, config)
        self.decider = decider or get_decider(config.decider, config)
        self.shield = PrivacyShield(config.privacy_shield, config.shield_apps)
        self.capturer = capturer or ScreenCapturer(
            max_width=config.max_width,
            jpeg_quality=config.jpeg_quality,
            private_app=config.private_app if config.private_mode else None,
            fake=fake,
        )
        self.capturer.shield = self.shield
        self.atspi = atspi or AtspiBridge(fake=fake)
        self.agent_desktop = AgentDesktopBridge(fake=fake)
        self.cdp = cdp or CdpBridge(fake=fake)
        self.executor = executor or UbuntuExecutor(
            capturer=self.capturer,
            atspi=self.atspi,
            agent_desktop=self.agent_desktop,
            cdp=self.cdp,
            shield=self.shield,
            fake=fake,
        )
        self.executor.shield = self.shield
        if self.executor.cdp is None:
            self.executor.cdp = self.cdp
        self.grounder: Provider | None = (
            get_provider(config.grounder, config) if config.grounder.strip() else None
        )
        self.killswitch = killswitch or KillSwitch()
        self._dispatching: asyncio.Task[None] | None = None
        self.safety = SafetyGate(self.decider, confirmations=config.confirmations)
        self.notes_store = notes_store or AppNotesStore()
        self.memory = memory or MemoryStore(None if fake else data_dir() / "memory.json")
        self.workflows = workflows or WorkflowStore(None if fake else data_dir() / "workflows.json")
        self.executor.should_stop = lambda: self.killswitch.stopped or self.killswitch.paused
        self._pixel_apps = {"antigravity ide", "antigravity-ide", "code"}  # apps whose accessibility tree turned out to be useless
        # Running processes whose tree turned out useless or missing: by process, so that the same app
        # restarted with accessibility on (see ubuntu.apps.launch_env) gets its tree read again
        self._pixel_pids: set[int] = set()
        self._last_cmd_needs_vision: bool = False
        self._task_seq = 0
        self.tasks: dict[int, TaskItem] = {}
        self._steer_queue: deque[str] = deque()
        self.has_acted = False  # the current task has done something, so it may look finished to the user
        self.next_waiting = False  # the user has already given the request that comes after this task
        self._numbered_elements: ElementTable | None = None
        self._numbered_window = (0, "")  # window id and title the numbers were drawn on
        self._undo_stack: list[tuple[str, str, int]] = []  # what was done, how to take it back, in which window

        # Always release held keys/buttons when emergency stop fires
        self.killswitch.on_stop(lambda _reason: self.executor.release_all())

    def reconfigure(self, config: Config) -> None:
        self.config = config
        self.provider = get_provider(config.provider, config)
        self.decider = get_decider(config.decider, config)
        self.safety = SafetyGate(self.decider, confirmations=config.confirmations)
        self.shield = PrivacyShield(config.privacy_shield, config.shield_apps)
        self.capturer.shield = self.shield
        self.executor.shield = self.shield
        self.grounder = get_provider(config.grounder, config) if config.grounder.strip() else None
        self.capturer.max_width = config.max_width
        self.capturer.jpeg_quality = config.jpeg_quality
        self.capturer.set_private_app(config.private_app if config.private_mode else None)

    def steer(self, text: str) -> None:
        """Queue a mid-task correction so the running loop drops its stale plan and pivots immediately."""
        clean = text.strip()
        if clean:
            self._steer_queue.append(clean)

    def take_unread_steering(self) -> str:
        """What was said too late for the task that has just ended ('' if nothing)."""
        return " ".join(self._drain_steer())

    def _drain_steer(self) -> list[str]:
        notes: list[str] = []
        while self._steer_queue:
            notes.append(self._steer_queue.popleft())
        return notes

    @property
    def can_undo(self) -> bool:
        return bool(self._undo_stack)

    def _instant_reply(self, text: str, mode: Mode, ok: bool, msg: str) -> RunResult:
        self._task_seq += 1
        item = TaskItem(id=self._task_seq, text=text, mode=mode, status="done" if ok else "error", summary=msg)
        item.finished_at = time.time()
        self.tasks[item.id] = item
        return RunResult(ok=ok, summary=msg, error="" if ok else msg, task=item, instant=True)

    def _remember_undo(self, cmd: Command, mode: Mode, elements: ElementTable | None) -> None:
        """Only the latest step can be undone: after a click or Return, Ctrl+Z would hit something else."""
        if cmd.verb not in MUTATING and not cmd.verb.startswith("el_"):
            return
        el = cmd.element()
        rev = "" if el is not None and el.ref_id.startswith("cdp:") else undo_line(cmd)
        if not rev:
            self._undo_stack.clear()
            return
        xid = 0
        if not self.fake:
            wins = list_running_windows()
            pid = (el.pid if el else 0) or (elements.pid if elements else 0)
            if mode == Mode.BACKGROUND and pid:
                win = next((w for w in wins if w.pid == pid), None)
            else:
                win = next((w for w in wins if w.active), None)
            xid = win.xid if win else 0
        self._undo_stack.append((cmd.describe(), rev, xid))
        del self._undo_stack[:-20]

    async def undo_last(
        self,
        *,
        mode: Mode | None = None,
        callbacks: RunCallbacks | None = None,
    ) -> RunResult:
        """Revert the most recent reversible step TuxDive performed."""
        cb = callbacks or RunCallbacks()
        effective_mode = mode or Mode.parse(self.config.default_mode)
        if not self._undo_stack:
            return self._instant_reply("undo", effective_mode, False, "The last step cannot be undone safely.")
        if effective_mode == Mode.BACKGROUND and not self.config.allow_drive_mode and not self.fake:
            return self._instant_reply("undo", effective_mode, False, "Undo needs the keyboard, and Drive mode is off in Settings.")
        orig_desc, undo_cmd, xid = self._undo_stack.pop()
        if xid and not any(w.xid == xid for w in list_running_windows()):
            return self._instant_reply(
                "undo", effective_mode, False, f"Cannot undo {orig_desc}: the window it was done in is closed."
            )
        # Explicit user-triggered undo sends a single reversible shortcut (e.g. ctrl+z)
        # even when default mode is Background; Guide and Dry-Run remain strictly non-mutating.
        run_mode = Mode.DRIVE if effective_mode == Mode.BACKGROUND else effective_mode
        res = await self.execute_lines([undo_cmd], mode=run_mode, callbacks=cb, window=xid, keep_stop=True, _record_undo=False)
        res.instant = True
        if res.ok:
            res.summary = f"Undid {orig_desc} ({undo_cmd})"
        return res

    async def _handle_numbers(
        self,
        action: str,
        cmd_line: str,
        *,
        task_text: str,
        mode: Mode,
        cb: RunCallbacks,
        telemetry: Telemetry,
    ) -> RunResult:
        self._task_seq += 1
        task_item = TaskItem(id=self._task_seq, text=task_text, mode=mode)
        self.tasks[task_item.id] = task_item
        if action == "hide":
            self._hide_numbers()
            msg = "Hid numbered targets."
            task_item.status = "done"
            task_item.summary = msg
            return RunResult(ok=True, summary=msg, task=task_item, instant=True)

        if action == "show":
            self._hide_numbers()
            target_filter = self.config.private_app if self.config.private_mode else ""
            front = None if (self.fake or target_filter) else work_window()
            if front is not None and self.shield.protects(front):
                msg = "Privacy shield is active; numbered targets are hidden for this window."
                task_item.status = "error"
                task_item.summary = msg
                return RunResult(ok=False, summary=msg, error=msg, task=task_item, instant=True)
            els, _ = await self.read_window(app=target_filter)
            self._numbered_elements = els
            self._numbered_window = (front.xid, front.title) if front else (0, "")
            shown = 0
            for el in els.elements.values():
                if el.width > 0 and el.height > 0:
                    self.executor._emit_overlay(
                        OverlayShape(
                            kind="number",
                            x=el.x,
                            y=el.y,
                            w=el.width,
                            h=el.height,
                            step_num=el.id,
                            label=el.display_name[:28],
                            keep=True,
                        )
                    )
                    shown += 1
            if not shown:
                self._numbered_elements = None
            msg = f"Showing {shown} numbered targets. Say 'click N' or 'hide numbers'." if shown else "No numbered targets found in the active window."
            task_item.status = "done" if shown else "error"
            task_item.summary = msg
            return RunResult(ok=shown > 0, summary=msg, error="" if shown else msg, task=task_item, instant=True)

        # action == "act": only on numbers the user can see, and only while that window is still in front
        els = self._numbered_elements
        front = None if (self.fake or self.config.private_mode) else work_window()
        if front is not None and (front.xid, front.title) != self._numbered_window:
            self._hide_numbers()
            msg = "The window has changed since the numbers were shown. Say 'show numbers' again."
            task_item.status = "error"
            task_item.summary = msg
            return RunResult(ok=False, summary=msg, error=msg, task=task_item, instant=True)
        self.executor.forget_windows()
        if self._numbered_window[0]:
            self.executor.pin_window(self._numbered_window[0])
        frame = Frame(jpeg=b"", width=1280, height=720)
        parsed = parse_line(cmd_line, width=frame.width, height=frame.height, elements=els)
        if not isinstance(parsed, Command):
            msg = parsed.reason if isinstance(parsed, Rejected) else f"No target for '{cmd_line}'"
            task_item.status = "error"
            task_item.summary = msg
            return RunResult(ok=False, summary=msg, error=msg, task=task_item, instant=True)
        ok, msg, _ = await self._run_single_command(
            parsed,
            mode=mode,
            task_text=task_text,
            task_item=task_item,
            frame=frame,
            elements=els,
            cb=cb,
            telemetry=telemetry,
            turn=1,
        )
        task_item.status = "done" if ok else "error"
        task_item.summary = msg
        if ok and mode in (Mode.DRIVE, Mode.BACKGROUND) and not self.fake and not self.killswitch.stopped:
            # The click may have changed what is on screen, so the numbers are drawn again
            await self._raise_opened_window()
            await self._handle_numbers("show", "", task_text=task_text, mode=mode, cb=cb, telemetry=telemetry)
        return RunResult(
            ok=ok,
            summary=msg,
            error="" if ok else msg,
            task=task_item,
            turns=1,
            instant=True,
            steps_executed=[f"{cmd_line} -> {msg}"],
        )

    def _hide_numbers(self) -> None:
        if self._numbered_elements is not None:
            self.executor._emit_overlay(OverlayShape(kind="clear"))
        self._numbered_elements = None

    def _emit_state(self, cb: RunCallbacks, state: CompanionState, detail: str = "") -> None:
        if cb.on_state:
            try:
                cb.on_state(state, detail)
            except Exception:
                pass

    def _emit_step(self, cb: RunCallbacks, task: TaskItem, step: TaskStep) -> None:
        task.steps.append(step)
        if cb.on_step:
            try:
                cb.on_step(step)
            except Exception:
                pass

    def _emit_log(self, cb: RunCallbacks, msg: str) -> None:
        if cb.on_log:
            try:
                cb.on_log(msg)
            except Exception:
                pass

    async def _frame_with_picture(self, frame: Frame) -> Frame:
        """For the confirmation box: turns that only read the accessibility tree have taken no screenshot."""
        if frame.jpeg:
            return frame
        try:
            return await asyncio.to_thread(self.capturer.capture, force=True) or frame
        except Exception:
            return frame

    async def read_window(self, *, app: str = "", max_elements: int = 80) -> tuple[ElementTable, str]:
        """Controls of the window in front (or of `app`), and why they are withheld if they are."""
        front = None if (self.fake or app) else work_window()
        if app and self.shield.protects_name(app):
            return ElementTable(), f"privacy shield: '{app}' is protected"
        if self.shield.protects(front):
            return ElementTable(), f"privacy shield: '{front.app_name}' is protected"
        els = ElementTable()
        if self.config.browser_bridge and front is not None and is_browser(front.app_name) and await self.cdp.available():
            els = await self.cdp.snapshot(max_elements=max_elements, window=front, scale=self.capturer.display_scale())
        if len(els) == 0 and self.agent_desktop.available and not self.fake:
            els = self.agent_desktop.snapshot(
                app_name=app,
                pid=front.pid if front else 0,
                window_title=front.title if front else "",
                max_elements=max_elements,
            )
        if len(els) == 0 or not any(e.width > 0 and e.height > 0 for e in els.elements.values()):
            atspi_els = self.atspi.snapshot(app_name=app, pid=front.pid if front else 0)
            if any(e.width > 0 and e.height > 0 for e in atspi_els.elements.values()) or len(els) == 0:
                els = atspi_els
        if self.shield.protects_name(els.app_name):
            return ElementTable(), f"privacy shield: '{els.app_name}' is protected"
        return els, ""

    async def _run_single_command(
        self,
        cmd: Command,
        *,
        mode: Mode,
        task_text: str,
        task_item: TaskItem,
        frame: Frame,
        elements: ElementTable | None,
        cb: RunCallbacks,
        telemetry: Telemetry,
        turn: int,
        obs_ms: float = 0.0,
        transport_ms: float = 0.0,
        inference_ms: float = 0.0,
        needs_label: bool = False,
        in_terminal: bool = False,
        record_undo: bool = True,
    ) -> tuple[bool, str, Frame | None]:
        """Validate with SafetyGate, prompt for confirmation if needed, then execute."""
        if self.killswitch.stopped:
            return False, self.killswitch.reason or "Stopped", None
        if self.killswitch.paused:
            return False, "Paused (user took control)", None

        # Optional pluggable click-grounder refines named pixel targets before gating/clicking
        if (
            self.grounder is not None
            and cmd.verb in {"click", "double"}
            and frame.jpeg
            and cmd.args.get("label")
            and "x" in cmd.args
            and "y" in cmd.args
        ):
            refined = await ground_locate(
                self.grounder,
                frame,
                str(cmd.args["label"]),
                int(cmd.args["x"]),
                int(cmd.args["y"]),
            )
            if refined is not None:
                self._emit_log(
                    cb,
                    f"[grounder] refined '{cmd.args['label']}' ({cmd.args['x']},{cmd.args['y']}) -> {refined}",
                )
                cmd.args["x"], cmd.args["y"] = refined

        # Hit-test coordinate clicks against AT-SPI elements for safety floor!
        target_el = cmd.element()
        if target_el is None and elements and "x" in cmd.args and "y" in cmd.args:
            sx, sy = frame.to_screen_coords(cmd.args["x"], cmd.args["y"])
            target_el = elements.hit_test(sx, sy)
        focused_el = elements.focused_element() if elements else None

        if cmd.verb in {"run", "upload", "delegate", "view"} and self.config.private_mode:
            return False, f"DENIED: {cmd.verb} is off in Private mode", None

        if not self.fake and (cmd.verb == "close" or (cmd.verb == "open" and is_window_id(cmd.args["text"]))):
            # Settle which window it is now, so that questions, logs and memory name it and it can't change
            win = await asyncio.to_thread(find_one, cmd.args["text"])
            if isinstance(win, str):
                self._emit_step(cb, task_item, TaskStep(command=cmd.describe(), status="error", detail=win))
                return False, win, None
            cmd.args["_window"] = win
            cmd.source, cmd.raw = cmd.as_written, f"{cmd.verb} {quote(short_title(win.title) or win.app_name)}"

        verdict = await self.safety.evaluate(
            cmd,
            mode=mode,
            task=task_text,
            target_element=target_el,
            focused_element=focused_el,
            frame=frame,
            needs_label=needs_label,
            in_terminal=in_terminal,
        )

        if cmd.verb == "upload" and verdict.decision == "confirm" and mode != Mode.DRY_RUN and not self.fake:
            # Look first, so the question shows exactly what would go where
            self._emit_state(cb, CompanionState.WORKING, "Checking folder and repository…")
            try:
                plan = await asyncio.to_thread(plan_upload, cmd.args["folder"], cmd.args["repo"])
            except (UploadError, OSError) as exc:
                msg = f"upload not possible: {exc}"
                self._emit_step(cb, task_item, TaskStep(command=cmd.describe(), status="error", detail=msg))
                return False, msg, None
            cmd.args["_plan"] = plan
            verdict.reason = plan.describe()

        if verdict.decision == "deny":
            step = TaskStep(command=cmd.describe(), status="denied", detail=verdict.reason)
            self._emit_step(cb, task_item, step)
            telemetry.record_action(
                ActionTiming(
                    turn=turn,
                    command=cmd.describe(),
                    verdict="deny",
                    status="denied",
                    observation_ms=obs_ms,
                    transport_ms=transport_ms,
                    inference_ms=inference_ms,
                )
            )
            return False, f"DENIED: {verdict.reason}", None

        if verdict.decision == "confirm":
            if mode == Mode.DRY_RUN:
                self._emit_log(cb, f"[dry-run] would ask confirmation: {cmd.describe()} ({verdict.reason})")
            else:
                if verdict.anchor is None:
                    shot = frame
                    if "x" in cmd.args and "y" in cmd.args:
                        sx, sy = frame.to_screen_coords(cmd.args["x"], cmd.args["y"])
                        verdict.anchor = (sx, sy, 0, 0)
                        if not verdict.preview and (shot := await self._frame_with_picture(frame)).jpeg:
                            verdict.preview = self.capturer.preview_crop(shot, *shot.from_screen_coords(sx, sy))
                    elif target_el is not None and target_el.width > 0 and target_el.height > 0:
                        verdict.anchor = (target_el.x, target_el.y, target_el.width, target_el.height)
                        if not verdict.preview and (shot := await self._frame_with_picture(frame)).jpeg:
                            fx1, fy1 = shot.from_screen_coords(target_el.x, target_el.y)
                            fx2, fy2 = shot.from_screen_coords(
                                target_el.x + target_el.width, target_el.y + target_el.height
                            )
                            verdict.preview = self.capturer.preview_crop(
                                shot, fx1, fy1, max(4, fx2 - fx1), max(4, fy2 - fy1)
                            )
                self._emit_state(cb, CompanionState.PAUSED, f"Confirm: {cmd.describe()}")
                approved = False
                if cb.on_confirm is not None:
                    approved = await cb.on_confirm(cmd, verdict)
                if not approved or self.killswitch.stopped:
                    step = TaskStep(command=cmd.describe(), status="cancelled", detail=f"Not approved ({verdict.reason})")
                    self._emit_step(cb, task_item, step)
                    telemetry.record_action(
                        ActionTiming(
                            turn=turn,
                            command=cmd.describe(),
                            verdict="confirm",
                            status="cancelled",
                            observation_ms=obs_ms,
                            transport_ms=transport_ms,
                            inference_ms=inference_ms,
                        )
                    )
                    return False, f"CANCELLED by user ({verdict.reason})", None

        self._emit_state(cb, CompanionState.WORKING, cmd.describe())
        self._last_cmd_needs_vision = False
        res = await self.executor.execute(cmd, mode=mode, frame=frame, elements=elements)
        self._last_cmd_needs_vision = bool(res.needs_vision)
        if res.ok and record_undo and mode in (Mode.DRIVE, Mode.BACKGROUND):
            self._remember_undo(cmd, mode, elements)
        status = "dry-run" if mode == Mode.DRY_RUN else ("done" if res.ok else "error")
        step = TaskStep(command=cmd.describe(), status=status, detail=res.summary or res.error)
        self._emit_step(cb, task_item, step)

        if cmd.verb == "say" and cb.on_say and res.summary:
            try:
                cb.on_say(res.summary)
            except Exception:
                pass

        if cmd.verb == "answer":
            full_answer = str(cmd.args.get("text") or "")
            if cb.on_answer and full_answer:
                try:
                    cb.on_answer(full_answer)
                except Exception:
                    pass

        telemetry.record_action(
            ActionTiming(
                turn=turn,
                command=cmd.describe(),
                verdict=verdict.decision,
                status=status,
                observation_ms=obs_ms,
                transport_ms=transport_ms,
                inference_ms=inference_ms,
                dispatch_ms=res.duration_ms,
            )
        )
        return res.ok, (res.summary if res.ok else res.error), res.inspect_frame

    async def execute_lines(
        self,
        lines: list[str],
        *,
        mode: Mode = Mode.DRY_RUN,
        callbacks: RunCallbacks | None = None,
        elements: ElementTable | None = None,
        keep_stop: bool = False,
        window: int = 0,
        _record_undo: bool = True,
    ) -> RunResult:
        """Validate and run explicit TuxDive command lines directly (used by MCP & scripts).

        `elements` is the table that `#N` refers to (default: a fresh one). The first line that fails ends the
        run, because the lines after it were written for a screen that it should have produced.
        `window` is where the first input must land (default: whatever is in front).
        `keep_stop` makes an earlier stop count, for callers that run one batch in several calls.
        """
        cb = callbacks or RunCallbacks()
        if not keep_stop:
            self.killswitch.reset()
        if mode in (Mode.DRIVE, Mode.BACKGROUND) and not self.fake and await asyncio.to_thread(screen_locked):
            return self._instant_reply("; ".join(lines), mode, False, LOCKED)
        self.executor.pin_window(window)  # an earlier request's window says nothing about these lines
        self.executor.forget_windows()
        if mode == Mode.DRIVE:
            self.executor.fields.start()
        self._task_seq += 1
        task_item = TaskItem(id=self._task_seq, text="; ".join(lines), mode=mode)
        self.tasks[task_item.id] = task_item
        telemetry = Telemetry(record_frames=self.config.record_frames)
        frame = self.capturer.latest()
        if elements is None:
            elements = self.atspi.snapshot(app_name=self.config.private_app if self.config.private_mode else "")
        executed: list[str] = []
        any_failed = False

        for idx, raw in enumerate(lines):
            parsed = parse_line(raw, width=frame.width, height=frame.height, index=idx, elements=elements)
            if not isinstance(parsed, Command):
                reason = parsed.reason if isinstance(parsed, Rejected) else "not a command"
                self._emit_step(cb, task_item, TaskStep(command=raw, status="error", detail=reason))
                executed.append(f"{raw} -> ERR: {reason}")
                any_failed = True
                break
            ok, msg, _ = await self._run_single_command(
                parsed,
                mode=mode,
                task_text=task_item.text,
                task_item=task_item,
                frame=frame,
                elements=elements,
                cb=cb,
                telemetry=telemetry,
                turn=1,
                record_undo=_record_undo,
            )
            executed.append(f"{parsed.raw} -> {msg}")
            if not ok:
                any_failed = True
                break
        executed += [f"{raw} -> skipped" for raw in lines[len(executed) :]]
        if mode == Mode.DRIVE and not self.fake:
            await self._raise_opened_window()

        overall_ok = not self.killswitch.stopped and not any_failed and bool(executed)
        task_item.status = "stopped" if self.killswitch.stopped else ("done" if overall_ok else "error")
        task_item.finished_at = time.time()
        return RunResult(
            ok=overall_ok,
            summary="; ".join(executed) or "No commands executed",
            error="" if overall_ok else ("; ".join(executed) or "No commands executed"),
            task=task_item,
            turns=1,
            telemetry_path=str(telemetry.path),
            steps_executed=executed,
        )

    async def run(
        self,
        task_text: str,
        *,
        mode: Mode | None = None,
        callbacks: RunCallbacks | None = None,
        keep_stop: bool = False,
    ) -> RunResult:
        """Run a user request and remember it, so the next request can refer back to it.
        `keep_stop`: the caller has reset the stop itself, so one that came since then already counts."""
        if not keep_stop:
            self.killswitch.reset()
        if reply := self._memory_reply(task_text, callbacks or RunCallbacks()):
            return reply
        started = time.time()
        res = await self._stoppable_task(task_text, mode=mode, callbacks=callbacks)
        while (late := self._drain_steer()) and not (self.killswitch.stopped or self.killswitch.paused):
            # A correction that came in as the task was ending still counts, as a request of its own
            self.memory.record(task_text, res.summary, ok=res.ok, opened=[], files=files_of(res.steps_executed, res.summary, started))
            task_text, started = " ".join(late), time.time()
            res = await self._stoppable_task(task_text, mode=mode, callbacks=callbacks)
        if res.task.mode != Mode.DRY_RUN:
            opened = [s.rsplit(" -> ", 1)[0] for s in res.steps_executed if s.startswith("open ")]
            self.memory.record(task_text, res.summary, ok=res.ok, opened=opened, files=files_of(res.steps_executed, res.summary, started))
        return res

    async def _stoppable_task(self, task_text: str, *, mode: Mode | None, callbacks: RunCallbacks | None) -> RunResult:
        """_run_task, but a stop ends it whatever it is waiting for."""
        task = asyncio.create_task(self._run_task(task_text, mode=mode, callbacks=callbacks))
        stopped_at = 0.0
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=0.1)
                if not self.killswitch.stopped:
                    continue
                stopped_at = stopped_at or time.monotonic()
                if time.monotonic() - stopped_at > STOP_GRACE_S and not task.done():
                    break
            else:
                return task.result()
        finally:
            if not task.done():
                task.cancel()
                if self._dispatching is not None:
                    self._dispatching.cancel()
                await asyncio.wait({task}, timeout=1.0)
        self.executor.release_all()
        return self._instant_reply(
            task_text, mode or Mode.parse(self.config.default_mode), False, self.killswitch.reason or "Stopped by user."
        )

    async def _raise_opened_window(self) -> None:
        """Give the app a moment to react, then bring a window it opened to the front."""
        await asyncio.to_thread(self.capturer.wait_for_reaction, self.executor.before_action, 0.4)
        await asyncio.to_thread(self.executor.raise_opened_window)

    async def _unverified(self, verbs: list[str], before, *, turn: int = 1) -> str:
        """Why `done` cannot be trusted yet, or "" if it can."""
        acts = [v for v in verbs if v in MUTATING and v not in _NO_SCREEN_VERBS]
        if turn > 1 and len(acts) > 1:
            return "several actions ran and their result has not been seen"
        if {"type", "el_type"} & set(verbs):
            return "text was typed but the result has not been seen"
        if {"click", "double", "press", "drag", "el_press", "el_right_click", "el_double", "el_select"} & set(verbs):
            until = time.monotonic() + 0.4
            while True:
                await asyncio.sleep(0.05)
                if self.capturer.changed(before, self.capturer.thumbnail()):
                    break
                if time.monotonic() >= until:
                    return "nothing visibly changed on screen"
        return ""

    def _wait_for_app(self, name: str, was_running: bool) -> None:
        """Wait for a just-opened app's window to appear and finish drawing."""
        deadline = time.monotonic() + (1.0 if was_running else 12.0)
        stop = self.executor.should_stop
        while work_window(name) is None and time.monotonic() < deadline and not stop():
            time.sleep(0.2)
        try:
            self.capturer.wait_until_settled(min_s=0.2 if was_running else 0.7, max_s=1.0 if was_running else 6.0, should_stop=stop)
        except Exception:
            pass

    def _wait_for_page(self, cb: RunCallbacks, old_title: str, verbs: set[str], since: float, *, peek: bool = False) -> _Watch | None:
        """Wait until the page or window that the last action asked for is there, so that the next look shows it.

        With `peek`, it does not wait for a page that shows nothing new and stands still. Then it returns what to
        watch while the model already works on that page."""

        def new_title() -> bool:
            win = work_window()
            return win is not None and bool(old_title) and win.title != old_title

        opened = "open" in verbs
        switched = "switch" in verbs
        win = work_window()
        tabs = (win.x, win.y, win.width, TAB_BAR_H) if win is not None and is_browser(win.app_name) else None
        for _ in range(2):
            try:
                # The companion moves all the time, which would look like a page that is still loading
                with self.capturer.clean():
                    why = self.capturer.wait_for_result(
                        self.executor.before_action,
                        # A click may only have set a tick or the focus: long enough to see that nothing more comes
                        give_up_s=2.5 if opened else 0.5 if switched and not verbs & {"click", "double", "press"} else 1.5 if verbs & {"click", "double"} else 0.9,
                        max_s=4.5 if opened else 3.0,
                        tabs=tabs,
                        new_title=new_title,
                        should_stop=self.executor.should_stop,
                        since=since,
                        peek_s=PEEK_S if peek and tabs and not opened else None,
                    )
                self._emit_log(cb, f"[settled] {why} after {time.monotonic() - since:.2f}s")
            except Exception:
                why = ""
                time.sleep(0.45)  # private mode without a visible window, Wayland without a grabber, ...
            if not self.executor.raise_opened_window():
                if why == "peek at the result":  # it may still be drawing
                    return _Watch(self.executor.before_action, old_title, verbs, since, time.monotonic() + 0.6, tabs)
                if why == "peek":
                    return _Watch(self.executor.before_action, old_title, verbs, since, since + (1.5 if verbs & {"click", "double"} else 0.9), tabs)
                return None
            since = time.monotonic()  # a window that opened behind the others is in front only now
            opened, tabs = False, None
        return None

    def _moved_on(self, watch: _Watch) -> bool:
        """Did the page change after all, so that the model is working on an old picture?"""
        try:
            if self.capturer.watch(watch.until, tabs=watch.tabs, should_stop=self.executor.should_stop):
                return True
            return self.executor.raise_opened_window()
        except Exception:
            return False

    def _memory_reply(self, text: str, cb: RunCallbacks) -> RunResult | None:
        reply = self.workflows.handle_request(text, recent_tasks=self.memory.recent_entries())
        if reply is None:
            reply = self.memory.handle_request(text)
            if reply is not None and reply.startswith(("I remember:", "Nothing saved yet.")):
                wfs = self.workflows.list_all()
                if wfs:
                    wf_block = "Saved workflows:\n" + "\n".join(f"- {w.name}" for w in wfs)
                    reply = wf_block if reply == "Nothing saved yet." else f"{reply}\n\n{wf_block}"
        if reply is None:
            return None
        self._task_seq += 1
        item = TaskItem(id=self._task_seq, text=text, mode=Mode.GUIDE, status="done", summary=reply)
        self.tasks[item.id] = item
        self._emit_state(cb, CompanionState.DONE, "Memory")
        return RunResult(ok=True, summary=reply, task=item, instant=True, answer_text=reply)

    def _is_full_screen(self) -> bool:
        front, (sw, sh) = work_window(), self.executor.screen_size()
        return front is not None and front.width >= sw and front.height >= sh

    async def _open_last_file(self, task_text: str, run_line: Callable[[str], Awaitable[tuple[bool, str]]]) -> tuple[bool, list[str]]:
        """ "Open that PDF in full screen", without the model, if it is clear which file is meant.

        Returns whether that was all, and what was done: the model takes over from there if something is missing."""
        want = match_last_file(task_text)
        path = self.memory.last_file(want.kind, want.ref) if want else ""
        if not want or not path:
            return False, []
        name = path.rpartition("/")[2].lower()

        def shows_it(win) -> bool:
            # Not a file manager, terminal or browser that only mentions the name
            return win is not None and name in win.title.lower() and not is_terminal(win.app_name) and not is_browser(win.app_name) and win.app_name != "Files"

        front = None if self.fake else work_window()
        if want.ref in {"this", "it"} and front is not None and not shows_it(front) and not is_terminal(front.app_name):
            return False, []  # it may be something in that window
        there = None if self.fake else next((w for w in user_windows() if shows_it(w)), None)
        steps: list[str] = []
        ok = True
        if there is None or front is None or there.xid != front.xid:
            line = f"open {quote(window_id(there) if there else path)}"
            ok, msg = await run_line(line)
            steps.append(f"{line} -> {'OK' if ok else 'ERR'}: {msg}")
        if not ok or not want.full:
            return ok, steps
        if not self.fake:
            until = time.monotonic() + 4.0
            while not shows_it(front := work_window()):
                if time.monotonic() > until or self.killswitch.stopped:
                    return False, steps
                await asyncio.sleep(0.05)
            if there is None:  # a key that comes before the window is drawn may be lost
                await asyncio.to_thread(self.capturer.wait_until_settled, min_s=0.2, max_s=1.5, should_stop=self.executor.should_stop)
            if self._is_full_screen():
                return True, steps or ["it was in full screen already"]
            if not f11_is_full_screen(front.app_name):
                return False, steps
        ok, msg = await run_line("press f11")
        steps.append(f"press f11 -> {'OK' if ok else 'ERR'}: {msg}")
        until = time.monotonic() + 1.5
        while ok and not self.fake and not self._is_full_screen():
            if time.monotonic() > until:
                return False, [*steps, "but the window is not in full screen"]
            await asyncio.sleep(0.05)
        return ok, steps

    async def _run_task(
        self,
        task_text: str,
        *,
        mode: Mode | None = None,
        callbacks: RunCallbacks | None = None,
    ) -> RunResult:
        """Run a user request end-to-end (instant command fast path or streaming multi-turn planner)."""
        cb = callbacks or RunCallbacks()
        self.has_acted = self.next_waiting = False
        effective_mode = mode or Mode.parse(self.config.default_mode)
        if effective_mode in (Mode.DRIVE, Mode.BACKGROUND) and not self.fake and await asyncio.to_thread(screen_locked):
            return self._instant_reply(task_text, effective_mode, False, LOCKED)
        self._task_seq += 1
        task_item = TaskItem(id=self._task_seq, text=task_text, mode=effective_mode)
        self.tasks[task_item.id] = task_item
        telemetry = Telemetry(record_frames=self.config.record_frames)
        telemetry.record("start", task=task_text, mode=effective_mode.value, provider=self.provider.name)

        # ---- 0. Offline Undo, Numbered Targets ("show numbers" / "click 12"), and Coding Delegation ----
        if effective_mode != Mode.GUIDE and UNDO_REQUEST.match(task_text):
            return await self.undo_last(mode=effective_mode, callbacks=cb)
        num_req = parse_numbers(task_text)
        # "press 5" is about a number on screen only while numbers are shown; otherwise it is an ordinary request
        if num_req and (num_req[0] != "act" or self._numbered_elements is not None):
            return await self._handle_numbers(
                num_req[0], num_req[1], task_text=task_text, mode=effective_mode, cb=cb, telemetry=telemetry
            )
        self._hide_numbers()
        if effective_mode != Mode.GUIDE and (del_line := delegate_line(task_text)):
            del_cmd = parse_line(del_line, width=1280, height=720)
            if isinstance(del_cmd, Command):
                self._emit_log(cb, f"[delegate] {del_line}")
                ok, msg, _ = await self._run_single_command(
                    del_cmd,
                    mode=effective_mode,
                    task_text=task_text,
                    task_item=task_item,
                    frame=Frame(jpeg=b"", width=1280, height=720),
                    elements=None,
                    cb=cb,
                    telemetry=telemetry,
                    turn=1,
                )
                task_item.status = "done" if ok else "error"
                task_item.summary = msg
                task_item.finished_at = time.time()
                self._emit_state(cb, CompanionState.DONE if ok else CompanionState.ERROR, msg)
                return RunResult(
                    ok=ok,
                    summary=msg,
                    error="" if ok else msg,
                    task=task_item,
                    turns=1,
                    instant=True,
                    telemetry_path=str(telemetry.path),
                    steps_executed=[f"{del_line} -> {msg}"],
                )

        t_start = time.monotonic()
        active_app = (
            self.config.private_app
            if self.config.private_mode and self.config.private_app
            else ("" if self.fake else _work_app_name())
        )

        self.executor.user_mouse.reset()
        self.executor.waited_for_mouse_s = 0.0
        self.executor.pin_window(0)  # the previous request's window says nothing about this one
        self.executor.forget_windows()
        if effective_mode == Mode.DRIVE:
            self.executor.fields.start()
        if effective_mode != Mode.DRY_RUN and not self.fake and (prewarm := getattr(self.provider, "prewarm", None)):
            # Programs that use TuxDive as a library do not know that starting a CLI for every step takes seconds
            await prewarm()
        shortcut_error = ""

        last_file_steps: list[str] = []
        if effective_mode == Mode.DRIVE and not self.config.private_mode:

            async def run_line(line: str) -> tuple[bool, str]:
                cmd = parse_line(line)
                assert isinstance(cmd, Command)
                self._emit_log(cb, f"[instant] {line}")
                blank = Frame(jpeg=b"", width=1280, height=720)
                ok, msg, _ = await self._run_single_command(
                    cmd, mode=effective_mode, task_text=task_text, task_item=task_item, frame=blank, elements=None, cb=cb, telemetry=telemetry, turn=1
                )
                return ok, msg

            finished, last_file_steps = await self._open_last_file(task_text, run_line)
            if finished and not self.killswitch.stopped:
                path = self.memory.last_file((want := match_last_file(task_text)).kind, want.ref)
                task_item.status, task_item.finished_at = "done", time.time()
                task_item.summary = f"Opened {path.rpartition('/')[2]}{' in full screen' if want.full else ''}."
                self._emit_state(cb, CompanionState.DONE, task_item.summary)
                telemetry.record("finish", ok=True, summary=task_item.summary)
                return RunResult(
                    ok=True, summary=task_item.summary, task=task_item, turns=1, instant=True, telemetry_path=str(telemetry.path),
                    steps_executed=[f"open {quote(path)} -> OK", *(s for s in last_file_steps if s.startswith("press"))],
                )

        # ---- 1. Instant command fast path (< 5ms, zero LLM call, works offline!) ----
        if effective_mode != Mode.GUIDE and not last_file_steps:
            intent = match_instant(
                task_text,
                last_scroll=self.executor.last_scroll,
                app_name=active_app,
            )
            if intent is not None and intent.keys == ("f11",) and intent.text and not self.fake:
                if work_window() is None or self._is_full_screen() != (intent.text == "leave full screen"):
                    intent = None  # F11 would do the opposite
            if intent is not None and intent.kind == "type" and not self.fake and not re.search(r"[\"“”]", task_text):
                front = work_window()
                if front is not None and is_terminal(front.app_name) and not is_claude_session(front):
                    intent = replace(intent, text=fix_command_case(intent.text))
            if intent is not None:
                t_obs0 = time.perf_counter()
                # Commands like `open`, `press`, `type` need no screenshot at all -> sub-2ms execution!
                if intent.kind in ("open", "press", "type"):
                    frame = Frame(jpeg=b"", width=1280, height=720)
                    ptr_frame = (640, 360)
                else:
                    frame = self.capturer.latest()
                    ptr_screen = self.executor.pointer_position()
                    ptr_frame = frame.from_screen_coords(*ptr_screen)
                obs_ms = (time.perf_counter() - t_obs0) * 1000.0
                line = intent_to_command_line(intent, pointer=ptr_frame, frame_size=(frame.width, frame.height))
                cmd = parse_line(line, width=frame.width, height=frame.height)
                if isinstance(cmd, Command):
                    self._emit_log(cb, f"[instant] {line}")
                    ok, msg, _ = await self._run_single_command(
                        cmd,
                        mode=effective_mode,
                        task_text=task_text,
                        task_item=task_item,
                        frame=frame,
                        elements=None,
                        cb=cb,
                        telemetry=telemetry,
                        turn=1,
                        obs_ms=obs_ms,
                    )
                    final = ok or self.killswitch.stopped or self.killswitch.paused
                    if final or msg.startswith(("DENIED", "CANCELLED")):
                        task_item.status = "done" if ok else "error"
                        task_item.summary = msg
                        task_item.finished_at = time.time()
                        self._emit_state(cb, CompanionState.DONE if ok else CompanionState.ERROR, msg)
                        may_open = cmd.verb in {"click", "double"} or (cmd.verb == "press" and "return" in cmd.args["keys"])
                        if ok and may_open and effective_mode == Mode.DRIVE and not self.fake:
                            await self._raise_opened_window()
                        return RunResult(
                            ok=ok,
                            summary=msg,
                            task=task_item,
                            turns=1,
                            instant=True,
                            error="" if ok else msg,
                            telemetry_path=str(telemetry.path),
                            steps_executed=[f"{line} -> {msg}"],
                        )
                    # The words did not fit as they are: let the model work out what was meant
                    shortcut_error = f"{line} -> ERR: {msg}"

        # ---- 2. Streaming multi-turn vision planner loop ----
        coord_space = (
            self.config.coordinate_space
            if self.config.coordinate_space in ("pixels", "norm1000")
            else getattr(self.provider, "coordinate_space", "pixels")
        )
        history: list[str] = []
        if shortcut_error:
            history.append(f"Taking the request literally failed, so work out what was meant: {shortcut_error}")
        history += [f"Already done for you: {s}" for s in last_file_steps]
        notes: list[str] = []
        executed_all: list[str] = list(last_file_steps)
        extra_pictures: list[tuple[str, Frame]] = []  # what `inspect` and `view` have fetched for the next turn
        done_summary = ""
        answer_texts: list[str] = []
        failed = False  # the task as a whole did not succeed
        pending_error = ""  # error from the latest turn that nothing has recovered from yet
        declined: list[str] = []
        steer_notes: list[str] = []
        nudged = False  # asked once to try another way before giving up
        file_work = 0  # `run` and `view` commands of this task
        checked = False  # asked once to compare the result of a long task with its request
        told_to_check = 0  # the turn in which the model was told to do so along the way
        looked_since = False  # and whether it has used `run` or `view` since then
        screens: list[tuple[int, Image.Image]] = []  # what each turn that followed an action has shown
        circling_until = 0  # no second warning before this turn
        empty_turns = 0  # replies in a row that held no command
        self_tool_aborts = 0  # turns in a row stopped because a CLI provider tried its own tool
        told_waiting = False  # the model knows that the user is waiting with the next request
        memory_lines = self.memory.context_lines()
        recent_entries = self.memory.recent_entries()
        workflow_lines = self.workflows.context_lines(task_text, recent=recent_entries)
        turn_limit = max(self.config.max_turns, 40) if workflow_lines else self.config.max_turns
        started_at = time.time()
        force_vision = False
        prev_tree_sig: tuple | None = None
        prev_before_thumb = None
        prev_mutated = False
        watch: _Watch | None = None  # the page may still change, so the model's reply has to wait for that
        last_turn_waited = False  # and that was cut short: if the model waits again, it gets all of it

        try:
            # "open X and ...": open X right away instead of spending a model turn on it
            m_open = _OPEN_THEN.match(task_text)
            if m_open and effective_mode in (Mode.DRIVE, Mode.BACKGROUND) and not self.fake:
                app = resolve_desktop_app(m_open.group(1))
                cmd0 = parse_line(f"open {quote(app.name)}") if app and not normalize_link(m_open.group(1)) else None
                if isinstance(cmd0, Command):
                    was_running = work_window(app.name) is not None
                    ok, msg, _ = await self._run_single_command(
                        cmd0,
                        mode=effective_mode,
                        task_text=task_text,
                        task_item=task_item,
                        frame=Frame(jpeg=b"", width=1280, height=720),
                        elements=None,
                        cb=cb,
                        telemetry=telemetry,
                        turn=0,
                    )
                    executed_all.append(f"{cmd0.raw} -> {msg}")
                    history.append(f"Already done for you: {cmd0.raw} -> {'OK' if ok else 'ERR'}: {msg}")
                    if ok:
                        self.has_acted = True
                        await asyncio.to_thread(self._wait_for_app, app.name, was_running)

            for turn in range(1, turn_limit + 2):
                if self.killswitch.stopped:
                    break
                last_look = turn > turn_limit  # the last step may have finished the task: look, but do nothing more
                if last_look:
                    history.append(
                        'No steps are left, and no further action will run. If the screen shows that the task is finished, write '
                        'done "summary" now. Otherwise write done "FAILED: what is still missing".'
                    )
                    force_vision = True
                if steered_before := self._drain_steer():
                    for note in steered_before:
                        self._emit_log(cb, f"[steer] {note}")
                        steer_notes.append(note)
                        history.append(f"The user said while you were working (follow this now): {note}")
                    force_vision = True
                    t_start = time.monotonic()  # new words, new time: they may be a whole new request
                if self.next_waiting and not told_waiting:
                    told_waiting = True
                    history.append(
                        "The user is already waiting with the next request. If the screen shows that this task is finished, "
                        "write only done now. Otherwise finish it first, without extra steps."
                    )
                if time.monotonic() - t_start - self.executor.waited_for_mouse_s > self.config.max_seconds:
                    done_summary = "Reached maximum time limit."
                    failed = True
                    break

                files = file_work >= FILE_WORK - CHECK_AHEAD
                check_due = DETAILED_TURNS if files or len(task_text.split()) >= DETAILED_WORDS else LONG_CHECK_TURNS
                if not told_to_check and turn >= check_due - CHECK_AHEAD and effective_mode in (Mode.DRIVE, Mode.BACKGROUND):
                    told_to_check = turn
                    history.append(
                        "This is a longer task, so check the result along the way, not in extra turns: in the same turn that makes "
                        "or changes the final result, add the commands that show it (run or view) and that compare it with the task "
                        "text: names, formats, limits, what must stay unchanged, anything empty or skipped, and the source of each "
                        "value you guessed. If what you then see is right, write done at once, without looking again."
                    )
                self._emit_state(cb, CompanionState.THINKING, "Checking the result…" if self.has_acted else f"Turn {turn}: reading desktop…")
                t_obs0 = time.perf_counter()
                target_app_filter = self.config.private_app if self.config.private_mode else ""

                # Fast Tree-First lane via `agent-desktop` (no screenshot encoding / no vision tokens!)
                # Used whenever tree_first=True, agent-desktop is installed, mode != GUIDE, and no `inspect` crop pending.
                use_tree_only = (
                    bool(self.config.tree_first)
                    and effective_mode != Mode.GUIDE
                    and not extra_pictures
                    and self.agent_desktop.available
                    and not self.fake
                )
                elements = ElementTable()
                frame: Frame | None = None
                images: list[Frame] = []
                attached: list[str] = []

                screen_read = True
                drive_live = effective_mode == Mode.DRIVE and not self.fake
                acts_live = effective_mode in (Mode.DRIVE, Mode.BACKGROUND) and not self.fake
                web = False  # front window is a browser: only pixels are useful
                if turn == 1 and not self.has_acted and use_tree_only and not self.config.private_mode and can_skip_screen(task_text):
                    screen_read = False
                    frame = Frame(jpeg=b"", width=1280, height=720)
                elif drive_live:
                    self.executor.pin_window(0)
                    await asyncio.to_thread(self.executor.raise_opened_window)  # one that came late
                    self.executor.focus_work_window()
                    front = work_window()
                    self.executor.pin_window(front.xid if front else 0)
                    active_app = front.app_name if front else active_app
                    web = (
                        is_browser(active_app)
                        or active_app.lower() in self._pixel_apps
                        or bool(front and front.pid in self._pixel_pids)
                    )
                before = self.capturer.thumbnail() if drive_live and screen_read else None
                if before is not None and prev_mutated:
                    same = [t for t, shown in screens if not self.capturer.changed(shown, before)]
                    screens.append((turn, before))
                    del screens[:-80]
                    if len(same) >= SAME_SCREEN_TIMES - 1 and turn >= circling_until:
                        circling_until = turn + 6
                        history.append(
                            f"This same screen came up in turns {', '.join(map(str, same[-6:]))} too. If you are going round in circles, "
                            "write a note with all that it tells you, then try something you have not tried yet."
                        )
                if drive_live and not screen_read:
                    front = work_window()
                front_title = front.title if drive_live and front else ""  # compared with later titles, so kept whole
                # Only the tree of the window the model is told is in front may be shown with it. An app
                # missing from the accessibility tree (OBS and other Qt apps started without it) must give
                # a screenshot, never the tree of some other window behind it.
                target_win = (front if drive_live else work_window()) if not (self.fake or target_app_filter) else None
                target_pid = target_win.pid if target_win is not None else 0
                shielded_front = bool(not self.fake and target_win is not None and self.shield.protects(target_win))
                if shielded_front:
                    self._emit_log(cb, f"[privacy-shield] hiding protected window '{target_win.app_name}'")

                # Optional Browser/Electron CDP bridge: direct DOM `#N` controls when targeting a browser
                # (or when no desktop GUI window exists, e.g. headless CDP). Never hijack a focused non-browser app.
                if (
                    self.config.browser_bridge
                    and (web or target_win is None)
                    and screen_read
                    and not self.fake
                    and not shielded_front
                ):
                    if await self.cdp.available():
                        cdp_els = await self.cdp.snapshot(
                            max_elements=90, window=target_win, scale=self.capturer.display_scale()
                        )
                        if len(cdp_els) > 0 or effective_mode == Mode.BACKGROUND:
                            elements = cdp_els
                            web = True
                            self._emit_log(cb, f"[cdp] {elements.window_title or 'Browser'}: {len(elements)} DOM elements")
                            if frame is None and effective_mode == Mode.BACKGROUND:
                                cdp_frame = await self.cdp.capture_frame(
                                    max_width=self.config.max_width,
                                    quality=self.config.jpeg_quality,
                                )
                                if cdp_frame is not None:
                                    frame = cdp_frame
                                    images = [frame]

                # A browser's tree is slow (~3s) and holds only toolbar buttons without positions
                if use_tree_only and screen_read and not web and not shielded_front:
                    # In a thread, so that the next request to the model is prepared meanwhile
                    elements = await asyncio.to_thread(
                        self.agent_desktop.snapshot,
                        app_name=target_app_filter,
                        pid=target_pid,
                        window_title=front_title,
                        max_elements=90,
                    )
                    if target_pid and elements.pid != target_pid:
                        elements = ElementTable()

                    # If the previous mutating turn visibly changed the screen while the accessibility
                    # tree stayed identical, an AT-SPI-invisible popup/menu/overlay/canvas updated -> see pixels!
                    if (
                        drive_live
                        and prev_mutated
                        and prev_before_thumb is not None
                        and before is not None
                        and prev_tree_sig is not None
                        and len(elements) > 0
                        and elements.signature() == prev_tree_sig
                        and self.capturer.changed(prev_before_thumb, before)
                    ):
                        force_vision = True

                    # Only permanently mark a process as pixel-only when it is absent from the
                    # accessibility bus or exposes an unlabeled Electron-style box tree; small dialogs
                    # (1-3 buttons) simply attach a screenshot for this turn while keeping their #N controls.
                    if drive_live and len(elements) == 0:
                        has_pid = getattr(self.agent_desktop, "has_pid", lambda _p: False)
                        if target_pid and not has_pid(target_pid):
                            self._pixel_pids.add(target_pid)
                        web = True
                    elif drive_live and len(elements) >= 10 and not tree_is_useful(elements):
                        if target_pid:
                            self._pixel_pids.add(target_pid)
                        else:
                            self._pixel_apps.add(active_app.lower())
                        web, elements = True, ElementTable()

                    need_screenshot = force_vision or tree_needs_vision(elements)
                    if drive_live and not need_screenshot and not elements.has_open_menu and list_override_popups():
                        need_screenshot = True

                    if len(elements) > 0 and not need_screenshot:
                        sw, sh = self.executor.screen_size()
                        frame = Frame(jpeg=b"", width=1280, height=720, screen_width=sw, screen_height=sh)
                        self._emit_log(
                            cb,
                            f"[fast-tree] {elements.app_name}: {len(elements)} elements via agent-desktop (no screenshot)",
                        )

                if frame is None:
                    # Vision lane (Guide mode, hybrid fallback, or when app has no accessible controls)
                    frame = await asyncio.to_thread(self.capturer.capture, force=True)
                    assert frame is not None
                    if len(elements) == 0 and not web and not shielded_front:
                        if self.agent_desktop.available and not self.fake and not use_tree_only:
                            elements = self.agent_desktop.snapshot(
                                app_name=target_app_filter,
                                pid=target_pid,
                                window_title=front_title,
                                max_elements=90,
                            )
                        if len(elements) == 0:
                            elements = self.atspi.snapshot(app_name=target_app_filter, pid=target_pid)
                        if target_pid and elements.pid and elements.pid != target_pid:
                            elements = ElementTable()
                    if len(elements) > 0 and use_tree_only:
                        self._emit_log(
                            cb,
                            f"[hybrid] {elements.app_name}: {len(elements)} elements + screenshot",
                        )
                    images = [frame]
                    if extra_pictures:
                        images += [f for _, f in extra_pictures]
                        attached = [what for what, _ in extra_pictures]
                        extra_pictures.clear()
                    force_vision = False

                if self.config.record_frames and frame.jpeg:
                    if rel_frame := telemetry.save_frame(turn, frame.jpeg):
                        telemetry.record("frame", turn=turn, frame_file=rel_frame, width=frame.width, height=frame.height)

                obs_ms = (time.perf_counter() - t_obs0) * 1000.0
                active_app = elements.app_name or active_app or ("" if self.fake else _work_app_name())
                app_notes = (
                    self.notes_store.for_app(active_app) if self.config.app_notes_enabled else []
                )

                sys_prompt = build_system_prompt(
                    mode=effective_mode,
                    coord_space=coord_space,
                    has_elements=len(elements) > 0,
                    language=self.config.stt_language,
                )
                effective_task = (
                    f"{task_text}\n\n[SAID BY THE USER SINCE THEN, latest last. Follow it immediately. If it corrects the task, "
                    "it overrides earlier steps. If it is a new request, the task above is over: do only the new one]: "
                    + " | ".join(steer_notes)
                    if steer_notes
                    else task_text
                )
                user_ctx = build_turn_context(
                    task=effective_task,
                    turn=turn,
                    frame=frame,
                    mode=effective_mode,
                    active_app=active_app,
                    elements=elements,
                    history=history,
                    notes=notes,
                    app_notes=app_notes,
                    memory=memory_lines,
                    workflows=workflow_lines,
                    screen_read=screen_read,
                    window_title=short_title(front_title),
                    windows=list_for_model(all_titles=not self.config.private_mode) if acts_live else None,
                    downloads=new_downloads(started_at) if acts_live and not self.config.private_mode else None,
                    coord_space=coord_space,
                    attached=attached,
                )

                messages = [Message("system", sys_prompt), Message("user", user_ctx)]
                parser = LineParser(
                    width=frame.width,
                    height=frame.height,
                    space=coord_space,
                    elements=elements if len(elements) > 0 else None,
                )

                cmd_queue: asyncio.Queue[Command | None] = asyncio.Queue()
                last_act_at = time.monotonic()
                self.executor.before_action = before
                self.executor.short_waits = drive_live and not last_turn_waited and not _ASKS_TO_WAIT.search(effective_task)
                turn_done = False
                turn_saw_inspect = False
                turn_acted = False
                turn_needs_vision = False
                turn_rejected = False
                turn_repeated = False
                turn_launches = False  # a `run` may have opened a window
                turn_errors: list[str] = []
                turn_verbs: list[str] = []

                async def _dispatcher(
                    q: asyncio.Queue[Command | None] = cmd_queue,
                    cur_frame: Frame = frame,
                    cur_els: ElementTable = elements,
                    cur_turn: int = turn,
                    cur_obs_ms: float = obs_ms,
                    errors: list[str] = turn_errors,
                    cur_screen_read: bool = screen_read,
                    cur_web: bool = web,
                    verbs: list[str] = turn_verbs,
                    cur_before=before,
                    cur_drive: bool = drive_live,
                    cur_last: bool = last_look,
                    told: int = told_to_check,
                    cur_terminal: bool = drive_live and screen_read and is_terminal(active_app),
                    watching: asyncio.Task[bool] | None = None,
                ) -> None:
                    nonlocal last_act_at, nudged, checked, file_work, looked_since, turn_launches, failed, done_summary, turn_done, turn_saw_inspect, turn_acted, turn_needs_vision, turn_repeated
                    unseen_terminal = False
                    while True:
                        cmd = await q.get()
                        if cmd is None:
                            return
                        if watching is not None and await watching:
                            continue  # written for a page that is gone
                        if self.killswitch.stopped or self.killswitch.paused:
                            continue
                        if self._steer_queue:
                            # User steered mid-turn: drop remaining stale-plan commands and re-plan immediately
                            turn_acted = True
                            continue
                        if cur_last and cmd.verb not in {"done", "answer"}:
                            turn_acted = True
                            continue
                        if cmd.verb == "note":
                            # It changes nothing, so it must not count as one of the actions of this turn
                            notes.append(f"(turn {cur_turn}) {cmd.args.get('text') or ''}")
                            self._emit_step(cb, task_item, TaskStep(command=cmd.describe(), status="done", detail=""))
                            turn_acted = True
                            continue
                        if cmd.verb == "done":
                            # `done` was written before the model could see that an action failed
                            if errors:
                                history.append(f"Turn {cur_turn}: done ignored, because an action failed: {errors[-1]}")
                                turn_acted = True
                                continue
                            claim = str(cmd.args.get("text") or "Done")
                            if _GAVE_UP.match(claim):
                                claim = f"FAILED: {claim}"  # said in plain words instead of the agreed form
                            if {"run", "view"} & set(verbs) and not claim.upper().startswith("FAILED"):
                                # its output was not known yet when `done` was written
                                history.append(f"Turn {cur_turn}: done not accepted yet: read the run output above first.")
                                turn_acted = True
                                continue
                            if cur_before is not None and not claim.upper().startswith("FAILED"):
                                if reason := await self._unverified(verbs, cur_before, turn=cur_turn):
                                    history.append(
                                        f"Turn {cur_turn}: done not accepted yet: {reason}. "
                                        "Check the screen: done if it worked, otherwise fix it."
                                    )
                                    turn_acted = True
                                    continue
                            if (
                                cur_turn >= (DETAILED_TURNS if file_work >= FILE_WORK or len(task_text.split()) >= DETAILED_WORDS else LONG_CHECK_TURNS)
                                and not checked
                                # Told in an earlier turn, and it has looked since (or all of its work is on the screen)
                                and not (told and cur_turn > told and (looked_since or not file_work))
                                and not cur_last
                                and not claim.upper().startswith("FAILED")
                                and not {"answer", "say"} & set(verbs)  # the user has already been told
                                and not self.next_waiting
                                and effective_mode in (Mode.DRIVE, Mode.BACKGROUND)
                            ):
                                checked = True
                                history.append(
                                    f"Turn {cur_turn}: done not accepted yet: check a task like this once before it ends. Go through the "
                                    "task text piece by piece, also file names, formats, limits and what must stay unchanged. Now try "
                                    "to prove your result wrong: with run or view, look at the final file itself, and at the source "
                                    "of each value or choice that you took from a name, a date, a summary or a guess. If similar "
                                    "candidates exist, compare them side by side. List what is still empty or was skipped, and search for it, "
                                    "also in pictures and scans, before you accept that. Do it all in this one turn, without done. "
                                    "Then fix what is wrong, or write done."
                                )
                                turn_acted = True
                                continue
                            done_summary = claim
                            gave_up = done_summary.upper().startswith("FAILED") and not declined
                            if gave_up and cur_turn > 1 and not nudged and not cur_last and effective_mode != Mode.GUIDE and "captcha" not in claim.lower():
                                # Models drop a task at the first obstacle although another way is open
                                nudged = True
                                history.append(
                                    f"Turn {cur_turn}: you wrote {claim[:200]}. Look again and try another way first: keyboard, "
                                    "a visible click, another app, run, or inspect. Only if none can work, write it again."
                                )
                                turn_acted = True
                                continue
                            if done_summary.upper().startswith("FAILED"):
                                failed = True
                                done_summary = done_summary[6:].lstrip(" :") or "Could not complete the task."
                            turn_done = True
                            self._emit_step(cb, task_item, TaskStep(command=cmd.raw, status="done", detail=done_summary))
                            continue

                        file_work += cmd.verb in {"run", "view"}
                        looked_since |= bool(told) and cmd.verb in {"run", "view"}
                        turn_launches |= cmd.verb == "run" and bool(_LAUNCHES.search(str(cmd.args.get("text") or "")))
                        opened_f11 = cmd.verb == "press" and list(cmd.args.get("keys") or []) == ["f11"] and "open" in verbs
                        if not cur_screen_read and cmd.verb in MUTATING and cmd.verb not in _NO_SCREEN_VERBS and not opened_f11:
                            # Never click or type at a screen the model has not seen
                            history.append(f"Turn {cur_turn}: {cmd.as_written} skipped: screen was not read yet")
                            turn_acted = True
                            errors.append("screen was not read yet")
                            continue
                        if errors and effective_mode != Mode.GUIDE:
                            # The rest of the plan assumed the failed step had worked
                            history.append(f"Turn {cur_turn}: {cmd.as_written} skipped after the error above")
                            continue
                        if unseen_terminal and cmd.verb in {"type", "press"}:
                            # It may be running something else, so the model has to look before typing
                            history.append(f"Turn {cur_turn}: {cmd.as_written} skipped: look at the terminal first")
                            continue
                        self.executor.nothing_done = cur_screen_read and not set(verbs) & _CHANGES
                        verbs.append(cmd.verb)
                        if cur_drive and cmd.verb in _SHOWS_RESULT:
                            # Clicks on a place replace it by the picture they take anyway
                            try:
                                if cmd.verb not in {"click", "double"}:
                                    self.executor.before_action = await asyncio.to_thread(self.capturer.thumbnail)
                            except Exception:
                                self.executor.before_action = None

                        ok, msg, inspect_f = await self._run_single_command(
                            cmd,
                            mode=effective_mode,
                            task_text=task_text,
                            task_item=task_item,
                            frame=cur_frame,
                            elements=cur_els,
                            cb=cb,
                            telemetry=telemetry,
                            turn=cur_turn,
                            obs_ms=cur_obs_ms,
                            transport_ms=self.provider.timing.transport_ms,
                            inference_ms=self.provider.timing.inference_ms,
                            needs_label=cur_web,
                            in_terminal=cur_terminal,
                        )
                        turn_acted = True
                        if cmd.verb in MUTATING:
                            last_act_at = time.monotonic()
                        if ok and cmd.verb not in {"wait", "note", "say", "inspect", "view"}:
                            self.has_acted = True
                        if self._last_cmd_needs_vision:
                            turn_needs_vision = True
                        if cmd.verb == "open" and ok and msg.startswith("switched to"):
                            verbs[-1] = "switch"
                        if cmd.verb == "open" and ok and cur_drive:
                            in_front = is_terminal(_work_app_name())
                            unseen_terminal = in_front and msg.startswith("switched to")
                            cur_terminal = in_front
                        if not ok and effective_mode != Mode.GUIDE:
                            if msg.startswith(("DENIED", "CANCELLED")):
                                declined.append(f"{cmd.describe()}: {msg}")
                            else:
                                errors.append(msg)
                        if cmd.verb == "answer":
                            ans_val = str(cmd.args.get("text") or "")
                            if ans_val:
                                answer_texts.append(ans_val)
                        executed_all.append(f"{cmd.raw} -> {msg[:300]}")
                        repeats = sum(h.split(": ", 1)[-1].startswith(f"{cmd.as_written} -> ") for h in history)
                        if repeats >= 2 and cmd.verb not in {"wait", "scroll", "press"}:
                            turn_repeated = True
                            history.append(f"You have now done `{cmd.as_written}` {repeats + 1} times. Try another way.")
                        history.append(f"Turn {cur_turn}: {cmd.as_written} -> {'OK' if ok else 'ERR'}: {msg}")
                        if inspect_f is not None:
                            extra_pictures.append((cmd.as_written, inspect_f))
                            del extra_pictures[:-MAX_PICTURES]
                            turn_saw_inspect = True

                watched, watching, watch = watch, None, None
                if watched is not None and frame.jpeg:
                    watching = asyncio.create_task(asyncio.to_thread(self._moved_on, watched))
                dispatch_task = self._dispatching = asyncio.create_task(_dispatcher(watching=watching))

                def outdated(watching: asyncio.Task[bool] | None = watching) -> bool:
                    return watching is not None and watching.done() and not watching.cancelled() and watching.result()

                self._emit_state(cb, CompanionState.THINKING, "Waiting for the model…")
                turn_self_tool_abort = False
                # Stream tokens from model with single transient-blip retry
                for attempt in range(2):
                    try:
                        async for chunk in _until(
                            self.provider.stream(messages, images=images, max_tokens=self.config.max_tokens),
                            lambda: self.killswitch.stopped or self.killswitch.paused or bool(self._steer_queue) or outdated(),
                        ):
                            for parsed in parser.feed(chunk):
                                if isinstance(parsed, Command):
                                    await cmd_queue.put(parsed)
                                elif isinstance(parsed, Rejected):
                                    turn_rejected = True
                                    history.append(f"Rejected `{parsed.raw}`: {parsed.reason}")
                        if not self._steer_queue and not outdated():
                            for parsed in parser.flush():
                                if isinstance(parsed, Command):
                                    await cmd_queue.put(parsed)
                                elif isinstance(parsed, Rejected):
                                    turn_rejected = True
                                    history.append(f"Rejected `{parsed.raw}`: {parsed.reason}")
                        break
                    except ProviderError as exc:
                        delay = blip_delay(exc)
                        if attempt == 0 and delay is not None and not self.killswitch.stopped:
                            self._emit_log(cb, f"Transient provider blip ({exc}); retrying in {delay:.1f}s…")
                            await asyncio.sleep(delay)
                            continue
                        if is_self_tool_abort(exc) and not self.killswitch.stopped:
                            turn_self_tool_abort = True
                            break
                        await cmd_queue.put(None)
                        await dispatch_task
                        raise

                await cmd_queue.put(None)
                await dispatch_task

                if self.killswitch.stopped or self.killswitch.paused:
                    break
                if self._steer_queue:
                    force_vision = True
                    continue
                if watched is not None and watching is not None and await watching:
                    self._emit_log(cb, f"[look again] the page changed {time.monotonic() - watched.since:.2f}s after the action")
                    self.executor.before_action = watched.before
                    await asyncio.to_thread(self._wait_for_page, cb, watched.old_title, watched.verbs, watched.since)
                    continue
                if turn_self_tool_abort:
                    self_tool_aborts += 1
                    self._emit_log(
                        cb,
                        f"[self-tool blocked] ({self_tool_aborts}/3) provider tried to use a tool of its own; retrying next turn",
                    )
                    if self_tool_aborts >= 3:
                        failed = True
                        done_summary = (
                            "Stopped because the model kept trying to use its own tools instead of Skydive commands."
                        )
                        break
                    history.append(
                        "Your last reply was stopped because you tried to use a built-in CLI tool of your own. "
                        "NEVER call external/built-in tools. Reply ONLY with plain-text Skydive command lines "
                        '(e.g. click, type, press, run, open, done).'
                    )
                    force_vision = True
                    continue
                self_tool_aborts = 0
                if turn_done:
                    if drive_live and set(turn_verbs) & _CHANGES:
                        await self._raise_opened_window()
                    pending_error = ""
                    break
                if turn_acted:
                    pending_error = turn_errors[-1] if turn_errors else ""
                # In Guide mode, finish after one turn unless model asked for `inspect`
                if effective_mode == Mode.GUIDE and not turn_saw_inspect:
                    done_summary = done_summary or "Guide shown on screen."
                    break
                if not turn_acted and not turn_saw_inspect:
                    # Words instead of commands: nothing happened, so this must never count as done
                    said = " ".join(parser.prose[:3])[:300]
                    empty_turns += 1
                    if empty_turns > 2:
                        failed = True
                        done_summary = f"The model stopped without finishing. It said: {said}" if said else (
                            "The model stopped without finishing: its replies held no usable command."
                        )
                        break
                    self._emit_log(cb, f"[no command] {said or (history[-1][:160] if turn_rejected else 'empty reply')}; asking again")
                    history.append(
                        "Your last reply held no valid command line, so NOTHING was done"
                        + (f" (you wrote: {said})" if said and not turn_rejected else "")
                        + ". Reply with command lines only, starting now. They are plain text that TuxDive runs for you. "
                        'If the task is finished write done "summary"; if it cannot be done write done "FAILED: reason".'
                    )
                    force_vision = True
                    continue
                empty_turns = 0
                last_turn_waited = "wait" in turn_verbs and self.executor.wait_cut_short
                # Give Ubuntu app a moment to repaint before capturing next turn's frame
                if effective_mode == Mode.DRY_RUN or self.fake:
                    continue
                mutated = bool(set(turn_verbs) & _CHANGES)
                page_wait = bool(set(turn_verbs) & {
                    "open",
                    "switch",
                    "click",
                    "double",
                    "press",
                    "el_press",
                    "el_double",
                    "el_right_click",
                    "el_select",
                }) and (web or "open" in turn_verbs or "switch" in turn_verbs)
                in_background = set(turn_verbs) <= _IN_BACKGROUND and not turn_launches
                if mutated and drive_live and not page_wait and not in_background:
                    await self._raise_opened_window()
                if page_wait:
                    peek = drive_live and web and not turn_errors
                    watch = await asyncio.to_thread(
                        self._wait_for_page, cb, front_title, set(turn_verbs), last_act_at, peek=peek
                    )
                elif not (mutated and drive_live) and not in_background:
                    await asyncio.sleep(0.35)

                # Escalate next turn to hybrid Vision + Tree whenever anything went wrong, was uncertain,
                # repeated, or produced no visible change on screen (self-healing for ALL apps).
                no_visual_effect = False
                if drive_live and mutated and before is not None and not set(turn_verbs) <= _NO_SCREEN_VERBS:
                    try:
                        no_visual_effect = not self.capturer.changed(before, self.capturer.thumbnail())
                    except Exception:
                        no_visual_effect = False
                if turn_errors or turn_needs_vision or turn_rejected or turn_repeated or no_visual_effect:
                    force_vision = True
                prev_tree_sig = elements.signature() if len(elements) > 0 else None
                prev_before_thumb = before
                prev_mutated = mutated and not (set(turn_verbs) <= _NO_SCREEN_VERBS)
            else:
                failed = True
                done_summary = f"Stopped after {turn_limit} steps without finishing."

            if self.killswitch.stopped:
                summary = self.killswitch.reason or "Stopped by user."
                task_item.status = "stopped"
                task_item.summary = summary
                task_item.finished_at = time.time()
                self._emit_state(cb, CompanionState.PAUSED, summary)
                return RunResult(
                    ok=False,
                    summary=summary,
                    task=task_item,
                    turns=turn if "turn" in locals() else 0,
                    telemetry_path=str(telemetry.path),
                    steps_executed=executed_all,
                )

            if pending_error:
                failed = True
                done_summary = f"{done_summary} Last error: {pending_error}".strip()
            final_msg = done_summary or "Completed."
            if declined:
                final_msg += f" (Skipped: {'; '.join(declined[:3])})"
            task_item.status = "error" if failed else "done"
            task_item.summary = final_msg
            task_item.finished_at = time.time()
            self._emit_state(cb, CompanionState.ERROR if failed else CompanionState.DONE, final_msg)
            telemetry.record("finish", ok=not failed, summary=final_msg)
            return RunResult(
                ok=not failed,
                error=final_msg if failed else "",
                summary=final_msg,
                task=task_item,
                turns=turn if "turn" in locals() else 1,
                answer_text="\n\n".join(answer_texts),
                telemetry_path=str(telemetry.path),
                steps_executed=executed_all,
            )

        except Exception as exc:
            err_msg = error_message(exc, self.provider.model)
            if shortcut_error:
                err_msg = f"{shortcut_error}. Then: {err_msg}"
            task_item.status = "error"
            task_item.summary = err_msg
            task_item.finished_at = time.time()
            self._emit_state(cb, CompanionState.ERROR, err_msg)
            telemetry.record("error", error=err_msg)
            return RunResult(
                ok=False,
                summary=err_msg,
                task=task_item,
                error=err_msg,
                telemetry_path=str(telemetry.path),
                steps_executed=executed_all,
            )
        finally:
            self.executor.short_waits = False
            self.executor.release_all()

    async def chat(
        self,
        prompt: str,
        *,
        history: list[Message] | None = None,
        attach_screen: bool = False,
        callbacks: RunCallbacks | None = None,
        keep_stop: bool = False,
    ) -> RunResult:
        """Pure ChatGPT/Gemini-style streaming conversation with optional live Ubuntu screen context."""
        cb = callbacks or RunCallbacks()
        if reply := self._memory_reply(prompt, cb):
            return reply
        if not keep_stop:
            self.killswitch.reset()
        self._task_seq += 1
        task_item = TaskItem(id=self._task_seq, text=prompt, mode=Mode.GUIDE)
        self.tasks[task_item.id] = task_item
        self._emit_state(cb, CompanionState.THINKING, f"Thinking ({self.provider.name})…")

        images: list[Frame] = []
        if attach_screen:
            try:
                frame = self.capturer.capture(force=True)
                if frame is not None:
                    images.append(frame)
            except Exception as exc:
                self._emit_log(cb, f"Screen attach skipped: {exc}")

        sys_msg = Message(
            "system",
            "You are TuxDive, a helpful, concise AI assistant running natively on Ubuntu Linux. "
            "Respond directly in clean Markdown (headings, lists, code blocks as appropriate). "
            + (
                "An up-to-date screenshot of the user's Ubuntu screen is attached; reference what you see accurately."
                if images
                else ""
            ),
        )
        if memory_lines := self.memory.context_lines():
            sys_msg = Message("system", sys_msg.content + "\n\n" + "\n".join(memory_lines))
        if wf_lines := self.workflows.context_lines(prompt, recent=self.memory.recent_entries()):
            sys_msg = Message("system", sys_msg.content + "\n\n" + "\n".join(wf_lines))
        msgs = [sys_msg]
        if history:
            msgs.extend(history[-16:])
        msgs.append(Message("user", prompt))

        chunks: list[str] = []
        try:
            async for delta in _until(
                self.provider.stream(msgs, images=images, max_tokens=max(1024, self.config.max_tokens)),
                lambda: self.killswitch.stopped,
            ):
                chunks.append(delta)
                if cb.on_token:
                    try:
                        cb.on_token(delta)
                    except Exception:
                        pass
            reply = "".join(chunks).strip()
            if self.killswitch.stopped:
                summary = reply or (self.killswitch.reason or "Stopped.")
                task_item.status = "stopped"
                task_item.summary = summary
                self._emit_state(cb, CompanionState.PAUSED, "Stopped")
                return RunResult(ok=False, summary=summary, task=task_item, answer_text=reply)
            task_item.status = "done"
            task_item.summary = reply
            self._emit_state(cb, CompanionState.DONE, "Ready")
            return RunResult(ok=True, summary=reply, task=task_item, turns=1, answer_text=reply)
        except Exception as exc:
            err = error_message(exc, self.provider.model)
            task_item.status = "error"
            task_item.summary = err
            self._emit_state(cb, CompanionState.ERROR, err[:80])
            return RunResult(ok=False, summary=err, task=task_item, error=err)
