"""Small, deterministic controls shared by voice and keyboard input."""

import asyncio
import re
from threading import Event


class ActionHold:
    """Qt writes, the planner reads. Ending speech must never undo an explicit pause."""

    def __init__(self):
        self.manual = Event()
        self.speech = Event()
        self.editing = Event()

    def active(self):
        return self.manual.is_set() or self.speech.is_set() or self.editing.is_set()

    def clear(self):
        self.manual.clear()
        self.speech.clear()
        self.editing.clear()

    async def ready(self, stopped):
        while self.active():
            if stopped():
                return False
            await asyncio.sleep(0.03)
        return not stopped()


def live_intent(text: str) -> tuple[str, str]:
    words = text.strip().rstrip(".,!?").casefold()
    if words in {"wait", "pause", "hold on", "pause task"}:
        return "pause", ""
    if words in {"resume", "continue", "carry on", "resume task"}:
        return "resume", ""
    if words in {"status", "what are you doing", "where are we", "what's happening", "what did you do"}:
        return "status", ""
    if match := re.fullmatch(r"(?:quick question|question)[:,. ]+(.+)", text.strip(), re.I):
        return "question", match[1]
    if re.match(r"^(why |what (?:is|does|are) |how (?:does|do|is) )", words):
        return "question", text
    if match := re.fullmatch(r"(?:forget that|cancel that|replace task)[,.: ]+(.+)", text.strip(), re.I):
        return "replace", match[1].strip()
    # Only unambiguous additions may let the previous plan finish its current batch.
    additive = re.match(
        r"^(?:also|and then|after that|additionally|también|además|और फिर|इसके अलावा)[, ]+",
        " ".join(words.split()),
    )
    if additive and not re.search(
        r"(?<!\w)(?:never|not|don't|don’t|instead|stop|cancel|avoid|except|skip|no|मत|नहीं)(?!\w)", words
    ):
        return "add", text
    return "correct", text
