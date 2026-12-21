"""Ultra-fast local & cloud speech-to-text backends:

- parakeet:v3 / parakeet:v2     NVIDIA Parakeet TDT 0.6B int8 via onnx-asr (Freefall's engine:
                                ~180 ms warm on CPU, auto-uses CUDA if onnxruntime-gpu present,
                                100% offline, zero API key, 25 languages)
- local:tiny.en / local:base    faster-whisper int8 (auto-uses RTX GPU if CUDA libs available,
                                else 4-thread CPU ~250 ms warm on tiny.en, 100% offline)
- whisper-local                 Loopback-only whisper.cpp / faster-whisper HTTP server
- openai:gpt-4o-mini-transcribe OpenAI API
- groq:whisper-large-v3-turbo   Groq API
- gemini:gemini-3.5-flash-lite  Gemini inline audio
- fake:<text>                   Offline test stub
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import glob
import io
import os
import re
import sys
import threading
import wave
from pathlib import Path
from typing import Any, Protocol

import httpx

from ..config import Config, ConfigError, split_spec
from ..providers._http import is_loopback_url, safe_error_text

_MODEL_CACHE: dict[str, Any] = {}
_MODEL_LOCK = threading.Lock()
_CUDA_LIBS_PRELOADED = False
_CPU_THREADS = 4  # Optimal for Parakeet & Whisper int8 on multi-core x86_64 CPUs


def _preload_nvidia_cuda_libs() -> None:
    """Preload pip-installed nvidia-*-cu12 shared libs globally so ORT-GPU and ctranslate2 find CUDA."""
    global _CUDA_LIBS_PRELOADED
    if _CUDA_LIBS_PRELOADED:
        return
    _CUDA_LIBS_PRELOADED = True

    try:
        import onnxruntime as ort

        if hasattr(ort, "preload_dlls"):
            ort.preload_dlls(cuda=True, cudnn=True, msvc=False)
    except Exception:
        pass

    # Also RTLD_GLOBAL-load nvidia/*/lib/*.so* from the active Python environment for ctranslate2 / ORT
    patterns = [
        "cuda_runtime/lib/libcudart.so*",
        "nvjitlink/lib/libnvJitLink.so*",
        "cublas/lib/libcublasLt.so*",
        "cublas/lib/libcublas.so*",
        "cufft/lib/libcufft.so*",
        "curand/lib/libcurand.so*",
        "cuda_nvrtc/lib/libnvrtc.so*",
        "cudnn/lib/libcudnn.so*",
        "cudnn/lib/libcudnn_ops.so*",
        "cudnn/lib/libcudnn_cnn.so*",
    ]
    site_roots = [Path(p) / "nvidia" for p in sys.path if (Path(p) / "nvidia").is_dir()]
    for root in site_roots:
        for pat in patterns:
            for so_file in sorted(glob.glob(str(root / pat))):
                try:
                    ctypes.CDLL(so_file, mode=ctypes.RTLD_GLOBAL)
                except OSError:
                    continue


def pcm_to_wav(pcm: bytes, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def read_wav_file(path: Path) -> tuple[bytes, int]:
    with wave.open(str(path), "rb") as w:
        rate = w.getframerate()
        pcm = w.readframes(w.getnframes())
    return pcm, rate


def _pcm_to_float32_16k(pcm: bytes, rate: int):
    import numpy as np

    usable = pcm[: (len(pcm) // 2) * 2]
    audio = np.frombuffer(usable, dtype=np.int16).astype(np.float32) / 32768.0
    if audio.size == 0:
        return audio
    if rate != 16000 and rate > 0:
        new_len = max(1, round(audio.size * (16000 / rate)))
        x_old = np.linspace(0.0, 1.0, audio.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
        audio = np.interp(x_new, x_old, audio).astype(np.float32)
    return audio


# Names Whisper otherwise mishears ("integrity" for Antigravity, "fireworks" for Firefox)
VOCABULARY = (
    "Hey TuxDive", "Hey Skydive", "Antigravity", "Firefox", "Chrome", "GitHub", "YouTube", "LinkedIn", "Gmail", "WhatsApp",
    "VS Code", "Claude", "ChatGPT", "Gemini", "Ubuntu", "Terminal", "repository", "tab", "backspace", "undo",
)  # fmt: skip
# Quieter than this is an empty recording; Whisper invents words for silence
MIN_SPEECH_RMS = 0.002
# Whisper also invents whole sentences for noise ("go to the next video"), but is then far less sure of the words:
# noise scores -1.6 and lower, speech -0.8 and higher
MIN_LOGPROB = -1.0
MAX_COMPRESSION = 2.4  # the same words over and over
# What Whisper typically "hears" in background noise; none of these is a command
_NOISE_PHRASES = re.compile(r"(?:thank you(?: very much| for watching)?|thanks for watching|you|bye)[.!]*", re.I)


class STTBackend(Protocol):
    name: str

    async def transcribe(self, pcm: bytes, rate: int = 16000) -> str: ...


class ParakeetOnnxSTT:
    """NVIDIA Parakeet TDT 0.6B int8 via onnx-asr (~180 ms on CPU, even faster with CUDA)."""

    MODEL_MAP = {
        "v3": "nemo-parakeet-tdt-0.6b-v3",
        "v2": "nemo-parakeet-tdt-0.6b-v2",
    }

    def __init__(self, version: str = "v3"):
        self.version = (version or "v3").strip().lower()
        self.model_id = self.MODEL_MAP.get(self.version, "nemo-parakeet-tdt-0.6b-v3")
        self.name = f"parakeet:{self.version}"
        self.active_device = "cpu"

    def _get_model(self):
        cache_key = f"onnx:{self.model_id}"
        with _MODEL_LOCK:
            cached = _MODEL_CACHE.get(cache_key)
            if cached is not None:
                self.active_device = cached[1]
                return cached[0]
            _preload_nvidia_cuda_libs()
            try:
                import onnx_asr
                import onnxruntime as ort
            except ImportError as exc:
                raise RuntimeError(
                    "Parakeet local STT requires `onnx-asr` and `onnxruntime`. "
                    "Install with: `uv pip install --python .venv/bin/python onnx-asr`"
                ) from exc
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = min(_CPU_THREADS, os.cpu_count() or 1)
            opts.log_severity_level = 3
            avail = ort.get_available_providers()
            has_gpu = "CUDAExecutionProvider" in avail
            if has_gpu:
                try:
                    import ctranslate2

                    has_gpu = ctranslate2.get_cuda_device_count() > 0
                except Exception:
                    pass
            model = None
            dev = "cpu"
            if has_gpu:
                try:
                    import numpy as np

                    cand = onnx_asr.load_model(
                        self.model_id,
                        quantization="int8",
                        sess_options=opts,
                        providers=["CUDAExecutionProvider"],
                    )
                    cand.recognize(np.zeros(8000, dtype=np.float32), sample_rate=16000)
                    model = cand
                    dev = "cuda"
                except Exception:
                    model = None
            if model is None:
                model = onnx_asr.load_model(
                    self.model_id,
                    quantization="int8",
                    sess_options=opts,
                    providers=["CPUExecutionProvider"],
                )
                dev = "cpu"
            self.active_device = dev
            _MODEL_CACHE[cache_key] = (model, dev)
            return model

    def _transcribe_sync(self, pcm: bytes, rate: int) -> str:
        audio = _pcm_to_float32_16k(pcm, rate)
        if audio.size < 1600:  # < 100 ms
            return ""
        model = self._get_model()
        text = model.recognize(audio, sample_rate=16000)
        return str(text or "").strip()

    def warm_sync(self) -> None:
        import numpy as np

        model = self._get_model()
        model.recognize(np.zeros(8000, dtype=np.float32), sample_rate=16000)

    async def transcribe(self, pcm: bytes, rate: int = 16000) -> str:
        if not pcm:
            return ""
        return await asyncio.to_thread(self._transcribe_sync, pcm, rate)


def speech_model(spec: str, language: str) -> str:
    """An explicit multilingual selection cannot be served by an English-only checkpoint."""
    vendor, model = split_spec(spec)
    lang = language.strip().lower().split("-", 1)[0]
    if vendor in ("local", "faster-whisper", "whisper") and lang and lang != "en":
        if model in {"tiny.en", "base.en", "small.en", "medium.en"}:
            return f"{vendor}:{model[:-3]}"
    return spec


class LocalFasterWhisperSTT:
    """Offline faster-whisper STT (auto-uses CUDA GPU if cuBLAS/cuDNN present, else 4-thread CPU int8)."""

    def __init__(self, model_size: str = "tiny.en", language: str = ""):
        self.model_size = (model_size or "tiny.en").strip()
        self.language = language.strip().lower()
        self.name = f"local:{self.model_size}"
        self.active_device = "cpu"

    def _get_model(self):
        cache_key = f"fw:{self.model_size}"
        with _MODEL_LOCK:
            cached = _MODEL_CACHE.get(cache_key)
            if cached is not None:
                self.active_device = cached[1]
                return cached[0]
            _preload_nvidia_cuda_libs()
            try:
                import ctranslate2
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise RuntimeError(
                    "Local Whisper STT requires `faster-whisper`. Install with: "
                    "`uv pip install --python .venv/bin/python faster-whisper`"
                ) from exc

            model = None
            dev = "cpu"
            # Try NVIDIA CUDA GPU first if available & runtime libraries are present
            if ctranslate2.get_cuda_device_count() > 0:
                try:
                    import numpy as np

                    # Large models: int8 weights halve GPU memory with no audible loss on short commands
                    ctype = "int8_float16" if "large" in self.model_size or "turbo" in self.model_size else "float16"
                    cand = WhisperModel(self.model_size, device="cuda", compute_type=ctype)
                    list(cand.transcribe(np.zeros(8000, dtype=np.float32), beam_size=1, vad_filter=False)[0])
                    model = cand
                    dev = "cuda"
                except Exception:
                    model = None
            if model is None:
                model = WhisperModel(
                    self.model_size,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=min(_CPU_THREADS, os.cpu_count() or 1),
                )
                dev = "cpu"
            self.active_device = dev
            _MODEL_CACHE[cache_key] = (model, dev)
            return model

    def _transcribe_sync(self, pcm: bytes, rate: int) -> str:
        audio = _pcm_to_float32_16k(pcm, rate)
        if audio.size < 1600 or float((audio**2).mean()) ** 0.5 < MIN_SPEECH_RMS:
            return ""
        model = self._get_model()
        lang = self.language.split("-", 1)[0] if (self.language and self.language != "auto") else None
        if self.model_size.endswith(".en"):
            lang = "en"
        # The vocabulary makes a very short word ("no") look unlikely, so doubtful words get a second look without it
        # English hotwords bias short multilingual commands towards English.
        hints = (", ".join(VOCABULARY), None) if lang == "en" else (None,)
        for hotwords in hints:
            segments, _info = model.transcribe(
                audio,
                language=lang,
                task="transcribe",
                beam_size=1,
                temperature=0.0,  # otherwise Whisper answers doubt with random guesses
                vad_filter=False,
                without_timestamps=True,
                condition_on_previous_text=False,
                hotwords=hotwords,
            )
            heard = [seg for seg in segments if seg.text and seg.text.strip() and seg.no_speech_prob < 0.8]
            sure = [s for s in heard if s.avg_logprob >= MIN_LOGPROB and s.compression_ratio <= MAX_COMPRESSION]
            if not heard or len(sure) == len(heard):
                break
        text = " ".join(seg.text.strip() for seg in sure).strip()
        return "" if _NOISE_PHRASES.fullmatch(text) else text

    def warm_sync(self) -> None:
        import numpy as np

        model = self._get_model()
        list(
            model.transcribe(
                np.zeros(8000, dtype=np.float32),
                beam_size=1,
                vad_filter=False,
                without_timestamps=True,
                condition_on_previous_text=False,
            )[0]
        )

    async def transcribe(self, pcm: bytes, rate: int = 16000) -> str:
        if not pcm:
            return ""
        return await asyncio.to_thread(self._transcribe_sync, pcm, rate)


class OpenAICompatibleSTT:
    def __init__(
        self,
        model: str,
        *,
        vendor: str,
        api_key: str | None,
        base_url: str,
        language: str = "",
        loopback_only: bool = False,
    ):
        self.model = model or "whisper-1"
        self.vendor = vendor
        self.name = f"{vendor}:{self.model}"
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.language = language.strip().lower()
        self.loopback_only = loopback_only

    async def transcribe(self, pcm: bytes, rate: int = 16000) -> str:
        if not pcm:
            return ""
        if self.loopback_only and not is_loopback_url(self.base_url):
            raise RuntimeError(
                f"Refused non-loopback whisper-local URL ({self.base_url}); "
                "local voice stays strictly on 127.0.0.1 / ::1."
            )
        if not self._key and not self.loopback_only and self.vendor not in {"openai-compatible"}:
            raise RuntimeError(
                f"No API key configured for STT vendor '{self.vendor}'. "
                "Switch STT to `parakeet:v3` or `local:tiny.en` in Settings > Voice for free offline speech."
            )

        wav_bytes = pcm_to_wav(pcm, rate)
        data: dict[str, str] = {"model": self.model, "response_format": "json"}
        if self.language and self.language != "auto":
            data["language"] = self.language.split("-", 1)[0]
        headers = {"Authorization": f"Bearer {self._key}"} if (self._key and not self.loopback_only) else {}

        async with httpx.AsyncClient(
            timeout=30.0,
            follow_redirects=not self.loopback_only,
            trust_env=not self.loopback_only,
        ) as client:
            resp = await client.post(
                f"{self.base_url}/audio/transcriptions",
                headers=headers,
                data=data,
                files={"file": ("speech.wav", wav_bytes, "audio/wav")},
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"STT HTTP {resp.status_code}: {safe_error_text(resp.content)}")
            return str(resp.json().get("text") or "").strip()


class GeminiSTT:
    def __init__(self, model: str, api_key: str | None, base_url: str, language: str = ""):
        self.model = model.removeprefix("models/") or "gemini-3.5-flash-lite"
        self.name = f"gemini:{self.model}"
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.language = "" if language.strip().lower() == "auto" else language.strip()

    async def transcribe(self, pcm: bytes, rate: int = 16000) -> str:
        if not pcm:
            return ""
        if not self._key:
            raise RuntimeError("No Gemini API key configured for Gemini STT (set GEMINI_API_KEY).")
        wav_b64 = base64.b64encode(pcm_to_wav(pcm, rate)).decode("ascii")
        lang_hint = f" The speaker is speaking {self.language}." if self.language else ""
        prompt = (
            "Transcribe the user's speech verbatim. Return ONLY the spoken text with no "
            f"extra commentary or timestamps.{lang_hint}"
        )
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inline_data": {"mime_type": "audio/wav", "data": wav_b64}},
                        {"text": prompt},
                    ],
                }
            ],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 256},
        }
        url = f"{self.base_url}/models/{self.model}:generateContent"
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                url,
                headers={"x-goog-api-key": self._key, "content-type": "application/json"},
                json=payload,
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"Gemini STT HTTP {resp.status_code}: {safe_error_text(resp.content)}")
            data = resp.json()
            parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
            return "".join(str(p.get("text") or "") for p in parts).strip()


class FakeSTT:
    def __init__(self, fixed_text: str = "scroll down"):
        self.fixed_text = fixed_text or "scroll down"
        self.name = f"fake:{self.fixed_text}"

    async def transcribe(self, pcm: bytes, rate: int = 16000) -> str:
        return self.fixed_text


def get_stt(spec: str | None = None, config: Config | None = None) -> STTBackend:
    cfg = config or Config.load()
    s = (spec or cfg.stt or "parakeet:v3").strip()
    vendor, model = split_spec(speech_model(s, cfg.stt_language))
    if vendor == "fake":
        return FakeSTT(model or "scroll down")
    if vendor == "parakeet":
        return ParakeetOnnxSTT(model or "v3")
    if vendor in ("local", "faster-whisper", "whisper"):
        return LocalFasterWhisperSTT(model or "base", language=cfg.stt_language)
    if vendor in ("gemini", "google"):
        return GeminiSTT(
            model or "gemini-3.5-flash-lite",
            api_key=cfg.api_key("gemini"),
            base_url=cfg.base_url("gemini"),
            language=cfg.stt_language,
        )
    if vendor == "whisper-local":
        return OpenAICompatibleSTT(
            model or "whisper-1",
            vendor="whisper-local",
            api_key=None,
            base_url=cfg.base_url("whisper-local"),
            language=cfg.stt_language,
            loopback_only=True,
        )
    if vendor in ("openai", "groq", "openai-compatible"):
        return OpenAICompatibleSTT(
            model or ("whisper-large-v3-turbo" if vendor == "groq" else "gpt-4o-mini-transcribe"),
            vendor=vendor,
            api_key=cfg.api_key(vendor),
            base_url=cfg.base_url(vendor),
            language=cfg.stt_language,
        )
    raise ConfigError(
        f"Unknown STT vendor {vendor!r}; use parakeet:v3, local:tiny.en, openai:..., groq:..., gemini:..., whisper-local, or fake:"
    )


def preload_stt(spec: str | None = None, config: Config | None = None) -> None:
    """Pre-load & warm local offline speech model on a background thread at app startup."""
    try:
        backend = get_stt(spec, config)
    except Exception:
        return
    warm_fn = getattr(backend, "warm_sync", None)
    if callable(warm_fn):
        def _bg() -> None:
            try:
                warm_fn()
            except Exception:
                pass

        threading.Thread(target=_bg, name="skydive-stt-warmup", daemon=True).start()
