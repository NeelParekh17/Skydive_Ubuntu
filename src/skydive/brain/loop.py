"""Streaming Brain Planner Loop with instant commands, incremental dispatch, and safety gate."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field, replace
from typing import Awaitable, Callable

from ..commands import MUTATING, Command, LineParser, Rejected, parse_line, quote
from ..config import Config, data_dir
from ..decide import Decider, get_decider
from ..instant import intent_to_command_line, is_browser, match_instant, normalize_link
from ..memory import MemoryStore
from ..notes import AppNotesStore
from ..providers import Provider, ProviderError, get_provider
from ..providers.base import blip_delay
from ..safety.gate import SafetyGate, Verdict
from ..safety.killswitch import KillSwitch
from ..telemetry import ActionTiming, Telemetry
from ..types import CompanionState, ElementTable, Frame, Message, Mode, TaskItem, TaskStep
from ..ubuntu.agent_desktop import AgentDesktopBridge
from ..ubuntu.apps import list_override_popups, resolve_desktop_app, work_window
from ..ubuntu.atspi import AtspiBridge
from ..ubuntu.capture import ScreenCapturer
from ..ubuntu.executor import UbuntuExecutor
from ..ubuntu.github import UploadError, plan_upload
from ..ubuntu.shell import fix_command_case, is_terminal
from ..ubuntu.windows import find_one, is_claude_session, is_window_id, list_for_model, short_title
from ..workflows import WorkflowStore
from .prompt import build_system_prompt, build_turn_context

# Requests that can be answered with `open` alone, so reading the screen first (~3s for Firefox) is wasted
_OPEN_ONLY = re.compile(r"^(?:\W*(?:hey|ok|okay|please|so|now|can you)\b)*\W*(?:open|launch|go to|search|look up|visit)\b", re.I)
_NEEDS_SCREEN = re.compile(
    r"\b(?:click|press|type|button|select|fill|scroll|play|this|here|screen|page|window|close|reply|write|first|second|"
    r"give|prompt|create|make|ask|tell|add|delete|remove|edit|put|set|enter|use|run|start|change|rename|install|"
    r"last|log ?in|sign|download|settings?|message|send|copy|paste|tabs?)\b",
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
_POINTS_AT_SCREEN = re.compile(r"\b(?:screen|page|window|click|press|scroll|tab|here|selected|highlighted)\b", re.I)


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


_NO_SCREEN_VERBS = frozenset({"open", "close", "run", "upload"})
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
        self.capturer = capturer or ScreenCapturer(
            max_width=config.max_width,
            jpeg_quality=config.jpeg_quality,
            private_app=config.private_app if config.private_mode else None,
            fake=fake,
        )
        self.atspi = atspi or AtspiBridge(fake=fake)
        self.agent_desktop = AgentDesktopBridge(fake=fake)
        self.executor = executor or UbuntuExecutor(
            capturer=self.capturer,
            atspi=self.atspi,
            agent_desktop=self.agent_desktop,
            fake=fake,
        )
        self.killswitch = killswitch or KillSwitch()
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

        # Always release held keys/buttons when emergency stop fires
        self.killswitch.on_stop(lambda _reason: self.executor.release_all())

    def reconfigure(self, config: Config) -> None:
        self.config = config
        self.provider = get_provider(config.provider, config)
        self.decider = get_decider(config.decider, config)
        self.safety = SafetyGate(self.decider, confirmations=config.confirmations)
        self.capturer.max_width = config.max_width
        self.capturer.jpeg_quality = config.jpeg_quality
        self.capturer.set_private_app(config.private_app if config.private_mode else None)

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
    ) -> tuple[bool, str, Frame | None]:
        """Validate with SafetyGate, prompt for confirmation if needed, then execute."""
        if self.killswitch.stopped:
            return False, self.killswitch.reason or "Stopped", None
        if self.killswitch.paused:
            return False, "Paused (user took control)", None

        # Hit-test coordinate clicks against AT-SPI elements for safety floor!
        target_el = cmd.element()
        if target_el is None and elements and "x" in cmd.args and "y" in cmd.args:
            sx, sy = frame.to_screen_coords(cmd.args["x"], cmd.args["y"])
            target_el = elements.hit_test(sx, sy)
        focused_el = elements.focused_element() if elements else None

        if cmd.verb in {"run", "upload"} and self.config.private_mode:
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
    ) -> RunResult:
        """Validate and run explicit Skydive command lines directly (used by MCP & scripts)."""
        cb = callbacks or RunCallbacks()
        self.killswitch.reset()
        self._task_seq += 1
        task_item = TaskItem(id=self._task_seq, text="; ".join(lines), mode=mode)
        self.tasks[task_item.id] = task_item
        telemetry = Telemetry()
        frame = self.capturer.latest()
        elements = self.atspi.snapshot(app_name=self.config.private_app if self.config.private_mode else "")
        executed: list[str] = []

        for idx, raw in enumerate(lines):
            parsed = parse_line(raw, width=frame.width, height=frame.height, index=idx, elements=elements)
            if not isinstance(parsed, Command):
                reason = parsed.reason if isinstance(parsed, Rejected) else "not a command"
                self._emit_step(cb, task_item, TaskStep(command=raw, status="error", detail=reason))
                continue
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
            )
            executed.append(f"{parsed.raw} -> {msg}")
            if not ok and self.killswitch.stopped:
                break

        task_item.status = "stopped" if self.killswitch.stopped else "done"
        task_item.finished_at = time.time()
        return RunResult(
            ok=not self.killswitch.stopped,
            summary="; ".join(executed) or "No commands executed",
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
    ) -> RunResult:
        """Run a user request and remember it, so the next request can refer back to it."""
        if reply := self._memory_reply(task_text, callbacks or RunCallbacks()):
            return reply
        res = await self._run_task(task_text, mode=mode, callbacks=callbacks)
        if res.task.mode != Mode.DRY_RUN:
            opened = [s.rsplit(" -> ", 1)[0] for s in res.steps_executed if s.startswith("open ")]
            self.memory.record(task_text, res.summary, ok=res.ok, opened=opened)
        return res

    async def _unverified(self, verbs: list[str], before) -> str:
        """Why `done` cannot be trusted yet, or "" if it can."""
        if {"type", "el_type"} & set(verbs):
            return "text was typed but the result has not been seen"
        if {"click", "double", "press", "drag", "el_press", "el_right_click", "el_double", "el_select"} & set(verbs):
            await asyncio.sleep(0.4)
            if not self.capturer.changed(before, self.capturer.thumbnail()):
                return "nothing visibly changed on screen"
        return ""

    def _wait_for_app(self, name: str, was_running: bool) -> None:
        """Wait for a just-opened app's window to appear and finish drawing."""
        deadline = time.monotonic() + (1.0 if was_running else 12.0)
        while work_window(name) is None and time.monotonic() < deadline:
            time.sleep(0.2)
        try:
            self.capturer.wait_until_settled(min_s=0.2 if was_running else 1.5, max_s=1.0 if was_running else 6.0)
        except Exception:
            pass

    def _wait_for_page(self, old_title: str, verbs: set[str]) -> None:
        t0 = time.monotonic()
        limit = 2.5 if "open" in verbs else 1.0 if verbs & {"click", "double"} else 0.0
        while time.monotonic() - t0 < limit:
            time.sleep(0.15)
            win = work_window()
            if win is not None and old_title and win.title != old_title:
                break
        try:
            self.capturer.wait_until_settled(min_s=0.3, max_s=2.0)
        except Exception:
            pass  # private mode without a visible window, Wayland without a grabber, ...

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

    async def _run_task(
        self,
        task_text: str,
        *,
        mode: Mode | None = None,
        callbacks: RunCallbacks | None = None,
    ) -> RunResult:
        """Run a user request end-to-end (instant command fast path or streaming multi-turn planner)."""
        cb = callbacks or RunCallbacks()
        effective_mode = mode or Mode.parse(self.config.default_mode)
        self.killswitch.reset()
        self._task_seq += 1
        task_item = TaskItem(id=self._task_seq, text=task_text, mode=effective_mode)
        self.tasks[task_item.id] = task_item
        telemetry = Telemetry()
        telemetry.record("start", task=task_text, mode=effective_mode.value, provider=self.provider.name)

        t_start = time.monotonic()
        active_app = (
            self.config.private_app
            if self.config.private_mode and self.config.private_app
            else ("" if self.fake else _work_app_name())
        )

        self.executor.user_mouse.reset()
        self.executor.waited_for_mouse_s = 0.0
        self.executor.pin_window(0)  # the previous request's window says nothing about this one
        shortcut_error = ""

        # ---- 1. Instant command fast path (< 5ms, zero LLM call, works offline!) ----
        if effective_mode != Mode.GUIDE:
            intent = match_instant(
                task_text,
                last_scroll=self.executor.last_scroll,
                app_name=active_app,
            )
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
        notes: list[str] = []
        executed_all: list[str] = []
        extra_inspect_frame: Frame | None = None
        done_summary = ""
        answer_texts: list[str] = []
        failed = False  # the task as a whole did not succeed
        pending_error = ""  # error from the latest turn that nothing has recovered from yet
        declined: list[str] = []
        memory_lines = self.memory.context_lines()
        recent_entries = self.memory.recent_entries()
        workflow_lines = self.workflows.context_lines(task_text, recent=recent_entries)
        turn_limit = max(self.config.max_turns, 40) if workflow_lines else self.config.max_turns
        force_vision = False
        prev_tree_sig: tuple | None = None
        prev_before_thumb = None
        prev_mutated = False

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
                        await asyncio.to_thread(self._wait_for_app, app.name, was_running)

            for turn in range(1, turn_limit + 1):
                if self.killswitch.stopped:
                    break
                if time.monotonic() - t_start - self.executor.waited_for_mouse_s > self.config.max_seconds:
                    done_summary = "Reached maximum time limit."
                    failed = True
                    break

                self._emit_state(cb, CompanionState.THINKING, f"Turn {turn}: reading desktop…")
                t_obs0 = time.perf_counter()
                target_app_filter = self.config.private_app if self.config.private_mode else ""

                # Fast Tree-First lane via `agent-desktop` (no screenshot encoding / no vision tokens!)
                # Used whenever tree_first=True, agent-desktop is installed, mode != GUIDE, and no `inspect` crop pending.
                use_tree_only = (
                    bool(self.config.tree_first)
                    and effective_mode != Mode.GUIDE
                    and extra_inspect_frame is None
                    and self.agent_desktop.available
                    and not self.fake
                )
                elements = ElementTable()
                frame: Frame | None = None
                images: list[Frame] = []

                screen_read = True
                drive_live = effective_mode == Mode.DRIVE and not self.fake
                acts_live = effective_mode in (Mode.DRIVE, Mode.BACKGROUND) and not self.fake
                web = False  # front window is a browser: only pixels are useful
                if turn == 1 and use_tree_only and not self.config.private_mode and can_skip_screen(task_text):
                    screen_read = False
                    frame = Frame(jpeg=b"", width=1280, height=720)
                elif drive_live:
                    self.executor.pin_window(0)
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
                if drive_live and not screen_read:
                    front = work_window()
                front_title = front.title if drive_live and front else ""  # compared with later titles, so kept whole
                # Only the tree of the window the model is told is in front may be shown with it. An app
                # missing from the accessibility tree (OBS and other Qt apps started without it) must give
                # a screenshot, never the tree of some other window behind it.
                target_win = (front if drive_live else work_window()) if not (self.fake or target_app_filter) else None
                target_pid = target_win.pid if target_win is not None else 0

                # A browser's tree is slow (~3s) and holds only toolbar buttons without positions
                if use_tree_only and screen_read and not web:
                    elements = self.agent_desktop.snapshot(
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
                    frame = self.capturer.capture(force=True)
                    assert frame is not None
                    if len(elements) == 0 and not web:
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
                    if extra_inspect_frame is not None:
                        images.append(extra_inspect_frame)
                        extra_inspect_frame = None
                    force_vision = False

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
                user_ctx = build_turn_context(
                    task=task_text,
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
                )

                messages = [Message("system", sys_prompt), Message("user", user_ctx)]
                parser = LineParser(
                    width=frame.width,
                    height=frame.height,
                    space=coord_space,
                    elements=elements if len(elements) > 0 else None,
                )

                cmd_queue: asyncio.Queue[Command | None] = asyncio.Queue()
                turn_done = False
                turn_saw_inspect = False
                turn_acted = False
                turn_needs_vision = False
                turn_rejected = False
                turn_repeated = False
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
                    cur_terminal: bool = drive_live and screen_read and is_terminal(active_app),
                ) -> None:
                    nonlocal failed, done_summary, turn_done, turn_saw_inspect, turn_acted, turn_needs_vision, turn_repeated, extra_inspect_frame
                    unseen_terminal = False
                    while True:
                        cmd = await q.get()
                        if cmd is None:
                            return
                        if self.killswitch.stopped or self.killswitch.paused:
                            continue
                        if cmd.verb == "note":
                            notes.append(str(cmd.args.get("text") or ""))
                        if cmd.verb == "done":
                            # `done` was written before the model could see that an action failed
                            if errors:
                                history.append(f"Turn {cur_turn}: done ignored, because an action failed: {errors[-1]}")
                                turn_acted = True
                                continue
                            claim = str(cmd.args.get("text") or "Done")
                            if "run" in verbs and not claim.upper().startswith("FAILED"):
                                # its output was not known yet when `done` was written
                                history.append(f"Turn {cur_turn}: done not accepted yet: read the run output above first.")
                                turn_acted = True
                                continue
                            if cur_before is not None and not claim.upper().startswith("FAILED"):
                                if reason := await self._unverified(verbs, cur_before):
                                    history.append(
                                        f"Turn {cur_turn}: done not accepted yet: {reason}. "
                                        "Check the screen: done if it worked, otherwise fix it."
                                    )
                                    turn_acted = True
                                    continue
                            done_summary = claim
                            if done_summary.upper().startswith("FAILED"):
                                failed = True
                                done_summary = done_summary[6:].lstrip(" :") or "Could not complete the task."
                            turn_done = True
                            self._emit_step(cb, task_item, TaskStep(command=cmd.raw, status="done", detail=done_summary))
                            continue

                        if not cur_screen_read and cmd.verb in MUTATING and cmd.verb not in _NO_SCREEN_VERBS:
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
                        verbs.append(cmd.verb)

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
                        if self._last_cmd_needs_vision:
                            turn_needs_vision = True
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
                            extra_inspect_frame = inspect_f
                            turn_saw_inspect = True

                dispatch_task = asyncio.create_task(_dispatcher())

                # Stream tokens from model with single transient-blip retry
                for attempt in range(2):
                    try:
                        async for chunk in self.provider.stream(
                            messages, images=images, max_tokens=self.config.max_tokens
                        ):
                            if self.killswitch.stopped or self.killswitch.paused:
                                break
                            for parsed in parser.feed(chunk):
                                if isinstance(parsed, Command):
                                    await cmd_queue.put(parsed)
                                elif isinstance(parsed, Rejected):
                                    turn_rejected = True
                                    history.append(f"Rejected `{parsed.raw}`: {parsed.reason}")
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
                        await cmd_queue.put(None)
                        await dispatch_task
                        raise

                await cmd_queue.put(None)
                await dispatch_task

                if self.killswitch.stopped or self.killswitch.paused:
                    break
                if turn_done:
                    pending_error = ""
                    break
                if turn_acted:
                    pending_error = turn_errors[-1] if turn_errors else ""
                # In Guide mode, finish after one turn unless model asked for `inspect`
                if effective_mode == Mode.GUIDE and not turn_saw_inspect:
                    done_summary = done_summary or "Guide shown on screen."
                    break
                if not turn_acted and not turn_saw_inspect:
                    if parser.prose:
                        done_summary = " ".join(parser.prose[:3])
                    else:
                        done_summary = "Model returned no further commands."
                    break
                # Give Ubuntu app a moment to repaint before capturing next turn's frame
                if effective_mode == Mode.DRY_RUN or self.fake:
                    continue
                mutated = bool(set(turn_verbs) & MUTATING)
                if set(turn_verbs) & {
                    "open",
                    "click",
                    "double",
                    "press",
                    "el_press",
                    "el_double",
                    "el_right_click",
                    "el_select",
                } and (web or "open" in turn_verbs):
                    # Page loads: new title first (if any), then wait for the picture to stop changing
                    await asyncio.to_thread(self._wait_for_page, front_title, set(turn_verbs))
                else:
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
            err_msg = f"{shortcut_error}. Then: {exc}" if shortcut_error else str(exc)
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
            self.executor.release_all()

    async def chat(
        self,
        prompt: str,
        *,
        history: list[Message] | None = None,
        attach_screen: bool = False,
        callbacks: RunCallbacks | None = None,
    ) -> RunResult:
        """Pure ChatGPT/Gemini-style streaming conversation with optional live Ubuntu screen context."""
        cb = callbacks or RunCallbacks()
        if reply := self._memory_reply(prompt, cb):
            return reply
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
            "You are Skydive, a helpful, concise AI assistant running natively on Ubuntu Linux. "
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
            async for delta in self.provider.stream(msgs, images=images, max_tokens=max(1024, self.config.max_tokens)):
                if self.killswitch.stopped:
                    break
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
            err = str(exc)
            task_item.status = "error"
            task_item.summary = err
            self._emit_state(cb, CompanionState.ERROR, err[:80])
            return RunResult(ok=False, summary=err, task=task_item, error=err)
