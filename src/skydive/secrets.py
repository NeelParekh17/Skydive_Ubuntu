"""Secret storage (Ubuntu GNOME Keyring via SecretService + env/.env) & redaction."""

from __future__ import annotations

import os
import re
from pathlib import Path

KEYRING_SERVICE = "skydive-ubuntu"
SUDO_KEY = "sudo-password"  # keyring entry, saved only if the user enters it in Settings

VENDOR_KEY_ENVS: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "claude": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "google": "GEMINI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "groq": "GROQ_API_KEY",
    "openai-compatible": "OPENAI_COMPATIBLE_API_KEY",
    "ollama": "OLLAMA_API_KEY",
    "lmstudio": "LMSTUDIO_API_KEY",
    "vllm": "VLLM_API_KEY",
}

_KEY_ALIASES = {"claude": "anthropic", "google": "gemini"}


def key_vendor(vendor: str) -> str:
    """The name a vendor's key is saved under: `claude:` and `anthropic:` share one key."""
    v = vendor.lower().strip()
    return _KEY_ALIASES.get(v, v)


KEYLESS_VENDORS = frozenset(
    {
        "fake",
        "agy",
        "antigravity",
        "chatgpt",
        "codex",
        "ollama",
        "lmstudio",
        "vllm",
        "openai-compatible",
        "whisper-local",
    }
)

# Token shape patterns redacted from all logs, errors, and UI diagnostics
_SECRET_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\bsk-or-v1-[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"),
    re.compile(r"\bgsk_[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bsk_[A-Za-z0-9]{20,}\b"),
    re.compile(r"(?i)(authorization:\s*bearer\s+)[^\s\"']+"),
    re.compile(r"(?i)(x-api-key:\s*)[^\s\"']+"),
    re.compile(r"(?i)(x-goog-api-key:\s*)[^\s\"']+"),
]

_KNOWN_SECRET_VALUES: set[str] = set()


def register_secret_for_redaction(secret: str | None) -> None:
    if secret and len(secret) >= 8:
        _KNOWN_SECRET_VALUES.add(secret)


def redact(text: str) -> str:
    """Scrub any known API keys or common key token shapes from text."""
    if not text:
        return text
    out = text
    for val in list(_KNOWN_SECRET_VALUES):
        if val in out:
            out = out.replace(val, "[REDACTED]")
    for rx in _SECRET_PATTERNS:
        if rx.groups:
            out = rx.sub(r"\1[REDACTED]", out)
        else:
            out = rx.sub("[REDACTED]", out)
    return out


def load_dotenv(path: Path | None = None) -> None:
    """Minimal safe .env reader (does not overwrite already-exported env vars)."""
    candidates = [path] if path else [Path.cwd() / ".env", Path.home() / ".config" / "skydive" / ".env"]
    for p in candidates:
        if not p or not p.is_file():
            continue
        try:
            for raw_line in p.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                key = k.strip().removeprefix("export ").strip()
                val = v.strip().strip('"').strip("'")
                if key and val and key not in os.environ:
                    os.environ[key] = val
                    if "KEY" in key or "TOKEN" in key or "SECRET" in key:
                        register_secret_for_redaction(val)
        except OSError:
            continue


def _secretstorage_collection():
    try:
        import secretstorage

        conn = secretstorage.dbus_init()
        coll = secretstorage.get_default_collection(conn)
        if coll.is_locked():
            return None
        return coll
    except Exception:
        return None


def keyring_available() -> bool:
    return _secretstorage_collection() is not None


def keyring_get(vendor: str) -> str | None:
    coll = _secretstorage_collection()
    if coll is None:
        return None
    try:
        items = list(coll.search_items({"application": KEYRING_SERVICE, "vendor": vendor}))
        if not items:
            return None
        secret = items[0].get_secret().decode("utf-8", errors="replace").strip()
        if secret:
            register_secret_for_redaction(secret)
            return secret
    except Exception:
        return None
    return None


def keyring_set(vendor: str, api_key: str) -> bool:
    """Save an API key in Ubuntu's GNOME Keyring (SecretService)."""
    coll = _secretstorage_collection()
    if coll is None:
        return False
    try:
        attrs = {"application": KEYRING_SERVICE, "vendor": key_vendor(vendor)}
        for old in coll.search_items(attrs):
            old.delete()
        if api_key.strip():
            coll.create_item(
                f"Skydive Ubuntu ({vendor})",
                attrs,
                api_key.strip().encode("utf-8"),
                replace=True,
            )
            register_secret_for_redaction(api_key.strip())
        return True
    except Exception:
        return False


def keyring_delete(vendor: str) -> bool:
    coll = _secretstorage_collection()
    if coll is None:
        return False
    try:
        for item in coll.search_items({"application": KEYRING_SERVICE, "vendor": key_vendor(vendor)}):
            item.delete()
        return True
    except Exception:
        return False


def resolve_api_key(vendor: str, custom_key_envs: dict[str, str] | None = None) -> str | None:
    """Resolve API key: explicit env var -> GNOME Keyring -> None."""
    v = vendor.lower().strip()
    env_name = (custom_key_envs or {}).get(v) or VENDOR_KEY_ENVS.get(v)
    if env_name:
        val = os.environ.get(env_name, "").strip()
        if val:
            register_secret_for_redaction(val)
            return val
    val = keyring_get(key_vendor(v))
    if val:
        return val
    return None


def list_available_keys() -> dict[str, str]:
    """Return {vendor: source} without ever revealing key values."""
    sources: dict[str, str] = {}
    for vendor in ("openai", "anthropic", "gemini", "openrouter", "deepseek", "groq"):
        env_name = VENDOR_KEY_ENVS[vendor]
        if os.environ.get(env_name, "").strip():
            sources[vendor] = f"env:{env_name}"
        elif keyring_get(vendor):
            sources[vendor] = "gnome-keyring"
    return sources
