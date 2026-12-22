"""Configuration loading/writing from ~/.config/pushnote/config.toml."""

from __future__ import annotations

import dataclasses
import math
import os
import re
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import tomli_w

from . import paths

DEFAULT_MARKDOWN_DIR = "~/notes/daily"
DEFAULT_OUTBOX_BACKOFF_S = [5, 15, 60, 300, 900, 3600]
DEFAULT_ENABLED_SINKS = ["anchor", "markdown", "notecraft"]

PREVIEW_MODES = ["overlay", "auto", "kdialog", "none"]
STT_DEVICES = ["cuda", "cpu"]
STT_COMPUTE_TYPES = ["float16", "int8_float16", "int8", "float32"]
STT_MODELS = ["large-v3-turbo", "distil-large-v3", "medium", "small"]

_LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,8}(?:[-_][A-Za-z0-9]{2,8})*$")


class ConfigError(Exception):
    """Raised when the config file cannot be read, parsed, or validated."""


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


def _default_sinks() -> dict[str, dict]:
    """Built-in sink config blocks with their constructor defaults."""
    from .sinks.anchor import (
        DEFAULT_BASE_URL,
        DEFAULT_TAG,
        DEFAULT_TIMEOUT_S,
        DEFAULT_TOKEN_FILE,
    )
    from .sinks.notecraft import (
        DEFAULT_NOTEBOOK,
        DEFAULT_PAGE_FORMAT,
        DEFAULT_SECTION,
    )

    return {
        "markdown": {"dir": DEFAULT_MARKDOWN_DIR},
        "notecraft": {
            "notebook": DEFAULT_NOTEBOOK,
            "section": DEFAULT_SECTION,
            "notebooks": "",
            "page_format": DEFAULT_PAGE_FORMAT,
        },
        "anchor": {
            "base_url": DEFAULT_BASE_URL,
            "token_file": DEFAULT_TOKEN_FILE,
            "tag": DEFAULT_TAG,
            "timeout_s": DEFAULT_TIMEOUT_S,
        },
    }


@dataclass
class Config:
    sink: str = "markdown"
    enabled_sinks: list[str] = field(
        default_factory=lambda: list(DEFAULT_ENABLED_SINKS)
    )
    audio: AudioConfig = field(default_factory=AudioConfig)
    stt: STTConfig = field(default_factory=STTConfig)
    preview: PreviewConfig = field(default_factory=PreviewConfig)
    outbox: OutboxConfig = field(default_factory=OutboxConfig)
    sinks: dict[str, dict] = field(default_factory=_default_sinks)
    path: Path | None = None

    def __post_init__(self) -> None:
        # Keep the configured sink usable even for direct Config() construction.
        if self.sink and self.sink not in self.enabled_sinks:
            self.enabled_sinks = [*self.enabled_sinks, self.sink]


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


def _known_sink_names() -> list[str]:
    names: list[str] = []
    try:
        from .sinks import available_sinks

        names = list(available_sinks())
    except Exception:  # noqa: BLE001
        names = []
    for name in DEFAULT_ENABLED_SINKS:
        if name not in names:
            names.append(name)
    return sorted(set(names))


def _parse_enabled_sinks(raw_value: object, sink: str) -> list[str]:
    if raw_value is None:
        ordered = list(DEFAULT_ENABLED_SINKS)
    else:
        if not isinstance(raw_value, list):
            raise ConfigError("enabled_sinks: must be a list of sink names")
        known = set(_known_sink_names())
        ordered = []
        for item in raw_value:
            if not isinstance(item, str) or not item.strip():
                raise ConfigError(
                    "enabled_sinks: every entry must be a non-empty sink name"
                )
            name = item.strip()
            if name not in known:
                raise ConfigError(
                    f"enabled_sinks: unknown sink {name!r} "
                    f"(available: {', '.join(sorted(known))})"
                )
            if name not in ordered:
                ordered.append(name)
        if not ordered:
            raise ConfigError("enabled_sinks: must contain at least one sink")
    if sink and sink not in ordered:
        ordered.append(sink)
    return ordered


def load_config(path: Path | str | None = None) -> Config:
    """Load config from ``path`` (or the configured default location).

    Missing file -> defaults. Parse/validation errors raise ConfigError.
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

    cfg.enabled_sinks = _parse_enabled_sinks(
        raw.get("enabled_sinks") if "enabled_sinks" in raw else None,
        cfg.sink,
    )
    return cfg


# ---------------------------------------------------------------------------
# JSON / TOML serialization
# ---------------------------------------------------------------------------


def config_to_dict(cfg: Config) -> dict:
    """Effective config as the JSON shape exposed to the settings UI."""
    defaults = _default_sinks()
    sinks_out: dict[str, dict] = {}
    for name, dblock in defaults.items():
        src = cfg.sinks.get(name) or {}
        block: dict = {}
        for key, default in dblock.items():
            value = src.get(key, default)
            if name == "anchor" and key == "timeout_s":
                try:
                    value = float(value)
                except (TypeError, ValueError):
                    pass
            block[key] = value
        sinks_out[name] = block
    for name, block in cfg.sinks.items():
        if name not in sinks_out and isinstance(block, dict):
            sinks_out[name] = dict(block)
    return {
        "sink": cfg.sink,
        "enabled_sinks": list(cfg.enabled_sinks),
        "audio": {
            "source": cfg.audio.source,
            "speech_threshold": cfg.audio.speech_threshold,
            "silence_hold_ms": cfg.audio.silence_hold_ms,
            "max_seconds": cfg.audio.max_seconds,
            "keep_audio": cfg.audio.keep_audio,
            "startup_skip_s": cfg.audio.startup_skip_s,
        },
        "stt": {
            "model": cfg.stt.model,
            "device": cfg.stt.device,
            "compute_type": cfg.stt.compute_type,
            "language": cfg.stt.language,
        },
        "preview": {
            "mode": cfg.preview.mode,
            "timeout_s": cfg.preview.timeout_s,
            "overlay_bin": cfg.preview.overlay_bin,
        },
        "outbox": {
            "poll_seconds": cfg.outbox.poll_seconds,
            "backoff_s": list(cfg.outbox.backoff_s),
        },
        "sinks": sinks_out,
    }


def config_to_toml(cfg: Config) -> str:
    return tomli_w.dumps(config_to_dict(cfg))


def save_config(cfg: Config, path: Path | str | None = None) -> Path:
    """Write the full schema atomically to the resolved config path."""
    if path is not None:
        target = Path(path).expanduser()
    else:
        target = Path(cfg.path).expanduser() if cfg.path else paths.config_path()
    text = config_to_toml(cfg)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp_name, 0o600)
        except OSError:
            pass
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


# ---------------------------------------------------------------------------
# strict validation for config.set
# ---------------------------------------------------------------------------


def _fail(path: str, message: str) -> None:
    raise ConfigError(f"{path}: {message}")


def _v_str(value: object, path: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        _fail(path, "must be a string")
    if not allow_empty and not value.strip():
        _fail(path, "must not be empty")
    return value


def _v_int(
    value: object,
    path: str,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    if isinstance(value, bool):
        _fail(path, "must be an integer")
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        number = int(value)
    elif isinstance(value, int):
        number = value
    else:
        _fail(path, "must be an integer")
    if min_value is not None and number < min_value:
        _fail(path, f"must be >= {min_value}")
    if max_value is not None and number > max_value:
        _fail(path, f"must be <= {max_value}")
    return number


def _v_float(
    value: object,
    path: str,
    *,
    min_value: float | None = None,
    exclusive_min: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail(path, "must be a number")
    number = float(value)
    if not math.isfinite(number):
        _fail(path, "must be a finite number")
    if min_value is not None and number < min_value:
        _fail(path, f"must be >= {min_value:g}")
    if exclusive_min is not None and number <= exclusive_min:
        _fail(path, f"must be > {exclusive_min:g}")
    return number


def _v_bool(value: object, path: str) -> bool:
    if not isinstance(value, bool):
        _fail(path, "must be true or false")
    return value


def _v_list(value: object, path: str) -> list:
    if not isinstance(value, list):
        _fail(path, "must be a list")
    return value


def _section(raw: dict, key: str) -> dict:
    value = raw.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        _fail(key, "must be an object")
    return value


def validate_config_dict(raw: object, path: Path | None = None) -> Config:
    """Strictly validate a full config JSON object and return a Config."""
    if not isinstance(raw, dict):
        raise ConfigError("config: must be an object")
    known = _known_sink_names()
    known_set = set(known)

    sink_raw = raw.get("sink", "markdown")
    sink = _v_str(sink_raw, "sink").strip()
    if sink not in known_set:
        _fail(
            "sink",
            f"unknown sink {sink!r} (available: {', '.join(known)})",
        )

    if "enabled_sinks" in raw:
        items = _v_list(raw["enabled_sinks"], "enabled_sinks")
        enabled: list[str] = []
        for item in items:
            name = _v_str(item, "enabled_sinks").strip()
            if name not in known_set:
                _fail("enabled_sinks", f"unknown sink {name!r}")
            if name not in enabled:
                enabled.append(name)
        if not enabled:
            _fail("enabled_sinks", "must contain at least one sink")
    else:
        enabled = list(DEFAULT_ENABLED_SINKS)
    if sink not in enabled:
        _fail(
            "enabled_sinks",
            f"default sink {sink!r} must be one of the enabled sinks",
        )

    audio_raw = _section(raw, "audio")
    defaults = Config()
    audio = AudioConfig(
        source=_v_str(
            audio_raw.get("source", defaults.audio.source),
            "audio.source",
            allow_empty=True,
        ),
        speech_threshold=_v_int(
            audio_raw.get("speech_threshold", defaults.audio.speech_threshold),
            "audio.speech_threshold",
            min_value=0,
        ),
        silence_hold_ms=_v_int(
            audio_raw.get("silence_hold_ms", defaults.audio.silence_hold_ms),
            "audio.silence_hold_ms",
            min_value=0,
        ),
        max_seconds=_v_int(
            audio_raw.get("max_seconds", defaults.audio.max_seconds),
            "audio.max_seconds",
            min_value=1,
        ),
        keep_audio=_v_bool(
            audio_raw.get("keep_audio", defaults.audio.keep_audio),
            "audio.keep_audio",
        ),
        startup_skip_s=_v_float(
            audio_raw.get("startup_skip_s", defaults.audio.startup_skip_s),
            "audio.startup_skip_s",
            min_value=0.0,
        ),
    )

    stt_raw = _section(raw, "stt")
    model = _v_str(stt_raw.get("model", defaults.stt.model), "stt.model").strip()
    device = _v_str(stt_raw.get("device", defaults.stt.device), "stt.device").strip()
    if device not in STT_DEVICES:
        _fail("stt.device", f"must be one of: {', '.join(STT_DEVICES)}")
    compute_type = _v_str(
        stt_raw.get("compute_type", defaults.stt.compute_type),
        "stt.compute_type",
    ).strip()
    language = _v_str(
        stt_raw.get("language", defaults.stt.language), "stt.language"
    ).strip()
    if not _LANGUAGE_RE.match(language):
        _fail("stt.language", "must be a language code such as 'en'")
    stt = STTConfig(
        model=model,
        device=device,
        compute_type=compute_type,
        language=language,
    )

    preview_raw = _section(raw, "preview")
    mode = _v_str(
        preview_raw.get("mode", defaults.preview.mode), "preview.mode"
    ).strip()
    if mode not in PREVIEW_MODES:
        _fail("preview.mode", f"must be one of: {', '.join(PREVIEW_MODES)}")
    preview = PreviewConfig(
        mode=mode,
        timeout_s=_v_float(
            preview_raw.get("timeout_s", defaults.preview.timeout_s),
            "preview.timeout_s",
            min_value=0.0,
        ),
        overlay_bin=_v_str(
            preview_raw.get("overlay_bin", defaults.preview.overlay_bin),
            "preview.overlay_bin",
            allow_empty=True,
        ),
    )

    outbox_raw = _section(raw, "outbox")
    poll_seconds = _v_float(
        outbox_raw.get("poll_seconds", defaults.outbox.poll_seconds),
        "outbox.poll_seconds",
        exclusive_min=0.0,
    )
    backoff_items = _v_list(
        outbox_raw.get("backoff_s", list(defaults.outbox.backoff_s)),
        "outbox.backoff_s",
    )
    if not backoff_items:
        _fail("outbox.backoff_s", "must not be empty")
    backoff = [
        _v_float(item, "outbox.backoff_s", min_value=0.0) for item in backoff_items
    ]
    outbox = OutboxConfig(poll_seconds=poll_seconds, backoff_s=backoff)

    sinks_raw = raw.get("sinks", {})
    if sinks_raw is None:
        sinks_raw = {}
    if not isinstance(sinks_raw, dict):
        _fail("sinks", "must be an object")
    default_sinks = _default_sinks()
    sinks: dict[str, dict] = {}

    md_raw = sinks_raw.get("markdown", {})
    if not isinstance(md_raw, dict):
        _fail("sinks.markdown", "must be an object")
    sinks["markdown"] = {
        "dir": _v_str(
            md_raw.get("dir", default_sinks["markdown"]["dir"]),
            "sinks.markdown.dir",
        )
    }

    nc_raw = sinks_raw.get("notecraft", {})
    if not isinstance(nc_raw, dict):
        _fail("sinks.notecraft", "must be an object")
    page_format = _v_str(
        nc_raw.get("page_format", default_sinks["notecraft"]["page_format"]),
        "sinks.notecraft.page_format",
        allow_empty=True,
    ).strip()
    if page_format not in ("", "cmgfm", "html"):
        _fail("sinks.notecraft.page_format", 'must be "cmgfm", "html", or ""')
    sinks["notecraft"] = {
        "notebook": _v_str(
            nc_raw.get("notebook", default_sinks["notecraft"]["notebook"]),
            "sinks.notecraft.notebook",
        ),
        "section": _v_str(
            nc_raw.get("section", default_sinks["notecraft"]["section"]),
            "sinks.notecraft.section",
        ),
        "notebooks": _v_str(
            nc_raw.get("notebooks", default_sinks["notecraft"]["notebooks"]),
            "sinks.notecraft.notebooks",
            allow_empty=True,
        ),
        "page_format": page_format,
    }

    an_raw = sinks_raw.get("anchor", {})
    if not isinstance(an_raw, dict):
        _fail("sinks.anchor", "must be an object")
    base_url = _v_str(
        an_raw.get("base_url", default_sinks["anchor"]["base_url"]),
        "sinks.anchor.base_url",
    ).strip()
    parsed_url = urlsplit(base_url)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
        _fail("sinks.anchor.base_url", "must be an http(s) URL")
    sinks["anchor"] = {
        "base_url": base_url.rstrip("/"),
        "token_file": _v_str(
            an_raw.get("token_file", default_sinks["anchor"]["token_file"]),
            "sinks.anchor.token_file",
        ),
        "tag": _v_str(
            an_raw.get("tag", default_sinks["anchor"]["tag"]),
            "sinks.anchor.tag",
            allow_empty=True,
        ),
        "timeout_s": _v_float(
            an_raw.get("timeout_s", default_sinks["anchor"]["timeout_s"]),
            "sinks.anchor.timeout_s",
            exclusive_min=0.0,
        ),
    }

    for name, block in sinks_raw.items():
        if name in sinks:
            continue
        if not isinstance(block, dict):
            _fail(f"sinks.{name}", "must be an object")
        sinks[str(name)] = dict(block)

    return Config(
        sink=sink,
        enabled_sinks=enabled,
        audio=audio,
        stt=stt,
        preview=preview,
        outbox=outbox,
        sinks=sinks,
        path=path,
    )
