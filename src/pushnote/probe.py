"""Best-effort environment probes for the settings UI (never crash)."""

from __future__ import annotations

import json
import logging
import subprocess

from . import paths

log = logging.getLogger("pushnote.probe")


def _sounddevice_module():
    """Import sounddevice lazily (tests monkeypatch this hook)."""
    import sounddevice  # noqa: PLC0415

    return sounddevice


def _dev_field(dev, key: str, default=None):
    if hasattr(dev, "get"):
        try:
            return dev.get(key, default)
        except Exception:  # noqa: BLE001
            pass
    return getattr(dev, key, default)


def parse_sounddevice_devices(devices, configured: str = "") -> list[dict[str, str]]:
    """Build ``{id, label}`` input list from ``sounddevice.query_devices()``.

    Ids are the sounddevice device indices as strings, which the capture
    backend accepts directly as ``audio.source`` (as does a name substring).
    """
    sources: list[dict[str, str]] = []
    try:
        items = list(devices or [])
    except TypeError:
        return _with_configured([], configured)
    for index, dev in enumerate(items):
        try:
            channels = int(_dev_field(dev, "max_input_channels", 0) or 0)
        except (TypeError, ValueError):
            continue
        if channels <= 0:
            continue
        name = str(_dev_field(dev, "name", "") or "").strip()
        sources.append({"id": str(index), "label": name or f"Input {index}"})
    return _with_configured(sources, configured)


def _list_windows_sources(configured: str) -> list[dict[str, str]]:
    try:
        sd = _sounddevice_module()
        return parse_sounddevice_devices(sd.query_devices(), configured)
    except Exception as exc:  # noqa: BLE001
        log.debug("sounddevice probe failed: %s", exc)
        return _with_configured([], configured)


def default_input_name() -> str:
    """Best-effort name of the default input device on Windows."""
    try:
        sd = _sounddevice_module()
        info = sd.query_devices(kind="input")
        return str(_dev_field(info, "name", "") or "").strip()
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
            timeout=timeout,
            check=False,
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
            timeout=timeout,
            check=False,
        )
        if cp.returncode == 0 and cp.stdout.strip():
            return parse_pactl_text(cp.stdout, configured)
    except Exception as exc:  # noqa: BLE001
        log.debug("pactl text probe failed: %s", exc)

    return _with_configured([], configured)
