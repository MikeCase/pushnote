"""Configuration loading from ~/.config/pushnote/config.toml."""

from __future__ import annotations

import dataclasses
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import paths

DEFAULT_MARKDOWN_DIR = "~/notes/daily"
DEFAULT_OUTBOX_BACKOFF_S = [5, 15, 60, 300, 900, 3600]


class ConfigError(Exception):
    """Raised when the config file cannot be read or parsed."""


@dataclass
class AudioConfig:
    source: str = ""
    speech_threshold: int = 350
    silence_hold_ms: int = 1500
    max_seconds: int = 300
    keep_audio: bool = False
    startup_skip_s: float = 0.6


@dataclass
class STTConfig:
    model: str = "large-v3-turbo"
    device: str = "cuda"
    compute_type: str = "float16"
    language: str = "en"


@dataclass
class PreviewConfig:
    mode: str = "auto"
    timeout_s: float = 30.0
    overlay_bin: str = ""


@dataclass
class OutboxConfig:
    poll_seconds: float = 2.0
    backoff_s: list[float] = field(
        default_factory=lambda: list(DEFAULT_OUTBOX_BACKOFF_S)
    )


@dataclass
class Config:
    sink: str = "markdown"
    audio: AudioConfig = field(default_factory=AudioConfig)
    stt: STTConfig = field(default_factory=STTConfig)
    preview: PreviewConfig = field(default_factory=PreviewConfig)
    outbox: OutboxConfig = field(default_factory=OutboxConfig)
    sinks: dict[str, dict] = field(
        default_factory=lambda: {"markdown": {"dir": DEFAULT_MARKDOWN_DIR}}
    )
    path: Path | None = None


def _apply_section(target: object, block: object, section_name: str) -> None:
    if block is None:
        return
    if not isinstance(block, dict):
        raise ConfigError(f"[{section_name}] must be a table")
    for f in dataclasses.fields(target):  # type: ignore[arg-type]
        if f.name not in block:
            continue
        value = block[f.name]
        current = getattr(target, f.name)
        try:
            if isinstance(current, bool):
                value = bool(value)
            elif isinstance(current, int):
                value = int(value)
            elif isinstance(current, float):
                value = float(value)
            elif isinstance(current, str):
                value = str(value)
            elif isinstance(current, list):
                if not isinstance(value, list):
                    raise ConfigError(f"[{section_name}] {f.name}: expected a list")
                try:
                    value = [float(item) for item in value]
                except (TypeError, ValueError) as exc:
                    raise ConfigError(
                        f"[{section_name}] {f.name}: invalid value {block[f.name]!r}"
                    ) from exc
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"[{section_name}] {f.name}: invalid value {block[f.name]!r}"
            ) from exc
        setattr(target, f.name, value)


def load_config(path: Path | str | None = None) -> Config:
    """Load config from ``path`` (or the configured default location).

    Missing file -> defaults. Parse errors raise ConfigError.
    """
    cfg_path = Path(path).expanduser() if path is not None else paths.config_path()
    cfg = Config(path=cfg_path)
    if not cfg_path.is_file():
        return cfg

    try:
        with cfg_path.open("rb") as fh:
            raw = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read config {cfg_path}: {exc}") from exc

    sink = raw.get("sink")
    if isinstance(sink, str) and sink.strip():
        cfg.sink = sink.strip()

    _apply_section(cfg.audio, raw.get("audio"), "audio")
    _apply_section(cfg.stt, raw.get("stt"), "stt")
    _apply_section(cfg.preview, raw.get("preview"), "preview")
    _apply_section(cfg.outbox, raw.get("outbox"), "outbox")
    if cfg.outbox.poll_seconds <= 0:
        raise ConfigError("[outbox] poll_seconds must be > 0")
    if not cfg.outbox.backoff_s or any(
        float(item) < 0 for item in cfg.outbox.backoff_s
    ):
        raise ConfigError(
            "[outbox] backoff_s must be a non-empty list of non-negative seconds"
        )

    sinks_raw = raw.get("sinks")
    if sinks_raw is not None:
        if not isinstance(sinks_raw, dict):
            raise ConfigError("[sinks] must be a table")
        for name, block in sinks_raw.items():
            if not isinstance(block, dict):
                raise ConfigError(f"[sinks.{name}] must be a table")
            merged = dict(cfg.sinks.get(str(name), {}))
            merged.update(block)
            cfg.sinks[str(name)] = merged

    return cfg
