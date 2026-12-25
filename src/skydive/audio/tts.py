"""Spoken replies (TTS), made on this computer.

- `kokoro`: Kokoro-82M ONNX — runs on an NVIDIA GPU when available (~0.04-0.17 s once warm) and
  falls back automatically to multi-threaded CPU (`CPUExecutionProvider`) on laptops without a GPU.
- `local`: the plain system voice (`spd-say` / `espeak-ng`); used only when chosen in Settings.
"""

from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..config import Config, data_dir

DEFAULT_KOKORO_VOICE = "af_heart"

# Curated warm female voices first (plus blend preset) shown in Settings
KOKORO_VOICE_PRESETS: tuple[tuple[str, str], ...] = (
    ("af_heart", "Heart — Warm & natural (US Female)"),
    ("af_bella", "Bella — Soft & expressive (US Female)"),
    ("af_nicole", "Nicole — Gentle & calm (US Female)"),
    ("af_sarah", "Sarah — Clear & friendly (US Female)"),
    ("af_sky", "Sky — Light & bright (US Female)"),
    ("bf_emma", "Emma — Warm & articulate (UK Female)"),
    ("bf_isabella", "Isabella — Smooth & calm (UK Female)"),
    ("hf_alpha", "Alpha — Natural (Indian Female)"),
    ("hf_beta", "Beta — Expressive (Indian Female)"),
    ("af_heart:0.75+hf_alpha:0.25", "Warm Blend — Heart + Alpha"),
)

_KOKORO_RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1"
_KOKORO_MODEL_NAME = "kokoro-v1.0.onnx"
_KOKORO_ALT_MODEL_NAME = "kokoro-v1.0.int8.onnx"
_KOKORO_VOICES_NAME = "voices-v1.0.bin"
_CPU_THREADS = 4

_ENGINE_CACHE: dict[tuple[str, str], tuple[Any, str]] = {}
_ENGINE_LOCK = threading.Lock()
_DOWNLOAD_LOCK = threading.Lock()
_VOICES_LOCK = threading.Lock()  # the voices are read from one open zip file, which two threads cannot share
_ACTIVE_DEVICE = ""
_RETRY_CUDA_AT = 0.0

_DEVANAGARI = re.compile(r"[\u0900-\u097f]")
_LANG_PREFIX = {
    "a": "en-us",
    "b": "en-gb",
    "e": "es",
    "f": "fr-fr",
    "i": "it",
    "p": "pt-br",
}


def kokoro_dir() -> Path:
    return data_dir() / "kokoro"


def _find_audio_player(rate: int, sink: str = "") -> list[str] | None:
    if shutil.which("paplay"):
        return [
            *(["paplay", f"--device={sink}"] if sink else ["paplay"]),
            "--raw",
            "--format=s16le",
            f"--rate={rate}",
            "--channels=1",
            "--client-name=TuxDive",
            "--stream-name=TuxDive Voice",
        ]
    if shutil.which("aplay"):
        return ["aplay", "-q", "-f", "S16_LE", "-r", str(rate), "-c", "1", "-t", "raw", "-"]
    return None


def kokoro_models_ready(directory: Path | None = None) -> bool:
    base = directory or kokoro_dir()
    voices = base / _KOKORO_VOICES_NAME
    model = base / _KOKORO_MODEL_NAME
    alt = base / _KOKORO_ALT_MODEL_NAME
    return voices.is_file() and (model.is_file() or alt.is_file())


def kokoro_available(directory: Path | None = None) -> bool:
    """True when `kokoro_onnx` is importable and an Ubuntu PCM audio player exists."""
    try:
        import kokoro_onnx  # noqa: F401
    except ImportError:
        return False
    return _find_audio_player(24000) is not None


def _download_file(url: str, dest: Path) -> None:
    import httpx

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + f".{os.getpid()}.tmp")
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=120.0) as resp:
            resp.raise_for_status()
            with tmp.open("wb") as f:
                for chunk in resp.iter_bytes(chunk_size=131072):
                    f.write(chunk)
        tmp.replace(dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def ensure_kokoro_models(
    directory: Path | None = None,
    *,
    download: bool = True,
    prefer_int8: bool = False,
) -> tuple[Path, Path]:
    """Return `(model_path, voices_path)`, downloading v1.0 ONNX files on first use."""
    base = directory or kokoro_dir()
    voices = base / _KOKORO_VOICES_NAME
    model = base / _KOKORO_MODEL_NAME
    alt = base / _KOKORO_ALT_MODEL_NAME

    if prefer_int8 and voices.is_file() and alt.is_file():
        return alt, voices
    if voices.is_file() and model.is_file():
        return model, voices
    if voices.is_file() and alt.is_file():
        return alt, voices
    if not download:
        raise FileNotFoundError(f"Kokoro ONNX model files not found in {base}")

    want = alt if prefer_int8 else model
    want_name = _KOKORO_ALT_MODEL_NAME if prefer_int8 else _KOKORO_MODEL_NAME
    with _DOWNLOAD_LOCK:
        if not voices.is_file():
            _download_file(f"{_KOKORO_RELEASE}/{_KOKORO_VOICES_NAME}", voices)
        if not model.is_file() and not alt.is_file():
            try:
                _download_file(f"{_KOKORO_RELEASE}/{want_name}", want)
            except Exception:
                if want is alt:
                    _download_file(f"{_KOKORO_RELEASE}/{_KOKORO_MODEL_NAME}", model)
                else:
                    raise
    if prefer_int8 and alt.is_file():
        return alt, voices
    return (model if model.is_file() else alt), voices


def parse_voice_spec(spec: str) -> list[tuple[str, float]]:
    """Parse `'af_heart'` or `'af_heart:0.75+hf_alpha:0.25'` into normalized `(name, weight)` pairs."""
    raw = (spec or DEFAULT_KOKORO_VOICE).strip()
    if not raw:
        return [(DEFAULT_KOKORO_VOICE, 1.0)]
    parts: list[tuple[str, float]] = []
    for chunk in raw.split("+"):
        chunk = chunk.strip()
        if not chunk:
            continue
        if ":" in chunk:
            name, _, w_str = chunk.partition(":")
            try:
                weight = float(w_str.strip())
            except ValueError:
                weight = 1.0
        else:
            name, weight = chunk, 1.0
        name = name.strip()
        if name and weight > 0:
            parts.append((name, weight))
    if not parts:
        return [(DEFAULT_KOKORO_VOICE, 1.0)]
    total = sum(w for _, w in parts)
    return [(n, w / total) for n, w in parts]


def _pick_lang(parts: list[tuple[str, float]], text: str) -> str:
    if _DEVANAGARI.search(text):
        return "hi"
    primary = max(parts, key=lambda item: item[1])[0].lower()
    if primary.startswith(("hf_", "hm_")):
        return "en-us"
    return _LANG_PREFIX.get(primary[:1], "en-us")


def kokoro_device() -> str:
    """Return active Kokoro execution device ('cuda', 'cpu', or '' if not loaded)."""
    return _ACTIVE_DEVICE


def _get_kokoro_engine(directory: Path | None = None, *, download: bool = True):
    global _ACTIVE_DEVICE, _RETRY_CUDA_AT
    from .stt import _preload_nvidia_cuda_libs

    _preload_nvidia_cuda_libs()
    import onnxruntime as ort
    from kokoro_onnx import Kokoro

    if hasattr(ort, "set_default_logger_severity"):
        ort.set_default_logger_severity(3)

    has_cuda = "CUDAExecutionProvider" in ort.get_available_providers()
    model_path, voices_path = ensure_kokoro_models(directory, download=download, prefer_int8=not has_cuda)
    key = (str(model_path), str(voices_path))
    with _ENGINE_LOCK:
        cached = _ENGINE_CACHE.get(key)
        # The graphics card may only have been full when the model was loaded: try it again now and then
        if cached is not None and has_cuda and cached[1] == "cpu" and time.monotonic() > _RETRY_CUDA_AT:
            cached = None
        if cached is not None:
            _ACTIVE_DEVICE = cached[1]
            return cached[0]

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = min(_CPU_THREADS, os.cpu_count() or 1)
        opts.log_severity_level = 3

        engine = None
        device = "cpu"
        if has_cuda:
            try:
                cuda_opts = {"arena_extend_strategy": "kSameAsRequested", "cudnn_conv_algo_search": "HEURISTIC"}
                sess = ort.InferenceSession(
                    str(model_path),
                    sess_options=opts,
                    providers=[("CUDAExecutionProvider", cuda_opts), "CPUExecutionProvider"],
                )
                if "CUDAExecutionProvider" in sess.get_providers():
                    cand = Kokoro.from_session(sess, str(voices_path))
                    cand.create("Hi.", voice=DEFAULT_KOKORO_VOICE, speed=1.0, lang="en-us")
                    engine = cand
                    device = "cuda"
            except Exception:
                engine = None

        if engine is None:
            sess = ort.InferenceSession(
                str(model_path),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            engine = Kokoro.from_session(sess, str(voices_path))
            device = "cpu"
            _RETRY_CUDA_AT = time.monotonic() + 300

        _ACTIVE_DEVICE = device
        _ENGINE_CACHE[key] = (engine, device)
        return engine


def synthesize_kokoro_pcm(
    text: str,
    *,
    voice: str = DEFAULT_KOKORO_VOICE,
    speed: float = 1.0,
    directory: Path | None = None,
    download: bool = True,
) -> tuple[bytes, int]:
    """Synthesize `text` to mono 16-bit signed little-endian PCM bytes and sample rate."""
    import numpy as np

    engine = _get_kokoro_engine(directory, download=download)
    parts = parse_voice_spec(voice)
    available = set(getattr(engine.voices, "files", ()))

    valid = [(n, w) for n, w in parts if not available or n in available]
    if not valid:
        fallback = DEFAULT_KOKORO_VOICE if (not available or DEFAULT_KOKORO_VOICE in available) else sorted(available)[0]
        valid = [(fallback, 1.0)]
    else:
        total = sum(w for _, w in valid)
        valid = [(n, w / total) for n, w in valid]

    with _VOICES_LOCK:
        if len(valid) == 1:
            style = engine.get_voice_style(valid[0][0])
        else:
            style = sum(w * engine.get_voice_style(n) for n, w in valid)

    clamped_speed = max(0.5, min(2.0, float(speed or 1.0)))
    lang = _pick_lang(valid, text)
    samples, sample_rate = engine.create(text, voice=style, speed=clamped_speed, lang=lang)
    pcm_i16 = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    return pcm_i16.tobytes(), int(sample_rate)


def preload_tts(config: Config | None = None) -> None:
    """Warm Kokoro ONNX on a background thread at app startup."""
    cfg = config or Config.load()
    backend = (cfg.tts_backend or "").strip().lower()
    if backend != "kokoro":
        return
    if not kokoro_available() or not kokoro_models_ready():
        return

    def _warm() -> None:
        from .stt import wait_until_warm

        wait_until_warm()
        try:
            synthesize_kokoro_pcm("Ready.", voice=cfg.tts_voice, speed=cfg.tts_speed, download=False)
        except Exception:
            pass

    threading.Thread(target=_warm, name="skydive-tts-warmup", daemon=True).start()


RESUME_BACK_S = 0.6  # a line that goes on repeats its last word or two
FIRST_PIECE_CHARS = 100  # short, so that a long text starts at once
PIECE_CHARS = 220
SYNTH_TIMEOUT_S = 25.0


def split_for_speech(text: str) -> list[str]:
    """Pieces that are spoken one after the other, so that a long text needs no long wait before its first word."""
    rest, pieces = " ".join(text.split()), []
    while rest:
        limit = PIECE_CHARS if pieces else FIRST_PIECE_CHARS
        if len(rest) <= limit:
            pieces.append(rest)
            break
        head = rest[: limit + 1]
        # A sentence end, but not the dot of a short form such as "Prof."; else a comma, else any space
        for pattern in (r"(?:\w{5}|\d|[)\]])[.!?।]\s", r"[,;:]\s", r"\s"):
            if ends := [m.end() for m in re.finditer(pattern, head) if m.end() > limit // 4]:
                cut = ends[-1]
                break
        else:
            cut = limit
        pieces.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    return pieces


class LocalSpeaker:
    """Non-blocking Ubuntu speech synthesizer with instant stop on Esc or Push-to-Talk."""

    def __init__(
        self,
        enabled: bool = False,
        *,
        backend: str = "kokoro",
        voice: str = DEFAULT_KOKORO_VOICE,
        speed: float = 1.0,
        model_dir: Path | None = None,
        on_error: Callable[[str], None] | None = None,
    ):
        self.enabled = enabled
        self.backend = (backend or "kokoro").strip().lower()
        self.voice = (voice or DEFAULT_KOKORO_VOICE).strip()
        self.speed = float(speed or 1.0)
        self.model_dir = model_dir
        self.on_error = on_error
        self.text = ""  # what is being said, or was said last (of a long text: the current piece and the one before)
        self.sink = ""  # output whose sound the echo cancellation removes from the microphone
        self._last_error = ""
        self._proc: subprocess.Popen[bytes] | None = None
        self._synthesizing = False
        self._used_spd_say = False
        self._gen = 0
        self._give_up_at = 0.0
        self._playing: tuple[bytes, int, float] | None = None  # sound, its rate, when it began
        self._rest: list[str] = []  # pieces of the text that have not begun yet
        self._cut: tuple[bytes, int, list[str]] | None = None  # what `interrupt` cut off: sound, its rate, later pieces
        self._lock = threading.Lock()

    def configure(
        self,
        *,
        enabled: bool | None = None,
        backend: str | None = None,
        voice: str | None = None,
        speed: float | None = None,
    ) -> None:
        if enabled is not None:
            self.enabled = enabled
        if backend is not None:
            self.backend = (backend or "kokoro").strip().lower()
        if voice is not None:
            self.voice = (voice or DEFAULT_KOKORO_VOICE).strip()
        if speed is not None:
            self.speed = float(speed or 1.0)

    @property
    def echo_cancelled(self) -> bool:
        return bool(self.sink) and self.backend == "kokoro"

    @property
    def audible(self) -> bool:
        """Sound is coming out now (`speaking` also covers the moment before, while it is prepared)."""
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    @property
    def speaking(self) -> bool:
        with self._lock:
            proc = self._proc
            synth = self._synthesizing
            deadline = self._give_up_at
        if not synth and (proc is None or proc.poll() is not None):
            return False
        if time.monotonic() > deadline:  # speech service hangs: the microphone must not stay muted
            self.stop()
            return False
        return True

    @property
    def unfinished(self) -> bool:
        """There is more to say: it speaks, or fell silent only because someone seemed to talk."""
        return self.speaking or self._cut is not None

    def speak(self, text: str, *, force: bool = False) -> None:
        if not text.strip():
            return
        if not force and (not self.enabled or self.backend == "off"):
            return
        self.stop()
        clean = " ".join(text.split())
        self.text = clean
        if self.backend == "local":
            self._speak_system(clean)
        elif kokoro_available(self.model_dir):
            self._speak_kokoro(clean)
        else:
            self._report("the voice package (kokoro-onnx) or an audio player (paplay) is missing")

    def _report(self, reason: str) -> None:
        """Say once on screen why nothing is heard, not again for every line."""
        if reason != self._last_error and self.on_error:
            self.on_error(f"Voice is silent: {reason}")
        self._last_error = reason

    def _speak_kokoro(self, clean: str) -> None:
        pieces = split_for_speech(clean)
        self.text = pieces[0]
        with self._lock:
            self._gen += 1
            gen = self._gen
            self._synthesizing = True
            self._rest = pieces
            self._give_up_at = time.monotonic() + SYNTH_TIMEOUT_S
        threading.Thread(target=self._say, args=(gen, pieces), name="skydive-kokoro-tts", daemon=True).start()

    def _current(self, gen: int) -> bool:
        with self._lock:
            return self._gen == gen

    def _prepare(self, gen: int, pieces: list[str], ready: queue.Queue[tuple[bytes, int] | Exception]) -> None:
        """Make the sound of the next pieces while the current one is heard."""
        voice, speed, model_dir = self.voice, self.speed, self.model_dir
        for piece in pieces:
            if not self._current(gen):
                return
            sound: tuple[bytes, int] | Exception
            try:
                sound = synthesize_kokoro_pcm(piece, voice=voice, speed=speed, directory=model_dir)
            except Exception as exc:
                sound = exc
            while self._current(gen):
                try:
                    ready.put(sound, timeout=0.2)
                    break
                except queue.Full:
                    continue
            if isinstance(sound, Exception):
                return

    def _say(self, gen: int, pieces: list[str], begun: tuple[bytes, int] | None = None) -> None:
        """Say `pieces` one after the other, after `begun`: the rest of a piece that was interrupted."""
        ready: queue.Queue[tuple[bytes, int] | Exception] = queue.Queue(maxsize=1)
        if pieces:
            threading.Thread(target=self._prepare, args=(gen, pieces, ready), name="skydive-tts-prepare", daemon=True).start()
        if begun is not None:
            self._play(*begun, gen)
            self._wait_until_said(gen)
        before = self.text if begun is not None else ""
        for n, piece in enumerate(pieces):
            while True:
                if not self._current(gen):
                    return
                try:
                    sound = ready.get(timeout=0.2)
                    break
                except queue.Empty:
                    continue
            with self._lock:
                if self._gen != gen:
                    return
                if isinstance(sound, Exception):
                    self._synthesizing = False
                    self._rest = []
                else:
                    self._rest = pieces[n + 1 :]
                    self.text = f"{before} {piece}".strip()  # its echo may still be in the room
            if isinstance(sound, Exception):
                self._report(str(sound)[:200] or type(sound).__name__)
                return
            self._last_error = ""
            before = piece
            self._play(*sound, gen)
            self._wait_until_said(gen)

    def _wait_until_said(self, gen: int) -> None:
        with self._lock:
            proc = self._proc if self._gen == gen else None
        if proc is not None:
            proc.wait()  # `stop` kills it
        with self._lock:
            if self._gen == gen and self._rest:
                self._give_up_at = time.monotonic() + SYNTH_TIMEOUT_S

    def _play(self, pcm: bytes, rate: int, gen: int) -> None:
        cmd = _find_audio_player(rate, self.sink)
        if not cmd or not pcm:
            with self._lock:
                if self._gen == gen:
                    self._synthesizing = bool(self._rest)
            return

        duration_s = len(pcm) / max(1, rate * 2)
        with self._lock:
            if self._gen != gen:
                return
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                self._synthesizing = bool(self._rest)
                return
            self._proc = proc
            self._playing = (pcm, rate, time.monotonic())
            self._cut = None
            self._used_spd_say = False
            self._synthesizing = bool(self._rest)
            self._give_up_at = time.monotonic() + 5.0 + duration_s

        try:
            assert proc.stdin is not None
            for off in range(0, len(pcm), 32768):
                with self._lock:
                    if self._gen != gen:
                        break
                proc.stdin.write(pcm[off : off + 32768])
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    def _speak_system(self, clean: str) -> None:
        cmd: list[str] | None = None
        used_spd = False
        if shutil.which("spd-say"):
            cmd = ["spd-say", "--wait", "--", clean]
            used_spd = True
        elif shutil.which("espeak-ng"):
            cmd = ["espeak-ng", "--", clean]
        elif shutil.which("espeak"):
            cmd = ["espeak", "--", clean]
        if not cmd:
            return
        with self._lock:
            self._gen += 1
            self._used_spd_say = used_spd
            self._give_up_at = time.monotonic() + 6.0 + len(clean) / 8
            try:
                self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                self._proc = None

    def interrupt(self) -> None:
        """Someone seems to talk: be quiet, but remember the rest for `resume`."""
        with self._lock:
            playing = self._playing if self._proc is not None and self._proc.poll() is None else None
            rest = list(self._rest)
        self.stop()
        pcm, rate = b"", 0
        if playing is not None:
            pcm, rate, began = playing
            pcm = pcm[int(max(0.0, time.monotonic() - began - RESUME_BACK_S) * rate) * 2 :]
        if pcm or rest:
            with self._lock:
                self._cut = (pcm, rate, rest)

    def resume(self) -> None:
        """It was only a noise: say the rest of the text, unless something else was said or stopped meanwhile."""
        with self._lock:
            cut, self._cut = self._cut, None
            if cut is None:
                return
            pcm, rate, rest = cut
            self._gen += 1
            gen = self._gen
            self._synthesizing = True
            self._rest = rest
            self._give_up_at = time.monotonic() + SYNTH_TIMEOUT_S
        begun = (pcm, rate) if pcm else None
        threading.Thread(target=self._say, args=(gen, rest, begun), name="skydive-tts-resume", daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            self._gen += 1
            self._playing = self._cut = None
            self._rest = []
            self._synthesizing = False
            proc = self._proc
            self._proc = None
            cancel_spd = self._used_spd_say
            self._used_spd_say = False
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()  # at once: nothing is worth finishing
            except Exception:
                pass
        if cancel_spd and shutil.which("spd-say"):
            try:
                subprocess.run(["spd-say", "--cancel"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1)
            except Exception:
                pass
