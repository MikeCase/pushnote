"""Pushnote daemon: state machine, capture/STT worker, unix socket IPC."""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import socket
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import paths
from .audio import AudioRecorder
from .config import Config
from .context import Context, default_context, take_snapshot
from .ipc import IpcError
from .note import Note
from .formatter import context_chips
from .notifier import Notifier, destination_label, preview_title
from .sinks import available_sinks, create_sink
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
        runtime_dir: Path | str | None = None,
        state_dir: Path | str | None = None,
        logger: logging.Logger | None = None,
        debounce_s: float = 0.3,
    ):
        self.cfg = cfg
        self.log = logger or logging.getLogger("pushnote.daemon")

        self.runtime_base = (
            Path(runtime_dir) if runtime_dir is not None else paths.runtime_base()
        )
        self.recording_dir = self.runtime_base / "pushnote"
        self.socket_path = (
            Path(socket_file)
            if socket_file is not None
            else self.runtime_base / "pushnote.sock"
        )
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

        self.audio = (
            audio if audio is not None else AudioRecorder(cfg.audio, self.recording_dir)
        )
        self.stt = stt if stt is not None else SttEngine(cfg.stt)
        self.sink = sink if sink is not None else create_sink(cfg)
        self.notifier = notifier if notifier is not None else Notifier(cfg.preview)
        self.snapshotter = snapshotter if snapshotter is not None else take_snapshot
        self._last = self._load_last()

    # ------------------------------------------------------------------
    # persistence
    # ------------------------------------------------------------------

    def _last_path(self) -> Path:
        return self.state_dir / "last.json"

    def _load_last(self) -> dict | None:
        try:
            raw = json.loads(self._last_path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return raw if isinstance(raw, dict) else None

    def _last_payload(self, note: Note, receipt) -> dict:
        return {
            "id": note.id,
            "created_at": note.created_at.isoformat(timespec="seconds"),
            "text": note.text,
            "sink": self.cfg.sink,
            "where": {
                "id": receipt.id,
                "path": receipt.path,
                "url": receipt.url,
            },
            "context": dataclasses.asdict(note.context),
        }

    def _write_last(self, data: dict) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.state_dir / "last.json.tmp"
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.replace(tmp, self._last_path())
        except OSError as exc:
            self.log.warning("could not write last.json: %s", exc)

    def _complete_success(self, attempt: int, note: Note, receipt) -> bool:
        """Record last note and return to idle atomically for status readers."""
        data = self._last_payload(note, receipt)
        with self._lock:
            if self._attempt != attempt:
                return False
            self._last = data
            try:
                self.machine.set(State.IDLE)
            except InvalidTransition:
                self.machine.force(State.IDLE)
            self._stop_event = None
            self._cancel_event = None
        self._write_last(data)
        return True

    # ------------------------------------------------------------------
    # socket server
    # ------------------------------------------------------------------

    def bind(self) -> None:
        self.runtime_base.mkdir(parents=True, exist_ok=True)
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
        try:
            self._accept_loop()
        finally:
            self._cleanup()

    def start_background(self) -> threading.Thread:
        self._stopping.clear()
        self.bind()
        self._start_warmup()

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
        try:
            self.socket_path.unlink()
        except OSError:
            pass
        self._thread = None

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
        if cmd == "ping":
            return {"ok": True, "pong": True}
        return {"ok": False, "error": f"unknown command: {cmd}"}

    # ------------------------------------------------------------------
    # command handlers
    # ------------------------------------------------------------------

    def _handle_status(self) -> dict:
        with self._lock:
            last = self._last
            return {"ok": True, "state": self.machine.state.value, "last": last}

    def _handle_last(self) -> dict:
        with self._lock:
            return {"ok": True, "note": self._last}

    def _handle_sinks(self) -> dict:
        return {
            "ok": True,
            "configured": self.cfg.sink,
            "available": available_sinks(),
        }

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
        self.notifier.recording_indicator()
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

            result = self.notifier.edit(
                preview_title(context),
                text,
                "Edit note, Enter to save, Esc to discard",
                cancel_ev,
                chips=context_chips(context),
                destination=destination_label(self.cfg.sink),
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
            save_t0 = time.monotonic()
            try:
                receipt = self.sink.add_note(note)
            except Exception as exc:  # noqa: BLE001
                self.log.exception("sink save failed: %s", exc)
                self._finish_idle(attempt)
                self.notifier.popup(f"pushnote: save failed — {exc}", seconds=8)
                return
            save_s = time.monotonic() - save_t0
            where = receipt.path or receipt.url or receipt.id
            completed = self._complete_success(attempt, note, receipt)
            if not self.cfg.audio.keep_audio:
                self._delete(rec.path)
            self.log.info(
                "saved sink=%s save_s=%.2f text_len=%d where=%s",
                self.cfg.sink,
                save_s,
                len(final_text),
                where,
            )
            if completed:
                self.notifier.popup(f"pushnote: saved → {where}", seconds=5)
        except Exception as exc:  # noqa: BLE001
            self.log.exception("attempt failed: %s", exc)
            self._finish_idle(attempt)
            try:
                self.notifier.popup(f"pushnote: error — {exc}", seconds=7)
            except Exception:  # noqa: BLE001
                pass


__all__ = ["Daemon", "IpcError"]
