"""Configuration loading/writing (schema v2: sink instances with types)."""

from __future__ import annotations

import copy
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
DEFAULT_KEEP_DIR = "~/.local/share/pushnote/audio"
WINDOWS_DEFAULT_KEEP_DIR = "%LOCALAPPDATA%/pushnote/audio"
DEFAULT_OUTBOX_BACKOFF_S = [5, 15, 60, 300, 900, 3600]
DEFAULT_SINK_ID = "notecraft"
DEFAULT_ANCHOR_URL = "http://localhost:3240"
DEFAULT_HOTKEY = "Meta+Alt+N"

PREVIEW_MODES = ["overlay", "auto", "kdialog", "none"]
WINDOWS_PREVIEW_MODES = ["overlay", "auto", "none"]
STT_DEVICES = ["cuda", "cpu"]
STT_COMPUTE_TYPES = ["float16", "int8_float16", "int8", "float32"]
STT_MODELS = ["large-v3-turbo", "distil-large-v3", "medium", "small"]
HOTKEY_ERROR = "must be a shortcut like Ctrl+Alt+N (or empty to disable)"

_MODIFIER_ALIASES = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "meta": "meta",
    "super": "meta",
    "win": "meta",
}
_KEY_ALIASES = {
    "space": "Space",
    "enter": "Enter",
    "return": "Enter",
    "tab": "Tab",
    "escape": "Escape",
    "esc": "Escape",
    "backspace": "Backspace",
    "delete": "Delete",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "PageUp",
    "pagedown": "PageDown",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
}
_KEY_ALIASES.update({f"f{i}": f"F{i}" for i in range(1, 25)})

_LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,8}(?:[-_][A-Za-z0-9]{2,8})*$")
_SINK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")

_DEFAULT_INSTANCE_LABELS = {
    "markdown": "Markdown folder",
    "notecraft": "Notecraft",
    "anchor": "Anchor",
    "command": "Command",
    "webhook": "Webhook",
}


class ConfigError(Exception):
    """Raised when the config file cannot be read, parsed, or validated."""


def default_keep_dir() -> str:
    return WINDOWS_DEFAULT_KEEP_DIR if paths.is_windows() else DEFAULT_KEEP_DIR


def available_preview_modes() -> list[str]:
    """Preview modes supported on this platform (no kdialog on Windows)."""
    return list(WINDOWS_PREVIEW_MODES if paths.is_windows() else PREVIEW_MODES)


@dataclass
class AudioConfig:
    source: str = ""
    speech_threshold: int = 350
    silence_hold_ms: int = 1500
    max_seconds: int = 300
    keep_audio: bool = False
    startup_skip_s: float = 0.6
    keep_dir: str = field(default_factory=default_keep_dir)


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
class HotkeyConfig:
    toggle: str = DEFAULT_HOTKEY


@dataclass
class OutboxConfig:
    poll_seconds: float = 2.0
    backoff_s: list[float] = field(
        default_factory=lambda: list(DEFAULT_OUTBOX_BACKOFF_S)
    )


def _default_sinks() -> dict[str, dict]:
    from .sinks.anchor import DEFAULT_TAG, DEFAULT_TOKEN_FILE
    from .sinks.notecraft import (
        DEFAULT_NOTEBOOK,
        DEFAULT_PAGE_FORMAT,
        DEFAULT_SECTION,
    )

    return {
        "notecraft": {
            "type": "notecraft",
            "label": "Notecraft",
            "enabled": True,
            "notebook": DEFAULT_NOTEBOOK,
            "section": DEFAULT_SECTION,
            "notebooks": "",
            "page_format": DEFAULT_PAGE_FORMAT,
        },
        "anchor": {
            "type": "anchor",
            "label": "Anchor",
            "enabled": True,
            "base_url": DEFAULT_ANCHOR_URL,
            "token_file": DEFAULT_TOKEN_FILE,
            "tag": DEFAULT_TAG,
            "timeout_s": 10.0,
        },
        "markdown": {
            "type": "markdown",
            "label": "Markdown folder",
            "enabled": True,
            "dir": DEFAULT_MARKDOWN_DIR,
        },
    }


@dataclass
class Config:
    sink: str = DEFAULT_SINK_ID
    audio: AudioConfig = field(default_factory=AudioConfig)
    stt: STTConfig = field(default_factory=STTConfig)
    preview: PreviewConfig = field(default_factory=PreviewConfig)
    hotkey: HotkeyConfig = field(default_factory=HotkeyConfig)
    outbox: OutboxConfig = field(default_factory=OutboxConfig)
    sinks: dict[str, dict] = field(default_factory=_default_sinks)
    path: Path | None = None


def _canonical_key(token: str) -> str | None:
    low = token.lower()
    if low in _KEY_ALIASES:
        return _KEY_ALIASES[low]
    if len(token) == 1 and token.isprintable() and not token.isspace():
        return token.upper()
    return None


def parse_accelerator(
    value: object,
) -> tuple[tuple[str, ...], str] | None:
    """Parse ``Ctrl+Alt+N`` into canonical modifiers + key, or None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    parts = [part.strip() for part in text.split("+")]
    if len(parts) < 2 or any(not part for part in parts):
        return None
    modifiers: list[str] = []
    key: str | None = None
    for index, part in enumerate(parts):
        low = part.lower()
        if low in _MODIFIER_ALIASES:
            if key is not None:
                return None
            modifier = _MODIFIER_ALIASES[low]
            if modifier not in modifiers:
                modifiers.append(modifier)
            continue
        if key is not None or index != len(parts) - 1:
            return None
        key = _canonical_key(part)
        if key is None:
            return None
    if key is None or not modifiers:
        return None
    return tuple(modifiers), key


def validate_hotkey(value: object) -> str | None:
    """Return an error message for an invalid accelerator, or None if valid."""
    if not isinstance(value, str):
        return HOTKEY_ERROR
    text = value.strip()
    if text == "":
        return None
    if parse_accelerator(text) is None:
        return HOTKEY_ERROR
    return None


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


def _sink_type_specs() -> dict[str, dict]:
    from .sinks import sink_types

    return {spec["id"]: spec for spec in sink_types()}


def _default_instance_label(type_id: str, spec: dict) -> str:
    if type_id in _DEFAULT_INSTANCE_LABELS:
        return _DEFAULT_INSTANCE_LABELS[type_id]
    return str(spec.get("label") or type_id)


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


# ---------------------------------------------------------------------------
# instance normalization (shared by load, validate, config_to_dict)
# ---------------------------------------------------------------------------


def _normalize_field(
    field_spec: dict, value: object, path: str, *, strict: bool
) -> object:
    kind = field_spec.get("type", "text")
    required = bool(field_spec.get("required", False))
    if kind == "text":
        if not isinstance(value, str):
            if strict:
                _fail(path, "must be a string")
            value = "" if value is None else str(value)
        if required and not value.strip():
            _fail(path, "is required")
        if field_spec.get("key") == "base_url":
            value = value.strip().rstrip("/")
        return value
    if kind == "number":
        if isinstance(value, bool):
            _fail(path, "must be a number")
        if isinstance(value, (int, float)):
            number = float(value)
        else:
            try:
                number = float(str(value).strip())
            except (TypeError, ValueError):
                _fail(path, "must be a number")
        if not math.isfinite(number):
            _fail(path, "must be a finite number")
        if field_spec.get("key") == "timeout_s" and number <= 0:
            _fail(path, "must be > 0")
        return number
    if kind == "bool":
        if not isinstance(value, bool):
            _fail(path, "must be true or false")
        return value
    if kind == "choice":
        options = field_spec.get("options") or []
        values = [opt.get("value") for opt in options if isinstance(opt, dict)]
        if not isinstance(value, str):
            if strict:
                _fail(path, "must be a string")
            value = "" if value is None else str(value)
        if required and not value.strip() and "" not in values:
            _fail(path, "is required")
        if values and value not in values:
            _fail(
                path,
                "must be one of: " + ", ".join(repr(v) for v in values),
            )
        return value
    if strict:
        _fail(path, f"unknown field type {kind!r}")
    return value


def _normalize_instance(
    instance_id: str,
    block: dict,
    specs: dict[str, dict],
    *,
    strict: bool,
    require_meta: bool = False,
) -> dict:
    if not isinstance(block, dict):
        _fail(f"sinks.{instance_id}", "must be an object")
    if strict and not _SINK_ID_RE.match(instance_id):
        _fail(
            "sinks",
            f"invalid instance id {instance_id!r} "
            "(use lowercase letters, digits, '_' and '-')",
        )
    if strict and "type" not in block:
        _fail(f"sinks.{instance_id}.type", "is required")
    if "type" in block:
        type_id = _v_str(block["type"], f"sinks.{instance_id}.type").strip()
    elif instance_id in specs:
        type_id = instance_id
    else:
        _fail(
            f"sinks.{instance_id}.type",
            f"is required (unknown sink type {instance_id!r})",
        )
    spec = specs.get(type_id)
    if spec is None:
        _fail(
            f"sinks.{instance_id}.type",
            f"unknown sink type {type_id!r} "
            f"(available: {', '.join(sorted(specs)) or '(none)'})",
        )
    if require_meta and "label" not in block:
        _fail(f"sinks.{instance_id}.label", "is required")
    if require_meta and "enabled" not in block:
        _fail(f"sinks.{instance_id}.enabled", "is required")
    label_raw = block.get("label")
    if label_raw is None:
        label = _default_instance_label(type_id, spec)
    else:
        label = _v_str(label_raw, f"sinks.{instance_id}.label")
    enabled_raw = block.get("enabled", True)
    enabled = _v_bool(enabled_raw, f"sinks.{instance_id}.enabled")

    fields = spec.get("fields", [])
    field_keys = [field_spec["key"] for field_spec in fields]
    if strict:
        for key in block:
            if key in ("type", "label", "enabled"):
                continue
            if key not in field_keys:
                _fail(f"sinks.{instance_id}.{key}", "unknown field")
    out: dict = {"type": type_id, "label": label, "enabled": enabled}
    for field_spec in fields:
        key = field_spec["key"]
        if key in block:
            value = block[key]
        else:
            value = copy.deepcopy(field_spec.get("default"))
        out[key] = _normalize_field(
            field_spec, value, f"sinks.{instance_id}.{key}", strict=strict
        )
    return out


# ---------------------------------------------------------------------------
# loading (lenient; migrates old-format configs)
# ---------------------------------------------------------------------------


def load_config(path: Path | str | None = None) -> Config:
    """Load config from ``path`` (or the configured default location).

    Missing file -> defaults. Old-format sink blocks (no ``type`` / top-level
    ``enabled_sinks``) are migrated into instances. Parse/validation errors
    raise ConfigError.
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
    _apply_section(cfg.hotkey, raw.get("hotkey"), "hotkey")
    cfg.hotkey.toggle = cfg.hotkey.toggle.strip()
    hotkey_error = validate_hotkey(cfg.hotkey.toggle)
    if hotkey_error is not None:
        raise ConfigError(f"hotkey.toggle: {hotkey_error}")
    _apply_section(cfg.outbox, raw.get("outbox"), "outbox")
    if cfg.outbox.poll_seconds <= 0:
        raise ConfigError("[outbox] poll_seconds must be > 0")
    if not cfg.outbox.backoff_s or any(
        float(item) < 0 for item in cfg.outbox.backoff_s
    ):
        raise ConfigError(
            "[outbox] backoff_s must be a non-empty list of non-negative seconds"
        )

    specs = _sink_type_specs()
    old_enabled: list[str] | None = None
    if "enabled_sinks" in raw:
        raw_enabled = raw["enabled_sinks"]
        if not isinstance(raw_enabled, list):
            raise ConfigError("enabled_sinks: must be a list of sink names")
        old_enabled = []
        for item in raw_enabled:
            if not isinstance(item, str) or not item.strip():
                raise ConfigError(
                    "enabled_sinks: every entry must be a non-empty sink name"
                )
            name = item.strip()
            if name not in old_enabled:
                old_enabled.append(name)

    sinks_raw = raw.get("sinks")
    if sinks_raw is not None and not isinstance(sinks_raw, dict):
        raise ConfigError("[sinks] must be a table")
    if sinks_raw is None or not sinks_raw:
        instances = copy.deepcopy(_default_sinks())
    else:
        old_style = "enabled_sinks" in raw or any(
            isinstance(block, dict) and "type" not in block
            for block in sinks_raw.values()
        )
        instances = copy.deepcopy(_default_sinks()) if old_style else {}
        for raw_id, block in sinks_raw.items():
            iid = str(raw_id)
            if not isinstance(block, dict):
                raise ConfigError(f"[sinks.{iid}] must be a table")
            merged = dict(instances.get(iid, {}))
            if old_style and iid in instances:
                merged.update(block)
                merged["type"] = merged.get("type") or iid
                merged.setdefault(
                    "label",
                    _default_instance_label(
                        merged.get("type", iid), specs.get(merged.get("type", iid), {})
                    ),
                )
            else:
                merged = dict(block)
            instances[iid] = _normalize_instance(iid, merged, specs, strict=False)
        if old_style and old_enabled is not None:
            for iid, block in instances.items():
                block["enabled"] = iid in old_enabled
            if sink in instances:
                instances[sink]["enabled"] = True

    if not instances:
        raise ConfigError("sinks: must contain at least one sink instance")
    if sink not in instances:
        enabled_ids = [iid for iid, block in instances.items() if block.get("enabled")]
        sink = enabled_ids[0] if enabled_ids else next(iter(instances))
    if not instances[sink].get("enabled"):
        enabled_ids = [iid for iid, block in instances.items() if block.get("enabled")]
        if enabled_ids:
            sink = enabled_ids[0]
        else:
            instances[sink]["enabled"] = True
    cfg.sink = sink
    cfg.sinks = instances
    return cfg


# ---------------------------------------------------------------------------
# JSON / TOML serialization
# ---------------------------------------------------------------------------


def config_to_dict(cfg: Config) -> dict:
    """Effective config in the schema-v2 JSON shape."""
    specs = _sink_type_specs()
    sinks_out: dict[str, dict] = {}
    for iid, block in cfg.sinks.items():
        if not isinstance(block, dict):
            continue
        type_id = str(block.get("type") or iid)
        spec = specs.get(type_id)
        label = block.get("label")
        if label is None:
            label = (
                _default_instance_label(type_id, spec) if spec is not None else type_id
            )
        enabled = bool(block.get("enabled", True))
        out: dict = {"type": type_id, "label": str(label), "enabled": enabled}
        if spec is not None:
            for field_spec in spec.get("fields", []):
                key = field_spec["key"]
                value = block.get(key, copy.deepcopy(field_spec.get("default")))
                if field_spec.get("type") == "number":
                    try:
                        value = float(value)
                    except (TypeError, ValueError):
                        pass
                out[key] = value
        else:
            for key, value in block.items():
                if key not in ("type", "label", "enabled"):
                    out[key] = value
        sinks_out[str(iid)] = out
    return {
        "sink": cfg.sink,
        "audio": {
            "source": cfg.audio.source,
            "speech_threshold": cfg.audio.speech_threshold,
            "silence_hold_ms": cfg.audio.silence_hold_ms,
            "max_seconds": cfg.audio.max_seconds,
            "keep_audio": cfg.audio.keep_audio,
            "startup_skip_s": cfg.audio.startup_skip_s,
            "keep_dir": cfg.audio.keep_dir,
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
        "hotkey": {"toggle": cfg.hotkey.toggle},
        "outbox": {
            "poll_seconds": cfg.outbox.poll_seconds,
            "backoff_s": list(cfg.outbox.backoff_s),
        },
        "sinks": sinks_out,
    }


def config_to_toml(cfg: Config) -> str:
    return tomli_w.dumps(config_to_dict(cfg))


def save_config(cfg: Config, path: Path | str | None = None) -> Path:
    """Write the full schema-v2 config atomically to the resolved path."""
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

_TOP_LEVEL_KEYS = ("sink", "audio", "stt", "preview", "hotkey", "outbox", "sinks")


def validate_config_dict(raw: object, path: Path | None = None) -> Config:
    """Strictly validate a full schema-v2 config JSON object."""
    if not isinstance(raw, dict):
        raise ConfigError("config: must be an object")
    for key in raw:
        if key not in _TOP_LEVEL_KEYS:
            if key == "enabled_sinks":
                _fail(
                    "enabled_sinks",
                    "is not part of the schema; use per-sink 'enabled'",
                )
            _fail(str(key), "unknown config key")
    for key in _TOP_LEVEL_KEYS:
        if key not in raw:
            _fail(key, "is required")

    sink = _v_str(raw["sink"], "sink").strip()
    defaults = Config()

    audio_raw = _section(raw, "audio")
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
        keep_dir=_v_str(
            audio_raw.get("keep_dir", defaults.audio.keep_dir),
            "audio.keep_dir",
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
    allowed_modes = available_preview_modes()
    if mode not in allowed_modes:
        _fail("preview.mode", f"must be one of: {', '.join(allowed_modes)}")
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

    hotkey_raw = _section(raw, "hotkey")
    toggle_raw = hotkey_raw.get("toggle", defaults.hotkey.toggle)
    if not isinstance(toggle_raw, str):
        _fail("hotkey.toggle", HOTKEY_ERROR)
    toggle = toggle_raw.strip()
    hotkey_error = validate_hotkey(toggle)
    if hotkey_error is not None:
        _fail("hotkey.toggle", hotkey_error)
    hotkey = HotkeyConfig(toggle=toggle)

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

    sinks_raw = raw["sinks"]
    if not isinstance(sinks_raw, dict):
        _fail("sinks", "must be an object")
    if not sinks_raw:
        _fail("sinks", "must contain at least one sink instance")
    specs = _sink_type_specs()
    sinks: dict[str, dict] = {}
    for raw_id, block in sinks_raw.items():
        iid = str(raw_id)
        if not _SINK_ID_RE.match(iid):
            _fail(
                "sinks",
                f"invalid instance id {raw_id!r} "
                "(use lowercase letters, digits, '_' and '-')",
            )
        if not isinstance(block, dict):
            _fail(f"sinks.{iid}", "must be an object")
        sinks[iid] = _normalize_instance(
            iid, block, specs, strict=True, require_meta=True
        )

    enabled_ids = [iid for iid, block in sinks.items() if block["enabled"]]
    if not enabled_ids:
        _fail("sinks", "at least one sink must be enabled")
    if sink not in sinks:
        _fail("sink", f"unknown sink instance {sink!r}")
    if not sinks[sink]["enabled"]:
        _fail("sink", f"default sink {sink!r} is not enabled")

    return Config(
        sink=sink,
        audio=audio,
        stt=stt,
        preview=preview,
        hotkey=hotkey,
        outbox=outbox,
        sinks=sinks,
        path=path,
    )
