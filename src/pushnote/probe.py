"""Best-effort environment probes for the settings UI (never crash)."""

from __future__ import annotations

import json
import logging
import subprocess

from . import paths
from .audio import (
    clean_device_name,
    input_devices,
    normalize_device_name,
    query_default_input_name,
    query_hostapis,
    refresh_devices,
    resolve_input_device,
)
from .procutil import no_window_kwargs

log = logging.getLogger("pushnote.probe")


def _sounddevice_module():
    """Import sounddevice lazily (tests monkeypatch this hook)."""
    import sounddevice  # noqa: PLC0415

    return sounddevice


def parse_sounddevice_devices(
    devices, configured: str = "", hostapis=None
) -> list[dict[str, str]]:
    """Build ``{id, label}`` input list from ``sounddevice.query_devices()``.

    On Windows this prefers the WASAPI hostapi: one clean entry per physical
    input device, deduped by name (MME/DirectSound/WDM-KS expose the same mics
    with truncated names and silent 16 kHz capture). Falls back to all input
    devices when no WASAPI hostapi is present. Ids are sounddevice device
    indices (usable directly as ``audio.source``).
    """
    infos = input_devices(devices, hostapis)
    if not infos:
        return _with_configured([], configured)
    wasapi = [dev for dev in infos if dev.is_wasapi]
    pool = wasapi or infos
    sources: list[dict[str, str]] = []
    seen: set[str] = set()
    for dev in pool:
        label = dev.label.strip() or f"Input {dev.index}"
        key = normalize_device_name(label)
        if key in seen:
            continue
        seen.add(key)
        sources.append({"id": str(dev.index), "label": label})
    return _with_configured_windows(devices, sources, configured, hostapis)


def _with_configured_windows(
    devices, sources: list[dict[str, str]], configured: str, hostapis
) -> list[dict[str, str]]:
    raw = (configured or "").strip()
    if not raw:
        return sources
    if any(item.get("id") == raw for item in sources):
        return sources
    if not raw.isdigit():
        raw_norm = normalize_device_name(raw)
        if any(
            normalize_device_name(item.get("label", "")) == raw_norm for item in sources
        ):
            return sources
    chosen, _error = resolve_input_device(devices, raw, hostapis=hostapis)
    if chosen is not None:
        label = chosen.label
        if any(
            normalize_device_name(item.get("label", "")) == normalize_device_name(label)
            for item in sources
        ):
            label = f"{label} (#{raw})"
        return sources + [{"id": raw, "label": label}]
    # Unknown/custom source string: keep it visible so settings can show it.
    return sources + [{"id": raw, "label": raw}]


def _list_windows_sources(configured: str) -> list[dict[str, str]]:
    try:
        sd = _sounddevice_module()
        # Re-enumerate so hot-plugged mics show up (no-op during a recording);
        # PortAudio otherwise keeps the device list from process startup.
        refresh_devices(sd)
        devices = list(sd.query_devices())
        hostapis = query_hostapis(sd)
        return parse_sounddevice_devices(devices, configured, hostapis)
    except Exception as exc:  # noqa: BLE001
        log.debug("sounddevice probe failed: %s", exc)
        return _with_configured([], configured)


def default_input_name() -> str:
    """Resolved name of the default input device (WASAPI on Windows)."""
    try:
        sd = _sounddevice_module()
        refresh_devices(sd)
        devices = list(sd.query_devices())
        hostapis = query_hostapis(sd)
        default_name = query_default_input_name(sd)
        chosen, _error = resolve_input_device(
            devices, "", hostapis=hostapis, default_name=default_name
        )
        if chosen is not None:
            return chosen.label
        return clean_device_name(default_name) if devices else ""
    except Exception as exc:  # noqa: BLE001
        log.debug("default input probe failed: %s", exc)
        return ""


def parse_pactl_json(payload: str, configured: str = "") -> list[dict[str, str]]:
    """Parse ``pactl -f json list sources`` into non-monitor ``{id, label}``."""
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return _with_configured([], configured)
    sources: list[dict[str, str]] = []
    if not isinstance(data, list):
        return _with_configured(sources, configured)
    for item in data:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        monitor_source = item.get("monitor_source")
        if isinstance(monitor_source, str) and monitor_source.strip() not in (
            "",
            "n/a",
        ):
            continue
        props = item.get("properties")
        if isinstance(props, dict) and props.get("device.class") == "monitor":
            continue
        description = item.get("description")
        label = (
            description.strip()
            if isinstance(description, str) and description.strip()
            else name
        )
        sources.append({"id": name, "label": label})
    return _with_configured(sources, configured)


def parse_pactl_text(payload: str, configured: str = "") -> list[dict[str, str]]:
    """Fallback parser for the human-readable ``pactl list sources`` output."""
    sources: list[dict[str, str]] = []
    current: dict[str, str] | None = None

    def flush() -> None:
        nonlocal current
        if current is not None and current.get("name"):
            monitor = current.get("monitor", "")
            if monitor.strip() in ("", "n/a"):
                name = current["name"]
                sources.append(
                    {
                        "id": name,
                        "label": current.get("description") or name,
                    }
                )
        current = None

    for line in (payload or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("Source #"):
            flush()
            current = {}
            continue
        if current is None:
            continue
        if stripped.startswith("Name:"):
            current["name"] = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Description:"):
            current["description"] = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Monitor of Sink:"):
            current["monitor"] = stripped.split(":", 1)[1].strip()
    flush()
    return _with_configured(sources, configured)


def _with_configured(
    sources: list[dict[str, str]], configured: str
) -> list[dict[str, str]]:
    configured = (configured or "").strip()
    if configured and not any(item.get("id") == configured for item in sources):
        sources.append({"id": configured, "label": configured})
    return sources


def list_audio_sources(
    configured: str = "", timeout: float = 1.5
) -> list[dict[str, str]]:
    """List input sources with best-effort labels; never raises."""
    if paths.is_windows():
        return _list_windows_sources(configured)
    try:
        cp = subprocess.run(
            ["pactl", "-f", "json", "list", "sources"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            **no_window_kwargs(),
        )
        if cp.returncode == 0 and cp.stdout.strip():
            parsed = parse_pactl_json(cp.stdout, configured)
            if parsed:
                return parsed
    except Exception as exc:  # noqa: BLE001
        log.debug("pactl json probe failed: %s", exc)

    try:
        cp = subprocess.run(
            ["pactl", "list", "sources"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            **no_window_kwargs(),
        )
        if cp.returncode == 0 and cp.stdout.strip():
            return parse_pactl_text(cp.stdout, configured)
    except Exception as exc:  # noqa: BLE001
        log.debug("pactl text probe failed: %s", exc)

    return _with_configured([], configured)
