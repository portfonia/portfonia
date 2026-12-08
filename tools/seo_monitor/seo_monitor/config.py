"""Monitor configuration, loaded from an untracked JSON file.

Secrets are never stored in the config itself: it only names files that hold
them, and those files are read at the moment of use.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_CONFIG = Path("~/.config/portfonia-seo/config.json").expanduser()


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class GscConfig:
    property: str
    credentials_file: Path


@dataclass(frozen=True)
class BingConfig:
    site_url: str
    api_key_file: Path


@dataclass(frozen=True)
class AccessLogConfig:
    ssh_target: str
    ssh_key: Path
    ssh_options: tuple[str, ...] = ()


@dataclass(frozen=True)
class EmailConfig:
    api_key_file: Path
    sender: str
    recipient: str


@dataclass(frozen=True)
class ObsidianConfig:
    vault_dir: Path
    note_dir: str
    note_prefix: str


@dataclass(frozen=True)
class Config:
    site: str
    state_dir: Path
    brand_terms: tuple[str, ...]
    timeout_seconds: float
    user_agent: str
    gsc: GscConfig | None = None
    bing: BingConfig | None = None
    access_log: AccessLogConfig | None = None
    email: EmailConfig | None = None
    obsidian: ObsidianConfig | None = None


def _str(obj: dict[str, Any], key: str, where: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where}.{key} must be a non-empty string")
    return value


def _path(obj: dict[str, Any], key: str, where: str) -> Path:
    return Path(_str(obj, key, where)).expanduser()


def _section(raw: dict[str, Any], key: str) -> dict[str, Any] | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ConfigError(f"{key} must be an object or null")
    return value


def parse_config(raw: dict[str, Any]) -> Config:
    site = _str(raw, "site", "config").rstrip("/")
    if not site.startswith("https://"):
        raise ConfigError("config.site must be an https:// origin")
    brand = raw.get("brand_terms", ["portfonia"])
    if not isinstance(brand, list) or not all(isinstance(t, str) and t for t in brand):
        raise ConfigError("config.brand_terms must be a list of strings")

    gsc = bing = access = email = obsidian = None
    if (s := _section(raw, "gsc")) is not None:
        gsc = GscConfig(_str(s, "property", "gsc"), _path(s, "credentials_file", "gsc"))
    if (s := _section(raw, "bing")) is not None:
        bing = BingConfig(_str(s, "site_url", "bing"), _path(s, "api_key_file", "bing"))
    if (s := _section(raw, "access_log")) is not None:
        opts = s.get("ssh_options", [])
        if not isinstance(opts, list) or not all(isinstance(o, str) for o in opts):
            raise ConfigError("access_log.ssh_options must be a list of strings")
        access = AccessLogConfig(
            _str(s, "ssh_target", "access_log"), _path(s, "ssh_key", "access_log"), tuple(opts)
        )
    if (s := _section(raw, "email")) is not None:
        email = EmailConfig(
            _path(s, "api_key_file", "email"), _str(s, "from", "email"), _str(s, "to", "email")
        )
    if (s := _section(raw, "obsidian")) is not None:
        obsidian = ObsidianConfig(
            _path(s, "vault_dir", "obsidian"),
            _str(s, "note_dir", "obsidian"),
            _str(s, "note_prefix", "obsidian"),
        )
    timeout = raw.get("timeout_seconds", 20)
    if not isinstance(timeout, int | float) or timeout <= 0:
        raise ConfigError("config.timeout_seconds must be a positive number")
    return Config(
        site=site,
        state_dir=_path(raw, "state_dir", "config"),
        brand_terms=tuple(t.lower() for t in brand),
        timeout_seconds=float(timeout),
        user_agent=raw.get("user_agent", "PortfoniaSEOMonitor/1.0 (+https://portfonia.com)"),
        gsc=gsc,
        bing=bing,
        access_log=access,
        email=email,
        obsidian=obsidian,
    )


def load_config(path: Path) -> Config:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"config file is not valid JSON: {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("config root must be an object")
    return parse_config(raw)


def read_secret(path: Path) -> str:
    """Return a secret file's single value, stripped. Never log the result."""
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise ConfigError(f"secret file is empty: {path}")
    return value
