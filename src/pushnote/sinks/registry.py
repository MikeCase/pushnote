"""Sink type registry, specs, plugin loading, and instance factory."""

from __future__ import annotations

import copy
import importlib.util
import logging
import sys
import threading
from pathlib import Path
from typing import Callable, TypeVar

from .base import NoteSink, SinkError

log = logging.getLogger("pushnote.sinks.registry")

_SINKS: dict[str, type] = {}
_SPECS: dict[str, dict] = {}
_BUILTIN_ORDER = ["markdown", "notecraft", "anchor", "command", "webhook"]
_BUILTIN_SET = set(_BUILTIN_ORDER)

T = TypeVar("T", bound=type)

_plugins_lock = threading.Lock()
_loaded_plugin_files: set[str] = set()


def _default_label(name: str) -> str:
    return name.replace("_", " ").replace("-", " ").title()


def register(
    name: str,
    *,
    label: str | None = None,
    description: str | None = None,
    fields: list[dict] | None = None,
):
    """Register a sink class and its declarative type spec."""

    def deco(cls: T) -> T:
        _SINKS[name] = cls
        specs: list[dict] = []
        for raw in fields or []:
            spec = copy.deepcopy(dict(raw))
            spec.setdefault("type", "text")
            spec.setdefault("required", False)
            if spec["type"] == "choice":
                spec.setdefault("options", [])
                spec.setdefault("default", "")
            elif "default" not in spec:
                if spec["type"] == "bool":
                    spec["default"] = False
                elif spec["type"] == "number":
                    spec["default"] = 0
                else:
                    spec["default"] = ""
            specs.append(spec)
        _SPECS[name] = {
            "id": name,
            "label": label or _default_label(name),
            "description": description or "",
            "fields": specs,
        }
        return cls

    return deco


def _spec_copy(spec: dict) -> dict:
    out = copy.deepcopy(spec)
    return out


def sink_types() -> list[dict]:
    """All sink type specs in stable order: built-ins, then plugins A-Z."""
    load_plugins()
    ordered = [name for name in _BUILTIN_ORDER if name in _SPECS]
    ordered.extend(sorted(name for name in _SPECS if name not in _BUILTIN_SET))
    return [_spec_copy(_SPECS[name]) for name in ordered]


def sink_type_ids() -> list[str]:
    return [spec["id"] for spec in sink_types()]


def get_sink_spec(type_id: str) -> dict | None:
    load_plugins()
    spec = _SPECS.get(type_id)
    return _spec_copy(spec) if spec is not None else None


def plugin_type_ids() -> list[str]:
    load_plugins()
    return sorted(name for name in _SPECS if name not in _BUILTIN_SET)


def available_sinks() -> list[str]:
    """Registered sink *type* ids, sorted."""
    load_plugins()
    return sorted(_SINKS)


def load_plugins(force: bool = False) -> list[str]:
    """Import ``*.py`` plugin files from ``paths.plugins_dir()`` (idempotent)."""
    from .. import paths

    directory = paths.plugins_dir()
    loaded: list[str] = []
    if not directory.is_dir():
        return loaded
    try:
        files = sorted(
            p
            for p in directory.iterdir()
            if p.is_file() and p.suffix == ".py" and not p.name.startswith("_")
        )
    except OSError as exc:
        log.warning("could not scan plugins dir %s: %s", directory, exc)
        return loaded

    with _plugins_lock:
        for path in files:
            key = str(path.resolve())
            if not force and key in _loaded_plugin_files:
                continue
            module_name = (
                "_pushnote_plugin_"
                + "".join(ch if ch.isalnum() else "_" for ch in path.stem)
                + "_"
                + str(abs(hash(key)))
            )
            try:
                spec = importlib.util.spec_from_file_location(module_name, path)
                if spec is None or spec.loader is None:
                    raise ImportError(f"cannot load {path}")
                module = importlib.util.module_from_spec(spec)
                sys.modules[module_name] = module
                try:
                    spec.loader.exec_module(module)
                except Exception:
                    sys.modules.pop(module_name, None)
                    raise
                _loaded_plugin_files.add(key)
                loaded.append(path.stem)
                log.info("loaded sink plugin %s", path.name)
            except Exception as exc:  # noqa: BLE001
                log.warning("failed to load sink plugin %s: %s", path, exc)
    return loaded


def _coerce_field(field: dict, value, path: str):
    kind = field.get("type", "text")
    if kind == "number":
        if isinstance(value, bool):
            raise SinkError(f"{path}: must be a number", retryable=False)
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise SinkError(f"{path}: must be a number", retryable=False) from exc
    if kind == "bool":
        return bool(value)
    if kind == "choice":
        allowed = [opt.get("value") for opt in field.get("options", [])]
        value = "" if value is None else str(value)
        if allowed and value not in allowed:
            raise SinkError(
                f"{path}: must be one of: {', '.join(repr(a) for a in allowed)}",
                retryable=False,
            )
        return value
    return "" if value is None else str(value)


def create_sink(cfg, instance_id: str | None = None) -> NoteSink:
    """Instantiate sink instance ``instance_id`` (default ``cfg.sink``)."""
    load_plugins()
    iid = instance_id or cfg.sink
    block = cfg.sinks.get(iid)
    if not isinstance(block, dict):
        raise SinkError(
            f"unknown sink instance {iid!r}; configured: "
            f"{', '.join(sorted(cfg.sinks)) or '(none)'}",
            retryable=False,
        )
    type_id = block.get("type") or iid
    cls = _SINKS.get(str(type_id))
    spec = _SPECS.get(str(type_id))
    if cls is None or spec is None:
        raise SinkError(
            f"unknown sink type {type_id!r} for instance {iid!r}; "
            f"available types: {', '.join(available_sinks()) or '(none)'}",
            retryable=False,
        )
    kwargs: dict = {}
    for field in spec.get("fields", []):
        key = field["key"]
        if key in block:
            value = block[key]
        else:
            value = copy.deepcopy(field.get("default"))
        kwargs[key] = _coerce_field(field, value, f"sinks.{iid}.{key}")
    try:
        return cls(**kwargs)
    except SinkError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SinkError(
            f"could not create sink {iid!r} ({type_id}): {exc}",
            retryable=False,
        ) from exc


__all__ = [
    "_SINKS",
    "available_sinks",
    "create_sink",
    "get_sink_spec",
    "load_plugins",
    "plugin_type_ids",
    "register",
    "sink_type_ids",
    "sink_types",
]
