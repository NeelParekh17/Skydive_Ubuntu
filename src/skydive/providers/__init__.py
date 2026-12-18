"""Model-agnostic provider registry: 'vendor:model' -> streaming Provider."""

from __future__ import annotations

import httpx

from ..config import Config, ConfigError, split_spec
from . import agy, anthropic, codex, fake, gemini, openai, openai_compat
from .base import Provider, ProviderError, StreamTiming

VENDORS: dict[str, str] = {
    "agy": "agy",
    "antigravity": "agy",
    "chatgpt": "codex",
    "codex": "codex",
    "openai": "openai",
    "anthropic": "anthropic",
    "claude": "anthropic",
    "gemini": "gemini",
    "google": "gemini",
    "openrouter": "openai_compat",
    "deepseek": "openai_compat",
    "groq": "openai_compat",
    "ollama": "openai_compat",
    "lmstudio": "openai_compat",
    "vllm": "openai_compat",
    "openai-compatible": "openai_compat",
    "fake": "fake",
}


def get_provider(spec: str, config: Config | None = None) -> Provider:
    cfg = config or Config.load()
    vendor, model = split_spec(spec)
    kind = VENDORS.get(vendor)
    if kind is None:
        known = ", ".join(sorted(VENDORS))
        raise ConfigError(f"Unknown provider vendor {vendor!r}. Supported: {known}")
    if not model and vendor not in ("fake", "agy", "antigravity", "chatgpt", "codex"):
        raise ConfigError(f"Provider spec {spec!r} needs a model name, e.g. {vendor}:<model>")

    if kind == "agy":
        return agy.create(model, cfg)
    if kind == "codex":
        return codex.create(model, cfg)
    if kind == "openai":
        return openai.create(model, cfg)
    if kind == "anthropic":
        return anthropic.create(model, cfg)
    if kind == "gemini":
        return gemini.create(model, cfg)
    if kind == "openai_compat":
        return openai_compat.create(model, cfg, vendor=vendor)
    return fake.create(model, cfg)


async def discover_ollama_models(base_url: str = "http://127.0.0.1:11434") -> list[str]:
    """Query local Ollama for installed models (returns [] if not running)."""
    url = base_url.rstrip("/").removesuffix("/v1") + "/api/tags"
    try:
        async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
            resp = await client.get(url)
            if resp.is_success:
                data = resp.json()
                return [m["name"] for m in data.get("models", []) if isinstance(m, dict) and m.get("name")]
    except Exception:
        pass
    return []


async def discover_openrouter_vision_models(limit: int = 80) -> list[dict[str, str]]:
    """Fetch currently live vision-capable models from OpenRouter."""
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.get("https://openrouter.ai/api/v1/models")
            if not resp.is_success:
                return []
            out: list[dict[str, str]] = []
            for m in resp.json().get("data", []):
                if not isinstance(m, dict):
                    continue
                mid = str(m.get("id") or "")
                if not mid or ":batch" in mid or ":tee" in mid:
                    continue
                mods = (m.get("architecture") or {}).get("input_modalities") or []
                if "image" in mods:
                    out.append({"id": mid, "spec": f"openrouter:{mid}", "name": str(m.get("name") or mid)})
                    if len(out) >= limit:
                        break
            return out
    except Exception:
        return []


__all__ = [
    "VENDORS",
    "Provider",
    "ProviderError",
    "StreamTiming",
    "get_provider",
    "discover_ollama_models",
    "discover_openrouter_vision_models",
]
