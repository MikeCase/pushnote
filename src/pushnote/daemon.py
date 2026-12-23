"""Pushnote daemon: state machine, capture/STT worker, unix socket IPC."""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import shutil
import socket
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import __version__, ipc, paths, updater
from .audio import AudioRecorder
from .config import (
    STT_COMPUTE_TYPES,
    STT_DEVICES,
    STT_MODELS,
    Config,
    ConfigError,
    available_preview_modes,
    config_to_dict,
    load_config,
    save_config,
    validate_config_dict,
)
from .bridge import BrowserBridge
from .context import (
    DEFAULT_PROVIDERS,
    Context,
    browser_url_provider,
    default_context,
    take_snapshot,
)
from .ipc import IpcError
from .note import Note
from .formatter import context_chips
from . import models as models_mod
from .notifier import Notifier, destination_label, preview_title
from .outbox import Outbox, deserialize_note
from .probe import list_audio_sources
from .router import Router
from .sinks import SinkError, available_sinks, load_plugins, sink_types
from .state import InvalidTransition, State, StateMachine, ToggleAction
from .stt import SttEngine, build_initial_prompt


class Daemon:
    def __init__(
        self,
        cfg: Config,
        *,
        audio=None,
        stt=None,
        sink=None,
        notifier=None,
        snapshotter=None,
        socket_file: Path | str | None = None,
        ipc_port: int | None = None,
        runtime_dir: Path | str | None = None,
        state_dir: Path | str | None = None,
        logger: logging.Logger | None = None,
        debounce_s: float = 0.3,
        outbox: Outbox | None = None,
        router: Router | None = None,
        stt_factory=None,
        notifier_factory=None,
        model_cache_dir: Path | str | None = None,
        model_downloader=None,
        bridge=None,
        update_checker=None,
        update_installer=None,
        auto_update_check: bool = False,
    ):
        self.cfg = cfg
        self.log = logger or logging.getLogger("pushnote.daemon")
        self._update_checker = update_checker
        self._update_installer = update_installer
        self._auto_update_check = bool(auto_update_check)
        self._update: dict | None = None
        self._update_lock = threading.Lock()
        self._update_stop = threading.Event()
        self._update_wake = threading.Event()
        self._update_thread: threading.Thread | None = None
        try:
            load_plugins()
        except Exception as exc:  # noqa: BLE001
            self.log.warning("sink plugin loading failed: %s", exc)
        self._stt_factory = stt_factory
        self._notifier_factory = notifier_factory
        self._config_lock = threading.Lock()
        self._model_cache_dir = model_cache_dir
        self._model_downloader = model_downloader
        self._model_job: dict | None = None
        self._model_job_lock = threading.Lock()

        self.runtime_base = (
            Path(runtime_dir) if runtime_dir is not None else paths.runtime_base()
        )
        self.recording_dir = self.runtime_base / "pushnote"
        self.socket_path = (
            Path(socket_file)
            if socket_file is not None
            else self.runtime_base / "pushnote.sock"
        )
        self.ipc_port = int(ipc_port) if ipc_port is not None else paths.ipc_port()
        self.state_dir = Path(state_dir) if state_dir is not None else paths.state_dir()

        self.machine = StateMachine(debounce_s=debounce_s)
        self._lock = threading.RLock()
        self._attempt = 0
        self._stop_event: threading.Event | None = None
        self._cancel_event: threading.Event | None = None
        self._server: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()
        self._warmed = False
        self._outbox_stop = threading.Event()
        self._outbox_wake = threading.Event()
        self._outbox_thread: threading.Thread | None = None

        self.audio = (
            audio if audio is not None else AudioRecorder(cfg.audio, self.recording_dir)
        )
        self.stt = stt if stt is not None else SttEngine(cfg.stt)
        if router is None:
            injected = {cfg.sink: sink} if sink is not None else None
            router = Router(cfg, sinks=injected)
        self.router = router
        if outbox is None:
            outbox = Outbox(
                self.state_dir / "outbox.db",
                backoff_s=cfg.outbox.backoff_s,
            )
        self.outbox = outbox
        self.outbox_poll_s = float(cfg.outbox.poll_seconds)
        self.notifier = notifier if notifier is not None else Notifier(cfg.preview)
        self.bridge = bridge if bridge is not None else BrowserBridge()
        if snapshotter is not None:
            self.snapshotter = snapshotter
        else:
            bridge_ref = self.bridge
            providers = tuple(DEFAULT_PROVIDERS) + (browser_url_provider(bridge_ref),)
            self.snapshotter = lambda: take_snapshot(providers=providers)
        self._last = self._load_last()

    # ------------------------------------------------------------------
    # persistence
    # ------------------------------------------------------------------

    def _last_path(self) -> Path:
        return self.state_dir / "last.json"

    def _enabled_instances(self) -> list[tuple[str, dict]]:
        return [
            (str(iid), block)
            for iid, block in self.cfg.sinks.items()
            if isinstance(block, dict) and block.get("enabled", True)
        ]

    def _instance_label(self, iid: str, block: dict) -> str:
        label = block.get("label")
        if isinstance(label, str) and label.strip():
            return label
        return destination_label(str(block.get("type") or iid))

    def _available_destinations(self) -> list[tuple[str, str]]:
        """Picker options: enabled instances, default first then config order."""
        enabled = self._enabled_instances()
        ordered: list[tuple[str, dict]] = []
        if any(iid == self.cfg.sink for iid, _ in enabled):
            ordered.append((self.cfg.sink, self.cfg.sinks[self.cfg.sink]))
        ordered.extend((iid, block) for iid, block in enabled if iid != self.cfg.sink)
        return [(iid, self._instance_label(iid, block)) for iid, block in ordered]

    def _all_sink_options(self) -> list[dict[str, str]]:
        return [
            {"id": str(iid), "label": self._instance_label(str(iid), block)}
            for iid, block in self.cfg.sinks.items()
            if isinstance(block, dict)
        ]

    def _sink_instances_payload(self) -> list[dict]:
        return [
            {
                "id": str(iid),
                "type": str(block.get("type") or iid),
                "label": self._instance_label(str(iid), block),
                "enabled": bool(block.get("enabled", True)),
                "default": str(iid) == self.cfg.sink,
            }
            for iid, block in self.cfg.sinks.items()
            if isinstance(block, dict)
        ]

    def _config_path(self) -> Path:
        if self.cfg.path:
            return Path(self.cfg.path).expanduser()
        return paths.config_path()

    def _load_last(self) -> dict | None:
        try:
            raw = json.loads(self._last_path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return raw if isinstance(raw, dict) else None

    def _last_payload(self, note: Note, receipt, sink: str | None = None) -> dict:
        return {
            "id": note.id,
            "created_at": note.created_at.isoformat(timespec="seconds"),
            "text": note.text,
            "sink": sink or self.cfg.sink,
            "where": {
                "id": receipt.id,
                "path": receipt.path,
                "url": receipt.url,
            },
            "context": dataclasses.asdict(note.context),
            "audio_path": getattr(note, "audio_path", None),
        }

    def _write_last(self, data: dict) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.state_dir / "last.json.tmp"
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.replace(tmp, self._last_path())
        except OSError as exc:
            self.log.warning("could not write last.json: %s", exc)

    # ------------------------------------------------------------------
    # socket / TCP server
    # ------------------------------------------------------------------

    @property
    def endpoint(self) -> str:
        return ipc.describe_endpoint(socket_file=self.socket_path, port=self.ipc_port)

    def bind(self) -> None:
        self.runtime_base.mkdir(parents=True, exist_ok=True)
        if paths.is_windows():
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                except OSError:
                    pass
            try:
                sock.bind((paths.DEFAULT_IPC_HOST, self.ipc_port))
            except OSError as exc:
                sock.close()
                raise OSError(
                    f"cannot listen on tcp {paths.DEFAULT_IPC_HOST}:{self.ipc_port}: "
                    f"{exc} (is another pushnote daemon running? "
                    "set PUSHNOTE_IPC_PORT to use another port)"
                ) from exc
            sock.listen(16)
            sock.settimeout(0.2)
            self._server = sock
            self.log.info(
                "IPC listening on tcp %s:%d", paths.DEFAULT_IPC_HOST, self.ipc_port
            )
            return

        try:
            os.chmod(self.runtime_base, 0o700)
        except OSError:
            pass
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            self.log.debug("could not unlink stale socket: %s", exc)

        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(self.socket_path))
        try:
            os.chmod(self.socket_path, 0o600)
        except OSError:
            pass
        sock.listen(16)
        sock.settimeout(0.2)
        self._server = sock

    def _start_warmup(self) -> None:
        if self._warmed:
            return
        self._warmed = True

        def _warm() -> None:
            try:
                ok = self.stt.warm()
                if ok is False:
                    self.log.warning("STT warm-up failed; will retry lazily")
            except Exception as exc:  # noqa: BLE001
                self.log.warning("STT warm-up failed: %s", exc)

        threading.Thread(target=_warm, name="pushnote-warmup", daemon=True).start()

    def serve_forever(self) -> None:
        self._stopping.clear()
        self.bind()
        self._start_warmup()
        self._start_bridge()
        self._start_outbox_worker()
        self._start_update_checker()
        try:
            self._accept_loop()
        finally:
            self._cleanup()

    def start_background(self) -> threading.Thread:
        self._stopping.clear()
        self.bind()
        self._start_warmup()
        self._start_bridge()
        self._start_outbox_worker()
        self._start_update_checker()

        def run() -> None:
            try:
                self._accept_loop()
            finally:
                self._cleanup()

        thread = threading.Thread(target=run, name="pushnote-daemon", daemon=True)
        self._thread = thread
        thread.start()
        return thread

    def stop(self) -> None:
        self._stopping.set()
        with self._lock:
            if self.machine.state != State.IDLE:
                self.machine.cancel()
            self._invalidate_attempt_locked()
        self._cleanup()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _cleanup(self) -> None:
        sock = self._server
        self._server = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if not paths.is_windows():
            try:
                self.socket_path.unlink()
            except OSError:
                pass
        self._stop_bridge()
        self._stop_outbox_worker()
        self._stop_update_checker()
        self._thread = None

    def _start_bridge(self) -> None:
        try:
            self.bridge.start()
        except Exception as exc:  # noqa: BLE001
            self.log.warning("browser bridge failed to start: %s", exc)

    def _stop_bridge(self) -> None:
        try:
            self.bridge.stop()
        except Exception as exc:  # noqa: BLE001
            self.log.debug("browser bridge stop failed: %s", exc)

    def _accept_loop(self) -> None:
        while not self._stopping.is_set():
            sock = self._server
            if sock is None:
                break
            try:
                conn, _ = sock.accept()
            except socket.timeout:
                continue
            except OSError as exc:
                if self._stopping.is_set():
                    break
                self.log.debug("accept failed: %s", exc)
                continue
            try:
                self._handle_connection(conn)
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def _handle_connection(self, conn: socket.socket) -> None:
        conn.settimeout(1.0)
        buf = b""
        try:
            while b"\n" not in buf:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > 1_000_000:
                    break
        except OSError:
            return
        if not buf.strip():
            return
        line = buf.split(b"\n", 1)[0]
        try:
            req = json.loads(line.decode("utf-8"))
            if not isinstance(req, dict):
                raise ValueError("request must be a JSON object")
        except Exception as exc:  # noqa: BLE001
            response = {"ok": False, "error": f"invalid request: {exc}"}
        else:
            try:
                response = self._handle_request(req)
            except Exception as exc:  # noqa: BLE001
                self.log.exception("IPC request failed: %s", exc)
                response = {"ok": False, "error": str(exc)}
        try:
            conn.sendall((json.dumps(response) + "\n").encode("utf-8"))
        except OSError:
            pass

    def _handle_request(self, req: dict) -> dict:
        cmd = req.get("cmd")
        if not isinstance(cmd, str) or not cmd:
            return {"ok": False, "error": "missing cmd"}
        if cmd == "toggle":
            return self._handle_toggle()
        if cmd == "status":
            return self._handle_status()
        if cmd == "cancel":
            return self._handle_cancel()
        if cmd == "last":
            return self._handle_last()
        if cmd == "sinks":
            return self._handle_sinks()
        if cmd == "retry":
            return self._handle_retry(req)
        if cmd == "config.get":
            return self._handle_config_get()
        if cmd == "config.set":
            return self._handle_config_set(req)
        if cmd == "stt.models":
            return self._handle_stt_models()
        if cmd == "stt.download":
            return self._handle_stt_download(req)
        if cmd == "update.check":
            return self._handle_update_check(req)
        if cmd == "update.install":
            return self._handle_update_install()
        if cmd == "ping":
            return {"ok": True, "pong": True}
        return {"ok": False, "error": f"unknown command: {cmd}"}

    # ------------------------------------------------------------------
    # command handlers
    # ------------------------------------------------------------------

    def _handle_status(self) -> dict:
        with self._lock:
            last = self._last
        with self._update_lock:
            update = self._update
        outbox_counts = self._safe_outbox_counts()
        return {
            "ok": True,
            "state": self.machine.state.value,
            "last": last,
            "outbox": outbox_counts,
            "update": update,
        }

    def _safe_outbox_counts(self) -> dict[str, int]:
        try:
            return self.outbox.counts()
        except Exception as exc:  # noqa: BLE001
            self.log.warning("could not read outbox counts: %s", exc)
            return {"pending": 0, "delivered": 0, "failed": 0}

    def _handle_retry(self, req: dict) -> dict:
        entry_id = req.get("id")
        parsed_id: int | None = None
        if entry_id is not None:
            try:
                parsed_id = int(entry_id)
            except (TypeError, ValueError):
                return {"ok": False, "error": f"invalid id: {entry_id!r}"}
        try:
            requeued = self.outbox.retry_now(parsed_id)
        except Exception as exc:  # noqa: BLE001
            self.log.exception("retry request failed: %s", exc)
            return {"ok": False, "error": str(exc)}
        self._outbox_wake.set()
        self.log.info("retry requested: requeued=%d", requeued)
        return {
            "ok": True,
            "requeued": requeued,
            "outbox": self._safe_outbox_counts(),
        }

    def _handle_last(self) -> dict:
        with self._lock:
            return {"ok": True, "note": self._last}

    def _handle_sinks(self) -> dict:
        return {
            "ok": True,
            "configured": self.cfg.sink,
            "available": available_sinks(),
            "instances": self._sink_instances_payload(),
        }

    def _handle_stt_models(self) -> dict:
        with self._lock:
            configured = self.cfg.stt.model
        models = [
            {
                "id": model_id,
                "cached": models_mod.is_model_cached(
                    model_id, cache_dir=self._model_cache_dir
                ),
            }
            for model_id in models_mod.suggested_models(configured)
        ]
        with self._model_job_lock:
            job = dict(self._model_job) if self._model_job is not None else None
        try:
            download_dir = str(models_mod.hf_hub_cache_dir(self._model_cache_dir))
        except Exception:  # noqa: BLE001
            download_dir = ""
        return {
            "ok": True,
            "models": models,
            "job": job,
            "download_dir": download_dir,
        }

    def _handle_stt_download(self, req: dict) -> dict:
        raw = req.get("model")
        if not isinstance(raw, str) or not raw.strip():
            return {"ok": False, "error": "model: must be a non-empty string"}
        model = raw.strip()
        with self._model_job_lock:
            job = self._model_job
            if job is not None and job.get("state") == "downloading":
                return {
                    "ok": False,
                    "error": f"a download is already running ({job.get('model')})",
                }
            if models_mod.is_model_cached(model, cache_dir=self._model_cache_dir):
                self._model_job = {
                    "model": model,
                    "state": "done",
                    "error": None,
                }
                return {"ok": True, "job": dict(self._model_job)}
            self._model_job = {
                "model": model,
                "state": "downloading",
                "error": None,
            }
            snapshot = dict(self._model_job)
        threading.Thread(
            target=self._run_model_download,
            args=(model,),
            name=f"pushnote-model-{model}",
            daemon=True,
        ).start()
        return {"ok": True, "job": snapshot}

    def _build_stt_engine(self, stt_cfg):
        factory = self._stt_factory or (lambda c: SttEngine(c))
        return factory(stt_cfg)

    def _run_model_download(self, model: str) -> None:
        started = time.monotonic()
        error: str | None = None
        try:
            if self._model_downloader is not None:
                result = self._model_downloader(model)
            else:
                result = models_mod.download_model(
                    model, cache_dir=self._model_cache_dir
                )
            if result is None:
                error = f"download failed for {model}"
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"[:200]
        elapsed = time.monotonic() - started
        with self._model_job_lock:
            self._model_job = {
                "model": model,
                "state": "error" if error else "done",
                "error": error,
            }
        self.log.info(
            "model download model=%s state=%s duration_s=%.2f%s",
            model,
            "error" if error else "done",
            elapsed,
            f" error={error}" if error else "",
        )
        if error:
            return
        warm_engine = None
        with self._lock:
            if self.cfg.stt.model == model:
                try:
                    warm_engine = self._build_stt_engine(self.cfg.stt)
                    self.stt = warm_engine
                except Exception as exc:  # noqa: BLE001
                    self.log.exception(
                        "could not swap in newly downloaded STT: %s", exc
                    )
                    warm_engine = None
        if warm_engine is not None:
            threading.Thread(
                target=self._warm_engine,
                args=(warm_engine,),
                name="pushnote-stt-warmup",
                daemon=True,
            ).start()

    def _handle_config_get(self) -> dict:
        from . import __version__

        with self._lock:
            cfg = self.cfg
            config = config_to_dict(cfg)
            config_path = str(self._config_path())
            sink_options = self._all_sink_options()
            configured_source = cfg.audio.source
        meta = {
            "version": __version__,
            "config_path": config_path,
            "sinks": sink_options,
            "available_sinks": available_sinks(),
            "sink_types": sink_types(),
            "audio_sources": list_audio_sources(configured_source),
            "stt_models": models_mod.suggested_models(cfg.stt.model),
            "stt_devices": list(STT_DEVICES),
            "stt_compute_types": list(STT_COMPUTE_TYPES),
            "preview_modes": available_preview_modes(),
        }
        return {"ok": True, "config": config, "meta": meta}

    def _handle_config_set(self, req: dict) -> dict:
        raw = req.get("config")
        with self._config_lock:
            target = self._config_path()
            try:
                validated = validate_config_dict(raw, path=target)
            except ConfigError as exc:
                return {"ok": False, "error": str(exc)}
            try:
                save_config(validated, target)
            except OSError as exc:
                self.log.error("config write failed: %s", exc)
                return {
                    "ok": False,
                    "error": f"config_path: could not write {target}: {exc}",
                }
            try:
                new_cfg = load_config(target)
            except ConfigError as exc:
                self.log.error("config reload failed after write: %s", exc)
                return {
                    "ok": False,
                    "error": f"config_path: saved config is invalid: {exc}",
                }
            try:
                applied = self._apply_config(new_cfg)
            except Exception as exc:  # noqa: BLE001
                self.log.exception("config apply failed: %s", exc)
                return {"ok": False, "error": f"config: could not apply: {exc}"}
            enabled_ids = [
                iid
                for iid, block in new_cfg.sinks.items()
                if isinstance(block, dict) and block.get("enabled")
            ]
            self.log.info(
                "config updated sink=%s enabled=%s stt_restarted=%s",
                new_cfg.sink,
                ",".join(enabled_ids),
                applied.get("stt_restarted"),
            )
            return {
                "ok": True,
                "config": config_to_dict(new_cfg),
                "applied": applied,
            }

    def _apply_config(self, new_cfg: Config) -> dict:
        new_stt = None
        with self._lock:
            old_cfg = self.cfg
            stt_changed = dataclasses.asdict(old_cfg.stt) != dataclasses.asdict(
                new_cfg.stt
            )
            self.cfg = new_cfg
            self.router.reconfigure(new_cfg)

            if isinstance(self.audio, AudioRecorder):
                self.audio = AudioRecorder(new_cfg.audio, self.recording_dir)
            else:
                try:
                    self.audio.cfg = new_cfg.audio
                except Exception:  # noqa: BLE001
                    pass

            try:
                if self._notifier_factory is not None:
                    self.notifier = self._notifier_factory(new_cfg.preview)
                else:
                    self.notifier = Notifier(new_cfg.preview)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("could not rebuild notifier: %s", exc)

            self.outbox_poll_s = float(new_cfg.outbox.poll_seconds)
            try:
                self.outbox.set_backoff(new_cfg.outbox.backoff_s)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("could not update outbox backoff: %s", exc)

            if stt_changed:
                try:
                    new_stt = self._build_stt_engine(new_cfg.stt)
                    self.stt = new_stt
                except Exception as exc:  # noqa: BLE001
                    self.log.exception("could not create new STT engine: %s", exc)
                    new_stt = None
            self._outbox_wake.set()
            self._update_wake.set()
        if new_stt is not None:
            threading.Thread(
                target=self._warm_engine,
                args=(new_stt,),
                name="pushnote-stt-warmup",
                daemon=True,
            ).start()
        return {
            "sink": new_cfg.sink,
            "enabled_sinks": [
                iid
                for iid, block in new_cfg.sinks.items()
                if isinstance(block, dict) and block.get("enabled")
            ],
            "stt_restarted": new_stt is not None,
            "outbox": {
                "poll_seconds": new_cfg.outbox.poll_seconds,
                "backoff_s": list(new_cfg.outbox.backoff_s),
            },
        }

    # ------------------------------------------------------------------
    # update check / install
    # ------------------------------------------------------------------

    UPDATE_CHECK_INTERVAL_S = 24 * 3600

    def run_update_check(self) -> dict:
        """Run a synchronous update check, cache and return the result."""
        checker = self._update_checker or updater.check_for_update
        try:
            result = checker(__version__)
        except Exception as exc:  # noqa: BLE001
            result = updater.error_result(exc)
        if not isinstance(result, dict):
            result = updater.error_result("invalid update check result")
        with self._update_lock:
            self._update = result
        if result.get("ok"):
            self.log.info(
                "update check current=%s latest=%s has_update=%s pending=%s",
                result.get("current"),
                result.get("latest"),
                result.get("has_update"),
                result.get("pending"),
            )
        else:
            self.log.warning("update check failed: %s", result.get("error"))
        return result

    def _handle_update_check(self, req: dict) -> dict:  # noqa: ARG002
        result = self.run_update_check()
        # Always a JSON object with top-level ok; check fields live alongside.
        return result

    def _handle_update_install(self) -> dict:
        with self._update_lock:
            update = self._update
        if isinstance(update, dict) and update.get("ok"):
            if update.get("pending"):
                return {"ok": False, "error": updater.ASSETS_PENDING_ERROR}
            if not update.get("has_update"):
                return {"ok": False, "error": "up to date"}
        else:
            update = self.run_update_check()
            if not update.get("ok"):
                return {
                    "ok": False,
                    "error": update.get("error") or "update check failed",
                }
            if update.get("pending"):
                return {"ok": False, "error": updater.ASSETS_PENDING_ERROR}
            if not update.get("has_update"):
                return {"ok": False, "error": "up to date"}
        installer = self._update_installer or updater.install_update
        try:
            result = installer(update)
        except Exception as exc:  # noqa: BLE001
            self.log.exception("update install failed: %s", exc)
            return {"ok": False, "error": updater.short_error(exc)}
        if not isinstance(result, dict):
            return {"ok": False, "error": "invalid install result"}
        if result.get("ok"):
            self.log.info(
                "update install requested version=%s installing=%s downloaded=%s path=%s",
                result.get("version"),
                result.get("installing"),
                result.get("downloaded"),
                result.get("path"),
            )
        else:
            self.log.warning("update install failed: %s", result.get("error"))
        return result

    def _start_update_checker(self) -> None:
        if not self._auto_update_check:
            return
        if os.environ.get("PUSHNOTE_DISABLE_UPDATE_CHECK", "").strip().lower() in (
            "1",
            "true",
            "yes",
        ):
            self.log.info("update checker disabled by PUSHNOTE_DISABLE_UPDATE_CHECK")
            return
        thread = self._update_thread
        if thread is not None and thread.is_alive():
            return
        self._update_stop.clear()
        self._update_wake.clear()
        thread = threading.Thread(
            target=self._update_loop, name="pushnote-updates", daemon=True
        )
        self._update_thread = thread
        thread.start()

    def _stop_update_checker(self) -> None:
        self._update_stop.set()
        self._update_wake.set()
        thread = self._update_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._update_thread = None

    def _update_loop(self) -> None:
        while not self._update_stop.is_set():
            with self._lock:
                enabled = bool(self.cfg.updates.auto_check)
            if enabled:
                self.run_update_check()
            if self._update_stop.is_set():
                break
            self._update_wake.wait(self.UPDATE_CHECK_INTERVAL_S)
            self._update_wake.clear()

    def _warm_engine(self, engine) -> None:
        try:
            ok = engine.warm()
            if ok is False:
                self.log.warning("new STT engine warm-up failed; will retry lazily")
        except Exception as exc:  # noqa: BLE001
            self.log.warning("new STT engine warm-up failed: %s", exc)

    def _invalidate_attempt_locked(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
        if self._stop_event is not None:
            self._stop_event.set()
        self._attempt += 1
        self._stop_event = None
        self._cancel_event = None

    def _start_attempt_locked(self) -> int:
        """Start a recording attempt; caller holds ``self._lock``.

        Used by the hotkey START branch and by the preview's rerecord action
        (which bypasses the toggle debounce).
        """
        self._attempt += 1
        attempt = self._attempt
        stop_ev = threading.Event()
        cancel_ev = threading.Event()
        self._stop_event = stop_ev
        self._cancel_event = cancel_ev
        if self.machine.state != State.RECORDING:
            try:
                self.machine.set(State.RECORDING)
            except InvalidTransition:
                self.machine.force(State.RECORDING)
        self.log.info("state -> recording (attempt %d)", attempt)
        self.notifier.recording_indicator(self.cfg.hotkey.toggle)
        threading.Thread(
            target=self._run_attempt,
            args=(attempt, stop_ev, cancel_ev),
            name=f"pushnote-attempt-{attempt}",
            daemon=True,
        ).start()
        return attempt

    def _handle_toggle(self) -> dict:
        with self._lock:
            action = self.machine.toggle()
            if action is ToggleAction.IGNORE:
                return {
                    "ok": True,
                    "action": action.value,
                    "state": self.machine.state.value,
                }
            if action is ToggleAction.START:
                self._start_attempt_locked()
                return {
                    "ok": True,
                    "action": action.value,
                    "state": self.machine.state.value,
                }
            if action is ToggleAction.STOP:
                if self._stop_event is not None:
                    self._stop_event.set()
                self.log.info("stop requested; state -> transcribing")
                return {
                    "ok": True,
                    "action": action.value,
                    "state": self.machine.state.value,
                }
            # toggle during transcribing/reviewing/saving: discard in-flight note
            self._invalidate_attempt_locked()
            self.log.info("cancelled in-flight note via toggle")
            return {
                "ok": True,
                "action": action.value,
                "state": self.machine.state.value,
            }

    def _handle_cancel(self) -> dict:
        with self._lock:
            active = self.machine.state != State.IDLE
            if active:
                self.machine.cancel()
                self._invalidate_attempt_locked()
                self.log.info("cancelled in-flight note via cancel command")
            return {
                "ok": True,
                "cancelled": active,
                "state": self.machine.state.value,
            }

    # ------------------------------------------------------------------
    # worker
    # ------------------------------------------------------------------

    def _is_current(self, attempt: int) -> bool:
        with self._lock:
            return self._attempt == attempt

    def _aborted(self, attempt: int, cancel_ev: threading.Event) -> bool:
        return cancel_ev.is_set() or not self._is_current(attempt)

    def _set_state(self, attempt: int, state: State) -> bool:
        with self._lock:
            if self._attempt != attempt:
                return False
            try:
                self.machine.set(state)
            except InvalidTransition as exc:
                self.log.warning(
                    "unexpected transition (%s); forcing %s", exc, state.value
                )
                self.machine.force(state)
            return True

    def _finish_idle(self, attempt: int) -> None:
        with self._lock:
            if self._attempt != attempt:
                return
            try:
                self.machine.set(State.IDLE)
            except InvalidTransition:
                self.machine.force(State.IDLE)
            self._stop_event = None
            self._cancel_event = None

    def _delete(self, path: Path | str | None) -> None:
        if not path:
            return
        try:
            Path(path).unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            self.log.debug("could not delete %s: %s", path, exc)

    def _keep_recording(self, src_path: Path | str, note: Note) -> str | None:
        """Move the runtime WAV into keep_dir; fall back to keeping it put."""
        src = Path(src_path)
        if not src.exists():
            self.log.warning("could not keep recording: missing %s", src)
            return None
        keep_dir = paths.expand_path(self.cfg.audio.keep_dir)
        try:
            created = not keep_dir.exists()
            keep_dir.mkdir(parents=True, exist_ok=True)
            if created:
                try:
                    os.chmod(keep_dir, 0o700)
                except OSError:
                    pass
            stamp = note.created_at.strftime("%Y-%m-%d_%H%M%S")
            base = f"{stamp}_{note.id[:8]}"
            dest = keep_dir / f"{base}.wav"
            suffix = 2
            while dest.exists():
                dest = keep_dir / f"{base}-{suffix}.wav"
                suffix += 1
            shutil.move(str(src), str(dest))
            try:
                os.chmod(dest, 0o600)
            except OSError:
                pass
            self.log.info("kept recording path=%s", dest)
            return str(dest)
        except Exception as exc:  # noqa: BLE001
            self.log.warning(
                "could not move recording %s to %s: %s; leaving in runtime dir",
                src,
                keep_dir,
                exc,
            )
            return str(src)

    def _take_snapshot(self) -> Context:
        try:
            context = self.snapshotter()
            if isinstance(context, Context):
                return context
        except Exception as exc:  # noqa: BLE001
            self.log.warning("context snapshot failed: %s", exc)
        return default_context()

    def _run_attempt(
        self,
        attempt: int,
        stop_ev: threading.Event,
        cancel_ev: threading.Event,
    ) -> None:
        rec = None
        try:
            # Snapshot at press time, before recording starts.
            context = self._take_snapshot()
            if self._aborted(attempt, cancel_ev):
                return

            capture_t0 = time.monotonic()
            rec = self.audio.record(stop_ev, cancel_ev)
            capture_s = time.monotonic() - capture_t0
            if self._aborted(attempt, cancel_ev):
                if rec is not None:
                    self._delete(rec.path)
                return
            if rec is None:
                self.log.info("capture_s=%.2f speech=false (discarded)", capture_s)
                self._finish_idle(attempt)
                self.notifier.popup("pushnote: nothing captured — discarded", seconds=4)
                return
            self.log.info(
                "capture_s=%.2f audio_s=%.2f path=%s",
                capture_s,
                rec.duration_s,
                rec.path,
            )

            if not self._set_state(attempt, State.TRANSCRIBING):
                self._delete(rec.path)
                return

            prompt = None
            try:
                prompt = build_initial_prompt(context)
            except Exception as exc:  # noqa: BLE001
                self.log.debug("prompt build failed: %s", exc)

            try:
                result = self.stt.transcribe(rec.path, prompt=prompt)
            except Exception as exc:  # noqa: BLE001
                self.log.exception("STT failed: %s", exc)
                self._finish_idle(attempt)
                self.notifier.popup(
                    f"pushnote: transcription failed — {exc}", seconds=7
                )
                return
            if self._aborted(attempt, cancel_ev):
                self._delete(rec.path)
                return

            text = (result.text or "").strip()
            self.log.info(
                "stt audio_s=%.2f transcribe_s=%.2f load_s=%.2f device=%s segments=%d text_len=%d",
                result.audio_s,
                result.transcribe_s,
                result.load_s,
                result.device,
                result.segments,
                len(text),
            )
            if not text:
                self._delete(rec.path)
                self._finish_idle(attempt)
                self.notifier.popup("pushnote: nothing captured — discarded", seconds=4)
                return

            if not self._set_state(attempt, State.REVIEWING):
                self._delete(rec.path)
                return

            destinations = self._available_destinations()
            default_sink = self.cfg.sink
            result = self.notifier.edit(
                preview_title(context),
                text,
                "Edit note, Enter to save, Esc to discard",
                cancel_ev,
                chips=context_chips(context),
                destination=destination_label(default_sink),
                destinations=destinations,
                default_destination=default_sink,
            )
            if self._aborted(attempt, cancel_ev):
                self._delete(rec.path)
                return
            action = getattr(result, "action", "save")
            edited = getattr(result, "text", "")
            if action == "rerecord":
                self._delete(rec.path)
                with self._lock:
                    if self._attempt != attempt:
                        return
                    self.log.info("rerecord requested in preview; starting new attempt")
                    self._start_attempt_locked()
                return
            if action != "save":
                self._delete(rec.path)
                self._finish_idle(attempt)
                self.log.info("discarded in preview")
                self.notifier.popup("pushnote: discarded", seconds=3)
                return

            final_text = (edited or "").strip() or text

            if not self._set_state(attempt, State.SAVING):
                self._delete(rec.path)
                return

            note = Note(
                id=str(uuid.uuid4()),
                created_at=datetime.now().astimezone(),
                text=final_text,
                context=context,
            )
            chosen = getattr(result, "destination", None)
            valid_sinks = {name for name, _ in destinations}
            if not isinstance(chosen, str) or chosen not in valid_sinks:
                chosen = default_sink
            if self.cfg.audio.keep_audio and rec.path:
                note.audio_path = self._keep_recording(rec.path, note)
            try:
                entry_id = self.outbox.enqueue(note, chosen)
            except Exception as exc:  # noqa: BLE001
                self.log.exception("outbox enqueue failed: %s", exc)
                self._finish_idle(attempt)
                self.notifier.popup(f"pushnote: save failed — {exc}", seconds=8)
                return
            self._finish_idle(attempt)
            if not self.cfg.audio.keep_audio:
                self._delete(rec.path)
            self.log.info(
                "queued sink=%s entry=%d text_len=%d",
                chosen,
                entry_id,
                len(final_text),
            )
            # Immediate delivery is done by the outbox worker; waking it keeps
            # this attempt thread free and avoids double-delivering an entry.
            self._outbox_wake.set()
        except Exception as exc:  # noqa: BLE001
            self.log.exception("attempt failed: %s", exc)
            self._finish_idle(attempt)
            try:
                self.notifier.popup(f"pushnote: error — {exc}", seconds=7)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------
    # outbox worker
    # ------------------------------------------------------------------

    def _start_outbox_worker(self) -> None:
        thread = self._outbox_thread
        if thread is not None and thread.is_alive():
            return
        self._outbox_stop.clear()
        self._outbox_wake.clear()
        thread = threading.Thread(
            target=self._outbox_loop, name="pushnote-outbox", daemon=True
        )
        self._outbox_thread = thread
        thread.start()

    def _stop_outbox_worker(self) -> None:
        self._outbox_stop.set()
        self._outbox_wake.set()
        thread = self._outbox_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._outbox_thread = None
        try:
            self.outbox.close()
        except Exception as exc:  # noqa: BLE001
            self.log.debug("outbox close failed: %s", exc)

    def _outbox_loop(self) -> None:
        while not self._outbox_stop.is_set():
            try:
                self.process_outbox_once()
            except Exception as exc:  # noqa: BLE001
                self.log.exception("outbox worker error: %s", exc)
            if self._outbox_stop.is_set():
                break
            self._outbox_wake.wait(self.outbox_poll_s)
            self._outbox_wake.clear()

    def _popup(self, message: str, seconds: int = 8) -> None:
        try:
            self.notifier.popup(message, seconds=seconds)
        except Exception as exc:  # noqa: BLE001
            self.log.debug("popup failed: %s", exc)

    def process_outbox_once(self, now: float | None = None) -> int:
        """Deliver all currently due outbox entries; returns delivered count."""
        delivered = 0
        try:
            entries = self.outbox.due(now=now, limit=10)
        except Exception as exc:  # noqa: BLE001
            self.log.exception("could not read outbox: %s", exc)
            return 0
        ts = time.time() if now is None else float(now)
        for entry in entries:
            if self._outbox_stop.is_set():
                break
            if self._deliver_entry(entry, now=ts):
                delivered += 1
        return delivered

    def _deliver_entry(self, entry, *, now: float | None = None) -> bool:
        try:
            note = deserialize_note(entry.payload)
        except Exception as exc:  # noqa: BLE001
            message = f"invalid queued note: {exc}"
            self.log.error("outbox entry %d has %s", entry.id, message)
            try:
                self.outbox.mark_failed(entry.id, message, now=now)
            except Exception:  # noqa: BLE001
                self.log.exception("could not mark outbox entry %d failed", entry.id)
            self._popup("pushnote: save failed — invalid queued note", seconds=8)
            return False

        try:
            sink_name, receipt = self.router.deliver(note, entry.sink)
        except SinkError as exc:
            if exc.retryable:
                self._handle_retryable_failure(entry, exc.message, now=now)
            else:
                self._handle_failed(entry, exc.message)
            return False
        except Exception as exc:  # noqa: BLE001
            message = f"{type(exc).__name__}: {exc}"
            self.log.exception(
                "outbox entry %d sink=%s unexpected failure", entry.id, entry.sink
            )
            self._handle_retryable_failure(entry, message, now=now)
            return False

        receipt_dict = {
            "id": receipt.id,
            "path": receipt.path,
            "url": receipt.url,
        }
        try:
            self.outbox.mark_delivered(entry.id, receipt_dict)
        except Exception as exc:  # noqa: BLE001
            self.log.exception(
                "could not mark outbox entry %d delivered: %s", entry.id, exc
            )

        data = self._last_payload(note, receipt, sink=sink_name)
        with self._lock:
            self._last = data
        self._write_last(data)

        where = receipt.path or receipt.url or receipt.id
        retried = entry.attempts > 0
        self.log.info(
            "saved sink=%s entry=%d attempts=%d text_len=%d where=%s",
            sink_name,
            entry.id,
            entry.attempts,
            len(note.text or ""),
            where,
        )
        suffix = " (retried)" if retried else ""
        self._popup(f"pushnote: saved → {where}{suffix}", seconds=5)
        return True

    def _handle_retryable_failure(
        self, entry, message: str, *, now: float | None = None
    ) -> None:
        try:
            self.outbox.mark_retryable(entry.id, message, now=now)
        except Exception as exc:  # noqa: BLE001
            self.log.exception(
                "could not mark outbox entry %d retryable: %s", entry.id, exc
            )
        updated = None
        try:
            updated = self.outbox.get(entry.id)
        except Exception:  # noqa: BLE001
            pass
        attempts = updated.attempts if updated is not None else entry.attempts + 1
        self.log.warning(
            "outbox entry %d sink=%s retryable failure (attempt %d): %s",
            entry.id,
            entry.sink,
            attempts,
            message,
        )
        if entry.attempts == 0:
            self._popup(
                f"pushnote: queued — {entry.sink} unreachable, will retry",
                seconds=8,
            )

    def _handle_failed(self, entry, message: str) -> None:
        try:
            self.outbox.mark_failed(entry.id, message)
        except Exception as exc:  # noqa: BLE001
            self.log.exception(
                "could not mark outbox entry %d failed: %s", entry.id, exc
            )
        self.log.error(
            "outbox entry %d sink=%s non-retryable failure: %s",
            entry.id,
            entry.sink,
            message,
        )
        self._popup(f"pushnote: save failed — {message}", seconds=8)


__all__ = ["Daemon", "IpcError"]
