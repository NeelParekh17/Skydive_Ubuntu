"""Defense-in-depth Safety Gate enforced in code before every action.

Evaluation order:
1. Mode enforcement: Guide mode strictly denies every non-GUIDE_VERBS command.
2. Always-ask rules (a yes is needed even when confirmations are off): dangerous Ubuntu/Linux shell text (`rm -rf`, `sudo`, `mkfs`,
   `dd if=`, fork bomb, `curl|sh`, `wget|bash`, `chmod -R 777 /`, self-spawning
   `skydive` with safety disabled), after stripping invisible chars & shell line-continuations.
3. Confirm rules (only when confirmations are on, which is the default; when off, only 1 and 2 apply):
   - Shell commands that change things, GitHub uploads, and keys sent to a terminal.
   - Close/quit combos (`Alt+F4`, `Ctrl+Q`, `Ctrl+W`, `Ctrl+F4`).
   - Destructive / lock combos (`Shift+Delete`, `Super+L`, `Ctrl+Alt+Delete`).
   - Send combos (`Ctrl+Return`) and multi-line typed text (`\\n`).
   - Password fields (never fast-pathed).
4. Deterministic element/dialog risk floor: buttons/targets named Delete/Send/Pay/Submit/etc.
5. Fast path: single-line typing/focus into ordinary safe text fields skips LLM decider.
6. Decider risk assessment for all other mutating actions.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from ..commands import GUIDE_VERBS, MUTATING, Command
from ..decide.base import Decider
from ..decide.local import LocalDecider, find_risk_words, is_backs_out
from ..types import Frame, Mode, UIElement
from ..ubuntu.shell import is_read_only

# Characters that act like Return/Enter when typed
LINE_BREAKS = frozenset("\n\r\x03\x0b\x0c\x85\u2028\u2029")

# Dangerous Linux shell text patterns
_SHELL = r"(?:(?:ba|z|da|k|a|c|tc)?sh|fish)\b"
_INTERP = r"(?:python[0-9.]*|perl[0-9.]*|ruby|node(?:js)?|php[0-9.]*)\b"
_FETCH = r"\b(?:curl|wget)\b"
_REMOTE_SCRIPT = (
    rf"{_FETCH}[^\r\n]*?\|\s*(?:sudo\s+|env\s+\S+\s+|nohup\s+)?(?:/[\w./-]*)?(?:{_SHELL}|{_INTERP})"
    rf"|\b(?:{_SHELL}|{_INTERP}|eval|source)\b[^\r\n;|&]*?(?:\$\(|<\(|`)[^)`]*?{_FETCH}"
)
_LINUX_DANGER = re.compile(
    r"("
    r"\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r|\brm\s+--no-preserve-root"
    r"|\bsudo\b|\bpkexec\b|\bdoas\b"
    r"|\bsecret-tool\b|\bsecretstorage\b|\bkeyring_get\b|\baskpass\b"  # could read the saved password
    r"|\bmkfs(?:\.[a-z0-9]+)?\b|\bdd\s+if="
    r"|:\(\)\s*\{|\bchmod\s+-R\s+777\s+/|\bchown\s+-R\s+\S+\s+/"
    r"|\b(?:shutdown|poweroff|reboot|halt)\b|\bsystemctl\s+(?:poweroff|reboot|disable|stop)\b"
    r"|" + _REMOTE_SCRIPT + r")",
    re.I | re.M,
)

# Self-spawning skydive with safety flags turned off
_SELF_SPAWN = re.compile(
    r"(?:python[\d.]*\s+-m\s+skydive(?:\.cli)?|\b(?:skydive|tuxdive)\b)\s+(?:run|serve|gui|mcp)\b",
    re.I,
)
# Tools that press keys and buttons themselves: through `run` they would go around mode, shield and confirmations
_DESKTOP_TOOL = re.compile(
    r"(?<![\w.-])(agent-desktop|xdotool|ydotool|dotool|wtype|org\.skydive[\w.]*|org\.gnome\.Mutter\.RemoteDesktop"
    r"|org\.freedesktop\.portal\.RemoteDesktop)(?![\w-])"
)
# Commands that may name such a tool, because they only look it up, install it or print it
_NAMES_ONLY = frozenset(
    "apt apt-get apt-cache aptitude dpkg dpkg-query snap flatpak pip pip3 pipx uv npm cargo brew which whereis type man whatis"
    " apropos info grep egrep fgrep rg cat less more head tail wc ls stat file echo printf git gh cd mkdir pgrep pkill killall ps"
    " systemctl journalctl".split()
)
_RUNS_TEXT = re.compile(rf"(?:{_SHELL}|{_INTERP}|eval|source|\.)$")
_PREFIX_WORD = re.compile(r"(?:sudo|env|if|then|do|else|while|until|!|\{|time|-\S*)$")


def desktop_tool(text: str) -> str | None:
    """The tool that this shell command would control the desktop with, or None.

    Any mention counts, also inside quotes (`bash -c '...'`), unless every part that names the tool starts with a
    command from _NAMES_ONLY. This stops a model that takes a shortcut. It is not a sandbox: a script written to a
    file first can still do anything, which is why `run` asks the user.
    """
    plain = re.sub(r"[\"'\\]", "", normalize_shell_text(text))
    if not (m := _DESKTOP_TOOL.search(plain)):
        return None
    runs_text = False
    for part in re.split(r"[;&|\n()`]+", plain):
        words = part.split()
        while words and _PREFIX_WORD.match(words[0]):
            words.pop(0)
        if not words:
            continue
        looks_up = words[:2] in (["command", "-v"], ["command", "-V"])
        if (found := _DESKTOP_TOOL.search(part)) and words[0] not in _NAMES_ONLY and not looks_up:
            return found[1]
        runs_text = runs_text or bool(_RUNS_TEXT.match(words[0].rsplit("/", 1)[-1]))
    return m[1] if runs_text else None  # echo "xdotool ..." | bash


_CHECKS_OFF = re.compile(r"(?:--no-confirm|--yes-live|--allow-all)", re.I)

# Ubuntu keyboard combos
CLOSE_COMBOS: list[frozenset[str]] = [
    frozenset({"alt", "f4"}),
    frozenset({"control", "f4"}),
    frozenset({"control", "w"}),
    frozenset({"control", "q"}),
]
DANGEROUS_COMBOS: list[frozenset[str]] = [
    frozenset({"shift", "delete"}),
    frozenset({"super", "l"}),
    frozenset({"control", "alt", "delete"}),
    frozenset({"control", "alt", "backspace"}),
]
SEND_COMBOS: list[frozenset[str]] = [
    frozenset({"control", "return"}),
    frozenset({"alt", "return"}),
]
SAFE_NAV_COMBOS: list[frozenset[str]] = [
    frozenset({"control", "l"}),
    frozenset({"control", "t"}),
    frozenset({"control", "f"}),
    frozenset({"control", "r"}),
    frozenset({"control", "c"}),
    frozenset({"control", "a"}),
    frozenset({"control", "z"}),
    frozenset({"control", "tab"}),
    frozenset({"control", "shift", "tab"}),
    frozenset({"control", "equal"}),
    frozenset({"control", "minus"}),
    frozenset({"alt", "left"}),
    frozenset({"alt", "right"}),
    frozenset({"alt", "tab"}),
]


_URL_QUERY_TEXT = re.compile(r"([?&](?:q|query|search|search_query|name)=)[^&\"\s]*", re.I)


def normalize_shell_text(text: str) -> str:
    """Strip invisible unicode marks, shell backslash escapes in words, and line continuations."""
    s = "".join(ch for ch in unicodedata.normalize("NFKC", text) if unicodedata.category(ch) != "Cf")
    s = re.sub(r"\\\r?\n", "", s)
    # Remove simple shell quote/backslash splitting like `s\udo` or `s''udo`
    s = re.sub(r"\\([A-Za-z])", r"\1", s)
    s = re.sub(r"''|\"\"", "", s)
    return s


# `curl ... | python3 -c '...'` with the program written out: what was downloaded is read as data and never run
_READS_DATA = re.compile(
    r"""\|\s*python3?\s+-c\s+(?:'(?P<single>[^']*)'|"(?P<double>(?:[^"\\]|\\.)*)")(?=\s*(?:$|[|;)]|&&|2>&1|2>/dev/null))""", re.S
)
_DATA_MODULES = frozenset("sys re json html csv math collections datetime itertools textwrap".split())
_IMPORT = re.compile(r"(?:\bfrom\s+([\w.]+)\s+)?\bimport\s+([\w., \t]+)")
# Ways for a program to run text, reach other modules or touch files
_CAN_DO_MORE = re.compile(
    r"\b(?:exec|eval|compile|open|input|getattr|setattr|globals|locals|vars|builtins|bltns|modules|importlib|os|subprocess"
    r"|system|popen|breakpoint|help|codecs|settrace|setprofile|string|formatter|get_field|enum|types|operator)\b|__|\._|\bf_\w", re.I
)


def _only_reads(m: re.Match[str]) -> str:
    """`| cat` for a program that can only work on its input and print, else the text as it was."""
    code = m["single"] if m["single"] is not None else m["double"]
    if m["single"] is None and re.search(r"[`$]", code):
        return m[0]  # the shell would put something else in there
    code = unicodedata.normalize("NFKC", code)
    if _CAN_DO_MORE.search(code) or len(re.findall(r"\bimport\b", code)) != len(imports := _IMPORT.findall(code)):
        return m[0]
    for source, names in imports:
        used = [source] if source else [n.split()[0] if n.split() else "" for n in names.split(",")]
        if not set(used) <= _DATA_MODULES:
            return m[0]
    return "| cat"


def danger_reason(text: str) -> str | None:
    """Why this text always needs the user's yes, or None if it holds no dangerous shell command."""
    text = _READS_DATA.sub(_only_reads, text)
    for candidate in (text, normalize_shell_text(text)):
        if m := _LINUX_DANGER.search(candidate):
            found = m.group(0).strip()[:40]
            if found.lower() in {"sudo", "pkexec", "doas"}:
                return f"runs as administrator ({found})"
            return f"dangerous shell command ({found})"
        if _SELF_SPAWN.search(candidate) and _CHECKS_OFF.search(candidate):
            return "launches another TuxDive agent with safety checks disabled"
    return None


# "close the terminal" must not end every terminal and whatever is running in them
_KILL_TERMINALS = re.compile(
    r"\b(?:pkill|killall)\b[^;|&\n]*(?:terminal|konsole|kitty|alacritty|tilix|xterm|wezterm|terminator|ptyxis|ghostty)", re.I
)


@dataclass
class Verdict:
    decision: str  # "allow" | "confirm" | "deny"
    reason: str
    risk_score: float = 0.0
    dangerous: bool = False  # only the user may approve this, never another program
    # What the question is about, so that it can be shown right there: x, y, width, height on screen, and a picture
    anchor: tuple[int, int, int, int] | None = None
    preview: bytes = b""


def _always_ask(reason: str) -> Verdict:
    """Ask even when confirmations are off."""
    return Verdict("confirm", reason, risk_score=1.0, dangerous=True)


class SafetyGate:
    """Evaluates every parsed Command before execution."""

    def __init__(
        self,
        decider: Decider | None = None,
        *,
        confirmations: bool = True,
        risk_threshold: float = 0.65,
    ):
        self.decider: Decider = decider or LocalDecider()
        self.local_floor = LocalDecider()
        self.confirmations = confirmations
        self.risk_threshold = risk_threshold

    async def evaluate(
        self,
        cmd: Command,
        *,
        mode: Mode,
        task: str = "",
        target_element: UIElement | None = None,
        focused_element: UIElement | None = None,
        frame: Frame | None = None,
        needs_label: bool = False,
        in_terminal: bool = False,
    ) -> Verdict:
        # 1. Guide mode hard enforcement
        if mode == Mode.GUIDE and cmd.verb not in GUIDE_VERBS:
            return Verdict("deny", f"Guide mode never executes '{cmd.verb}'", risk_score=1.0)

        if cmd.verb == "view":  # like `run "cat ..."`: what is in the file goes to the AI model
            return self._maybe_confirm("shows this file to the AI model", 0.9)

        # Non-mutating commands (say, answer, note, done, wait, inspect, move, Guide shapes)
        if cmd.verb not in MUTATING:
            return Verdict("allow", "non-mutating command", risk_score=0.0)

        el = cmd.element() or target_element

        # 2. Dangerous shell text always asks
        if cmd.verb in {"type", "el_type"}:
            text = str(cmd.args.get("text") or "")
            if danger := danger_reason(text):
                return _always_ask(danger)
            if _SELF_SPAWN.search(text) or _SELF_SPAWN.search(normalize_shell_text(text)):
                return self._maybe_confirm("launching another TuxDive instance", 0.9)
            # Multi-line text presses Return mid-stream (could send message / execute command)
            if any(ch in LINE_BREAKS for ch in text):
                return self._maybe_confirm("typed text contains a newline/Return", 0.8)

        if cmd.verb == "run":
            text = str(cmd.args.get("text") or "")
            if tool := desktop_tool(text):
                return Verdict("deny", f"run cannot control the desktop with {tool}: use click, type, press and #N commands", risk_score=0.9)
            if danger := danger_reason(text):
                return _always_ask(danger)
            if _KILL_TERMINALS.search(normalize_shell_text(text)):
                return _always_ask("closes every terminal and whatever is running in them")
            if is_read_only(text):
                return Verdict("allow", "read-only command", risk_score=0.05)
            return self._maybe_confirm("runs this command on your computer", 0.9)
        if cmd.verb == "delegate":
            from ..coding import AGENTS

            return _always_ask(f"lets {AGENTS[cmd.args['agent']][0]} change files in '{cmd.args['folder']}'")
        if cmd.verb == "close":
            return self._maybe_confirm("closes this window and whatever is running in it", 0.9)
        if cmd.verb == "upload":
            return self._maybe_confirm("uploads files to GitHub", 0.95)
        # Text in a terminal is a command, and the terminal may be running something else (an AI session, ssh)
        if in_terminal and cmd.verb in {"type", "el_type", "press"}:
            return self._maybe_confirm("sends keys to an open terminal", 0.9)

        # 3. Password fields
        active_el = el or (focused_element if cmd.verb in {"type", "press"} else None)
        if active_el is not None and active_el.is_password:
            return self._maybe_confirm("action targets a password field", 0.95)

        # 4. Keyboard combo rules
        if cmd.verb == "press":
            combo = frozenset(cmd.args.get("keys") or ())
            for close_c in CLOSE_COMBOS:
                if close_c <= combo:
                    return self._maybe_confirm(
                        f"closes window/tab or quits app ({'+'.join(cmd.args['keys'])})", 0.9
                    )
            for dang_c in DANGEROUS_COMBOS:
                if dang_c <= combo:
                    return self._maybe_confirm(
                        f"destructive or system shortcut ({'+'.join(cmd.args['keys'])})", 0.95
                    )
            for send_c in SEND_COMBOS:
                if send_c <= combo:
                    return self._maybe_confirm(f"send shortcut ({'+'.join(cmd.args['keys'])})", 0.85)
            if combo in SAFE_NAV_COMBOS:
                return Verdict("allow", "standard navigation shortcut", risk_score=0.05)

        # 5. Deterministic element & dialog risk floor
        target_desc = active_el.describe() if active_el is not None else ""
        dialog_text = active_el.dialog if active_el is not None else ""
        if active_el is not None:
            names_joined = " ".join(active_el.all_names)
            if names_joined and is_backs_out(names_joined):
                return Verdict("allow", "safe cancel/back action", risk_score=0.0)
            risk_hits = find_risk_words(names_joined)
            if risk_hits:
                return self._maybe_confirm(
                    f"target element looks irreversible ({', '.join(risk_hits[:3])})", 0.9
                )
            if dialog_text and find_risk_words(dialog_text):
                return self._maybe_confirm(f'inside risky dialog ("{dialog_text[:60]}")', 0.85)

        # 6. Fast path for ordinary single-line text field focus/typing or scrolling
        if cmd.verb in {"scroll", "el_focus"}:
            return Verdict("allow", "fast path (scroll/focus)", risk_score=0.05)
        if cmd.verb in {"el_type", "el_press"} and active_el is not None and active_el.is_text_input:
            if not dialog_text and active_el.display_name and not find_risk_words(active_el.display_name):
                return Verdict("allow", "fast path (ordinary text field)", risk_score=0.05)

        label = str(cmd.args.get("label") or "")
        if cmd.verb in {"click", "double"}:
            if label and is_backs_out(label):
                return Verdict("allow", "safe cancel/back action", risk_score=0.0)
            # A web page gives us only pixels, so without a name we can't tell Search from Delete
            if needs_label and not label and active_el is None:
                return self._maybe_confirm("the model did not say which button this is", 0.8)

        # 7. Decider assessment (bounded fast judgment)
        desc = cmd.describe()
        if cmd.verb == "open":
            desc = _URL_QUERY_TEXT.sub(r"\1", desc)  # searching for "how to pay" is not paying
        decision = await self.decider.assess_risk(
            desc,
            task=task,
            target_desc=target_desc,
            dialog_text=dialog_text,
            frame=frame,
        )
        # Never allow an LLM decider to weaken the local floor
        floor = await self.local_floor.assess_risk(
            desc,
            task=task,
            target_desc=target_desc,
            dialog_text=dialog_text,
        )
        effective_score = max(decision.score, floor.score)
        if decision.value or floor.value or effective_score >= self.risk_threshold:
            reason = floor.reason if floor.score >= decision.score else decision.reason
            return self._maybe_confirm(reason or "high-risk action", effective_score)

        return Verdict("allow", decision.reason or "safe", risk_score=effective_score)

    def _maybe_confirm(self, reason: str, score: float) -> Verdict:
        if self.confirmations:
            return Verdict("confirm", reason, risk_score=score)
        return Verdict("allow", f"confirmations off ({reason})", risk_score=score)
