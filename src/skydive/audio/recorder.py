"""Zero-dependency Ubuntu microphone recorder using PipeWire/PulseAudio (`parecord`) or ALSA (`arecord`)."""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
import threading
import time
from typing import Callable

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2  # 16-bit signed little-endian PCM
CHUNK_BYTES = 1600  # 50 ms at 16 kHz mono s16le


def compute_rms_level(pcm: bytes) -> float:
    """Return normalized RMS volume level in 0.0 .. 1.0."""
    n = len(pcm) // 2
    if n == 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", pcm[: n * 2])
    mean_sq = sum(s * s for s in samples) / n
    rms = math.sqrt(mean_sq) / 32768.0
    return min(1.0, rms * 5.0)


def _echo_cancel_device(kind: str) -> str | None:
    if not shutil.which("pactl"):
        return None
    try:
        out = subprocess.check_output(["pactl", "list", "short", kind], text=True, timeout=1.5)
    except Exception:
        return None
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            name = parts[1]
            low = name.lower()
            if ("echo" in low or "aec" in low) and not name.endswith(".monitor"):
                return name
    return None


def echo_cancel_source() -> str | None:
    """Return an active PipeWire/PulseAudio echo-cancelled input source name if loaded."""
    return _echo_cancel_device("sources")


def echo_cancel_sink() -> str | None:
    """The output that goes with it. Only sound played there is removed from the microphone."""
    return _echo_cancel_device("sinks")


def load_echo_cancel_module() -> str:
    """Load PipeWire/PulseAudio WebRTC `module-echo-cancel` on demand. Returns module ID or ''."""
    if echo_cancel_source() or not shutil.which("pactl"):
        return ""
    try:
        res = subprocess.run(
            [
                "pactl",
                "load-module",
                "module-echo-cancel",
                "aec_method=webrtc",
                "source_name=skydive-echo-cancel-source",
                "sink_name=skydive-echo-cancel-sink",
            ],
            capture_output=True,
            text=True,
            timeout=3.0,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return ""


def unload_echo_cancel_module(module_id: str) -> None:
    if not module_id or not shutil.which("pactl"):
        return
    try:
        subprocess.run(["pactl", "unload-module", module_id], capture_output=True, timeout=2.0)
    except Exception:
        pass


def _recorder_command(*, echo_cancel: bool = False) -> list[str]:
    if shutil.which("parecord"):
        cmd = [
            "parecord",
            "--raw",
            f"--rate={SAMPLE_RATE}",
            "--format=s16le",
            f"--channels={CHANNELS}",
            "--latency-msec=40",
        ]
        if echo_cancel:
            if src := echo_cancel_source():
                cmd.append(f"--device={src}")
            else:
                cmd.append("--property=filter.want=echo-cancel")
        return cmd
    if shutil.which("arecord"):
        return [
            "arecord",
            "-q",
            "-t",
            "raw",
            "-f",
            "S16_LE",
            "-r",
            str(SAMPLE_RATE),
            "-c",
            str(CHANNELS),
        ]
    raise RuntimeError("No audio recorder found on Ubuntu (expected `parecord` or `arecord`).")


def playback_command() -> list[str] | None:
    """Records what the speakers play, in the format of the microphone; None if this sound system cannot."""
    if not shutil.which("parecord"):
        return None
    cmd = ["parecord", "--raw", f"--rate={SAMPLE_RATE}", "--format=s16le", f"--channels={CHANNELS}", "--latency-msec=40"]
    return [*cmd, "--device=@DEFAULT_MONITOR@"]


class MicRecorder:
    """Push-to-talk & VAD audio capture over PipeWire/PulseAudio."""

    def __init__(self, on_level: Callable[[float], None] | None = None):
        self.on_level = on_level
        self._proc: subprocess.Popen[bytes] | None = None
        self._chunks: list[bytes] = []
        self._thread: threading.Thread | None = None
        self._recording = False
        self._lock = threading.Lock()

    @property
    def is_recording(self) -> bool:
        return self._recording

    def start(self) -> None:
        with self._lock:
            if self._recording:
                return
            cmd = _recorder_command()
            self._chunks = []
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            self._recording = True
            self._thread = threading.Thread(target=self._read_loop, name="skydive-mic", daemon=True)
            self._thread.start()

    def _read_loop(self) -> None:
        proc = self._proc
        if not proc or not proc.stdout:
            return
        while self._recording:
            data = proc.stdout.read(CHUNK_BYTES)
            if not data:
                break
            self._chunks.append(data)
            if self.on_level:
                try:
                    self.on_level(compute_rms_level(data))
                except Exception:
                    pass

    def stop(self) -> tuple[bytes, int]:
        """Stop recording and return (raw_pcm_bytes, sample_rate)."""
        with self._lock:
            self._recording = False
            proc = self._proc
            self._proc = None
        if proc:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        if self.on_level:
            try:
                self.on_level(0.0)
            except Exception:
                pass
        return b"".join(self._chunks), SAMPLE_RATE

    def record_utterance(
        self,
        *,
        max_seconds: float = 12.0,
        silence_seconds: float = 1.2,
        speech_threshold: float = 0.08,
    ) -> tuple[bytes, int]:
        """Record one spoken utterance automatically ending after trailing silence."""
        cmd = _recorder_command()
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        chunks: list[bytes] = []
        started = time.monotonic()
        saw_speech = False
        last_speech = started
        try:
            assert proc.stdout is not None
            while (time.monotonic() - started) < max_seconds:
                data = proc.stdout.read(CHUNK_BYTES)
                if not data:
                    break
                chunks.append(data)
                lvl = compute_rms_level(data)
                if self.on_level:
                    try:
                        self.on_level(lvl)
                    except Exception:
                        pass
                now = time.monotonic()
                if lvl >= speech_threshold:
                    saw_speech = True
                    last_speech = now
                elif saw_speech and (now - last_speech) >= silence_seconds:
                    break
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            if self.on_level:
                try:
                    self.on_level(0.0)
                except Exception:
                    pass
        return b"".join(chunks), SAMPLE_RATE
