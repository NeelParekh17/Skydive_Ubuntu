"""Configuration, XDG paths, vendor specs, and model presets for Skydive Ubuntu."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from .secrets import KEYLESS_VENDORS, load_dotenv, resolve_api_key


class ConfigError(ValueError):
    """Raised when configuration or a model spec is invalid."""


def config_dir() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    d = base / "skydive"
    d.mkdir(parents=True, exist_ok=True)
    return d


def data_dir() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    d = base / "skydive"
    d.mkdir(parents=True, exist_ok=True)
    return d


def runs_dir() -> Path:
    d = data_dir() / "runs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_file() -> Path:
    return config_dir() / "config.toml"


DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "claude": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "google": "https://generativelanguage.googleapis.com/v1beta",
    "openrouter": "https://openrouter.ai/api/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "ollama": "http://127.0.0.1:11434/v1",
    "lmstudio": "http://127.0.0.1:1234/v1",
    "vllm": "http://127.0.0.1:8000/v1",
    "openai-compatible": "http://127.0.0.1:8000/v1",
    "whisper-local": "http://127.0.0.1:8178/v1",
}

# Curated starter presets shown in UI and `skydive models` (any custom model ID works too!)
MODEL_PRESETS: list[dict[str, str]] = [
    {
        "spec": "agy:gemini-helium",
        "vendor": "agy",
        "label": "Antigravity CLI — Gemini Helium",
        "note": "Default: uses your signed-in `agy` CLI (no API key needed)",
    },
    {
        "spec": "agy:gemini-4-hydrogen",
        "vendor": "agy",
        "label": "Antigravity CLI — Gemini 4 Hydrogen",
        "note": "Uses your signed-in `agy` CLI (no API key needed)",
    },
    {
        "spec": "agy:gemini-4-carbon",
        "vendor": "agy",
        "label": "Antigravity CLI — Gemini 4 Carbon",
        "note": "Frontier Gemini 4 via your signed-in `agy` CLI",
    },
    {
        "spec": "agy:gemini-4-neon",
        "vendor": "agy",
        "label": "Antigravity CLI — Gemini 4 Neon",
        "note": "Flagship Gemini 4 reasoning via your signed-in `agy` CLI",
    },
    {
        "spec": "chatgpt:default",
        "vendor": "chatgpt",
        "label": "ChatGPT plan — Codex CLI",
        "note": "Uses your signed-in `codex` CLI (no API key needed)",
    },
    {
        "spec": "openrouter:google/gemini-3.5-flash-lite",
        "vendor": "openrouter",
        "label": "OpenRouter (Gemini 3.5 Flash Lite)",
        "note": "Fast, native 0-1000 vision grounding via OpenRouter",
    },
    {
        "spec": "openrouter:anthropic/claude-haiku-5.5",
        "vendor": "openrouter",
        "label": "OpenRouter (Claude Haiku 5.5)",
        "note": "Ultra-fast vision planner via OpenRouter",
    },
    {
        "spec": "openrouter:openai/gpt-6-luna",
        "vendor": "openrouter",
        "label": "OpenRouter (GPT-6 Luna)",
        "note": "Fast OpenAI model via OpenRouter",
    },
    {
        "spec": "openrouter:qwen/qwen3.8-omni-flash",
        "vendor": "openrouter",
        "label": "OpenRouter (Qwen 3.8 Omni Flash)",
        "note": "Fast open-weights multimodal vision",
    },
    {
        "spec": "gemini:gemini-3.5-flash-lite",
        "vendor": "gemini",
        "label": "Google Gemini 3.5 Flash Lite",
        "note": "Direct Gemini API, native 0-1000 grounding",
    },
    {
        "spec": "anthropic:claude-haiku-5.5",
        "vendor": "anthropic",
        "label": "Anthropic Claude Haiku 5.5",
        "note": "Direct Anthropic Messages streaming API",
    },
    {
        "spec": "openai:gpt-6-luna",
        "vendor": "openai",
        "label": "OpenAI GPT-6 Luna",
        "note": "Direct OpenAI Responses streaming API",
    },
    {
        "spec": "ollama:qwen3.5:9b",
        "vendor": "ollama",
        "label": "Ollama Local (Qwen 3.5 9B)",
        "note": "100% local, private, no API key",
    },
    {
        "spec": "lmstudio:qwen3.5-9b",
        "vendor": "lmstudio",
        "label": "LM Studio Local",
        "note": "100% local on 127.0.0.1:1234",
    },
    {
        "spec": "fake:demo",
        "vendor": "fake",
        "label": "Offline Demo (No API Key)",
        "note": "Scripted dry-run preview, zero network",
    },
]


def split_spec(spec: str) -> tuple[str, str]:
    """Split 'vendor:model' into ('vendor', 'model')."""
    s = (spec or "").strip()
    if not s:
        raise ConfigError("empty model spec; expected 'vendor:model' (e.g. gemini:gemini-2.5-flash)")
    if ":" not in s:
        return s.lower(), ""
    vendor, _, model = s.partition(":")
    return vendor.strip().lower(), model.strip()


def is_local_vendor(vendor: str) -> bool:
    return vendor.lower() in KEYLESS_VENDORS


_TABLES = ("base_urls", "key_envs")


@dataclass
class Config:
    """User configuration for Skydive Ubuntu."""

    provider: str = "fake:demo"
    decider: str = "local"
    stt: str = "local:base"
    stt_language: str = ""
    speak_replies: bool = False
    tts_backend: str = "kokoro"  # kokoro | local (spd-say / espeak-ng) | off
    tts_voice: str = "af_heart"  # Kokoro voice or blend, e.g. "af_heart" or "af_heart:0.75+hf_alpha:0.25"
    tts_speed: float = 1.0
    default_mode: str = "background"
    allow_drive_mode: bool = False
    confirmations: bool = True  # ask before sending, deleting, paying, closing, ...; MCP and websocket clients are always checked
    max_width: int = 1280
    jpeg_quality: int = 75
    max_turns: int = 40
    max_seconds: float = 300.0
    max_tokens: int = 700
    coordinate_space: str = "auto"  # auto | pixels | norm1000
    talk_shortcut: str = "ctrl+space"
    hands_free: bool = False  # always listen on this computer for "Hey Skydive ..."
    follow_up_seconds: int = 60  # after a voice task, take the next request without "Hey Skydive"; 0 = off
    tree_first: bool = True  # Use fast agent-desktop accessibility tree (no screenshot) when available
    private_mode: bool = False
    private_app: str = ""
    privacy_shield: bool = True  # hide password managers and password prompts from screenshots
    shield_apps: str = ""  # more apps or window titles to hide, separated by commas
    barge_in: bool = True  # keep listening while Skydive talks (its own voice is subtracted, see audio/echo.py)
    browser_bridge: bool = False  # read pages in the browser started by `skydive browser` (see ubuntu/cdp.py)
    grounder: str = ""  # optional vendor:model that double-checks where a named button is
    record_frames: bool = False  # keep the screenshots of each task on this computer for `skydive replay`
    app_notes_enabled: bool = True
    brain_host: str = "127.0.0.1"
    brain_port: int = 8765
    onboarding_complete: bool = False
    base_urls: dict[str, str] = field(default_factory=dict)
    key_envs: dict[str, str] = field(default_factory=dict)

    def base_url(self, vendor: str) -> str:
        v = vendor.lower().strip()
        env_key = f"SKYDIVE_{v.upper().replace('-', '_')}_BASE_URL"
        if env_val := os.environ.get(env_key, "").strip():
            return env_val.rstrip("/")
        if v in self.base_urls and self.base_urls[v].strip():
            return self.base_urls[v].strip().rstrip("/")
        return DEFAULT_BASE_URLS.get(v, "").rstrip("/")

    def api_key(self, vendor: str) -> str | None:
        return resolve_api_key(vendor, self.key_envs)

    def hosted_services(self) -> list[dict[str, str]]:
        """Describe every external service data will be sent to under current config."""
        services: list[dict[str, str]] = []
        p_vendor, p_model = split_spec(self.provider)
        if p_vendor in ("agy", "antigravity"):
            services.append(
                {
                    "role": "Planner",
                    "vendor": "google-antigravity",
                    "model": p_model or "default",
                    "url": "local `agy` CLI -> Google Antigravity",
                    "sends": "screen frames, your request, and visible app accessibility text",
                }
            )
        elif p_vendor in ("chatgpt", "codex"):
            services.append(
                {
                    "role": "Planner",
                    "vendor": "openai-codex",
                    "model": p_model or "default",
                    "url": "local `codex` CLI -> OpenAI",
                    "sends": "screen frames, your request, and visible app accessibility text",
                }
            )
        elif not is_local_vendor(p_vendor):
            services.append(
                {
                    "role": "Planner",
                    "vendor": p_vendor,
                    "model": p_model,
                    "url": self.base_url(p_vendor),
                    "sends": "screen frames, your request, and visible app accessibility text",
                }
            )
        if self.grounder:
            g_vendor, g_model = split_spec(self.grounder)
            if g_vendor in ("agy", "antigravity"):
                services.append(
                    {
                        "role": "Button finder",
                        "vendor": "google-antigravity",
                        "model": g_model or "default",
                        "url": "local `agy` CLI -> Google Antigravity",
                        "sends": "screen frames and the names of buttons to click",
                    }
                )
            elif g_vendor in ("chatgpt", "codex"):
                services.append(
                    {
                        "role": "Button finder",
                        "vendor": "openai-codex",
                        "model": g_model or "default",
                        "url": "local `codex` CLI -> OpenAI",
                        "sends": "screen frames and the names of buttons to click",
                    }
                )
            elif not is_local_vendor(g_vendor):
                services.append(
                    {
                        "role": "Button finder",
                        "vendor": g_vendor,
                        "model": g_model,
                        "url": self.base_url(g_vendor),
                        "sends": "screen frames and the names of buttons to click",
                    }
                )
        d_vendor, d_rest = split_spec(self.decider)
        if d_vendor == "structured" and d_rest:
            d_vendor, d_rest = split_spec(d_rest)
        if d_vendor not in ("local", "fake") and not is_local_vendor(d_vendor):
            services.append(
                {
                    "role": "Decider",
                    "vendor": d_vendor,
                    "model": d_rest,
                    "url": self.base_url(d_vendor),
                    "sends": "action descriptions and frames for safety/completion checks",
                }
            )
        return services

    def to_toml(self) -> str:
        def q(s: str) -> str:
            escaped = s.replace("\\", "\\\\").replace('"', '\\"')
            return f'"{escaped}"'

        def show(v: Any) -> str:
            if isinstance(v, bool):
                return "true" if v else "false"
            return q(v) if isinstance(v, str) else str(round(v, 2) if isinstance(v, float) else v)

        lines = ["# Skydive Ubuntu configuration (~/.config/skydive/config.toml)"]
        lines += [f"{f.name} = {show(getattr(self, f.name))}" for f in fields(self) if f.name not in _TABLES]
        if self.base_urls:
            lines.append("\n[base_urls]")
            for k, v in sorted(self.base_urls.items()):
                lines.append(f"{q(k)} = {q(v)}")
        if self.key_envs:
            lines.append("\n[key_envs]")
            for k, v in sorted(self.key_envs.items()):
                lines.append(f"{q(k)} = {q(v)}")
        return "\n".join(lines) + "\n"

    def save(self, path: Path | None = None) -> Path:
        target = path or config_file()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.to_toml(), encoding="utf-8")
        return target

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        load_dotenv()
        target = path or config_file()
        data: dict[str, Any] = {}
        if target.is_file():
            try:
                data = tomllib.loads(target.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        cfg = cls()
        for f in fields(cls):
            if f.name in data and f.name not in _TABLES:
                setattr(cfg, f.name, data[f.name])
        if isinstance(data.get("base_urls"), dict):
            cfg.base_urls = {str(k): str(v) for k, v in data["base_urls"].items()}
        if isinstance(data.get("key_envs"), dict):
            cfg.key_envs = {str(k): str(v) for k, v in data["key_envs"].items()}

        # Auto-pick a live model on first run when `agy` CLI or an API key is already present
        if not target.is_file() and "provider" not in data:
            import shutil

            if shutil.which("agy") or (Path.home() / ".local/bin/agy").is_file():
                cfg.provider = "agy:gemini-helium"
            elif shutil.which("codex") or (Path.home() / ".local/bin/codex").is_file():
                cfg.provider = "chatgpt:default"
            else:
                for vendor, default_spec in (
                    ("openrouter", "openrouter:google/gemini-3.5-flash-lite"),
                    ("gemini", "gemini:gemini-3.5-flash-lite"),
                    ("anthropic", "anthropic:claude-haiku-5.5"),
                    ("openai", "openai:gpt-6-luna"),
                    ("deepseek", "deepseek:deepseek-chat"),
                ):
                    if cfg.api_key(vendor):
                        cfg.provider = default_spec
                        break

        # Environment overrides
        if env_p := os.environ.get("SKYDIVE_PROVIDER", "").strip():
            cfg.provider = env_p
        if env_d := os.environ.get("SKYDIVE_DECIDER", "").strip():
            cfg.decider = env_d
        if env_s := os.environ.get("SKYDIVE_STT", "").strip():
            cfg.stt = env_s
        if env_lang := os.environ.get("SKYDIVE_STT_LANGUAGE", "").strip():
            cfg.stt_language = env_lang
        if env_tb := os.environ.get("SKYDIVE_TTS_BACKEND", "").strip():
            cfg.tts_backend = env_tb
        if env_tv := os.environ.get("SKYDIVE_TTS_VOICE", "").strip():
            cfg.tts_voice = env_tv
        cfg.tts_backend = str(cfg.tts_backend).strip().lower()
        if cfg.tts_backend not in {"kokoro", "local", "off"}:
            cfg.tts_backend = "kokoro"  # includes engines that no longer exist
        return cfg
