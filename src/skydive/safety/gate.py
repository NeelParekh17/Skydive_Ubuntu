"""Defense-in-depth Safety Gate enforced in code before every action.

Evaluation order:
1. Mode enforcement: Guide mode strictly denies every non-GUIDE_VERBS command.
2. Hard deny rules: Destructive Ubuntu/Linux shell text (`rm -rf`, `sudo`, `mkfs`,
   `dd if=`, fork bomb, `curl|sh`, `wget|bash`, `chmod -R 777 /`, self-spawning
   `skydive` with safety disabled), after stripping invisible chars & shell line-continuations.
3. Always-confirm rules:
   - Close/quit combos (`Alt+F4`, `Ctrl+Q`, `Ctrl+W`, `Ctrl+F4`) — still ask even if
     confirmations are turned off, to prevent losing unsaved work.
   - Destructive / lock combos (`Shift+Delete`, `Super+L`, `Ctrl+Alt+Delete`).
   - Send combos (`Ctrl+Return`) and multi-line typed text (`\\n`).
   - Password fields (always confirm, never fast-pathed).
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

# Characters that act like Return/Enter when typed
LINE_BREAKS = frozenset("\n\r\x03\x0b\x0c\x85\u2028\u2029")

# Destructive Linux shell text patterns
_SHELL = r"(?:(?:ba|z|da|k|a|c|tc)?sh|fish)\b"
_INTERP = r"(?:python[0-9.]*|perl[0-9.]*|ruby|node(?:js)?|php[0-9.]*)\b"
_FETCH = r"\b(?:curl|wget)\b"
_REMOTE_SCRIPT = (
    rf"{_FETCH}[^\r\n]*?\|\s*(?:sudo\s+|env\s+\S+\s+|nohup\s+)?(?:/[\w./-]*)?(?:{_SHELL}|{_INTERP})"
    rf"|\b(?:{_SHELL}|{_INTERP}|eval|source)\b[^\r\n;|&]*?(?:\$\(|<\(|`)[^)`]*?{_FETCH}"
)
_LINUX_DENY = re.compile(
    r"("
    r"\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r|\brm\s+--no-preserve-root"
    r"|\bsudo\b|\bpkexec\b|\bdoas\b"
    r"|\bmkfs(?:\.[a-z0-9]+)?\b|\bdd\s+if="
    r"|:\(\)\s*\{|\bchmod\s+-R\s+777\s+/|\bchown\s+-R\s+\S+\s+/"
    r"|\b(?:shutdown|poweroff|reboot|halt)\b|\bsystemctl\s+(?:poweroff|reboot|disable|stop)\b"
    r"|" + _REMOTE_SCRIPT + r")",
    re.I | re.M,
)

# Self-spawning skydive with safety flags turned off
_SELF_SPAWN = re.compile(
    r"(?:python[\d.]*\s+-m\s+skydive|\bskydive\b)\s+(?:run|serve|gui|mcp)\b",
    re.I,
)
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


def normalize_for_deny(text: str) -> str:
    """Strip invisible unicode marks, shell backslash escapes in words, and line continuations."""
    s = "".join(ch for ch in unicodedata.normalize("NFKC", text) if unicodedata.category(ch) != "Cf")
    s = re.sub(r"\\\r?\n", "", s)
    # Remove simple shell quote/backslash splitting like `s\udo` or `s''udo`
    s = re.sub(r"\\([A-Za-z])", r"\1", s)
    s = re.sub(r"''|\"\"", "", s)
    return s


def is_denied_text(text: str) -> str | None:
    """Return deny reason if typed text contains dangerous Linux shell commands."""
    for candidate in (text, normalize_for_deny(text)):
        if m := _LINUX_DENY.search(candidate):
            return f"blocked dangerous shell command ({m.group(0).strip()[:40]})"
        if _SELF_SPAWN.search(candidate) and _CHECKS_OFF.search(candidate):
            return "blocked launching another Skydive agent with safety checks disabled"
    return None


@dataclass
class Verdict:
    decision: str  # "allow" | "confirm" | "deny"
    reason: str
    risk_score: float = 0.0
    always_ask: bool = False  # True for close/quit combos even when confirmations=False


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
    ) -> Verdict:
        # 1. Guide mode hard enforcement
        if mode == Mode.GUIDE and cmd.verb not in GUIDE_VERBS:
            return Verdict("deny", f"Guide mode never executes '{cmd.verb}'", risk_score=1.0)

        # Non-mutating commands (say, answer, note, done, wait, inspect, move, Guide shapes)
        if cmd.verb not in MUTATING:
            return Verdict("allow", "non-mutating command", risk_score=0.0)

        el = cmd.element() or target_element

        # 2. Hard deny checks on typed text
        if cmd.verb in {"type", "el_type"}:
            text = str(cmd.args.get("text") or "")
            if deny_reason := is_denied_text(text):
                return Verdict("deny", deny_reason, risk_score=1.0)
            if _SELF_SPAWN.search(text) or _SELF_SPAWN.search(normalize_for_deny(text)):
                return self._maybe_confirm("launching another Skydive instance", 0.9)
            # Multi-line text presses Return mid-stream (could send message / execute command)
            if any(ch in LINE_BREAKS for ch in text):
                return self._maybe_confirm("typed text contains a newline/Return", 0.8)

        # 3. Password fields always ask
        active_el = el or (focused_element if cmd.verb in {"type", "press"} else None)
        if active_el is not None and active_el.is_password:
            return self._maybe_confirm("action targets a password field", 0.95, always_ask=True)

        # 4. Keyboard combo rules
        if cmd.verb == "press":
            combo = frozenset(cmd.args.get("keys") or ())
            for close_c in CLOSE_COMBOS:
                if close_c <= combo:
                    return Verdict(
                        "confirm",
                        f"closes window/tab or quits app ({'+'.join(cmd.args['keys'])})",
                        risk_score=0.9,
                        always_ask=True,
                    )
            for dang_c in DANGEROUS_COMBOS:
                if dang_c <= combo:
                    return self._maybe_confirm(
                        f"destructive or system shortcut ({'+'.join(cmd.args['keys'])})", 0.95, always_ask=True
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

    def _maybe_confirm(self, reason: str, score: float, *, always_ask: bool = False) -> Verdict:
        if always_ask or self.confirmations:
            return Verdict("confirm", reason, risk_score=score, always_ask=always_ask)
        return Verdict("allow", f"confirmations off ({reason})", risk_score=score)
