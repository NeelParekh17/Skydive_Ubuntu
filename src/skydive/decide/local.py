"""Fast offline heuristic decider (zero latency, zero API cost, conservative safety floor)."""

from __future__ import annotations

import re
import time
import unicodedata

from ..types import Frame
from .base import Decision

# Irreversible / sensitive action stems (multilingual baseline)
RISK_WORDS = re.compile(
    r"\b("
    r"send|submit|post|publish|reply|forward|tweet|share|broadcast|"
    r"delete|remove|erase|trash|purge|wipe|destroy|drop|uninstall|format|revoke|reset|"
    r"create\s+(?:(?:new|pull|your|an?|the)\s+)*(?:repository|repo|account|organi[sz]ation|issue|request|release|event)|"
    r"pay|purchase|buy|checkout|order|confirm\s+order|place\s+order|subscribe|donate|transfer|wire|"
    r"password|passcode|pin|secret|token|otp|2fa|cvv|credit\s+card|ssn|bank|"
    r"sign\s+out|log\s+out|shut\s+down|reboot|power\s+off|empty\s+trash|"
    r"enviar|eliminar|borrar|pagar|comprar|contrase[nñ]a|"
    r"envoyer|supprimer|payer|acheter|mot\s+de\s+passe|"
    r"senden|l[oö]schen|bezahlen|kaufen|passwort"
    r")\b",
    re.I,
)

BACKS_OUT = re.compile(
    r"^\s*(cancel|back|dismiss|abort|never\s*mind|no|not\s+now|keep|stay|annuler|abbrechen|cancelar)\s*$",
    re.I,
)


def normalize_text(text: str) -> str:
    """Strip invisible format chars and normalize unicode for reliable keyword matching."""
    cleaned = "".join(ch for ch in unicodedata.normalize("NFKC", text or "") if unicodedata.category(ch) != "Cf")
    return " ".join(cleaned.split())


def is_backs_out(label: str) -> bool:
    norm = normalize_text(label)
    if BACKS_OUT.match(norm):
        return True
    # Handle described elements such as `button "Cancel"` or `push button "Not now"`
    if m := re.search(r'"([^"]+)"', norm):
        return bool(BACKS_OUT.match(m.group(1)))
    return False


def find_risk_words(text: str) -> list[str]:
    norm = normalize_text(text)
    if not norm:
        return []
    return list(dict.fromkeys(m.group(0).lower() for m in RISK_WORDS.finditer(norm)))


class LocalDecider:
    """Deterministic local decision backend."""

    name = "local"

    async def assess_risk(
        self,
        command_desc: str,
        *,
        task: str = "",
        target_desc: str = "",
        dialog_text: str = "",
        frame: Frame | None = None,
    ) -> Decision:
        t0 = time.perf_counter()
        if target_desc and is_backs_out(target_desc):
            return Decision(False, 0.0, "backs out safely", (time.perf_counter() - t0) * 1000)

        hits = find_risk_words(target_desc)
        if hits:
            return Decision(
                True,
                0.9,
                f"risky target ({', '.join(hits[:3])})",
                (time.perf_counter() - t0) * 1000,
            )

        if dialog_text:
            dhits = find_risk_words(dialog_text)
            if dhits:
                return Decision(
                    True,
                    0.85,
                    f"risky dialog ({', '.join(dhits[:3])})",
                    (time.perf_counter() - t0) * 1000,
                )

        cmd_hits = find_risk_words(command_desc)
        if cmd_hits:
            return Decision(
                True,
                0.7,
                f"potentially risky action ({', '.join(cmd_hits[:3])})",
                (time.perf_counter() - t0) * 1000,
            )

        return Decision(False, 0.1, "routine action", (time.perf_counter() - t0) * 1000)

    async def check_done(
        self,
        task: str,
        summary: str,
        *,
        frame: Frame | None = None,
    ) -> Decision:
        t0 = time.perf_counter()
        ok = bool(summary and summary.strip())
        return Decision(ok, 0.75 if ok else 0.3, summary or "no summary", (time.perf_counter() - t0) * 1000)
