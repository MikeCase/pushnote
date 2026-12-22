#!/usr/bin/env python3
"""M0 spike: record a short clip from the headset mic, transcribe with faster-whisper."""

import argparse
import array
import os
import subprocess
import sys
import time
import wave
from pathlib import Path

DEFAULT_SOURCE = os.environ.get("PUSHNOTE_AUDIO_SOURCE", "")
HERE = Path(__file__).resolve().parent


def record(
    path: Path,
    seconds: float,
    source: str,
    rate: int = 16000,
    wait_speech: bool = False,
) -> None:
    raw = path.with_suffix(".raw")
    cmd = ["pw-record"]
    if source:
        cmd.append("--target=" + source)
    cmd += [
        "--rate",
        str(rate),
        "--channels",
        "1",
        "--format",
        "s16",
        "--latency",
        "50ms",
        "--media-category",
        "Capture",
        "--media-role",
        "Production",
    ]
    t0 = time.monotonic()
    if wait_speech:
        print("Listening for speech (up to 30s) ... speak now", flush=True)
        p = subprocess.Popen(cmd + ["-"], stdout=subprocess.PIPE)
        chunks: list[bytes] = []
        started = False
        started_at = 0.0
        last_loud = 0.0
        deadline = t0 + 30
        ignore_until = t0 + 0.6  # skip pw-record startup click
        # read in ~0.1s blocks (1600 samples = 3200 bytes)
        hold = 2500
        while time.monotonic() < deadline:
            block = p.stdout.read(3200)
            if not block:
                break
            now = time.monotonic()
            if now < ignore_until:
                continue
            chunks.append(block)
            samples = array.array("h", block)
            rms = (sum(s * s for s in samples) / max(1, len(samples))) ** 0.5
            if rms > 350:
                if not started:
                    started = True
                    started_at = now
                    print("Speech detected, recording ...", flush=True)
                last_loud = now
            if started and (
                now - started_at >= seconds
                or (last_loud and now - last_loud >= hold / 1000)
            ):
                break
        p.terminate()
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            p.kill()
        data = b"".join(chunks)
        if not started:
            print("No speech detected in 30s.", flush=True)
            return
    else:
        print(f"Recording {seconds:.0f}s from {source} ... speak now", flush=True)
        with raw.open("wb") as f:
            p = subprocess.Popen(cmd + ["-"], stdout=f)
            try:
                time.sleep(seconds)
            finally:
                p.terminate()
                try:
                    p.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    p.kill()
        data = raw.read_bytes()
    elapsed = time.monotonic() - t0
    if raw.exists():
        raw.unlink()
    samples = array.array("h", data)
    peak = max((abs(s) for s in samples), default=0)
    rms = (sum(s * s for s in samples) / max(1, len(samples))) ** 0.5
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data)
    print(
        f"Captured {len(samples) / rate:.2f}s in {elapsed:.2f}s wall; "
        f"peak={peak} rms={rms:.0f} (of 32768) -> {path}"
    )


def transcribe(
    path: Path, model_name: str, device: str, compute_type: str, prompt: str | None
) -> None:
    from faster_whisper import WhisperModel

    t0 = time.monotonic()
    model = WhisperModel(model_name, device=device, compute_type=compute_type)
    load_s = time.monotonic() - t0
    print(f"Model {model_name} loaded on {device} ({compute_type}) in {load_s:.2f}s")

    import numpy as np

    with wave.open(str(path), "rb") as w:
        assert (
            w.getnchannels() == 1
            and w.getsampwidth() == 2
            and w.getframerate() == 16000
        )
        audio = (
            np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(
                np.float32
            )
            / 32768.0
        )
        audio = audio - audio.mean()
        peak = float(np.abs(audio).max()) or 1.0
        audio = audio / peak * 0.9  # headset mic is quiet; normalize before STT

    t1 = time.monotonic()
    segments, info = model.transcribe(
        audio,
        language="en",
        beam_size=5,
        vad_filter=True,
        initial_prompt=prompt,
    )
    segs = list(segments)
    elapsed = time.monotonic() - t1
    dur = info.duration
    print(
        f"Transcribed {dur:.2f}s audio in {elapsed:.2f}s "
        f"(RTF {elapsed / max(dur, 1e-6):.2f}); language={info.language} p={info.language_probability:.2f}"
    )
    for s in segs:
        print(f"  [{s.start:5.2f} -> {s.end:5.2f}] {s.text}")
    text = " ".join(s.text.strip() for s in segs).strip()
    print(f"TEXT: {text!r}")


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    rec = sub.add_parser("record")
    rec.add_argument("--seconds", type=float, default=10)
    rec.add_argument("--source", default=DEFAULT_SOURCE)
    rec.add_argument("--out", type=Path, default=HERE / "note.wav")
    rec.add_argument("--wait-speech", action="store_true")

    tr = sub.add_parser("transcribe")
    tr.add_argument("--wav", type=Path, default=HERE / "note.wav")
    tr.add_argument("--model", default="large-v3-turbo")
    tr.add_argument("--device", default="cuda")
    tr.add_argument("--compute-type", default="float16")
    tr.add_argument("--prompt", default=None)

    dl = sub.add_parser("download")
    dl.add_argument("--model", default="large-v3-turbo")

    args = ap.parse_args()
    if args.cmd == "record":
        record(args.out, args.seconds, args.source, wait_speech=args.wait_speech)
    elif args.cmd == "transcribe":
        transcribe(args.wav, args.model, args.device, args.compute_type, args.prompt)
    elif args.cmd == "download":
        from faster_whisper import WhisperModel

        t0 = time.monotonic()
        WhisperModel(args.model, device="cuda", compute_type="float16")
        print(f"downloaded + loaded {args.model} in {time.monotonic() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
