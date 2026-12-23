"""Pushnote CLI: daemon, toggle, status, cancel, last, sinks, doctor."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
from pathlib import Path

from . import __version__, ipc, paths
from .config import ConfigError, load_config
from .daemon import Daemon
from .log import setup_logging
from .procutil import no_window_kwargs


def _print_ipc_error(cmd: str, exc: Exception) -> None:
    print(f"pushnote: {exc}", file=sys.stderr)
    if cmd == "toggle":
        print(
            "pushnote: start the daemon first: `pushnote daemon` "
            "(or `systemctl --user start pushnote`)",
            file=sys.stderr,
        )


def _where(last: dict | None) -> str:
    if not last:
        return ""
    where = last.get("where") or {}
    return str(
        where.get("path")
        or where.get("url")
        or where.get("id")
        or last.get("sink")
        or ""
    )


def cmd_toggle(args: argparse.Namespace) -> int:
    try:
        resp = ipc.request("toggle", timeout=1.0)
    except ipc.IpcError as exc:
        _print_ipc_error("toggle", exc)
        return 1
    if not resp.get("ok"):
        print(f"pushnote: {resp.get('error', 'request failed')}", file=sys.stderr)
        return 1
    action = resp.get("action", "")
    state = resp.get("state", "")
    if action == "ignored":
        print(f"pushnote: ignored (debounced), state={state}")
    elif action == "start":
        print("pushnote: recording — press the hotkey again to stop")
    elif action == "stop":
        print("pushnote: transcribing…")
    elif action == "cancel":
        print("pushnote: cancelled in-flight note")
    else:
        print(f"pushnote: {action or 'ok'} (state={state})")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    try:
        resp = ipc.request("status", timeout=2.0)
    except ipc.IpcError as exc:
        _print_ipc_error("status", exc)
        return 1
    print(f"state: {resp.get('state', 'unknown')}")
    last = resp.get("last")
    if last:
        print(f"last: {last.get('created_at', '')} {last.get('text', '')!r}")
        print(f"  where: {_where(last)}")
    else:
        print("last: (none)")
    outbox = resp.get("outbox") or {}
    print(
        f"outbox: {outbox.get('pending', 0)} pending, {outbox.get('failed', 0)} failed"
    )
    return 0


def cmd_retry(args: argparse.Namespace) -> int:
    fields = {}
    if getattr(args, "id", None) is not None:
        fields["id"] = args.id
    try:
        resp = ipc.request("retry", timeout=2.0, **fields)
    except ipc.IpcError as exc:
        _print_ipc_error("retry", exc)
        return 1
    if not resp.get("ok"):
        print(f"pushnote: {resp.get('error', 'request failed')}", file=sys.stderr)
        return 1
    print(f"pushnote: requeued {resp.get('requeued', 0)} note(s)")
    outbox = resp.get("outbox") or {}
    print(
        f"outbox: {outbox.get('pending', 0)} pending, {outbox.get('failed', 0)} failed"
    )
    return 0


def cmd_cancel(args: argparse.Namespace) -> int:
    try:
        resp = ipc.request("cancel", timeout=1.0)
    except ipc.IpcError as exc:
        _print_ipc_error("cancel", exc)
        return 1
    if not resp.get("ok"):
        print(f"pushnote: {resp.get('error', 'request failed')}", file=sys.stderr)
        return 1
    if resp.get("cancelled"):
        print("pushnote: cancelled")
    else:
        print("pushnote: nothing to cancel")
    return 0


def cmd_last(args: argparse.Namespace) -> int:
    try:
        resp = ipc.request("last", timeout=2.0)
    except ipc.IpcError as exc:
        _print_ipc_error("last", exc)
        return 1
    note = resp.get("note")
    if not note:
        print("pushnote: no notes saved yet")
        return 0
    print(f"{note.get('created_at', '')} — {note.get('text', '')}")
    where = _where(note)
    if where:
        print(f"  {note.get('sink', '')}: {where}")
    ctx = note.get("context") or {}
    chips = [f"{k}={ctx[k]}" for k in ("repo", "branch", "file", "app") if ctx.get(k)]
    if chips:
        print("  context: " + " · ".join(chips))
    audio_path = note.get("audio_path")
    if audio_path:
        print(f"  audio: {audio_path}")
    return 0


def cmd_sinks(args: argparse.Namespace) -> int:
    try:
        resp = ipc.request("sinks", timeout=1.0)
    except ipc.IpcError as exc:
        _print_ipc_error("sinks", exc)
        return 1
    print(f"default: {resp.get('configured', '')}")
    instances = resp.get("instances")
    if instances:
        for inst in instances:
            flags = []
            flags.append("enabled" if inst.get("enabled") else "disabled")
            if inst.get("default"):
                flags.append("default")
            print(
                f"  {inst.get('id', '')}  type={inst.get('type', '')}  "
                f"label={inst.get('label', '')!r}  [{', '.join(flags)}]"
            )
    print("available types: " + ", ".join(resp.get("available", [])))
    return 0


def cmd_config_get(args: argparse.Namespace) -> int:
    try:
        resp = ipc.request("config.get", timeout=3.0)
    except ipc.IpcError as exc:
        _print_ipc_error("config", exc)
        return 1
    if not resp.get("ok"):
        print(f"pushnote: {resp.get('error', 'request failed')}", file=sys.stderr)
        return 1
    print(json.dumps(resp, indent=2, ensure_ascii=False))
    return 0


def cmd_config_set(args: argparse.Namespace) -> int:
    try:
        if not args.file or args.file == "-":
            text = sys.stdin.read()
        else:
            text = Path(args.file).expanduser().read_text(encoding="utf-8")
        payload = json.loads(text)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"pushnote: invalid config JSON: {exc}", file=sys.stderr)
        return 1
    try:
        resp = ipc.request("config.set", timeout=10.0, config=payload)
    except ipc.IpcError as exc:
        _print_ipc_error("config", exc)
        return 1
    if not resp.get("ok"):
        print(f"pushnote: {resp.get('error', 'request failed')}", file=sys.stderr)
        return 1
    print(json.dumps(resp, indent=2, ensure_ascii=False))
    return 0


def cmd_daemon(args: argparse.Namespace) -> int:
    try:
        cfg = load_config()
    except ConfigError as exc:
        print(f"pushnote: {exc}", file=sys.stderr)
        return 1

    setup_logging(paths.state_dir(), args.log_level)
    log = logging.getLogger("pushnote.daemon")

    runtime_base = paths.runtime_base()
    kwargs: dict = {}
    if args.stub:
        from .stub import StubAudio, StubNotifier, StubSTT

        kwargs["audio"] = StubAudio(runtime_base / "pushnote")
        kwargs["stt"] = StubSTT()
        kwargs["notifier"] = StubNotifier(log.getChild("stub"))

    try:
        daemon = Daemon(cfg, auto_update_check=True, **kwargs)
    except Exception as exc:  # noqa: BLE001
        log.exception("failed to initialise daemon: %s", exc)
        print(f"pushnote: failed to start daemon: {exc}", file=sys.stderr)
        return 1

    previous = signal.getsignal(signal.SIGTERM)

    def _handle_term(signum, frame):  # noqa: ARG001
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _handle_term)
    log.info(
        "daemon starting pid=%d endpoint=%s config=%s sink=%s",
        os.getpid(),
        daemon.endpoint,
        cfg.path,
        cfg.sink,
    )
    try:
        daemon.serve_forever()
    except KeyboardInterrupt:
        log.info("daemon stopping")
    except OSError as exc:
        log.error("daemon failed: %s", exc)
        print(f"pushnote: {exc}", file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous)
        daemon.stop()
    return 0


def _which(name: str) -> str:
    return shutil.which(name) or "MISSING"


def _tool_version(path: str) -> str:
    try:
        cp = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1.0,
            check=False,
            **no_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if cp.returncode != 0:
        return ""
    lines = (cp.stdout or cp.stderr).strip().splitlines()
    return lines[0].strip() if lines else ""


def _tcp_reachable(url: str, timeout: float = 1.0) -> bool:
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
        host = parts.hostname
        if not host:
            return False
        port = parts.port or (443 if parts.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def _default_source() -> str:
    if shutil.which("pactl"):
        try:
            cp = subprocess.run(
                ["pactl", "get-default-source"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=1.0,
                check=False,
                **no_window_kwargs(),
            )
            if cp.returncode == 0 and cp.stdout.strip():
                return cp.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    if shutil.which("wpctl"):
        try:
            cp = subprocess.run(
                ["wpctl", "status"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=1.0,
                check=False,
                **no_window_kwargs(),
            )
            if cp.returncode == 0:
                in_sources = False
                for line in cp.stdout.splitlines():
                    if line.strip().startswith("Sources:"):
                        in_sources = True
                        continue
                    if in_sources:
                        if line.strip().startswith(("Sinks:", "Filters:", "Streams:")):
                            break
                        if "*" in line:
                            return line.strip().lstrip(" *").replace("*", "").strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return "unknown"


def _cuda_device_count() -> str:
    try:
        import ctranslate2

        return str(ctranslate2.get_cuda_device_count())
    except Exception as exc:  # noqa: BLE001
        return f"error ({exc})"


def _model_cache_info(model: str) -> tuple[str | None, Path | None]:
    repo_id: str | None = None
    try:
        from faster_whisper.utils import _MODELS  # type: ignore[attr-defined]

        repo_id = _MODELS.get(model)
    except Exception:  # noqa: BLE001
        repo_id = None
    if not repo_id and "/" in model:
        repo_id = model
    if not repo_id:
        return None, None
    if os.environ.get("HF_HUB_CACHE"):
        hub = Path(os.environ["HF_HUB_CACHE"]).expanduser()
    else:
        hf_home = Path(
            os.environ.get("HF_HOME") or (Path.home() / ".cache" / "huggingface")
        ).expanduser()
        hub = hf_home / "hub"
    cache = hub / ("models--" + repo_id.replace("/", "--"))
    return repo_id, cache


def _package_version(name: str) -> str:
    try:
        from importlib import metadata

        return metadata.version(name)
    except Exception:  # noqa: BLE001
        return ""


def cmd_doctor(args: argparse.Namespace) -> int:
    windows = paths.is_windows()
    print(f"pushnote {__version__}")
    cfg_path = paths.config_path()
    cfg = None
    status = "found" if cfg_path.is_file() else "not found (using defaults)"
    print(f"config: {cfg_path} [{status}]")
    try:
        cfg = load_config(cfg_path)
        enabled_ids = [
            iid
            for iid, block in cfg.sinks.items()
            if isinstance(block, dict) and block.get("enabled", True)
        ]
        source_label = "(default input)" if windows else "(PipeWire default)"
        print(
            f"  sink={cfg.sink} enabled={','.join(enabled_ids)} "
            f"source={cfg.audio.source or source_label} "
            f"stt.model={cfg.stt.model} stt.device={cfg.stt.device} "
            f"preview.mode={cfg.preview.mode} preview.timeout_s={cfg.preview.timeout_s:g}"
        )
    except ConfigError as exc:
        print(f"  error: {exc}")

    from .notifier import resolve_overlay_bin
    from .config import DEFAULT_HOTKEY

    overlay_bin = resolve_overlay_bin(cfg.preview.overlay_bin if cfg else "")
    fallback_label = "save-as-is fallback" if windows else "kdialog/save-as-is fallback"
    print(
        f"overlay: {overlay_bin or 'MISSING'}"
        + (f" [found]" if overlay_bin else f" [not found — {fallback_label}]")
    )

    hotkey_value = cfg.hotkey.toggle if cfg is not None else DEFAULT_HOTKEY
    print(f"hotkey: {hotkey_value or '(disabled)'}")

    if windows:
        print(f"git: {_which('git')}")
        sounddevice_version = _package_version("sounddevice")
        print(
            "sounddevice: "
            + (sounddevice_version or "MISSING (audio capture unavailable)")
        )
        from .probe import list_audio_sources

        sources = list_audio_sources(cfg.audio.source if cfg else "")
        if sources:
            print(
                "audio inputs: "
                + ", ".join(f"{item.get('id')}={item.get('label')}" for item in sources)
            )
        else:
            print("audio inputs: none found")
    else:
        for tool in ("pw-record", "kdialog", "notify-send", "gdbus", "xprop", "git"):
            print(f"{tool}: {_which(tool)}")

    from .sinks.notecraft import resolve_notecraft_cli

    notecraft = resolve_notecraft_cli()
    if notecraft:
        version = _tool_version(notecraft)
        print(f"notecraft-cli: {notecraft}" + (f" [{version}]" if version else ""))
    else:
        print("notecraft-cli: MISSING [sinks.notecraft unavailable]")

    from .sinks import load_plugins, plugin_type_ids, sink_type_ids

    load_plugins()
    plugin_ids = plugin_type_ids()
    plugin_dir = paths.plugins_dir()
    plugin_files = 0
    try:
        if plugin_dir.is_dir():
            plugin_files = len(
                [
                    p
                    for p in plugin_dir.iterdir()
                    if p.is_file() and p.suffix == ".py" and not p.name.startswith("_")
                ]
            )
    except OSError:
        plugin_files = 0
    print("sink types: " + ", ".join(sink_type_ids()))
    print(
        f"plugins: {plugin_dir} "
        f"[{len(plugin_ids)} loaded type(s), {plugin_files} file(s)]"
    )

    from .sinks.anchor import DEFAULT_BASE_URL, DEFAULT_TOKEN_FILE

    anchor_block = (cfg.sinks.get("anchor", {}) if cfg else {}) or {}
    anchor_base = str(
        anchor_block.get("base_url", DEFAULT_BASE_URL) or DEFAULT_BASE_URL
    ).rstrip("/")
    anchor_token_file = paths.expand_path(
        str(anchor_block.get("token_file", DEFAULT_TOKEN_FILE) or DEFAULT_TOKEN_FILE)
    )
    if anchor_token_file.is_file():
        try:
            token_len = len(anchor_token_file.read_text(encoding="utf-8").strip())
            token_state = f"present, {token_len} chars"
        except OSError as exc:
            token_state = f"unreadable ({exc.strerror or exc})"
    else:
        token_state = "MISSING"
    reachable = "reachable" if _tcp_reachable(anchor_base) else "unreachable"
    print(
        f"anchor: {anchor_base} [{reachable}] "
        f"token_file={anchor_token_file} [{token_state}]"
    )

    if windows:
        from .probe import default_input_name

        print(f"default input: {default_input_name() or 'unknown'}")
    else:
        print(f"default source: {_default_source()}")
    print(f"cuda devices (ctranslate2): {_cuda_device_count()}")

    model = cfg.stt.model if cfg else "large-v3-turbo"
    repo_id, cache = _model_cache_info(model)
    if repo_id and cache:
        state = "found" if cache.exists() else "missing"
        print(f"model cache ({repo_id}): {cache} [{state}]")
    else:
        print(f"model cache: unknown for model {model!r}")

    from .models import hf_hub_cache_dir, is_model_cached, suggested_models

    model_status = ", ".join(
        f"{name} [{'cached' if is_model_cached(name) else 'missing'}]"
        for name in suggested_models(model)
    )
    print(f"models: {model_status}")
    try:
        print(f"model cache dir: {hf_hub_cache_dir()}")
    except Exception:  # noqa: BLE001
        pass
    if cfg is not None:
        keep_dir = paths.expand_path(cfg.audio.keep_dir)
        print(
            f"audio keep_dir: {keep_dir} "
            f"[keep_audio={str(cfg.audio.keep_audio).lower()}]"
        )

    endpoint = ipc.describe_endpoint()
    try:
        resp = ipc.request("status", timeout=0.3)
        print(f"daemon: running at {endpoint} (state={resp.get('state', '?')})")
    except ipc.IpcError:
        print(f"daemon: not running ({endpoint})")

    if windows:
        print("Windows hotkey:")
        print(
            "  Set the shortcut in the Pushnote tray app "
            "(or any shortcut running `pushnote toggle`)."
        )
    else:
        print("KDE shortcut setup:")
        print("  System Settings → Shortcuts → Custom → New → Command")
        print("  Command: pushnote toggle")
        print("  Trigger: Meta+Alt+N (suggested)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pushnote", description="Push-to-talk scratchpad"
    )
    parser.add_argument(
        "--version", action="version", version=f"pushnote {__version__}"
    )
    sub = parser.add_subparsers(dest="cmd")

    p = sub.add_parser("daemon", help="run the pushnote daemon in the foreground")
    p.add_argument("--log-level", default="INFO", help="log level (default: INFO)")
    p.add_argument("--stub", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(handler=cmd_daemon)

    p = sub.add_parser("toggle", help="hotkey command: start/stop/cancel")
    p.set_defaults(handler=cmd_toggle)

    p = sub.add_parser("status", help="show daemon state and last note summary")
    p.set_defaults(handler=cmd_status)

    p = sub.add_parser("cancel", help="cancel the in-flight note")
    p.set_defaults(handler=cmd_cancel)

    p = sub.add_parser("retry", help="retry queued or failed outbox notes")
    p.add_argument("--id", type=int, default=None, help="retry one outbox entry")
    p.set_defaults(handler=cmd_retry)

    p = sub.add_parser("last", help="show the last saved note")
    p.set_defaults(handler=cmd_last)

    p = sub.add_parser("sinks", help="show configured and available sinks")
    p.set_defaults(handler=cmd_sinks)

    p = sub.add_parser("config", help="read or update configuration")
    cfg_sub = p.add_subparsers(dest="config_cmd")
    p_cfg_get = cfg_sub.add_parser(
        "get", help="print effective config and metadata as JSON"
    )
    p_cfg_get.set_defaults(handler=cmd_config_get)
    p_cfg_set = cfg_sub.add_parser(
        "set",
        help="validate, save and apply a full config JSON from a file or stdin",
    )
    p_cfg_set.add_argument(
        "--file",
        "-f",
        default="-",
        help="config JSON file, or - for stdin (default)",
    )
    p_cfg_set.set_defaults(handler=cmd_config_set)

    p = sub.add_parser("doctor", help="check dependencies and configuration")
    p.set_defaults(handler=cmd_doctor)

    return parser


def _configure_stdio() -> None:
    """Use UTF-8 on Windows pipes/consoles so unicode output never crashes."""
    if not paths.is_windows():
        return
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 0
    return handler(args)


if __name__ == "__main__":
    sys.exit(main())
